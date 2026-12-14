"""
services/gate_service.py — Logic untuk stats, analytics, network, load balance.

Semua fungsi get_*_data() yang dulu ada di dashboard.py dipindah ke sini.
Route handler di routes/ cukup panggil fungsi dari sini — tidak ada
logic di dalam route handler.

Kenapa dipisah:
- Bisa di-test tanpa perlu jalankan HTTP server.
- Route handler jadi pendek dan mudah dibaca.
- Kalau perlu ganti sumber data (misal dari Redis ke DB lain),
  cukup ubah di sini, route tidak perlu disentuh.
"""

import json
import time
from datetime import datetime
from collections import defaultdict

from backend.services.redis_service import r


def _gate_ids() -> list:
    """
    Daftar gate dari set indeks gate:index (O(1) SMEMBERS).

    Sebelumnya setiap snapshot memakai scan_iter("gate:stats:*"), yang
    memaksa Redis menyisir SELURUH keyspace — termasuk ribuan
    gate:registered:* — sekali per detik. Terukur 186 ms pada 5.000
    peserta hanya untuk get_stats.
    """
    ids = r.smembers("gate:index")
    if ids:
        return sorted(ids, key=lambda x: int(x))
    # Fallback deployment lama sebelum indeks ada.
    return sorted({k.split(":")[-1] for k in r.scan_iter("gate:stats:*")},
                  key=lambda x: int(x))


def get_stats(entered: int | None = None) -> dict:
    """
    Statistik utama: total peserta terdaftar, sudah masuk, total tap,
    status per gate, dan jumlah gate online.

    `entered` boleh dilewatkan kalau pemanggil sudah menghitungnya
    (lihat get_snapshot) supaya pipeline peserta tidak jalan dua kali
    dalam satu detik.

    total_entry pakai counter O(1) gate:counter:total_entry —
    tidak loop semua UID terdaftar (lihat redis_handler.py untuk
    penjelasan kenapa ini penting untuk performa saat peserta ribuan).
    """
    total_reg   = r.scard("gate:registered:all") or 0
    total_entry = int(r.get("gate:counter:total_entry") or 0)
    # Keluar dihitung terpisah: gate keluar tidak memotong kuota, jadi
    # angkanya tidak boleh dicampur dengan total_entry.
    total_exit  = int(r.get("gate:counter:total_exit") or 0)
    gate_stats  = {}
    now         = datetime.now()
    # Heartbeat gate tiap 30 detik (terukur 30,0-30,3 s). Timeout harus
    # menoleransi minimal satu heartbeat hilang di RSSI rendah.
    HB_TIMEOUT  = 90

    for gid in _gate_ids():
        data = r.hgetall(f"gate:stats:{gid}")
        gate_stats[f"gate_{gid}"] = {
            "total_tap": int(data.get("total_tap", 0)),
            "last_seen": data.get("last_seen", "-"),
        }

    for gid in _gate_ids():
        hb_data   = r.hgetall(f"gate:heartbeat:{gid}")
        gate_name = f"gate_{gid}"
        if gate_name not in gate_stats:
            gate_stats[gate_name] = {"total_tap": 0, "last_seen": "-"}
        last_hb = hb_data.get("last_heartbeat", "")
        online  = False
        if last_hb:
            try:
                hb_time = datetime.strptime(last_hb, "%Y-%m-%dT%H:%M:%S")
                online  = (now - hb_time).total_seconds() < HB_TIMEOUT
            except Exception:
                pass
        gate_stats[gate_name]["online"] = online
        # reader_fail=1 → PN532 bisu. Gate masih mengirim heartbeat, jadi
        # "online" saja menyesatkan: tampilkan sebagai reader bermasalah.
        gate_stats[gate_name]["reader_ok"] = (hb_data.get("reader_fail", "0") == "0")
        gate_stats[gate_name]["rssi"]      = int(hb_data.get("rssi", 0) or 0)

    locked_gates = r.smembers("gate:lockdown:active")
    for gate_name, info in gate_stats.items():
        gid = gate_name.replace("gate_", "")
        info["locked"] = gid in locked_gates

    online_count = sum(1 for g in gate_stats.values() if g.get("online"))
    return {
        "total_registered":     total_reg,
        "total_entry":          total_entry,
        # Catatan: dulu baris ini total_entry, sehingga satu peserta bisa
        # terhitung 3x (300%) saat token_max > 1. Angka unik yang benar
        # dihitung dari last_entry per peserta, lihat get_quota().
        "total_unique_entries": entered if entered is not None else _count_entered(),
        "total_exit":           total_exit,
        "total_tap":            sum(g["total_tap"] for g in gate_stats.values()),
        "gates":                gate_stats,
        "online_gates":         online_count,
        "timestamp":            time.strftime("%H:%M:%S"),
    }


# Alasan penolakan yang mungkin muncul di gate:log
DENY_REASONS = {
    "denied_unregistered": "Kartu belum terdaftar",
    "denied_token_empty":  "Kuota habis",
    "denied_locked":       "Gate terkunci",
}

# Jendela waktu untuk panel "Kenapa ditolak"
DENY_WINDOW_MIN = 5


def get_deny_reasons() -> dict:
    """
    Hitung alasan penolakan dalam DENY_WINDOW_MIN menit terakhir.

    Dipakai panitia saat acara: kalau banyak orang ditolak, panel ini
    menunjukkan sebabnya tanpa perlu buka terminal. Sumbernya gate:log
    (500 entri terakhir), jadi tidak perlu key Redis baru.
    """
    cutoff = time.time() - DENY_WINDOW_MIN * 60
    counts = {k: 0 for k in DENY_REASONS}
    last   = {}
    total  = 0

    for raw in r.lrange("gate:log", 0, 499):
        try:
            e  = json.loads(raw)
            ts = e.get("server_timestamp") or e.get("timestamp") or ""
            if not ts:
                continue
            dt = datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S")
            if dt.timestamp() < cutoff:
                continue
            status = e.get("status", "")
            if status not in DENY_REASONS:
                continue
            counts[status] += 1
            total          += 1
            last[status]    = ts[11:19]
        except Exception:
            continue

    return {
        "window_min": DENY_WINDOW_MIN,
        "total":      total,
        "reasons": [
            {
                "status": k,
                "label":  label,
                "count":  counts[k],
                "last":   last.get(k, "-"),
            }
            for k, label in DENY_REASONS.items()
        ],
    }


def _entered_and_tokenmax():
    """
    Hitung peserta yang sudah masuk + token_max yang berlaku, dengan SATU
    pipeline.

    Sebelumnya setiap peserta butuh HGET sendiri: untuk 3.000 peserta itu
    ~6.000 round-trip Redis per detik (snapshot 1 detik + get_quota), dan
    dashboard tersendat justru saat acara paling ramai. Pipeline mengubah
    biaya itu jadi satu round-trip.
    """
    # Jalur cepat O(1): receiver menaikkan gate:counter:unique_entry saat
    # peserta PERTAMA kali masuk. Tanpa ini, dashboard harus memindai
    # semua peserta tiap detik — terukur 570 ms untuk 5.000 peserta,
    # lebih dari separuh siklus 1 detik.
    counter = r.get("gate:counter:unique_entry")
    tmax = _common_token_max()
    if counter is not None:
        return int(counter), tmax
    return _count_entered_scan(), tmax


def _common_token_max():
    """
    token_max yang berlaku umum, atau None kalau peserta berbeda-beda.

    Dibaca dari hash kecil gate:meta:token_max yang diisi saat registrasi
    dan import (satu field per nilai token_max + jumlahnya). O(1), bukan
    satu HGET per peserta.
    """
    counts = r.hgetall("gate:meta:token_max")
    if not counts:
        return None
    if len(counts) != 1:
        return None          # peserta punya token_max berbeda-beda
    return int(next(iter(counts)))


def _count_entered_scan() -> int:
    """
    Fallback untuk data yang dibuat SEBELUM counter ada.
    Pemindaian penuh; hanya dipakai kalau gate:counter:unique_entry belum
    pernah ditulis (deployment lama / data hasil import manual).
    """
    uids = r.smembers("gate:registered:all")
    if not uids:
        return 0
    pipe = r.pipeline()
    for uid in uids:
        pipe.hget(f"gate:registered:{uid}", "last_entry")
    entered = 0
    for last in pipe.execute():
        if last and last != "-":
            entered += 1
    return entered


def _count_entered() -> int:
    """Peserta terdaftar yang benar-benar pernah masuk (punya last_entry)."""
    return _entered_and_tokenmax()[0]


def get_quota() -> dict:
    """
    Sisa kuota keseluruhan: berapa peserta terdaftar vs berapa yang
    sudah masuk. Angka yang paling sering ditanya panitia.

    "Sudah masuk" dihitung dari peserta TERDAFTAR yang punya
    last_entry, BUKAN dari gate:counter:total_entry. Counter itu
    kumulatif dan tidak di-reset saat data peserta dihapus, sehingga
    bisa melebihi jumlah terdaftar (pernah terukur 3 masuk dari 1
    terdaftar) dan menghasilkan persentase di atas 100.
    """
    entered, token_max = _entered_and_tokenmax()
    return _quota_body(entered, token_max)


def _quota_body(entered: int, token_max) -> dict:
    reg = r.scard("gate:registered:all") or 0
    return {
        "token_max":       token_max,
        "registered":      reg,
        "entered":         entered,
        "not_entered":     max(reg - entered, 0),
        "percent_entered": round(entered / reg * 100, 1) if reg else 0.0,
    }


def get_snapshot() -> dict:
    """
    Semua bagian payload dashboard dalam satu panggilan.

    Dipakai broadcast_loop. Pipeline peserta (_entered_and_tokenmax)
    dijalankan SEKALI, lalu hasilnya dipakai untuk stats dan quota —
    sebelumnya dua fungsi itu masing-masing membaca seluruh peserta,
    jadi biayanya dua kali lipat setiap detik.
    """
    entered, token_max = _entered_and_tokenmax()
    return {
        "stats":        get_stats(entered=entered),
        "analytics":    get_analytics(),
        "network":      get_network(),
        "quota":        _quota_body(entered, token_max),
        "deny_reasons": get_deny_reasons(),
    }


def get_analytics() -> dict:
    """
    Data untuk chart tap per menit, per gate.
    Ambil 1000 entri terakhir dari gate:log dan kelompokkan per menit.
    """
    entries  = r.lrange("gate:log", 0, 999)
    per_all  = defaultdict(lambda: {"allowed": 0, "denied": 0, "retry": 0})
    per_gate = defaultdict(lambda: defaultdict(lambda: {"allowed": 0, "denied": 0, "retry": 0}))

    for raw in entries:
        try:
            e      = json.loads(raw)
            ts     = e.get("server_timestamp") or e.get("timestamp", "")
            if not ts or "T" not in ts:
                continue
            minute  = ts[:16].replace("T", " ")
            status  = e.get("status", "")
            gate_id = str(e.get("gate_id", "all"))
            # duplicate = paket retry yang keputusannya sudah pernah diputar.
            # Menghitungnya sebagai "denied" membuat satu tap tampil dua kali
            # (sekali ditolak, sekali retry) di chart.
            if status == "allowed":
                key = "allowed"
            elif status == "duplicate":
                key = "retry"
            else:
                key = "denied"
            per_all[minute][key]           += 1
            per_gate[gate_id][minute][key] += 1
        except Exception:
            continue

    sorted_minutes = sorted(per_all.keys())[-30:]
    gates_data = {}
    for gid, minutes in per_gate.items():
        gates_data[f"gate_{gid}"] = {
            "allowed": [minutes.get(m, {}).get("allowed", 0) for m in sorted_minutes],
            "denied":  [minutes.get(m, {}).get("denied",  0) for m in sorted_minutes],
            "retry":   [minutes.get(m, {}).get("retry",   0) for m in sorted_minutes],
        }

    return {
        "labels":      sorted_minutes,
        "all_allowed": [per_all[m]["allowed"] for m in sorted_minutes],
        "all_denied":  [per_all[m]["denied"]  for m in sorted_minutes],
        "all_retry":   [per_all[m].get("retry", 0) for m in sorted_minutes],
        "gates":       gates_data,
    }


def get_load_balance() -> dict:
    """
    Deteksi ketidakseimbangan beban antar gate.
    Kalau gate paling ramai > 40% lebih sibuk dari gate paling sepi,
    return suggestion untuk redirect peserta.
    """
    gate_stats = {}
    for gid in _gate_ids():
        data = r.hgetall(f"gate:stats:{gid}")
        gate_stats[gid] = int(data.get("total_tap", 0))

    if not gate_stats:
        return {"status": "no_data", "suggestion": None, "gates": {}}

    total    = sum(gate_stats.values()) or 1
    busiest  = max(gate_stats, key=gate_stats.get)
    quietest = min(gate_stats, key=gate_stats.get)
    busy_pct = (gate_stats[busiest]  / total) * 100
    quiet_pct= (gate_stats[quietest] / total) * 100

    suggestion = None
    if len(gate_stats) > 1 and (busy_pct - quiet_pct) > 40:
        suggestion = {
            "from_gate": busiest,
            "to_gate":   quietest,
            "message":   (
                f"Gate {busiest} terlalu ramai ({gate_stats[busiest]} tap). "
                f"Arahkan ke Gate {quietest} ({gate_stats[quietest]} tap)."
            ),
            "severity": "high" if (busy_pct - quiet_pct) > 60 else "medium",
        }

    return {
        "status":   "ok",
        "suggestion": suggestion,
        "gates":    gate_stats,
        "busiest":  busiest,
        "quietest": quietest,
    }


def get_network() -> dict:
    """
    Latency dan RSSI per gate dari Redis.
    Latency dari gate:latency:{gid} (list integer ms).
    RSSI dari 200 entri terakhir gate:log.
    """
    gate_ids = {int(g) for g in _gate_ids()}

    # Parse gate:log SEKALI, bukan sekali per gate. Dulu 200 entri JSON
    # dibongkar ulang untuk setiap gate pada tiap snapshot (1 detik).
    rssi_by_gate = {}
    for raw in r.lrange("gate:log", 0, 199):
        try:
            e = json.loads(raw)
        except Exception:
            continue
        gid = e.get("gate_id")
        rssi = e.get("rssi")
        if gid is not None and rssi not in (None, 0):
            rssi_by_gate.setdefault(gid, []).append(rssi)

    result = {}
    for gid in sorted(gate_ids):
        # Riwayat latensi tumbuh terus; cukup 200 sampel terbaru untuk
        # current/min/max/avg/history. lrange(0,-1) menarik semuanya.
        latencies = r.lrange(f"gate:latency:{gid}", 0, 199)
        nums = [int(x) for x in latencies]

        rssi_values = rssi_by_gate.get(gid, [])[-20:]

        result[f"gate_{gid}"] = {
            "latency": {
                # store_latency memakai LPUSH → elemen [0] adalah sampel TERBARU
                "current": nums[0]   if nums else 0,
                "min":     min(nums) if nums else 0,
                "max":     max(nums) if nums else 0,
                "avg":     round(sum(nums) / len(nums)) if nums else 0,
                "samples": len(nums),
                "history": nums[-20:],
            },
            "rssi": {
                "current": rssi_values[-1]  if rssi_values else 0,
                "avg":     round(sum(rssi_values) / len(rssi_values)) if rssi_values else 0,
                "min":     min(rssi_values) if rssi_values else 0,
                "history": rssi_values[-20:],
            },
        }
    return result
