"""
routes/participants.py — Endpoint manajemen peserta.

Mencakup: list peserta, import CSV, revoke UID.
"""

import csv
import io
import json

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from datetime import datetime, timezone
from backend.config import REDIS_HOST, REDIS_PORT, REDIS_PASS, TOKEN_DEFAULT
from backend.services.redis_service import r
from backend.services.gate_service import to_epoch_ms

router = APIRouter(prefix="/api", tags=["participants"])


def _ms_field(row: dict, ms_key: str, str_key: str):
    v = row.get(ms_key)
    try:
        if v is not None and str(v) != "":
            return int(v)
    except Exception:
        pass
    return to_epoch_ms(row.get(str_key))


@router.get("/register")
def api_register_list(limit: int = 200):
    """List semua UID terdaftar, diurutkan dari yang terbaru."""
    uids   = list(r.smembers("gate:registered:all"))[:limit]
    result = []
    for uid in uids:
        data = r.hgetall(f"gate:registered:{uid}")
        if data:
            data["uid"] = uid
            data["registered_at_ms"] = _ms_field(data, "registered_at_ms", "registered_at")
            le = data.get("last_entry")
            data["last_entry_ms"] = None if le in (None, "", "-") else _ms_field(data, "last_entry_ms", "last_entry")
            lx = data.get("last_exit")
            data["last_exit_ms"] = None if lx in (None, "", "-") else _ms_field(data, "last_exit_ms", "last_exit")
            result.append(data)
    return sorted(result, key=lambda x: (x.get("registered_at_ms") or 0), reverse=True)


@router.delete("/register/{uid}")
def api_revoke_uid(uid: str):
    """
    Hapus satu UID dari registrasi.
    Juga mendekremen counter total_entry kalau UID ini sudah pernah masuk,
    supaya stats tetap akurat (lihat redis_handler.revoke_uid untuk konteks).
    """
    uid = uid.upper()
    if len(uid) != 8 or not all(c in "0123456789ABCDEF" for c in uid):
        raise HTTPException(400, "Format UID tidak valid (8 karakter hex)")

    key = f"gate:registered:{uid}"
    if not r.hexists(key, "uid"):
        raise HTTPException(404, "UID tidak ditemukan")

    data = r.hgetall(key)
    last_entry = data.get("last_entry")
    if last_entry and last_entry != "-":
        r.decr("gate:counter:unique_entry")
        r.decr("gate:counter:total_entry")
    tok = str(data.get("token_max", "") or "").strip()
    if tok:
        try:
            r.hincrby("gate:meta:token_max", tok, -1)
        except Exception:
            pass

    r.delete(key)
    r.delete(f"gate:event:{uid}")
    r.srem("gate:registered:all", uid)
    return {"status": "revoked", "uid": uid}


@router.post("/register/import")
async def api_import_uids(upload: UploadFile = File(...)):
    """
    Import massal UID dari file CSV.
    Header wajib: uid, name, token_max (token_max boleh kosong — pakai TOKEN_DEFAULT).
    """
    if not upload.filename or not upload.filename.endswith(".csv"):
        raise HTTPException(400, "Hanya file .csv yang didukung")

    content = await upload.read()
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("latin-1")

    reader = csv.DictReader(io.StringIO(text))
    rows   = list(reader)
    if not rows:
        raise HTTPException(400, "File CSV kosong atau header tidak ditemukan")
    if "uid" not in rows[0]:
        raise HTTPException(400, "Kolom 'uid' wajib ada di header CSV")

    # Import pakai GateRedis supaya token, last_entry, dll. di-set konsisten
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../receiver"))
    from redis_handler import GateRedis
    db     = GateRedis(host=REDIS_HOST, port=REDIS_PORT, password=REDIS_PASS)
    result = db.import_uids(rows, token_max=TOKEN_DEFAULT)
    result["filename"] = upload.filename
    return result


@router.get("/log/export")
def api_log_export():
    """Export event log ke CSV, siap download."""
    import json
    entries = [json.loads(e) for e in r.lrange("gate:log", 0, -1)]
    output  = io.StringIO()
    writer  = csv.writer(output)
    writer.writerow([
        "timestamp", "gate_id", "ktp_uid", "status",
        "name", "token_left", "token_max", "crc_valid", "rssi",
    ])
    for e in reversed(entries):
        writer.writerow([
            e.get("server_timestamp") or e.get("timestamp", ""),
            e.get("gate_id",    ""),
            e.get("ktp_uid",    ""),
            e.get("status",     ""),
            e.get("name",       ""),
            e.get("token_left", ""),
            e.get("token_max",  ""),
            e.get("crc_valid",  ""),
            e.get("rssi",       ""),
        ])
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=gate_log.csv"},
    )

@router.post("/register/{uid}/checkin")
def api_manual_checkin(uid: str, body: dict):
    """
    Manual Check-In oleh panitia dari Data View.
    Mencatat gate_id dan alasan di log supaya bisa diaudit.
    Token dikurangi secara atomik (WATCH/MULTI) supaya tidak balapan
    dengan tap receiver di gate.
    """
    from redis.exceptions import WatchError

    uid      = uid.upper()
    gate_id  = int(body.get("gate_id", 0))
    reason   = str(body.get("reason", "manual check-in"))[:100]
    ms       = int(datetime.now().timestamp() * 1000)
    dt       = datetime.fromtimestamp(ms / 1000)
    now      = dt.strftime("%Y-%m-%dT%H:%M:%S")
    now_ms_iso = dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}"

    key = f"gate:registered:{uid}"
    done = None
    for _ in range(20):
        with r.pipeline() as pipe:
            try:
                pipe.watch(key)
                data = pipe.hgetall(key)
                if not data or not data.get("uid"):
                    pipe.unwatch()
                    raise HTTPException(404, "UID tidak ditemukan")
                token_left = int(data.get("token_left", 0))
                token_max  = int(data.get("token_max",  TOKEN_DEFAULT))
                if token_left <= 0:
                    pipe.unwatch()
                    raise HTTPException(400, "Token peserta sudah habis")
                new_token = token_left - 1
                is_first  = data.get("last_entry", "-") in ("-", "", None)
                pipe.multi()
                pipe.hset(key, mapping={
                    "last_entry": now,
                    "last_entry_ms": ms,
                    "token_left": new_token,
                })
                if is_first:
                    pipe.incr("gate:counter:unique_entry")
                pipe.incr("gate:counter:total_entry")
                pipe.execute()
                done = (data, new_token, token_max)
                break
            except WatchError:
                continue
    if done is None:
        raise HTTPException(409, "Gagal mengurangi token, coba lagi")
    data, new_token, token_max = done

    # Tulis ke gate:log dengan flag manual (schema sama dengan receiver)
    log_entry = {
        "command":          "MANUAL",
        "timestamp":        now_ms_iso,
        "ts_ms":            ms,
        "server_timestamp": now_ms_iso,
        "gate_id":          gate_id,
        "ktp_uid":          uid,
        "status":           "allowed",
        "name":             data.get("name", ""),
        "token_left":       new_token,
        "token_max":        token_max,
        "crc_valid":        True,
        "manual":           True,
        "manual_reason":    reason,
        "rssi":             0,
    }
    pipe = r.pipeline()
    pipe.lpush("gate:log", json.dumps(log_entry))
    pipe.ltrim("gate:log", 0, 999)
    pipe.hincrby(f"gate:stats:{gate_id}", "total_tap", 1)
    pipe.hset(f"gate:stats:{gate_id}", mapping={"last_seen": now, "last_seen_ms": ms})
    pipe.sadd("gate:index", str(gate_id))
    pipe.execute()

    return {
        "status":     "allowed",
        "uid":        uid,
        "name":       data.get("name", ""),
        "gate_id":    gate_id,
        "token_left": new_token,
        "token_max":  token_max,
        "reason":     reason,
        "manual":     True,
    }
