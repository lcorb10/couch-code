"""Persistencia en SQLite (stdlib): dispositivos, solicitudes, eventos y medios.

SQLite permite que la CLI (otro proceso) revoque dispositivos o registre medios
mientras el hub esta corriendo. El hub consulta la tabla de dispositivos en cada
autenticacion, asi que una revocacion es inmediata.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    last_seen REAL,
    revoked_at REAL,
    expired_at REAL
);
CREATE TABLE IF NOT EXISTS requests (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    project TEXT NOT NULL,
    type TEXT NOT NULL,
    priority TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at REAL NOT NULL,
    event_ts REAL NOT NULL,
    updated_at REAL NOT NULL,
    status TEXT NOT NULL,
    source TEXT NOT NULL,
    resolution TEXT,
    postponed_until REAL,
    media_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_requests_session ON requests(session_id, status);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    project TEXT NOT NULL,
    started_at REAL,
    ended_at REAL,
    last_event TEXT,
    last_event_at REAL
);
CREATE TABLE IF NOT EXISTS media (
    id TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    name TEXT NOT NULL,
    start_s REAL,
    end_s REAL,
    note TEXT NOT NULL,
    meta TEXT,
    created_at REAL NOT NULL
);
"""

# Columnas anadidas despues de la v0.1 (aprobacion remota). Se crean con ALTER TABLE si faltan.
MIGRATIONS = {
    "awaiting_decision": "INTEGER NOT NULL DEFAULT 0",
    "detail": "TEXT",
    "corr": "TEXT",
    "tool_use_id": "TEXT",
    "decision": "TEXT",
    "decided_by": "TEXT",
    "answers": "TEXT",  # respuestas de la TV a AskUserQuestion (JSON), solo para el hook
}
DEVICE_MIGRATIONS = {"expired_at": "REAL"}
# Campos internos que nunca se envian a los dispositivos.
INTERNAL_FIELDS = ("corr", "tool_use_id", "decision", "decided_by", "answers")
# Tipos de registro que un dispositivo puede decidir mientras el hook PermissionRequest espera.
DECIDABLE_TYPES = ("permission", "question", "plan")
_DECIDABLE_SQL = "(" + ",".join(f"'{t}'" for t in DECIDABLE_TYPES) + ")"

OPEN_STATUSES = ("pending", "seen", "postponed")
STATUSES = OPEN_STATUSES + ("resolved",)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


class Store:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=5.0, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(SCHEMA)
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(requests)")}
            for col, ddl in MIGRATIONS.items():
                if col not in cols:
                    self._conn.execute(f"ALTER TABLE requests ADD COLUMN {col} {ddl}")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_requests_corr ON requests(corr)")
            dcols = {r[1] for r in self._conn.execute("PRAGMA table_info(devices)")}
            for col, ddl in DEVICE_MIGRATIONS.items():
                if col not in dcols:
                    self._conn.execute(f"ALTER TABLE devices ADD COLUMN {col} {ddl}")
        # Reloj de la caducidad de tokens (las pruebas lo sustituyen).
        self.clock = time.time

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _q(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, params))

    def _x(self, sql: str, params: tuple = ()) -> int:
        with self._lock:
            cur = self._conn.execute(sql, params)
            return cur.rowcount

    # ---------------- dispositivos ----------------
    def add_device(self, name: str, kind: str) -> tuple[dict, str]:
        token = secrets.token_urlsafe(32)
        dev_id = new_id("dev")
        now = self.clock()
        self._x(
            "INSERT INTO devices(id,name,kind,token_hash,created_at,last_seen) VALUES (?,?,?,?,?,?)",
            (dev_id, name, kind, hash_token(token), now, now),
        )
        return self.get_device(dev_id), token

    def get_device(self, dev_id: str) -> dict | None:
        rows = self._q("SELECT * FROM devices WHERE id=?", (dev_id,))
        return _device(rows[0]) if rows else None

    def device_by_token(self, token: str, idle_expiry_s: float | None = None) -> dict | None:
        """Dispositivo activo con ese token. Si lleva mas de ``idle_expiry_s`` sin uso se marca caducado."""
        if not token or len(token) > 200:
            return None
        rows = self._q("SELECT * FROM devices WHERE token_hash=? AND revoked_at IS NULL AND expired_at IS NULL",
                       (hash_token(token),))
        if not rows:
            return None
        dev = _device(rows[0])
        if idle_expiry_s is not None and self.is_idle(dev, idle_expiry_s):
            self._x("UPDATE devices SET expired_at=? WHERE id=? AND expired_at IS NULL", (self.clock(), dev["id"]))
            return None
        return dev

    def is_idle(self, dev: dict, idle_expiry_s: float) -> bool:
        last = dev.get("last_seen") or dev.get("created_at") or 0
        return self.clock() - last > idle_expiry_s

    def touch_device(self, dev_id: str, last_seen: float | None = None, min_interval_s: float = 0) -> bool:
        """Actualiza ``last_seen``. Con ``min_interval_s`` no escribe si el ultimo uso es mas reciente."""
        now = self.clock()
        if last_seen is not None and now - last_seen < min_interval_s:
            return False
        return self._x("UPDATE devices SET last_seen=? WHERE id=? AND (last_seen IS NULL OR last_seen<?)",
                       (now, dev_id, now)) > 0

    def list_devices(self) -> list[dict]:
        return [_device(r) for r in self._q("SELECT * FROM devices ORDER BY created_at")]

    def revoke_device(self, dev_id: str) -> bool:
        return self._x("UPDATE devices SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (time.time(), dev_id)) > 0

    def revoked_ids(self, ids: list[str]) -> set[str]:
        if not ids:
            return set()
        marks = ",".join("?" * len(ids))
        rows = self._q(f"SELECT id FROM devices WHERE id IN ({marks}) AND "
                       "(revoked_at IS NOT NULL OR expired_at IS NOT NULL)", tuple(ids))
        return {r["id"] for r in rows}

    # ---------------- solicitudes ----------------
    def create_request(self, rec: dict) -> dict:
        now = time.time()
        rec = dict(rec)
        rec.setdefault("id", new_id("req"))
        rec.setdefault("created_at", now)
        rec.setdefault("event_ts", now)
        rec.setdefault("status", "pending")
        rec.setdefault("media_id", None)
        rec["updated_at"] = now
        detail = rec.get("detail")
        self._x(
            "INSERT INTO requests(id,session_id,project,type,priority,title,message,created_at,event_ts,"
            "updated_at,status,source,media_id,awaiting_decision,detail,corr,tool_use_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rec["id"], rec["session_id"], rec["project"], rec["type"], rec["priority"], rec["title"],
             rec["message"], rec["created_at"], rec["event_ts"], rec["updated_at"], rec["status"],
             rec["source"], rec["media_id"], 1 if rec.get("awaiting_decision") else 0,
             json.dumps(detail, ensure_ascii=False) if detail is not None else None,
             rec.get("corr"), rec.get("tool_use_id")),
        )
        return self.get_request(rec["id"])

    def get_request(self, req_id: str) -> dict | None:
        rows = self._q("SELECT * FROM requests WHERE id=?", (req_id,))
        return _request(rows[0]) if rows else None

    def list_requests(self, status: str | None = None, limit: int = 50) -> list[dict]:
        limit = max(1, min(int(limit), 200))
        if status == "open":
            rows = self._q(
                f"SELECT * FROM requests WHERE status IN ({','.join('?' * len(OPEN_STATUSES))}) "
                "ORDER BY created_at DESC LIMIT ?", OPEN_STATUSES + (limit,))
        elif status:
            rows = self._q("SELECT * FROM requests WHERE status=? ORDER BY created_at DESC LIMIT ?", (status, limit))
        else:
            rows = self._q("SELECT * FROM requests ORDER BY created_at DESC LIMIT ?", (limit,))
        return [_request(r) for r in rows]

    def open_requests_for_session(self, session_id: str, before_ts: float) -> list[dict]:
        rows = self._q(
            f"SELECT * FROM requests WHERE session_id=? AND event_ts<? AND status IN "
            f"({','.join('?' * len(OPEN_STATUSES))}) ORDER BY created_at",
            (session_id, before_ts) + OPEN_STATUSES,
        )
        return [_request(r) for r in rows]

    def recent_open_of_type(self, session_id: str, types: tuple[str, ...], since_ts: float) -> dict | None:
        rows = self._q(
            f"SELECT * FROM requests WHERE session_id=? AND type IN ({','.join('?' * len(types))}) "
            "AND status IN ('pending','seen') AND event_ts>=? ORDER BY created_at DESC LIMIT 1",
            (session_id,) + types + (since_ts,),
        )
        return _request(rows[0]) if rows else None

    def awaiting_in_session(self, session_id: str) -> dict | None:
        """Permiso, pregunta o plan de la sesion con un hook esperando decision (sin limite de tiempo)."""
        rows = self._q(
            f"SELECT * FROM requests WHERE session_id=? AND type IN {_DECIDABLE_SQL} AND awaiting_decision=1 "
            "AND status!='resolved' ORDER BY created_at DESC LIMIT 1",
            (session_id,),
        )
        return _request(rows[0]) if rows else None

    def get_request_by_corr(self, corr: str) -> dict | None:
        rows = self._q("SELECT * FROM requests WHERE corr=? ORDER BY created_at DESC LIMIT 1", (corr,))
        return _request(rows[0]) if rows else None

    def claim_decision(self, req_id: str, behavior: str, by: str, resolution: str,
                       answers: dict | None = None) -> dict | None:
        """Registra la decision solo si el registro sigue esperando (atomico: gana la primera)."""
        n = self._x(
            "UPDATE requests SET awaiting_decision=0, decision=?, decided_by=?, status='resolved', "
            "resolution=?, postponed_until=NULL, updated_at=?, answers=? "
            f"WHERE id=? AND type IN {_DECIDABLE_SQL} AND awaiting_decision=1 AND status!='resolved' "
            "AND decision IS NULL",
            (behavior, by, resolution, time.time(),
             json.dumps(answers, ensure_ascii=False) if answers is not None else None, req_id))
        return self.get_request(req_id) if n == 1 else None

    def claim_feedback(self, req_id: str, verdict: str, text: str, by: str, resolution: str) -> dict | None:
        """Guarda la opinion de la TV sobre una revision de medios (atomico: gana la primera).

        Reutiliza las columnas internas ``decision`` (veredicto) y ``answers`` (``{"text": ...}``), que nunca
        se envian a los dispositivos."""
        n = self._x(
            "UPDATE requests SET decision=?, decided_by=?, status='resolved', resolution=?, postponed_until=NULL, "
            "updated_at=?, answers=? WHERE id=? AND type='media_review' AND status!='resolved' AND decision IS NULL",
            (verdict, by, resolution, time.time(), json.dumps({"text": text}, ensure_ascii=False), req_id))
        return self.get_request(req_id) if n == 1 else None

    def expire_decision(self, corr: str) -> dict | None:
        """El hook dejo de esperar: ya no se admiten decisiones. Devuelve el registro si cambio."""
        rows = self._q("SELECT id FROM requests WHERE corr=? AND awaiting_decision=1", (corr,))
        if not rows:
            return None
        n = self._x("UPDATE requests SET awaiting_decision=0, updated_at=? WHERE id=? AND awaiting_decision=1",
                    (time.time(), rows[0]["id"]))
        return self.get_request(rows[0]["id"]) if n == 1 else None

    def clear_stale_awaiting(self) -> int:
        """Al arrancar ningun hook puede estar esperando a esta instancia."""
        return self._x("UPDATE requests SET awaiting_decision=0 WHERE awaiting_decision=1")

    def update_request(self, req_id: str, **fields: Any) -> dict | None:
        allowed = {"status", "resolution", "postponed_until", "message", "title", "awaiting_decision", "detail",
                   "corr", "tool_use_id", "type", "priority"}
        fields = {k: v for k, v in fields.items() if k in allowed}
        if "detail" in fields and fields["detail"] is not None:
            fields["detail"] = json.dumps(fields["detail"], ensure_ascii=False)
        if "awaiting_decision" in fields:
            fields["awaiting_decision"] = 1 if fields["awaiting_decision"] else 0
        if not fields:
            return self.get_request(req_id)
        fields["updated_at"] = time.time()
        sets = ",".join(f"{k}=?" for k in fields)
        self._x(f"UPDATE requests SET {sets} WHERE id=?", tuple(fields.values()) + (req_id,))
        return self.get_request(req_id)

    def due_postponed(self, now: float) -> list[dict]:
        rows = self._q("SELECT * FROM requests WHERE status='postponed' AND postponed_until<=?", (now,))
        return [_request(r) for r in rows]

    def prune(self, request_retention: int, event_retention: int) -> None:
        self._x(
            "DELETE FROM requests WHERE status='resolved' AND id NOT IN "
            "(SELECT id FROM requests ORDER BY created_at DESC LIMIT ?)", (request_retention,))
        self._x("DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT ?)",
                (event_retention,))

    # ---------------- eventos (para replay por WebSocket) ----------------
    def add_event(self, kind: str, payload: dict) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO events(kind,payload,created_at) VALUES (?,?,?)",
                (kind, json.dumps(payload, ensure_ascii=False, separators=(",", ":")), time.time()),
            )
            return int(cur.lastrowid)

    def events_after(self, last_id: int, limit: int = 200) -> list[dict]:
        rows = self._q("SELECT * FROM events WHERE id>? ORDER BY id LIMIT ?", (last_id, limit))
        return [{"id": r["id"], "kind": r["kind"], "payload": json.loads(r["payload"])} for r in rows]

    def event_bounds(self) -> tuple[int, int]:
        row = self._q("SELECT COALESCE(MIN(id),0) AS lo, COALESCE(MAX(id),0) AS hi FROM events")[0]
        return int(row["lo"]), int(row["hi"])

    # ---------------- sesiones ----------------
    def touch_session(self, session_id: str, project: str, event: str, started: bool = False,
                      ended: bool = False) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO sessions(session_id,project,started_at,last_event,last_event_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(session_id) DO UPDATE SET project=excluded.project, last_event=excluded.last_event, "
                "last_event_at=excluded.last_event_at",
                (session_id, project, now if started else None, event, now),
            )
            if started:
                self._conn.execute("UPDATE sessions SET started_at=?, ended_at=NULL WHERE session_id=?",
                                   (now, session_id))
            if ended:
                self._conn.execute("UPDATE sessions SET ended_at=? WHERE session_id=?", (now, session_id))

    def list_sessions(self, active_only: bool = True) -> list[dict]:
        sql = "SELECT * FROM sessions" + (" WHERE ended_at IS NULL" if active_only else "") + \
              " ORDER BY last_event_at DESC LIMIT 50"
        return [dict(r) for r in self._q(sql)]

    # ---------------- medios ----------------
    def add_media(self, path: str, name: str, start_s: float | None, end_s: float | None, note: str,
                  meta: dict | None, mid: str | None = None) -> dict:
        mid = mid or new_id("med")
        self._x(
            "INSERT INTO media(id,path,name,start_s,end_s,note,meta,created_at) VALUES (?,?,?,?,?,?,?,?)",
            (mid, path, name, start_s, end_s, note, json.dumps(meta) if meta is not None else None, time.time()),
        )
        return self.get_media(mid)

    def get_media(self, mid: str) -> dict | None:
        rows = self._q("SELECT * FROM media WHERE id=?", (mid,))
        if not rows:
            return None
        d = dict(rows[0])
        d["meta"] = json.loads(d["meta"]) if d["meta"] else None
        return d

    def set_media_meta(self, mid: str, meta: dict) -> None:
        self._x("UPDATE media SET meta=? WHERE id=?", (json.dumps(meta), mid))

    def list_media(self) -> list[dict]:
        out = []
        for r in self._q("SELECT * FROM media ORDER BY created_at DESC LIMIT 100"):
            d = dict(r)
            d["meta"] = json.loads(d["meta"]) if d["meta"] else None
            out.append(d)
        return out


def _device(row: sqlite3.Row) -> dict:
    d = dict(row)
    d.pop("token_hash", None)
    return d


def _request(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["awaiting_decision"] = bool(d.get("awaiting_decision"))
    raw = d.get("detail")
    try:
        d["detail"] = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        d["detail"] = None
    try:
        ans = json.loads(d["answers"]) if d.get("answers") else None
        d["answers"] = ans if isinstance(ans, dict) else None
    except (TypeError, ValueError):
        d["answers"] = None
    return d
