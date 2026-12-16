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


def to_epoch_ms(ts):
    """
    Ubah timestamp string (naive server-local, dengan/tanpa ms) jadi epoch ms.

    Semua timestamp receiver lama ditulis `datetime.now()` tanpa offset;
    nilai itu wall-clock server (Pi = Asia/Jakarta), jadi konversi ke epoch
    memakai timezone lokal server. Frontend lalu menampilkannya kembali
    dalam timezone device pengguna (Windows/Linux/macOS).
    """
    if ts is None:
        return None
    s = str(ts).strip()
    if not s or s == "-":
        return None
    s = s.replace(" ", "T")
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        return int(dt.timestamp() * 1000)
    except Exception:
        try:
            return int(datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").timestamp() * 1000)
        except Exception:
            return None


def entry_ts_ms(e: dict):
    """Epoch ms kanonik sebuah entri log/trace."""
    if not isinstance(e, dict):
        return None
    v = e.get("ts_ms")
    if v is not None:
        try:
            return int(v)
        except Exception:
            pass
    return to_epoch_ms(e.get("timestamp") or e.get("server_timestamp")
                       or e.get("last_heartbeat"))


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
        ls = data.get("last_seen", "-")
        ls_ms = data.get("last_seen_ms")
        try:
            ls_ms = int(ls_ms) if ls_ms is not None else to_epoch_ms(ls)
        except Exception:
            ls_ms = to_epoch_ms(ls)
        gate_stats[f"gate_{gid}"] = {
            "total_tap": int(data.get("total_tap", 0)),
            "last_seen": ls,
            "last_seen_ms": ls_ms,
        }

    for gid in _gate_ids():
        hb_data   = r.hgetall(f"gate:heartbeat:{gid}")
        gate_name = f"gate_{gid}"
        if gate_name not in gate_stats:
            gate_stats[gate_name] = {"total_tap": 0, "last_seen": "-",
                                     "last_seen_ms": None}
        last_hb = hb_data.get("last_heartbeat", "")
        online  = False
        hb_ms = hb_data.get("last_heartbeat_ms")
        try:
            if hb_ms is not None:
                online = (time.time() * 1000 - int(hb_ms)) / 1000 < HB_TIMEOUT
            elif last_hb:
                hb_time = datetime.strptime(last_hb, "%Y-%m-%dT%H:%M:%S")
                online  = (now - hb_time).total_seconds() < HB_TIMEOUT
        except Exception:
            pass
        gate_stats[gate_name]["online"] = online
        try:
            gate_stats[gate_name]["last_heartbeat_ms"] = (
                int(hb_ms) if hb_ms is not None else to_epoch_ms(last_hb))
        except Exception:
            gate_stats[gate_name]["last_heartbeat_ms"] = to_epoch_ms(last_hb)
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
        "server_ts_ms":         int(time.time() * 1000),
    }


# Alasan penolakan yang mungkin muncul di gate:log
DENY_REASONS = {
    "denied_unregistered":    "Kartu belum terdaftar",
    "denied_token_empty":     "Kuota habis",
    "denied_locked":          "Gate terkunci",
    "denied_wrong_direction": "Arah gate salah",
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
    cutoff_ms = (time.time() - DENY_WINDOW_MIN * 60) * 1000
    counts = {k: 0 for k in DENY_REASONS}
    last_ms = {}
    total  = 0

    for e in get_log_entries(500):
        try:
            ms = entry_ts_ms(e)
            if ms is None or ms < cutoff_ms:
                continue
            status = e.get("status", "")
            if status not in DENY_REASONS:
                continue
            counts[status] += 1
            total          += 1
            last_ms[status] = ms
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
                "last":   (time.strftime("%H:%M:%S", time.localtime(last_ms[k] / 1000))
                           if k in last_ms else "-"),
                "last_ms": last_ms.get(k),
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
    # Field dengan hitungan 0 ditinggalkan oleh re-import/revoke; abaikan.
    positive = {k: int(v) for k, v in counts.items() if int(v or 0) > 0}
    if len(positive) != 1:
        return None          # peserta punya token_max berbeda-beda
    return int(next(iter(positive)))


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
        "trace":        get_trace(300),
    }


def get_log_entries(limit: int = 100) -> list:
    """Entri gate:log terbaru dengan ts_ms kanonik (termasuk data lama)."""
    try:
        limit = max(1, min(int(limit or 100), 1000))
    except Exception:
        limit = 100
    out = []
    for raw in r.lrange("gate:log", 0, limit - 1):
        try:
            e = json.loads(raw)
            if not isinstance(e, dict):
                continue
            ms = entry_ts_ms(e)
            if ms is not None:
                e["ts_ms"] = ms
            out.append(e)
        except Exception:
            continue
    return out


def get_trace(limit: int = 200) -> list:
    """
    Log alur receiver/transmit: RX, DECISION, TX, GATEWAY, SERIAL.

    Berbeda dari gate:log (hanya keputusan akhir), gate:trace menyimpan
    seluruh tahap termasuk paket gagal/CRC error dan balasan yang dikirim
    balik ke gateway.
    """
    try:
        limit = max(1, min(int(limit or 200), 2000))
    except Exception:
        limit = 200
    out = []
    for raw in r.lrange("gate:trace", 0, limit - 1):
        try:
            e = json.loads(raw)
            if not isinstance(e, dict):
                continue
            if e.get("ts_ms") is None:
                ms = to_epoch_ms(e.get("timestamp") or e.get("ts"))
                if ms is not None:
                    e["ts_ms"] = ms
            out.append(e)
        except Exception:
            continue
    return out


def get_analytics() -> dict:
    """
    Data untuk chart tap per menit, per gate.

    Window selalu 30 menit terakhir (menit berjalan, termasuk bucket kosong)
    supaya chart benar-benar mewakili 30 menit terakhir dan sumbu waktu
    berurutan — bukan hanya menit yang kebetulan punya event (yang bisa
    melompati berjam-jam/hari pada log lama).

    Bucket memakai epoch-ms (menit UTC) sehingga tidak bergantung timezone;
    `labels_ms` dipakai frontend untuk memformat HH:MM di timezone device.
    """
    window_min = 30
    now_ms = int(time.time() * 1000)
    end_min = (now_ms // 60000) * 60000
    signed = [end_min - (window_min - 1 - i) * 60000 for i in range(window_min)]
    bucket_index = {m: i for i, m in enumerate(signed)}

    entries  = r.lrange("gate:log", 0, 999)
    keys = ("allowed", "denied", "retry", "exit")
    counts_all = {k: [0] * window_min for k in keys}
    per_gate = defaultdict(lambda: {k: [0] * window_min for k in keys})

    for raw in entries:
        try:
            e      = json.loads(raw)
            ms     = entry_ts_ms(e)
            if ms is None or ms < signed[0] or ms >= end_min + 60000:
                continue
            idx    = bucket_index.get((int(ms) // 60000) * 60000)
            if idx is None:
                continue
            status = e.get("status", "")
            gate_id = str(e.get("gate_id", "all"))
            # duplicate = paket retry yang keputusannya sudah pernah diputar.
            # exit/exit_unknown adalah kejadian keluar yang sah — bukan ditolak.
            if status == "allowed":
                key = "allowed"
            elif status == "duplicate":
                key = "retry"
            elif status in ("exit", "exit_unknown"):
                key = "exit"
            elif str(status).startswith("denied"):
                key = "denied"
            else:
                continue
            counts_all[key][idx]       += 1
            per_gate[gate_id][key][idx] += 1
        except Exception:
            continue

    labels = [datetime.fromtimestamp(m / 1000).strftime("%Y-%m-%d %H:%M") for m in signed]
    gates_data = {f"gate_{gid}": {k: counts for k, counts in data.items()}
                  for gid, data in per_gate.items()}

    return {
        "window_min":  window_min,
        "labels":      labels,
        "labels_ms":   signed,
        "all_allowed": counts_all["allowed"],
        "all_denied":  counts_all["denied"],
        "all_retry":   counts_all["retry"],
        "all_exit":    counts_all["exit"],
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
        nums = [int(x) for x in latencies]  # LPUSH → [0] = terbaru

        # gate:log juga LPUSH (terbaru di depan); ambil 20 terbaru lalu
        # balik supaya history berurutan lama→baru.
        rssi_values = rssi_by_gate.get(gid, [])[:20]

        result[f"gate_{gid}"] = {
            "latency": {
                # store_latency memakai LPUSH → elemen [0] adalah sampel TERBARU
                "current": nums[0]   if nums else 0,
                "min":     min(nums) if nums else 0,
                "max":     max(nums) if nums else 0,
                "avg":     round(sum(nums) / len(nums)) if nums else 0,
                "samples": len(nums),
                "history": list(reversed(nums[:20])),
            },
            "rssi": {
                "current": rssi_values[0]  if rssi_values else 0,
                "avg":     round(sum(rssi_values) / len(rssi_values)) if rssi_values else 0,
                "min":     min(rssi_values) if rssi_values else 0,
                "history": list(reversed(rssi_values[:20])),
            },
        }
    return result
