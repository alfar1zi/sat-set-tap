#!/usr/bin/env python3
"""Reset data uji sat-set-tap tanpa menghapus daftar peserta.

Dipakai sebelum setiap putaran pengujian jarak supaya hitungan tap,
log, anomali, dan lockdown mulai dari nol. Daftar peserta
(gate:registered:*, gate:meta:*) dipilih lewat --keep-participants.

Pemakaian di Raspberry Pi:

    python3 tools/reset_test_data.py            # pratinjau saja
    python3 tools/reset_test_data.py --yes      # hapus data uji
    python3 tools/reset_test_data.py --yes --wipe-participants
"""
import os
import sys

import redis

# Data operasional: selalu dihapus (log, hitungan, anomali, lockdown).
PREFIXES_UJI = (
    "gate:log",
    "gate:counter:",
    "gate:event:",
    "gate:air-latency:",
    "gate:latency:",
    "gate:anomaly:active:",
    "gate:anomaly:log",
    "gate:lockdown",
    "gate:status:",
    "gate:heartbeat:",
    "gate:stats:",
    "gate:index",
    "gate:gates",
)
# Data peserta: HANYA dihapus dengan --wipe-participants.
# gate:registered:all adalah indeks yang dipakai dashboard untuk menghitung
# peserta, jadi hash saja tidak cukup dipertahankan.
PREFIXES_PESERTA = (
    "gate:registered:",
    "gate:meta:",
)
PREFIX_PESERTA = "gate:registered:"


def koneksi():
    return redis.Redis(
        host=os.getenv("REDIS_HOST", "localhost"),
        port=int(os.getenv("REDIS_PORT", "6379")),
        password=os.getenv("REDIS_PASS") or None,
        db=int(os.getenv("REDIS_DB", "0")),
        decode_responses=True,
    )


def kunci_sasaran(r, wipe_participants):
    sasaran = []
    for key in r.scan_iter("gate:*", count=1000):
        operasional = any(key == p or key.startswith(p) for p in PREFIXES_UJI)
        peserta = any(key == p or key.startswith(p) for p in PREFIXES_PESERTA)
        if operasional or (peserta and wipe_participants):
            sasaran.append(key)
    return sorted(sasaran)


def main():
    wipe = "--wipe-participants" in sys.argv
    r = koneksi()
    daftar = kunci_sasaran(r, wipe)

    # Jumlah peserta diambil dari indeks resmi, bukan dari pemindaian hash,
    # karena dashboard pun menghitung dari indeks itu.
    peserta = r.scard("gate:registered:all")
    print(f"Redis: {r.connection_pool.connection_kwargs.get('host')}"
          f":{r.connection_pool.connection_kwargs.get('port')}"
          f" db={r.connection_pool.connection_kwargs.get('db')}")
    print(f"Peserta terdaftar: {peserta}")
    print(f"Kunci akan dihapus: {len(daftar)}")
    if daftar:
        for k in daftar[:15]:
            print(f"  - {k}")
        if len(daftar) > 15:
            print(f"  ... dan {len(daftar) - 15} lagi")
    if not wipe:
        print("Daftar peserta DIPERTAHANKAN (pakai --wipe-participants untuk menghapus).")

    if "--yes" not in sys.argv:
        print("\nPratinjau saja. Tambahkan --yes untuk benar-benar menghapus.")
        return 0

    dihapus = 0
    for i in range(0, len(daftar), 500):
        dihapus += r.delete(*daftar[i:i + 500])
    print(f"\nDihapus: {dihapus} kunci")

    sisa = list(r.scan_iter("gate:*", count=1000))
    print(f"Sisa kunci gate:*: {len(sisa)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
