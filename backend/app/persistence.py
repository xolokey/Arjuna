"""SQLite persistence: append-only audit log and incident snapshots."""
from __future__ import annotations

import json
import sqlite3
import threading

from .domain import AuditEntry, Incident


class Persistence:
    def __init__(self, path: str) -> None:
        self._lock = threading.Lock()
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
        """)
        self._db.commit()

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

    def close(self) -> None:
        with self._lock:
            self._db.close()
