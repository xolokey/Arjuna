"""SQLite persistence (fallback when no PostgreSQL is configured or reachable).

Keeps the append-only audit log, incident snapshots and the login accounts in a local file. It does not
reload operational state on restart; the PostgreSQL backend (app/db/pg.py) does.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from typing import Any, Optional

from .domain import AuditEntry, Decision, Incident


class Persistence:
    backend = "sqlite"

    def __init__(self, path: str, reason: Optional[str] = None) -> None:
        self._lock = threading.Lock()
        self.reason = reason            # why we are on the fallback (shown in /health)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                at TEXT NOT NULL, incident_id TEXT NOT NULL, actor TEXT NOT NULL,
                action TEXT NOT NULL, details TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS ix_audit_incident ON audit_log(incident_id);
            CREATE TABLE IF NOT EXISTS incidents (
                id TEXT PRIMARY KEY, updated_at TEXT NOT NULL, state TEXT NOT NULL, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE, password_hash TEXT,
                display_name TEXT NOT NULL, role TEXT NOT NULL, station TEXT, staff_id TEXT,
                is_active INTEGER NOT NULL DEFAULT 1, last_login_at TEXT);
        """)
        self._db.commit()

    # ------------------------------------------------------------------ audit & incidents
    def audit(self, e: AuditEntry) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO audit_log(at, incident_id, actor, action, details) VALUES (?,?,?,?,?)",
                (e.at.isoformat(), e.incident_id, e.actor, e.action, json.dumps(e.details, default=str)))
            self._db.commit()

    def audit_for(self, incident_id: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT at, actor, action, details FROM audit_log WHERE incident_id=? ORDER BY id",
                (incident_id,)).fetchall()
        return [{"at": r[0], "actor": r[1], "action": r[2], "details": json.loads(r[3])} for r in rows]

    def save_incident(self, inc: Incident) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO incidents(id, updated_at, state, body) VALUES (?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at, state=excluded.state, body=excluded.body",
                (inc.id, inc.updated_at.isoformat(), inc.state.value, inc.model_dump_json()))
            self._db.commit()

    def record_decision(self, incident_id: str, version: Optional[int], d: Decision, staff_id: Optional[str]) -> None:
        """Decisions are already in the audit log here; the PostgreSQL backend also fills `decisions`."""

    # ------------------------------------------------------------------ accounts
    def find_login(self, email: str) -> Optional[dict]:
        with self._lock:
            r = self._db.execute(
                "SELECT id, email, password_hash, display_name, role, station, staff_id, is_active "
                "FROM users WHERE lower(email)=lower(?)", (email.strip(),)).fetchone()
        if not r:
            return None
        return {"user_id": r[0], "email": r[1], "password_hash": r[2], "name": r[3], "role": r[4],
                "station": r[5], "staff_id": r[6], "is_active": bool(r[7])}

    def touch_login(self, user_id: int) -> None:
        with self._lock:
            self._db.execute("UPDATE users SET last_login_at=datetime('now') WHERE id=?", (user_id,))
            self._db.commit()

    def ensure_users(self, accounts: list[dict], password_hash: str) -> int:
        """Insert demo accounts that do not exist yet. Existing users (and changed passwords) are kept."""
        added = 0
        with self._lock:
            for a in accounts:
                cur = self._db.execute(
                    "INSERT OR IGNORE INTO users(email, password_hash, display_name, role, station, staff_id) "
                    "VALUES (?,?,?,?,?,?)",
                    (a["email"], password_hash, a["name"], a["role"], a["station"], a["staff_id"]))
                added += cur.rowcount
            self._db.commit()
        return added

    # ------------------------------------------------------------------ live state (no-ops on SQLite)
    def load_into(self, store: Any, orch: Any) -> bool:
        return False

    def start(self, store: Any, orch: Any, bus: Any) -> None:
        pass

    async def flush(self) -> None:
        pass

    def checkpoint(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    def reset_run(self, store: Any) -> None:
        pass

    def after_reset(self, store: Any) -> None:
        pass

    def status(self) -> dict:
        return {"backend": "sqlite-fallback", "error": self.reason}

    def close(self) -> None:
        with self._lock:
            self._db.close()
