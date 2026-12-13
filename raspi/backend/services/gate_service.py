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


def get_stats() -> dict:
    """
    Statistik utama: total peserta terdaftar, sudah masuk, total tap,
    status per gate, dan jumlah gate online.

    total_entry pakai counter O(1) gate:counter:total_entry —
    tidak loop semua UID terdaftar (lihat redis_handler.py untuk
    penjelasan kenapa ini penting untuk performa saat peserta ribuan).
    """
    total_reg   = r.scard("gate:registered:all") or 0
    total_entry = int(r.get("gate:counter:total_entry") or 0)
    gate_stats  = {}
    now         = datetime.now()
    # Heartbeat gate tiap 30 detik (terukur 30,0-30,3 s). Timeout harus
    # menoleransi minimal satu heartbeat hilang di RSSI rendah.
    HB_TIMEOUT  = 90

    for key in r.scan_iter("gate:stats:*"):
        gid  = key.split(":")[-1]
        data = r.hgetall(key)
        gate_stats[f"gate_{gid}"] = {
            "total_tap": int(data.get("total_tap", 0)),
            "last_seen": data.get("last_seen", "-"),
        }

    for hb_key in r.scan_iter("gate:heartbeat:*"):
        gid       = hb_key.split(":")[-1]
        hb_data   = r.hgetall(hb_key)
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
        "total_unique_entries": _count_entered(),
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


def _count_entered() -> int:
    """
    Peserta terdaftar yang benar-benar pernah masuk (punya last_entry).
    Satu UID dihitung sekali, berapa pun jumlah tap-nya.
    """
    n = 0
    for uid in r.smembers("gate:registered:all"):
        last = r.hget(f"gate:registered:{uid}", "last_entry")
        if last and last != "-":
            n += 1
    return n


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
    reg     = r.scard("gate:registered:all") or 0
    entered = _count_entered()
    # token_max bisa berbeda antar peserta; kirim nilai yang berlaku umum
    # supaya UI tidak menebak "1".
    tmax = {r.hget(f"gate:registered:{u}", "token_max")
            for u in r.smembers("gate:registered:all")}
    tmax.discard(None)
    tmax.discard("")
    token_max = int(tmax.pop()) if len(tmax) == 1 else None
    return {
        "token_max":       token_max,
        "registered":      reg,
        "entered":         entered,
        "not_entered":     max(reg - entered, 0),
        "percent_entered": round(entered / reg * 100, 1) if reg else 0.0,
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
    for key in r.scan_iter("gate:stats:*"):
        gid = key.split(":")[-1]
        data = r.hgetall(key)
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
    gate_ids = set()
    for key in r.scan_iter("gate:latency:*"):
        gate_ids.add(int(key.split(":")[-1]))

    result = {}
    for gid in sorted(gate_ids):
        latencies = r.lrange(f"gate:latency:{gid}", 0, -1)
        nums = [int(x) for x in latencies]

        rssi_values = []
        for raw in r.lrange("gate:log", 0, 199):
            try:
                e = json.loads(raw)
                if e.get("gate_id") == gid and "rssi" in e and e["rssi"] != 0:
                    rssi_values.append(e["rssi"])
            except Exception:
                pass
        rssi_values = rssi_values[-20:]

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
