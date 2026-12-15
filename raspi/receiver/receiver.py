"""
receiver.py v5 — Thread-safe serial dengan response queue.
Gate tap bersamaan tidak akan saling block.
"""

import argparse, logging, os, sys, time, threading, queue
from packet import parse_hex_packet, build_hex_packet, Command
from anomaly import AnomalyDetector
import threading
from redis_handler import GateRedis

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("receiver")


def _parse_gate_roles(spec: str) -> dict:
    """Ubah "1:entry,2:exit" jadi {1: "entry", 2: "exit"}."""
    roles = {}
    for item in spec.split(","):
        item = item.strip()
        if ":" not in item:
            continue
        gid, role = item.split(":", 1)
        try:
            roles[int(gid)] = role.strip().lower()
        except ValueError:
            continue
    return roles


# Arah diikat ke ID gate. Gate masuk hanya boleh TAP_REQUEST; gate keluar
# hanya EXIT_REQUEST. Tanpa ini, EXIT_REQUEST dari gate mana pun dibalas OK
# dan TAP_REQUEST dari gate keluar bisa ikut memotong kuota — arah tidak
# terkontrol. Gate yang tidak terdaftar di sini tidak dibatasi.
GATE_ROLE = _parse_gate_roles(os.getenv("GATE_ROLE", "1:entry,2:exit"))

STATUS_ICON = {
    "allowed":             "✓ MASUK   ",
    "denied_unregistered": "✗ TDK DFTR",
    "denied_token_empty":  "✗ TOKEN HS",
    "duplicate":           "↺ RETRY   ",
}

# Queue untuk response yang perlu dikirim balik ke gateway
response_queue = queue.Queue()
detector = None

_rawlog_f = None
def _rawlog(s):
    """Log mentah serial dengan cap waktu epoch — untuk korelasi timeline antar-node."""
    global _rawlog_f
    try:
        if _rawlog_f is None:
            _rawlog_f = open("/tmp/rx_raw.log", "a", buffering=1)
        _rawlog_f.write(s + "\n")
    except Exception:
        pass

def send_response_worker(ser_holder):
    """
    Thread terpisah khusus untuk kirim response ke Serial.
    Semua response masuk ke queue dulu, dikirim satu per satu.
    Tidak akan bentrok dengan thread baca Serial.
    """
    while True:
        try:
            line = response_queue.get(timeout=1)
            if line is None:  # signal stop
                break
            s = ser_holder["ser"] if isinstance(ser_holder, dict) else ser_holder
            s.write(line.encode("ascii"))
            s.flush()
            _rawlog(f"{time.time():.3f} TXRESP {line.strip()}")
            log.debug(f"Serial TX: {line.strip()}")
        except queue.Empty:
            continue
        except Exception as e:
            log.error(f"Serial write error: {e}")


def send_response(command: Command, gate_id: int, ktp_uid: str):
    """Masukkan response ke queue — non-blocking."""
    try:
        hex_pkt = build_hex_packet(command, gate_id, ktp_uid)
        line    = f"RESP:{hex_pkt}\n"
        response_queue.put(line)
        log.info(f"→ QUEUE {command.name} | Gate {gate_id} | UID: {ktp_uid}")
    except Exception as e:
        log.error(f"Gagal queue response: {e}")


def parse_serial_line(line: str):
    line = line.strip()
    if not line or line.startswith("#"): return None
    if line.startswith("DATA:"):
        parts = line.split(":")
        if len(parts) >= 3:
            try:    return parts[1], int(parts[2])
            except: return parts[1], 0
    return None


# Gate tidak punya RTC, jadi timestamp paket adalah detik sejak boot gate.
# Untuk satu gate, berlaku:
#
#   received_at - packet_ts  =  boot_gate(di jam Pi)  +  latency_radio
#
# Suku pertama konstan selama gate hidup, suku kedua hanya beberapa ratus
# milidetik. Jadi nilai minimum ekspresi itu = waktu boot gate, dan
# latency = (received_at - packet_ts) - boot. Selisih ini mengukur waktu
# tempuh nyata: udara LoRa + antrean relay + serial gateway.
#
# Dua penyesuaian:
#   - Gate reboot: packet_ts kembali kecil, jadi raw melompat naik.
#     Dideteksi dari packet_ts yang MUNDUR, lalu acuan diambil ulang.
#   - Hasil > 10 detik tidak fisis untuk LoRa; itu tanda jam gate
#     melompat, jadi acuan diambil ulang dan sampel dibuang.
_gate_boot: dict    = {}
_gate_last_ts: dict = {}


def air_latency_ms(gate_id: int, packet_ts: int, received_at: float) -> int:
    """Latency jalur radio dalam ms (gate kirim -> Pi terima)."""
    raw  = received_at - packet_ts
    last = _gate_last_ts.get(gate_id)
    rebooted = last is not None and packet_ts < last - 2

    if rebooted or gate_id not in _gate_boot:
        _gate_boot[gate_id]    = raw
        _gate_last_ts[gate_id] = packet_ts
        return 0

    _gate_last_ts[gate_id] = packet_ts
    latency = round((raw - _gate_boot[gate_id]) * 1000)
    if latency > 10_000:
        _gate_boot[gate_id] = raw
        return 0
    return max(latency, 0)


def handle_packet(hex_str: str, rssi: int, db: GateRedis):
    received_at = time.time()
    try:
        packet = parse_hex_packet(hex_str)
    except ValueError as e:
        log.error(f"✗ PARSE/CRC ERR | '{hex_str}' | {e}")
        return

    if packet.command == Command.HEARTBEAT:
        air_ms = air_latency_ms(packet.gate_id, packet.timestamp, received_at)
        db.store_air_latency(packet.gate_id, air_ms)
        # byte 4 = status reader (0 ok, 1 PN532 bisu) → gate "online" tapi
        # tidak bisa membaca kartu harus terlihat di dashboard.
        reader_fail = int(packet.reader_fail or 0)
        db.store_heartbeat(packet.gate_id, rssi=rssi,
                           gate_uptime=packet.timestamp, reader_fail=reader_fail)
        log.debug(f"❤️ HEARTBEAT | Gate {packet.gate_id} | RSSI: {rssi}")
        # Heartbeat membawa status lock gate di byte ke-4 paket, yang
        # terparse sebagai byte kedua ktp_uid (layout heartbeat:
        # cmd|gate|gate|isLocked|00|00|hop|00|ts|ts|crc|crc). Rekonsiliasi:
        # gate menyimpan isLocked di RAM dan hanya berubah saat menerima
        # CMD_LOCKDOWN/CMD_UNLOCK. Kalau receiver restart atau state Redis
        # dibersihkan, gate bisa tertinggal terkunci tanpa ada yang
        # mengirim UNLOCK — gate lalu menolak scan dan tap tidak jalan.
        if detector is not None:
            gate_thinks_locked = int(packet.ktp_uid[2:4], 16) != 0
            policy_locked      = detector.is_locked(packet.gate_id)
            if gate_thinks_locked and not policy_locked:
                log.warning(f"🔓 REKONSILIASI | Gate {packet.gate_id} masih terkunci di perangkat — kirim UNLOCK")
                _send_lockdown_cmd(packet.gate_id, lock=False)
            elif policy_locked and not gate_thinks_locked:
                log.warning(f"🔒 REKONSILIASI | Gate {packet.gate_id} seharusnya terkunci — kirim LOCKDOWN")
                _send_lockdown_cmd(packet.gate_id, lock=True)
        return

    # ── Arah diikat ke ID gate ───────────────────────────────
    # Gate masuk hanya boleh TAP_REQUEST, gate keluar hanya EXIT_REQUEST.
    # Paket yang salah arah ditolak: gate tidak dibuka dan kuota tidak
    # berubah, supaya salah pasang firmware tidak diam-diam menambah
    # hitungan masuk lewat gerbang keluar.
    role = GATE_ROLE.get(packet.gate_id)

    if packet.command == Command.EXIT_REQUEST and role == "entry":
        log.warning(
            f"ARAH SALAH | Gate {packet.gate_id} adalah gate MASUK "
            f"tetapi mengirim EXIT_REQUEST | UID: {packet.ktp_uid}"
        )
        db.log_wrong_direction(packet, rssi=rssi)
        send_response(Command.RESPONSE_DENY, packet.gate_id, packet.ktp_uid)
        return

    if packet.command == Command.TAP_REQUEST and role == "exit":
        log.warning(
            f"ARAH SALAH | Gate {packet.gate_id} adalah gate KELUAR "
            f"tetapi mengirim TAP_REQUEST | UID: {packet.ktp_uid}"
        )
        db.log_wrong_direction(packet, rssi=rssi)
        send_response(Command.RESPONSE_DENY, packet.gate_id, packet.ktp_uid)
        return

    # ── Gate keluar ──────────────────────────────────────────
    # Keluar tidak memotong kuota dan selalu dibuka, jadi tidak lewat
    # jalur token. Tetap dicatat supaya dashboard bisa menampilkan
    # berapa orang sudah keluar dan mendeteksi kartu asing.
    if packet.command == Command.EXIT_REQUEST:
        hasil = db.store_exit(packet, rssi=rssi)
        latency_ms = int((time.time() - received_at) * 1000)
        db.store_latency(packet.gate_id, latency_ms)
        log.info(
            f"↩ KELUAR | Gate {packet.gate_id:>3} "
            f"| UID: {packet.ktp_uid} | {hasil.get('message','')} "
            f"| RSSI: {rssi}"
        )
        send_response(Command.RESPONSE_OK, packet.gate_id, packet.ktp_uid)
        return

    if packet.command != Command.TAP_REQUEST:
        return

    if detector is not None and detector.is_locked(packet.gate_id):
        # Catat sebagai denied_locked supaya panel "kenapa ditolak" dan log
        # tidak membeku saat gate terkunci. Dulu jalur ini return tanpa log,
        # sehingga lockdown tidak terlihat sama sekali di dashboard.
        log.warning(f"BLOCKED | Gate {packet.gate_id} lockdown | UID: {packet.ktp_uid}")
        db.log_locked_tap(packet, rssi=rssi)
        send_response(Command.RESPONSE_DENY, packet.gate_id, packet.ktp_uid)
        return

    result = db.store_tap(packet, rssi=rssi)

    # Hitung server-side processing latency
    latency_ms = int((time.time() - received_at) * 1000)
    db.store_latency(packet.gate_id, latency_ms)
    if detector is not None:
        detector.process_event({
            "status": result["status"],
            "ktp_uid": result.get("ktp_uid", packet.ktp_uid),
            "gate_id": packet.gate_id,
        })
    icon   = STATUS_ICON.get(result["status"], "?")
    rssi_w = " ⚡LEMAH" if rssi < -100 else ""

    log.info(
        f"{icon} | Gate {packet.gate_id:>3} "
        f"| UID: {packet.ktp_uid} "
        f"| {result.get('message','')}"
        f"| RSSI: {rssi}{rssi_w}"
    )

    # Retry packet: putar ulang keputusan aslinya, jangan jadi DENY
    # untuk tap yang sebenarnya sudah ALLOW.
    effective = result["status"]
    if effective == "duplicate":
        effective = result.get("original_status", "denied")

    # Kirim response via queue.
    # Retry (duplicate) memutar ulang keputusan aslinya, jadi gate tetap
    # membuka kalau tap aslinya ALLOW — bukan berubah jadi DENY.
    allowed = effective == "allowed"
    cmd     = Command.RESPONSE_OK if allowed else Command.RESPONSE_DENY
    send_response(cmd, packet.gate_id, packet.ktp_uid)


def _send_lockdown_cmd(gate_id: int, lock: bool, repeat: int = 3):
    """
    Masukkan CMD_LOCKDOWN atau CMD_UNLOCK ke response_queue.

    Dikirim `repeat` kali: jalur gateway→gate di lapangan lossy (heartbeat
    gate→gateway sampai, tapi UNLOCK tunggal sering tidak diterima gate).
    Satu perintah yang hilang membuat gate tertinggal terkunci dan
    menolak semua tap, jadi lebih baik dikirim berulang.
    """
    cmd     = Command.LOCKDOWN if lock else Command.UNLOCK
    hex_pkt = build_hex_packet(cmd, gate_id, "00000000")
    for _ in range(repeat):
        response_queue.put(f"RESP:{hex_pkt}\n")
    action  = "🔒 LOCKDOWN" if lock else "🔓 UNLOCK"
    log.warning(f"{action} | Gate {gate_id} x{repeat}")


def _poll_lockdown(ser, detector: AnomalyDetector):
    """
    Thread polling Redis tiap 2 detik.
    Kirim CMD_LOCKDOWN jika gate baru terkunci.
    Kirim CMD_UNLOCK jika gate di-unlock dari dashboard.
    """
    prev_locked = set()
    while True:
        try:
            current_locked = set(str(g) for g in detector.get_locked_gates())
            for gid in current_locked - prev_locked:
                _send_lockdown_cmd(int(gid), lock=True)
            for gid in prev_locked - current_locked:
                _send_lockdown_cmd(int(gid), lock=False)
            prev_locked = current_locked
        except Exception as e:
            log.error(f"poll_lockdown: {e}")
        time.sleep(2)


def run_serial(db: GateRedis, port: str, baudrate=115200):
    try:
        import serial
    except ImportError:
        log.error("sudo apt install python3-serial")
        sys.exit(1)

    log.info(f"Membuka serial {port} @ {baudrate} baud...")
    try:
        ser = serial.Serial(port, baudrate, timeout=2)
    except Exception as e:
        log.error(f"Gagal buka {port}: {e}")
        sys.exit(1)

    log.info("Serial OK — menunggu data...\n")

    # Holder agar writer thread selalu memakai fd terbaru setelah reopen
    ser_holder = {"ser": ser}

    def _reopen():
        nonlocal ser
        try: ser.close()
        except Exception: pass
        time.sleep(1)
        ser = serial.Serial(port, baudrate, timeout=2)
        ser_holder["ser"] = ser
        log.info("Serial dibuka ulang — menunggu data...")

    # Start response writer thread
    writer = threading.Thread(target=send_response_worker, args=(ser_holder,), daemon=True)
    writer.start()

    # Start lockdown polling thread
    global detector
    detector = AnomalyDetector(db.r)
    poll_thread = threading.Thread(target=_poll_lockdown, args=(ser, detector), daemon=True)
    poll_thread.start()

    # Main thread: baca Serial
    _last_read_t = time.time()
    _empty_fast = 0
    while True:
        try:
            raw  = ser.readline()
            _now = time.time()
            if not raw:
                # fd mati (USB cabut) mengembalikan b'' hampir seketika
                # berulang kali; timeout normal menunggu ~2 dtk.
                _empty_fast = _empty_fast + 1 if (_now - _last_read_t < 0.5) else 0
                _last_read_t = _now
                if _empty_fast >= 20:
                    log.warning("Serial sunyi beruntun (port mati?) — membuka ulang...")
                    _empty_fast = 0
                    _reopen()
                continue
            _empty_fast = 0
            _last_read_t = _now
            line = raw.decode("ascii", errors="ignore").strip()
            if not line: continue
            _rawlog(f"{time.time():.3f} RX {line}")
            if line.startswith("#"):
                log.debug(f"GW: {line[1:].strip()}")
                continue

            # Handle LATENCY line dari gate node
            if line.startswith("[LATENCY]"):
                try:
                    # Format: [LATENCY] gate=1 ms=234
                    parts = line.replace("[LATENCY]", "").strip().split()
                    gid = int(parts[0].split("=")[1])
                    lat = int(parts[1].split("=")[1])
                    db.store_latency(gid, lat)
                    log.debug(f"LATENCY Gate {gid}: {lat}ms")
                except Exception:
                    pass
                continue

            result = parse_serial_line(line)
            if result:
                hex_str, rssi = result
                # Proses di thread baru agar tidak block pembacaan Serial
                t = threading.Thread(
                    target=handle_packet,
                    args=(hex_str, rssi, db),
                    daemon=True
                )
                t.start()

        except KeyboardInterrupt:
            log.info("Receiver berhenti.")
            response_queue.put(None)  # stop writer
            break
        except Exception as e:
            log.error(f"Serial error: {e}")
            try:
                _reopen()
            except Exception as e2:
                log.error(f"Reopen gagal: {e2}")
                time.sleep(2)


def run_mock(db: GateRedis):
    import random
    from packet import build_hex_packet

    MOCK_UIDS = ["12AB34CD", "AABBCCDD", "DEADBEEF", "CAFEBABE", "00112233"]
    log.info("Mode MOCK — Ctrl+C keluar.\n")

    # Register beberapa UID dulu untuk test
    for uid in MOCK_UIDS[:3]:
        db.r.hset(f"gate:registered:{uid}", mapping={
            "uid": uid, "name": f"Test {uid[:4]}",
            "token_max": 3, "token_left": 3,
            "registered_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "last_entry": "-",
        })
        db.r.sadd("gate:registered:all", uid)
    log.info(f"Mock: {len(MOCK_UIDS[:3])} UID di-register\n")

    start = int(time.time())
    count = 0
    while True:
        try:
            uid  = random.choice(MOCK_UIDS)
            gate = random.randint(1, 2)
            ts   = (int(time.time()) - start) % 65535
            hex_str = build_hex_packet(Command.TAP_REQUEST, gate, uid, ts)
            handle_packet(hex_str, random.randint(-90, -40), db)
            count += 1
            if count % 5 == 0:
                s = db.get_stats()
                log.info(f"--- Stats: {s['total_registered']} registered, "
                         f"{s['total_entry']} sudah masuk ---")
            time.sleep(2)
        except KeyboardInterrupt:
            log.info("Mock berhenti.")
            break


def run_stdin(db: GateRedis):
    log.info("Mode STDIN — ketik hex 24 char. Ctrl+C keluar.")
    while True:
        try:
            line = input("hex> ").strip()
            if line: handle_packet(line, 0, db)
        except (KeyboardInterrupt, EOFError):
            break


def main():
    parser = argparse.ArgumentParser(description="Gate Receiver v5")
    group  = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--serial", metavar="PORT")
    group.add_argument("--mock",   action="store_true")
    group.add_argument("--stdin",  action="store_true")
    parser.add_argument("--redis-host", default="localhost")
    parser.add_argument("--redis-port", type=int, default=6379)
    parser.add_argument("--redis-pass", default=os.getenv("REDIS_PASS") or None)
    parser.add_argument("--baud",       type=int, default=115200)
    args = parser.parse_args()

    db = GateRedis(host=args.redis_host, port=args.redis_port, password=args.redis_pass)
    if not db.ping():
        log.error("Redis tidak jalan!")
        sys.exit(1)
    log.info(f"Redis OK @ {args.redis_host}:{args.redis_port}")

    if args.serial: run_serial(db, args.serial, args.baud)
    elif args.mock:  run_mock(db)
    elif args.stdin: run_stdin(db)


if __name__ == "__main__":
    main()
