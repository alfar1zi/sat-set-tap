"""
Analisis ukuran data yang dikirim via LoRa.

Jalankan: python3 tests/mock/packet_size.py
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../raspi/receiver"))

from packet import Command, build_hex_packet, parse_hex_packet  # noqa: E402

EXAMPLE_UID = "12AB34CD"          # 4 byte = 8 char hex, sesuai build_hex_packet()
packet_hex   = build_hex_packet(Command.TAP_REQUEST, 1, EXAMPLE_UID)
packet_bytes = bytes.fromhex(packet_hex)
parsed       = parse_hex_packet(packet_hex)

print("=" * 50)
print("  ANALISIS UKURAN PACKET LORA")
print("=" * 50)

print("\n[ Format yang dikirim via Serial (hex string) ]")
print(f"  String  : {packet_hex}")
print(f"  Panjang : {len(packet_hex)} karakter")
print(f"  Ukuran  : {len(packet_hex.encode())} bytes  ← ini yang lewat serial ke RPi")

print("\n[ Payload aktual di udara (raw bytes) ]")
print(f"  Bytes   : {packet_bytes.hex(' ').upper()}")
print(f"  Ukuran  : {len(packet_bytes)} bytes  ← ini yang LoRa pancarkan")

print("\n[ Breakdown per field ]")
fields = [
    (0, 1,  "command ", f"0x{packet_bytes[0]:02X} = {parsed.command_label}"),
    (1, 2,  "gate_id ", f"{packet_bytes[1]}"),
    (2, 6,  "ktp_uid ", parsed.ktp_uid),
    (6, 7,  "hop     ", f"{packet_bytes[6]} (relay kurangi 1, buang jika 0)"),
    (7, 8,  "reserved", f"0x{packet_bytes[7]:02X}"),
    (8, 10, "timestamp", f"{int.from_bytes(packet_bytes[8:10], 'big')}"),
    (10, 12, "crc16  ", f"0x{int.from_bytes(packet_bytes[10:12], 'big'):04X} "
                         f"({'valid' if parsed.is_crc_valid else 'INVALID'})"),
]
for start, end, name, desc in fields:
    b = packet_bytes[start:end]
    print(f"  {name} : {b.hex().upper():6s}  ({end - start} byte)  — {desc}")

print("\n[ Perbandingan metode pengiriman ]")
rows = [
    ("Raw bytes (LoRa payload)", len(packet_bytes),        "Ideal, paling efisien"),
    ("Hex string via Serial",    len(packet_hex.encode()), "Yang sekarang dipakai ke RPi"),
    ("Teks biasa (nama+uid)",    45,                       "Contoh: 'GATE1 12AB34CD'"),
    ("JSON",                     80,                       "Contoh: {cmd:TX,gate:1,uid:...}"),
]
for label, size, note in rows:
    print(f"  {label:<30} {size:>3} bytes  {'█' * size}  ({note})")

print("\n[ Konteks LoRa bandwidth ]")
print("  Konfigurasi proyek: 433 MHz, SF9, BW125kHz, CR4/5")
print(f"  Airtime 12 byte @ SF9/BW125 ≈ 0,2 detik per paket (perkiraan)")
print("  Duty cycle 1% → maksimal ~5 paket/menit per node tanpa jeda aman")
print("=" * 50)
