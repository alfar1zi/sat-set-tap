"""
Redis handler v4 — dengan sistem pre-registration + token.

Key schema:
  gate:registered:{uid}  → Hash: uid, name, token_max, token_left, registered_at, last_entry
  gate:registered:all    → Set : semua UID terdaftar
  gate:event:{uid}       → Hash: detail event terakhir
  gate:log               → List: 1000 event terakhir
  gate:uid:seen          → Set : UID yang sudah masuk HARI INI (di-flush tiap event)
  gate:stats:{gate_id}   → Hash: total_tap, last_seen
"""

import json
import time
from redis import Redis
from redis.exceptions import WatchError


class GateRedis:
    def __init__(self, host="localhost", port=6379, db=0, password=None):
        self.r = Redis(
            host=host, port=port, db=db,
            password=password, decode_responses=True
        )

    def ping(self) -> bool:
        try:
            return self.r.ping()
        except Exception:
            return False

    def store_tap(self, packet, rssi: int = 0) -> dict:
        """
        Proses TAP_REQUEST dengan sistem token.

        Logic:
          1. Cek apakah UID terdaftar (gate:registered:{uid})
          2. Jika tidak terdaftar → DENY (tidak dikenal)
          3. Jika terdaftar, cek token_left
          4. token_left > 0 → ALLOW, kurangi token, catat entry
          5. token_left = 0 → DENY (token habis)

        Retry packet didedupe lewat (gate, uid, timestamp-paket): gate
        mengirim ulang byte yang identik kalau RESP tidak sampai, dan
        tanpa dedupe satu tap fisik memotong token berkali-kali.
        Keputusan asli disimpan supaya retry memutar ulang respons yang
        sama — bukan berubah jadi DENY untuk tap yang sudah ALLOW.
        """
        dedup_key = f"gate:dedup:{packet.gate_id}:{packet.ktp_uid}:{packet.timestamp}"
        seen = self.r.get(dedup_key)
        if seen is not None:
            original = seen.decode() if isinstance(seen, bytes) else seen
            # Catat retry ke log supaya bisa dihitung di chart. Tanpa ini
            # status duplicate tidak pernah muncul dan seri "Retry" selalu 0.
            from datetime import datetime
            now = datetime.now()
            ts  = now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond//1000:03d}"
            self._log_event(packet, "duplicate", ts, rssi=rssi)
            return {
                "status":          "duplicate",
                "original_status": original,
                "ktp_uid":         packet.ktp_uid,
                "gate_id":         packet.gate_id,
                "message":         f"Packet retry — sudah diproses ({original})",
            }

        import time
        t0 = time.time()
        result = self._apply_tap(packet, rssi)
        latency_ms = int((time.time() - t0) * 1000)
        result["latency_ms"] = latency_ms
        # tempel latency ke entri log yang barusan ditulis
        raw = self.r.lindex("gate:log", 0)
        if raw:
            try:
                entry = json.loads(raw)
                if (entry.get("ktp_uid") == packet.ktp_uid
                        and entry.get("packet_ts") == packet.timestamp):
                    entry["latency_ms"] = latency_ms
                    self.r.lset("gate:log", 0, json.dumps(entry))
            except Exception:
                pass
        self.r.set(dedup_key, result["status"], ex=30)
        return result

    def store_exit(self, packet, rssi: int = 0) -> dict:
        """
        Proses EXIT_REQUEST dari gate keluar.

        Keluar TIDAK memotong kuota masuk: kuota hanya dipakai saat masuk.
        Gate keluar selalu dibuka supaya tidak ada orang yang terjebak di
        dalam, tetapi kejadiannya dicatat untuk statistik. Kartu asing tetap
        dibuka (mengunci orang di dalam lebih berbahaya daripada membiarkan
        kartu tak dikenal keluar) dan ditandai exit_unknown.

        Retry didedupe dengan kunci yang sama seperti tap masuk supaya satu
        tap fisik tercatat sekali.
        """
        dedup_key = f"gate:dedup:exit:{packet.gate_id}:{packet.ktp_uid}:{packet.timestamp}"
        seen = self.r.get(dedup_key)
        if seen is not None:
            original = seen.decode() if isinstance(seen, bytes) else seen
            return {
                "status":          "duplicate",
                "original_status": original,
                "ktp_uid":         packet.ktp_uid,
                "gate_id":         packet.gate_id,
                "message":         f"Packet retry — sudah dicatat ({original})",
            }

        from datetime import datetime
        now     = datetime.now()
        now_iso = now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond//1000:03d}"
        uid     = packet.ktp_uid
        reg_key = f"gate:registered:{uid}"

        if self.r.exists(reg_key):
            self.r.hset(reg_key, "last_exit", now_iso)
            self.r.incr("gate:counter:total_exit")
            # Refund kuota masuk sampai maksimumnya: kartu yang sudah keluar
            # boleh masuk lagi (re-entry konser). Dibatasi token_max supaya
            # exit berulang tidak menggelembungkan kuota; kartu yang masih
            # di dalam (token_left=0) tetap tidak bisa dipakai orang kedua.
            tmax = int(self.r.hget(reg_key, "token_max") or 1)
            cur = int(self.r.hget(reg_key, "token_left") or 0)
            if cur < tmax:
                self.r.hset(reg_key, "token_left", tmax)
            self._log_event(packet, "exit", now_iso, rssi=rssi)
            status, message = "exit", "Keluar dicatat"
        else:
            self._log_event(packet, "exit_unknown", now_iso, rssi=rssi)
            status, message = "exit_unknown", "Kartu tidak terdaftar — tetap dibuka"

        self._update_stats(packet.gate_id, now_iso)
        self.r.set(dedup_key, status, ex=30)
        return {"status": status, "ktp_uid": uid,
                "gate_id": packet.gate_id, "message": message}

    def log_locked_tap(self, packet, rssi: int = 0) -> None:
        """
        Catat tap yang ditolak karena gate sedang lockdown.
        Tanpa ini, tap saat lockdown tidak meninggalkan jejak di gate:log
        dan panel "kenapa ditolak" selalu kosong.
        """
        from datetime import datetime
        now = datetime.now()
        ts  = now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond//1000:03d}"
        self._log_event(packet, "denied_locked", ts, rssi=rssi)
        self._update_stats(packet.gate_id, ts)

    def log_wrong_direction(self, packet, rssi: int = 0) -> None:
        """
        Catat paket yang arahnya tidak sesuai peran gate — misalnya
        TAP_REQUEST datang dari gate keluar, atau EXIT_REQUEST dari gate
        masuk. Ditolak tanpa membuka gate dan tanpa mengubah kuota, tapi
        tetap masuk log supaya salah pasang firmware terlihat di dashboard.
        """
        from datetime import datetime
        now = datetime.now()
        ts  = now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond//1000:03d}"
        self._log_event(packet, "denied_wrong_direction", ts, rssi=rssi)
        self._update_stats(packet.gate_id, ts)

    def _apply_tap(self, packet, rssi: int = 0) -> dict:
        from datetime import datetime
        now     = datetime.now()
        now_iso = now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond//1000:03d}"
        uid     = packet.ktp_uid
        reg_key = f"gate:registered:{uid}"

        # ── Cek registrasi ───────────────────────────────────
        reg_data = self.r.hgetall(reg_key)

        if not reg_data:
            # UID tidak terdaftar
            self._log_event(packet, "denied_unregistered", now_iso, rssi=rssi)
            self._update_stats(packet.gate_id, now_iso)
            return {
                "status":   "denied_unregistered",
                "ktp_uid":  uid,
                "gate_id":  packet.gate_id,
                "message":  "UID tidak terdaftar",
            }

        token_left = int(reg_data.get("token_left", 0))
        token_max  = int(reg_data.get("token_max",  1))

        if token_left <= 0:
            # Token habis
            self._log_event(packet, "denied_token_empty", now_iso, reg_data, rssi=rssi)
            self._update_stats(packet.gate_id, now_iso)
            return {
                "status":   "denied_token_empty",
                "ktp_uid":  uid,
                "gate_id":  packet.gate_id,
                "token_left": 0,
                "token_max":  token_max,
                "message":  "Token habis",
            }

        # ── Allow — kurangi token secara atomik ───────────────
        # HGETALL lalu HSET tanpa WATCH membuat dua gate yang tap
        # bersamaan sama-sama membaca token_left=1 dan sama-sama
        # menulis 0 → dua orang masuk dengan satu token.
        new_token = self._consume_token(reg_key, now_iso)
        if new_token < 0:
            if new_token == -1:
                # Record hilang di tengah jalan (UID di-revoke saat tap)
                self._log_event(packet, "denied_unregistered", now_iso, rssi=rssi)
                self._update_stats(packet.gate_id, now_iso)
                return {
                    "status":   "denied_unregistered",
                    "ktp_uid":  uid,
                    "gate_id":  packet.gate_id,
                    "message":  "UID tidak terdaftar",
                }
            # Kalah balapan: kuota sudah habis
            self._log_event(packet, "denied_token_empty", now_iso, reg_data, rssi=rssi)
            self._update_stats(packet.gate_id, now_iso)
            return {
                "status":     "denied_token_empty",
                "ktp_uid":    uid,
                "gate_id":    packet.gate_id,
                "token_left": 0,
                "token_max":  token_max,
                "message":    "Token habis",
            }

        self._log_event(packet, "allowed", now_iso, reg_data, new_token, rssi=rssi)
        self._update_stats(packet.gate_id, now_iso)
        # Backend membaca gate:counter:total_entry (O(1)); tanpa ini
        # dashboard selalu menampilkan "Sudah Masuk: 0" untuk tap nyata.
        self.r.incr("gate:counter:total_entry")

        return {
            "status":     "allowed",
            "ktp_uid":    uid,
            "gate_id":    packet.gate_id,
            "token_left": new_token,
            "token_max":  token_max,
            "name":       reg_data.get("name", ""),
            "message":    f"Masuk — token sisa: {new_token}/{token_max}",
        }

    def _consume_token(self, key: str, now_iso: str, attempts: int = 50):
        """
        Kurangi token_left secara atomik dengan WATCH/MULTI.

        Return:
          >= 0      token sisa setelah pengurangan
          -1        record hilang (UID di-revoke di tengah tap)
          -2        kuota habis / kalah balapan
        """
        for _ in range(attempts):
            with self.r.pipeline() as pipe:
                try:
                    pipe.watch(key)
                    data = pipe.hgetall(key)
                    if not data:
                        pipe.unwatch()
                        return -1
                    left = int(data.get("token_left", 0))
                    if left <= 0:
                        pipe.unwatch()
                        return -2
                    # first entry: last_entry masih "-" → naikkan counter unik
                    # sekali saja. Dashboard lalu cukup GET satu angka O(1),
                    # tidak lagi memindai seluruh peserta setiap detik.
                    first_entry = data.get("last_entry", "-") in ("-", "", None)
                    pipe.multi()
                    updates = {
                        "token_left": left - 1,
                        "last_entry": now_iso,
                    }
                    pipe.hset(key, mapping=updates)
                    if first_entry:
                        pipe.incr("gate:counter:unique_entry")
                    pipe.execute()
                    return left - 1
                except WatchError:
                    continue
        return -2

    def _log_event(self, packet, status: str, ts: str,
                   reg_data: dict = None, token_left: int = None,
                   rssi: int = 0, latency_ms: int = None):
        entry = {
            "command":          packet.command_label,
            "gate_id":          packet.gate_id,
            "ktp_uid":          packet.ktp_uid,
            "status":           status,
            "timestamp":        ts,
            "packet_ts":        packet.timestamp,
            "crc_valid":        packet.is_crc_valid,
            "rssi":             rssi,
        }
        if latency_ms is not None:
            entry["latency_ms"] = latency_ms
        if reg_data:
            entry["name"]       = reg_data.get("name", "")
            entry["token_max"]  = reg_data.get("token_max", "-")
        if token_left is not None:
            entry["token_left"] = token_left

        self.r.lpush("gate:log", json.dumps(entry))
        self.r.ltrim("gate:log", 0, 999)

        # Simpan detail event per UID
        self.r.hset(f"gate:event:{packet.ktp_uid}", mapping={
            "status":    status,
            "gate_id":   packet.gate_id,
            "timestamp": ts,
            "raw_hex":   packet.raw_hex,
        })
        return entry

    def store_latency(self, gate_id: int, latency_ms: int):
        """Simpan latency measurement ke Redis, keep last 50 entries."""
        key = f"gate:latency:{gate_id}"
        self.r.lpush(key, latency_ms)
        self.r.ltrim(key, 0, 49)

    def store_air_latency(self, gate_id: int, latency_ms: int):
        """
        Latency jalur radio (Gate -> LoRa -> Gateway -> Pi) dalam ms.

        BUKAN waktu proses Redis. Dihitung dari jam gate di dalam paket
        heartbeat/tap versus waktu terima di Pi, jadi mencakup waktu
        udara LoRa ditambah waktu relay meneruskan. Disimpan terpisah
        dari gate:latency supaya angka proses lokal tidak tercampur.
        Nilai negatif (jam tidak sinkron) atau > 60 detik dibuang.
        """
        if latency_ms < 0 or latency_ms > 60_000:
            return
        key = f"gate:air-latency:{gate_id}"
        self.r.lpush(key, latency_ms)
        self.r.ltrim(key, 0, 49)

    def store_heartbeat(self, gate_id: int, rssi: int = 0, gate_uptime: int = -1,
                        reader_fail: int = 0):
        """Simpan heartbeat dari gate node ke Redis."""
        from datetime import datetime
        key = f"gate:heartbeat:{gate_id}"
        now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        self.r.hset(key, mapping={
            "gate_id":        gate_id,
            "last_heartbeat": now,
            "rssi":           rssi,
            "gate_uptime_s":  gate_uptime,
            "reader_fail":    reader_fail,
        })
        # TTL: expired setelah 10 menit (cleanup otomatis jika gate mati total)
        self.r.expire(key, 600)

    def _update_stats(self, gate_id: int, ts: str):
        key = f"gate:stats:{gate_id}"
        pipe = self.r.pipeline()
        pipe.hincrby(key, "total_tap", 1)
        pipe.hset(key, "last_seen", ts)
        # Indeks gate: supaya pembaca tidak perlu SCAN seluruh keyspace
        # (mahal saat peserta ribuan karena satu keyspace dengan
        # gate:registered:*).
        pipe.sadd("gate:index", str(gate_id))
        pipe.execute()

    def get_recent_log(self, count=20) -> list:
        return [json.loads(e) for e in self.r.lrange("gate:log", 0, count - 1)]

    def get_stats(self) -> dict:
        total_reg  = self.r.scard("gate:registered:all") or 0
        total_entry = 0
        gate_stats  = {}

        for key in self.r.scan_iter("gate:stats:*"):
            gid  = key.split(":")[-1]
            data = self.r.hgetall(key)
            gate_stats[f"gate_{gid}"] = {
                "total_tap": int(data.get("total_tap", 0)),
                "last_seen": data.get("last_seen", "-"),
            }

        # Hitung berapa yang sudah masuk (token berkurang)
        for uid in self.r.smembers("gate:registered:all"):
            data = self.r.hgetall(f"gate:registered:{uid}")
            if data and data.get("last_entry", "-") != "-":
                total_entry += 1

        return {
            "total_registered":  total_reg,
            "total_entry":       total_entry,
            "total_unique_entries": total_entry,  # backward compat dashboard
            "total_tap":         sum(g["total_tap"] for g in gate_stats.values()),
            "gates":             gate_stats,
        }

    def get_registered_list(self, limit=100) -> list:
        uids   = list(self.r.smembers("gate:registered:all"))[:limit]
        result = []
        for uid in uids:
            data = self.r.hgetall(f"gate:registered:{uid}")
            if data:
                result.append(data)
        return sorted(result, key=lambda x: x.get("registered_at", ""), reverse=True)

    def flush_all(self):
        """DANGER: hapus semua data gate."""
        keys = list(self.r.scan_iter("gate:*"))
        if keys:
            self.r.delete(*keys)

    def flush_event_only(self):
        """Flush event log saja, tapi pertahankan data registrasi."""
        for key in ["gate:log", "gate:uid:seen"]:
            self.r.delete(key)
        for key in self.r.scan_iter("gate:stats:*"):
            self.r.delete(key)
        for key in self.r.scan_iter("gate:event:*"):
            self.r.delete(key)

    def import_uids(self, rows: list, token_max: int = None) -> dict:
        """
        Import massal UID dari list dict (hasil csv.DictReader).

        Setiap row harus punya key 'uid' (8 char hex). Opsional: 'name',
        'token_max'. Kalau token_max tidak ada / kosong, pakai nilai default.

        Return summary: {"added", "updated", "skipped", "errors"}.
        """
        from datetime import datetime
        now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

        def _normalize_uid(raw: str) -> str:
            uid = raw.strip().replace(":", "").replace(" ", "").replace("-", "").upper()
            bytes.fromhex(uid)  # validasi hex
            return uid[:8]

        added   = 0
        updated = 0
        skipped = 0
        errors  = 0
        pipe    = self.r.pipeline()
        seen    = set()   # UID yang sudah diproses DI FILE INI

        for row in rows:
            try:
                uid = _normalize_uid(str(row["uid"]))
            except (KeyError, ValueError, TypeError):
                errors += 1
                continue

            # Baris ganda di dalam satu file: satu KTP = satu record.
            # Tanpa ini, dua baris UID sama dihitung "added" dua kali dan
            # baris terakhir diam-diam menimpa baris pertama.
            if uid in seen:
                skipped += 1
                continue
            seen.add(uid)

            name       = str(row.get("name", "")).strip()
            tok_raw    = row.get("token_max")
            tok        = int(tok_raw) if str(tok_raw).strip().isdigit() else (token_max or 3)

            key = f"gate:registered:{uid}"
            prev = self.r.hmget(key, "uid", "token_max")
            if prev[0]:
                updated += 1
                prev_tok = prev[1]
                # JANGAN reset token_left / registered_at / last_entry.
                # Re-import yang mengisi ulang kuota berarti kartu yang
                # sudah masuk bisa masuk lagi — itu double entry.
                patch = {"uid": uid, "name": name, "token_max": tok}
                # Tapi kalau token_max DITURUNKAN, sisa kuota tidak boleh
                # lebih besar dari batas baru (invariant token_left <= token_max).
                left_raw = self.r.hget(key, "token_left")
                try:
                    left = int(left_raw) if left_raw is not None else tok
                except (TypeError, ValueError):
                    left = tok
                if left > tok:
                    patch["token_left"] = tok
                pipe.hset(key, mapping=patch)
            else:
                added += 1
                pipe.hset(key, mapping={
                    "uid":           uid,
                    "name":          name,
                    "token_max":     tok,
                    "token_left":    tok,
                    "registered_at": now,
                    "last_entry":    "-",
                })
            pipe.sadd("gate:registered:all", uid)
            # Metadata O(1) untuk dashboard: jumlah peserta per nilai
            # token_max. Tambah hanya untuk peserta BARU, atau saat nilai
            # token_max-nya berubah pada re-import.
            if not prev[0]:
                pipe.hincrby("gate:meta:token_max", str(tok), 1)
            elif str(prev_tok) != str(tok):
                if prev_tok not in (None, ""):
                    pipe.hincrby("gate:meta:token_max", str(prev_tok), -1)
                pipe.hincrby("gate:meta:token_max", str(tok), 1)

        pipe.execute()
        return {
            "added":   added,
            "updated": updated,
            "skipped": skipped,
            "errors":  errors,
        }
