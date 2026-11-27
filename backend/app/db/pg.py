"""PostgreSQL write-through persistence for the live application.

The engines keep working on the fast in-memory OpsStore. This module mirrors every operational change into
the normalized schema in db/schema.sql (plus the additive migrations next to this file) and reloads the
current simulation run on restart.

Write path (never blocks a request or the orchestrator):
  bus event / save_incident / audit ──► collect() on the event loop: diff the store against fingerprints,
  build plain row tuples ──► queue ──► one writer thread applies the batch in a single transaction, in
  foreign-key order. On failure the batch is retried on the next cycle (upserts are idempotent; audit rows
  carry a client_uid).
"""
from __future__ import annotations

import asyncio
import json
import logging
import pickle
import queue
import threading
import time
import uuid
from collections import defaultdict
from datetime import datetime, time as dtime, timezone, timedelta
from pathlib import Path
from typing import Any, Optional

import psycopg

from ..domain import (
    AuditEntry, Decision, Incident, Mode, Notification, RebookingOffer, Service, StaffTask, WorkOrder,
)

log = logging.getLogger("persistence.pg")

ROOT = Path(__file__).resolve().parents[3]
SCHEMA_SQL = ROOT / "db" / "schema.sql"
MIGRATIONS = Path(__file__).resolve().parent / "migrations"


def _j(v: Any) -> str:
    return json.dumps(v, default=str)


def _uid(x: Any) -> str:
    return str(x)


class PgPersistence:
    backend = "postgres"

    def __init__(self, url: str, connect_timeout: int = 8) -> None:
        self.url, self.timeout = url, connect_timeout
        self._rconn = self._connect()            # reads from request threads (logins), guarded by _rlock
        self._rlock = threading.Lock()
        self._bootstrap()
        self.run_id: int = self._meta("run_id") or 1
        self._audit_cache: dict[str, list[dict]] = defaultdict(list)
        self._pending_audit: list[tuple] = []
        self._pending_decisions: list[tuple] = []
        self._dirty_incidents: set[str] = set()
        self._plans_written: dict[tuple[str, int], str] = {}   # (incident, version) -> hash of plan json
        self._fp: dict[str, dict] = {}
        self._notif_ids: set[str] = set()
        self._engine_fp: Any = None
        self._q: "queue.Queue[Optional[dict]]" = queue.Queue()
        self.last_error: Optional[str] = None
        self.last_write: Optional[str] = None
        self.batches = 0
        self._writer: Optional[threading.Thread] = None
        self._tasks: list[asyncio.Task] = []
        self._kick: Optional[asyncio.Event] = None
        self.store = self.orch = None

    # ================================================================== connection & schema
    def _connect(self) -> psycopg.Connection:
        c = psycopg.connect(self.url, connect_timeout=self.timeout, autocommit=True)
        c.execute("SET search_path TO orchestrator, public")
        return c

    def _bootstrap(self) -> None:
        c = self._rconn
        if c.execute("SELECT to_regclass('orchestrator.users')").fetchone()[0] is None:
            log.warning("schema 'orchestrator' not found: creating it from %s", SCHEMA_SQL)
            c.execute(SCHEMA_SQL.read_text())
            c.execute("SET search_path TO orchestrator, public")
        for f in sorted(MIGRATIONS.glob("*.sql")):
            for stmt in self._statements(f.read_text()):
                c.execute(stmt)
        log.info("postgres schema ready (migrations: %s)", ", ".join(p.name for p in sorted(MIGRATIONS.glob('*.sql'))))

    @staticmethod
    def _statements(sql: str) -> list[str]:
        lines = [ln for ln in sql.splitlines() if not ln.strip().startswith("--")]
        return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]

    def _meta(self, key: str) -> Any:
        with self._rlock:
            r = self._rconn.execute("SELECT value FROM app_meta WHERE key=%s", (key,)).fetchone()
        return r[0] if r else None

    def _set_meta(self, cur, key: str, value: Any = None, blob: Optional[bytes] = None) -> None:
        cur.execute("INSERT INTO app_meta(key, value, blob, updated_at) VALUES (%s,%s,%s,now()) "
                    "ON CONFLICT (key) DO UPDATE SET value=excluded.value, blob=excluded.blob, updated_at=now()",
                    (key, None if value is None else _j(value), blob))

    # ================================================================== reference data (seed once)
    def ensure_seeded(self, store) -> bool:
        """Load the generated network, travellers and bookings once per (ops_date, seed)."""
        want = {"ops_date": store.ops_date.isoformat(), "seed": store.seed}
        if self._meta("seed") == want:
            return False
        t0 = time.time()
        with self._rlock, self._rconn.transaction():
            cur = self._rconn.cursor()
            self._seed_reference(cur, store)
            self.run_id = (self._meta_in(cur, "run_id") or 0) + 1     # a new day is a new run
            self._set_meta(cur, "run_id", self.run_id)
            self._set_meta(cur, "seed", want)
            cur.execute("DELETE FROM app_meta WHERE key='engine'")
        log.info("seeded reference data for %s in %.1fs (run %s)", want["ops_date"], time.time() - t0, self.run_id)
        return True

    @staticmethod
    def _meta_in(cur, key: str) -> Any:
        r = cur.execute("SELECT value FROM app_meta WHERE key=%s", (key,)).fetchone()
        return r[0] if r else None

    def _seed_reference(self, cur, store) -> None:
        cities, services = store.cities, store.services
        cur.executemany(
            "INSERT INTO locations(code,name,latitude,longitude,has_airport,has_rail,is_hub) VALUES (%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (code) DO UPDATE SET name=excluded.name, latitude=excluded.latitude, longitude=excluded.longitude, "
            "has_airport=excluded.has_airport, has_rail=excluded.has_rail, is_hub=excluded.is_hub",
            [(c.code, c.name, c.lat, c.lon, c.has_airport, c.has_rail, c.is_hub) for c in cities.values()])
        segs: dict[str, tuple[str, str]] = {}
        for s in sorted(services.values(), key=lambda s: s.id):
            for g in s.segments:
                segs.setdefault(g, (s.origin, s.destination))
        for a in store.assets.values():
            if a.segment:
                segs.setdefault(a.segment, (a.location, a.location))
        cur.executemany("INSERT INTO segments(id,from_location,to_location,name) VALUES (%s,%s,%s,%s) "
                        "ON CONFLICT (id) DO NOTHING", [(k, a, b, k) for k, (a, b) in segs.items()])
        vehicles = {}
        for s in services.values():
            if s.tail_or_unit and s.tail_or_unit not in vehicles:
                vehicles[s.tail_or_unit] = (s.tail_or_unit, s.mode.value, s.operator, None, s.capacity, True, s.origin)
        cur.executemany("INSERT INTO vehicles(id,mode,operator,model,seats,accessible,home_location) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING", list(vehicles.values()))
        cur.executemany(
            "INSERT INTO services(id,mode,operator,vehicle_id,origin,destination,sched_dep,sched_arr,est_dep,est_arr,"
            "capacity,booked,status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,0,%s) "
            "ON CONFLICT (id) DO UPDATE SET mode=excluded.mode, operator=excluded.operator, vehicle_id=excluded.vehicle_id, "
            "origin=excluded.origin, destination=excluded.destination, sched_dep=excluded.sched_dep, sched_arr=excluded.sched_arr, "
            "est_dep=excluded.est_dep, est_arr=excluded.est_arr, capacity=excluded.capacity, status=excluded.status",
            [self._service_row(s)[:11] + (s.status,) for s in services.values()])
        cur.execute("DELETE FROM service_segments WHERE service_id = ANY(%s)", (list(services),))
        cur.executemany("INSERT INTO service_segments(service_id,seq,segment_id) VALUES (%s,%s,%s)",
                        [(s.id, i, g) for s in services.values() for i, g in enumerate(s.segments)])

        parties = sorted({p.party_id for p in store.passengers.values() if p.party_id})
        cur.executemany("INSERT INTO travel_parties(id,label) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                        [(p, None) for p in parties])
        self._copy_upsert(cur, "travellers",
                          ["id", "full_name", "language", "channel", "phone", "email", "tier", "prm",
                           "unaccompanied_minor", "medical", "party_id"],
                          [(p.id, p.name, p.language, p.channel,
                            None if "@" in p.contact else p.contact, p.contact if "@" in p.contact else None,
                            p.tier, p.prm, p.unaccompanied_minor, p.medical, p.party_id)
                           for p in store.passengers.values()])
        self._copy_upsert(cur, "bookings", ["id", "traveller_id", "origin", "destination", "status"],
                          [(b.id, b.passenger_id, b.origin, b.destination, b.status) for b in store.bookings.values()])
        self._reset_legs(cur, store)

        crew = store.crew
        # Decisions need a controller row even when demo accounts are disabled.
        cur.execute("INSERT INTO staff(id,full_name,role,base_location,channel) "
                    "VALUES ('STF-CONTROLLER','Duty controller','controller','LON','ops_app') ON CONFLICT DO NOTHING")
        self._copy_upsert(cur, "staff", ["id", "full_name", "role", "base_location", "channel"],
                          [(c.id, c.name, c.role, c.base, "ops_app") for c in crew.values()])
        cur.executemany(
            "INSERT INTO crew_pairings(id,mode,base_location,report_offset_min,release_offset_min,max_duty_min,duty_date) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO UPDATE SET max_duty_min=excluded.max_duty_min, "
            "duty_date=excluded.duty_date",
            [(p.id, p.mode.value, crew[p.crew_ids[0]].base if p.crew_ids else services[p.services[0]].origin,
              p.report_offset_min, p.release_offset_min, p.max_duty_min, store.ops_date)
             for p in store.pairings.values()])
        cur.execute("DELETE FROM pairing_services WHERE pairing_id = ANY(%s)", (list(store.pairings),))
        cur.executemany("INSERT INTO pairing_services(pairing_id,seq,service_id) VALUES (%s,%s,%s)",
                        [(p.id, i, s) for p in store.pairings.values() for i, s in enumerate(p.services)])
        cur.execute("DELETE FROM pairing_members WHERE pairing_id = ANY(%s)", (list(store.pairings),))
        cur.executemany("INSERT INTO pairing_members(pairing_id,staff_id,role) VALUES (%s,%s,%s)",
                        [(p.id, c, crew[c].role) for p in store.pairings.values() for c in p.crew_ids if c in crew])
        day = datetime.combine(store.ops_date, dtime(0), tzinfo=timezone.utc)
        cur.execute("DELETE FROM reserve_roster")
        cur.executemany(
            "INSERT INTO reserve_roster(team_code,staff_id,base_location,mode,available_from,available_to) "
            "VALUES (%s,%s,%s,%s,%s,%s)",
            [(t, c, crew[c].base, "train" if t.startswith("RSV-RAIL-") else "flight", day, day + timedelta(days=1))
             for t, members in store.reserve_teams.items() for c in members if c in crew])
        cur.executemany(
            "INSERT INTO assets(id,kind,location,segment_id,criticality,health,status) VALUES (%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (id) DO UPDATE SET health=excluded.health, status=excluded.status, criticality=excluded.criticality",
            [(a.id, a.kind, a.location, a.segment, a.criticality, a.health, a.status) for a in store.assets.values()])
        cur.execute("DELETE FROM asset_fault_history WHERE asset_id = ANY(%s)", (list(store.assets),))
        rows = []
        for a in store.assets.values():
            for h in a.fault_history:
                d, _, desc = h.partition(" ")
                rows.append((a.id, datetime.fromisoformat(d).replace(tzinfo=timezone.utc), None, desc))
        cur.executemany("INSERT INTO asset_fault_history(asset_id,occurred_at,fault_code,description) "
                        "VALUES (%s,%s,%s,%s)", rows)

    @staticmethod
    def _service_row(s: Service, incident_id: Optional[str] = None) -> tuple:
        return (s.id, s.mode.value, s.operator, s.tail_or_unit, s.origin, s.destination, s.sched_dep, s.sched_arr,
                s.est_dep, s.est_arr, s.capacity, s.booked, s.status, incident_id)

    @staticmethod
    def _copy_upsert(cur, table: str, cols: list[str], rows: list[tuple]) -> None:
        """Bulk upsert through COPY into a temp table (fast for ~12k travellers / bookings)."""
        tmp = f"tmp_{table}"
        cur.execute(f"CREATE TEMP TABLE {tmp} (LIKE {table} INCLUDING DEFAULTS) ON COMMIT DROP")
        with cur.copy(f"COPY {tmp} ({','.join(cols)}) FROM STDIN") as cp:
            for r in rows:
                cp.write_row(r)
        upd = ",".join(f"{c}=excluded.{c}" for c in cols if c != "id")
        cur.execute(f"INSERT INTO {table} ({','.join(cols)}) SELECT {','.join(cols)} FROM {tmp} "
                    f"ON CONFLICT (id) DO UPDATE SET {upd}")

    def _reset_legs(self, cur, store) -> None:
        """Make booking_legs and services.booked match the in-memory seed exactly."""
        cur.execute("ALTER TABLE booking_legs DISABLE TRIGGER trg_booking_legs_booked")
        try:
            cur.execute("UPDATE booking_legs SET is_active=false, replaced_at=now() WHERE is_active")
            with cur.copy("COPY booking_legs (booking_id, seq, service_id) FROM STDIN") as cp:
                for b in store.bookings.values():
                    for i, sid in enumerate(b.legs):
                        cp.write_row((b.id, i, sid))
            cur.executemany("UPDATE services SET booked=%s WHERE id=%s",
                            [(s.booked, s.id) for s in store.services.values()])
            cur.execute("UPDATE services SET booked=0 WHERE created_by_incident IS NOT NULL")
        finally:
            cur.execute("ALTER TABLE booking_legs ENABLE TRIGGER trg_booking_legs_booked")

    # ================================================================== accounts
    def ensure_users(self, accounts: list[dict], password_hash: str) -> int:
        added = 0
        with self._rlock, self._rconn.transaction():
            cur = self._rconn.cursor()
            for a in accounts:
                r = cur.execute("INSERT INTO users(email,password_hash,display_name) VALUES (%s,%s,%s) "
                                "ON CONFLICT (email) DO NOTHING RETURNING id",
                                (a["email"], password_hash, a["name"])).fetchone()
                uid = r[0] if r else cur.execute("SELECT id FROM users WHERE email=%s", (a["email"],)).fetchone()[0]
                added += 1 if r else 0
                cur.execute(
                    "INSERT INTO staff(id,user_id,full_name,role,base_location,email,channel) "
                    "VALUES (%s,%s,%s,%s,%s,%s,'ops_app') ON CONFLICT (id) DO UPDATE SET user_id=excluded.user_id",
                    (a["staff_id"], uid, a["name"], a["role"], a["station"] or "LON", a["email"]))
        return added

    def find_login(self, email: str) -> Optional[dict]:
        with self._rlock:
            r = self._rconn.execute(
                "SELECT u.id, u.email, u.password_hash, u.display_name, u.is_active, s.id, s.role, s.base_location "
                "FROM users u LEFT JOIN staff s ON s.user_id = u.id WHERE lower(u.email)=lower(%s) LIMIT 1",
                (email.strip(),)).fetchone()
        if not r:
            return None
        staff_id = r[5]
        return {"user_id": r[0], "email": r[1], "password_hash": r[2], "name": r[3], "is_active": r[4],
                "staff_id": staff_id, "role": r[6],
                "station": None if staff_id and staff_id.endswith("-NET") else r[7]}

    def touch_login(self, user_id: int) -> None:
        with self._rlock:
            self._rconn.execute("UPDATE users SET last_login_at=now() WHERE id=%s", (user_id,))

    # ================================================================== audit & incidents (Persistence API)
    def audit(self, e: AuditEntry) -> None:
        row = {"at": e.at.isoformat(), "actor": e.actor, "action": e.action, "details": e.details}
        self._audit_cache[e.incident_id].append(json.loads(_j(row)))
        self._pending_audit.append((e.at, e.incident_id, e.actor, e.action, _j(e.details), _uid(uuid.uuid4())))
        self._dirty_incidents.add(e.incident_id)
        self._wake()

    def audit_for(self, incident_id: str) -> list[dict]:
        return list(self._audit_cache.get(incident_id, []))

    def save_incident(self, inc: Incident) -> None:
        self._dirty_incidents.add(inc.id)
        self._wake()

    def record_decision(self, incident_id: str, version: Optional[int], d: Decision, staff_id: Optional[str]) -> None:
        inc = self.orch.incidents.get(incident_id) if self.orch else None
        option = d.option_id or (inc.approved_option_id if inc and d.type.value in ("approve", "override") else None)
        if version is None:
            return
        self._pending_decisions.append((incident_id, version, d.type.value, staff_id or "STF-CONTROLLER", option,
                                        _j(d.excluded_action_ids), d.reason, datetime.now(timezone.utc)))
        self._wake()

    # ================================================================== reload
    def load_into(self, store, orch) -> bool:
        """Restore the current run into the in-memory store and orchestrator. False if there is nothing."""
        self.store, self.orch = store, orch
        if self._meta("seed") != {"ops_date": store.ops_date.isoformat(), "seed": store.seed}:
            return False
        run = self.run_id
        with self._rlock:
            c = self._rconn
            q = lambda sql, *a: c.execute(sql, a).fetchall()  # noqa: E731
            incs = [Incident.model_validate(r[0]) for r in
                    q("SELECT snapshot FROM incidents WHERE run_id=%s AND snapshot IS NOT NULL ORDER BY created_at", run)]
            ids = [i.id for i in incs]
            for sid, dep, arr, status, cap, booked in q(
                    "SELECT id, est_dep, est_arr, status, capacity, booked FROM services WHERE created_by_incident IS NULL"):
                s = store.services.get(sid)
                if s:
                    s.est_dep, s.est_arr, s.status, s.capacity, s.booked = dep, arr, status, cap, booked
            for r in q("SELECT id, operator, origin, destination, sched_dep, sched_arr, est_dep, est_arr, capacity, "
                       "booked, status FROM services WHERE created_by_incident = ANY(%s)", ids):
                store.services[r[0]] = Service(id=r[0], mode=Mode.BUS, operator=r[1], origin=r[2], destination=r[3],
                                               sched_dep=r[4], sched_arr=r[5], est_dep=r[6], est_arr=r[7],
                                               capacity=r[8], booked=r[9], status=r[10])
            legs: dict[str, list[str]] = defaultdict(list)
            for bid, sid in q("SELECT booking_id, service_id FROM booking_legs WHERE is_active ORDER BY booking_id, seq"):
                legs[bid].append(sid)
            for bid, status in q("SELECT id, status FROM bookings"):
                b = store.bookings.get(bid)
                if b:
                    b.status = status
                    if legs.get(bid):
                        b.legs = legs[bid]
            for aid, health, status in q("SELECT id, health, status FROM assets"):
                if aid in store.assets:
                    store.assets[aid].health, store.assets[aid].status = float(health), status
            for r in q("SELECT id, asset_id, fault_code, probable_cause, recommended_team, parts, priority, repair_p50_min, "
                       "repair_p90_min, repair_window_start, repair_end_p50, repair_end_p90, confidence, status, "
                       "reasoning_source FROM work_orders WHERE run_id=%s", run):
                store.work_orders[r[0]] = WorkOrder(
                    id=r[0], asset_id=r[1], fault_code=r[2], probable_cause=r[3], recommended_team=r[4], parts=r[5],
                    priority=r[6], repair_p50_min=r[7], repair_p90_min=r[8], repair_window_start=r[9],
                    repair_window_end_p50=r[10], repair_window_end_p90=r[11], confidence=float(r[12]), status=r[13],
                    reasoning_source=r[14])
            deps: dict[str, list[str]] = defaultdict(list)
            for t, d in q("SELECT task_id, depends_on_task_id FROM task_dependencies td JOIN tasks t ON t.id = td.task_id "
                          "WHERE t.incident_id = ANY(%s)", ids):
                deps[t].append(d)
            for r in q("SELECT id, incident_id, version, action_id, role, station, title, detail, stage, status, "
                       "created_at, sent_at, acknowledged_at FROM tasks WHERE incident_id = ANY(%s)", ids):
                store.tasks[r[0]] = StaffTask(id=r[0], incident_id=r[1], plan_version=r[2], action_id=r[3], role=r[4],
                                              station=r[5], title=r[6], detail=r[7], order=r[8], depends_on=deps[r[0]],
                                              status=r[9], created_at=r[10], sent_at=r[11], acknowledged_at=r[12])
            offer_ids: dict[str, list[str]] = defaultdict(list)
            for r in q("SELECT id, incident_id, booking_id, traveller_id, notification_id, keep_service_ids, "
                       "offered_service_ids, summary, est_arrival, is_assigned, status FROM rebooking_offers "
                       "WHERE incident_id = ANY(%s) ORDER BY created_at, id", ids):
                store.offers[r[0]] = RebookingOffer(id=r[0], incident_id=r[1], booking_id=r[2], passenger_id=r[3],
                                                    keep_legs=r[5], legs=r[6], mode_summary=r[7], est_arrival=r[8],
                                                    is_assigned=r[9], status=r[10])
                if r[4]:
                    offer_ids[r[4]].append(r[0])
            for r in q("SELECT id, incident_id, recipient_type, traveller_id, recipient_role, channel, language, subject, "
                       "body, content_source, delivery_status, created_at FROM notifications "
                       "WHERE incident_id = ANY(%s) ORDER BY created_at, id", ids):
                store.notifications[r[0]] = Notification(
                    id=r[0], incident_id=r[1], recipient_type="passenger" if r[2] == "traveller" else "staff",
                    recipient_id=r[3] or r[4], channel="ops-app" if r[5] == "ops_app" else r[5], language=r[6],
                    subject=r[7], body=r[8], offer_ids=offer_ids.get(r[0], []), source=r[9], delivery_status=r[10],
                    created_at=r[11])
            for team, inc_id in q("SELECT DISTINCT team_code, called_out_incident FROM reserve_roster "
                                  "WHERE called_out_incident = ANY(%s)", ids):
                store.reserves_used[team] = inc_id
            for inc_id, at, actor, action, details in q(
                    "SELECT incident_id, at, actor, action, details FROM audit_log WHERE incident_id = ANY(%s) ORDER BY id", ids):
                self._audit_cache[inc_id].append({"at": at.isoformat(), "actor": actor, "action": action,
                                                  "details": details})
            eng = c.execute("SELECT value, blob FROM app_meta WHERE key='engine'").fetchone()
        store._rebuild_indexes()
        for inc in incs:
            orch.incidents[inc.id] = inc
        if eng and eng[1] and (eng[0] or {}).get("run_id") == run:
            st = pickle.loads(eng[1])
            orch.effects, orch.templates = st["effects"], st["templates"]
            orch.events.extend(st["events"])
            orch.watch_events, orch.watch_conf, orch.sim_now = st["watch_events"], st["watch_conf"], st["sim_now"]
        for inc in incs:
            for p in inc.plans:
                self._plans_written[(inc.id, p.version)] = self._plan_hash(p)
        log.info("reloaded run %s: %d incidents, %d tasks, %d notifications, %d offers",
                 run, len(incs), len(store.tasks), len(store.notifications), len(store.offers))
        return bool(incs)

    # ================================================================== write-behind sync
    def start(self, store, orch, bus) -> None:
        self.store, self.orch = store, orch
        self._baseline()
        self._kick = asyncio.Event()
        self._writer = threading.Thread(target=self._write_loop, name="pg-writer", daemon=True)
        self._writer.start()
        self._tasks = [asyncio.create_task(self._sync_loop(), name="pg-sync"),
                       asyncio.create_task(self._bus_listener(bus), name="pg-bus")]

    def _wake(self) -> None:
        if self._kick is not None:
            self._kick.set()

    async def _bus_listener(self, bus) -> None:
        q = bus.subscribe()
        while True:
            try:
                await q.get()
            except asyncio.CancelledError:
                bus.unsubscribe(q)
                raise
            self._wake()
            if q not in bus._subs:        # dropped as a slow consumer: re-subscribe
                q = bus.subscribe()

    async def _sync_loop(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self._kick.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass
            self._kick.clear()
            await asyncio.sleep(0.25)       # debounce bursts (a plan execution emits thousands of changes)
            try:
                self._enqueue(self.collect())
            except Exception as e:          # never let persistence break the app
                self.last_error = f"collect: {e}"
                log.exception("persistence collect failed")

    def _enqueue(self, batch: Optional[dict]) -> None:
        if batch:
            self._q.put(batch)

    async def flush(self) -> None:
        """Write everything pending and wait until it is committed (tests, shutdown, reset)."""
        self._enqueue(self.collect())
        await asyncio.get_running_loop().run_in_executor(None, self._q.join)

    def checkpoint(self) -> None:
        """Collect now (called before the orchestrator clears its state on reset)."""
        self._enqueue(self.collect())

    # ---------------------------------------------------------------- fingerprints
    def _fps(self) -> dict[str, dict]:
        st = self.store
        return {
            "services": {s.id: (s.est_dep, s.est_arr, s.status, s.capacity) for s in st.services.values()},
            "bookings": {b.id: (b.status, tuple(b.legs)) for b in st.bookings.values()},
            "assets": {a.id: (a.health, a.status) for a in st.assets.values()},
            "work_orders": {w.id: w.model_dump_json() for w in st.work_orders.values()},
            "tasks": {t.id: (t.status, t.sent_at, t.acknowledged_at) for t in st.tasks.values()},
            "offers": {o.id: o.status for o in st.offers.values()},
            "reserves": dict(st.reserves_used),
        }

    def _baseline(self) -> None:
        self._fp = self._fps()
        self._notif_ids = set(self.store.notifications)
        self._engine_fp = self._engine_key()

    def _engine_key(self) -> tuple:
        o = self.orch
        return (len(o.effects), len(o.templates), len(o.events), o.events[-1].id if o.events else None,
                tuple(o.watch_events), o.sim_now)

    @staticmethod
    def _plan_hash(p) -> str:
        return str(hash(p.model_dump_json(exclude={"impact": {"passengers"}})))

    # ---------------------------------------------------------------- collect (event loop)
    def collect(self) -> Optional[dict]:
        st, orch = self.store, self.orch
        if st is None:
            return None
        new = self._fps()
        changed = {k: [i for i, v in new[k].items() if self._fp.get(k, {}).get(i) != v] for k in new}
        self._fp = new
        new_notifs = [n for nid, n in st.notifications.items() if nid not in self._notif_ids]
        self._notif_ids.update(n.id for n in new_notifs)
        audits, self._pending_audit = self._pending_audit, []
        decisions, self._pending_decisions = self._pending_decisions, []
        dirty, self._dirty_incidents = self._dirty_incidents, set()

        # Which incident created each runtime coach, and which incident each work order belongs to.
        bus_owner, wo_owner = {}, {}
        for inc in orch.incidents.values():
            for p in inc.plans:
                if p.work_order:
                    wo_owner.setdefault(p.work_order.id, inc.id)
                for o in p.options:
                    for a in o.actions:
                        if a.extra.get("bus_id"):
                            bus_owner.setdefault(a.extra["bus_id"], inc.id)
        for nid in [t.incident_id for t in (st.tasks[i] for i in changed["tasks"] if i in st.tasks)]:
            dirty.add(nid)
        dirty.update(n.incident_id for n in new_notifs)
        incs = [orch.incidents[i] for i in dirty if i in orch.incidents]

        batch: dict[str, Any] = {"run_id": self.run_id}
        batch["services_new"] = [self._service_row(st.services[i], bus_owner.get(i)) for i in changed["services"]
                                 if i in st.services and i.startswith("BUS-")]
        batch["services_upd"] = [(s.est_dep, s.est_arr, s.status, s.capacity, s.id) for s in
                                 (st.services[i] for i in changed["services"] if i in st.services and not i.startswith("BUS-"))]
        batch["assets"] = [(st.assets[i].health, st.assets[i].status, i) for i in changed["assets"] if i in st.assets]
        batch["incidents"] = [(i.id, i.title, i.state.value, i.severity.value, i.location, i.asset_id, i.segment,
                               i.escalated, i.replan_pending, i.approved_plan_version, i.created_at, self.run_id,
                               i.model_dump_json(), i.approved_option_id) for i in incs]
        wos = {w: st.work_orders[w] for w in changed["work_orders"] if w in st.work_orders}
        plans = []
        for inc in incs:
            for p in inc.plans:
                if p.work_order and p.work_order.id not in wos and p.work_order.id not in st.work_orders:
                    wos[p.work_order.id] = p.work_order
                h = self._plan_hash(p)
                key = (inc.id, p.version)
                if self._plans_written.get(key) != h:
                    plans.append(self._plan_rows(inc.id, p, first=key not in self._plans_written))
                    self._plans_written[key] = h
        batch["work_orders"] = [self._wo_row(w, wo_owner.get(w.id)) for w in wos.values()]
        batch["plans"] = plans
        batch["bookings"] = [(st.bookings[i].id, st.bookings[i].status, list(st.bookings[i].legs))
                             for i in changed["bookings"] if i in st.bookings]
        tasks = [st.tasks[i] for i in changed["tasks"] if i in st.tasks]
        batch["tasks"] = [self._task_row(t) for t in tasks]
        batch["task_deps"] = [(t.id, d) for t in tasks for d in t.depends_on]
        batch["notifications"] = [self._notif_row(n) for n in new_notifs]
        offer_notif = {oid: n.id for n in new_notifs for oid in n.offer_ids}
        batch["offers"] = [self._offer_row(st.offers[i], offer_notif.get(i)) for i in changed["offers"] if i in st.offers]
        batch["reserves"] = [(inc_id, team) for team, inc_id in (st.reserves_used.items())
                             if team in changed["reserves"]]
        batch["decisions"] = decisions
        batch["audit"] = audits
        ek = self._engine_key()
        if ek != self._engine_fp:
            self._engine_fp = ek
            batch["engine"] = pickle.dumps({"effects": orch.effects, "templates": orch.templates,
                                           "events": list(orch.events), "watch_events": orch.watch_events,
                                           "watch_conf": orch.watch_conf, "sim_now": orch.sim_now})
        if not any(v for k, v in batch.items() if k != "run_id"):
            return None
        return batch

    # ---------------------------------------------------------------- row builders
    @staticmethod
    def _wo_row(w: WorkOrder, incident_id: Optional[str]) -> tuple:
        return (w.id, incident_id, w.asset_id, w.fault_code, w.probable_cause, w.recommended_team, _j(w.parts),
                w.priority.value, w.repair_p50_min, w.repair_p90_min, w.repair_window_start, w.repair_window_end_p50,
                w.repair_window_end_p90, round(w.confidence, 2), w.status, w.reasoning_source)

    @staticmethod
    def _task_row(t: StaffTask) -> tuple:
        done_at = t.acknowledged_at if t.status == "done" else None
        return (t.id, t.incident_id, t.plan_version, t.action_id, t.role, t.station, t.title, t.detail,
                max(1, min(3, t.order)), t.status, t.created_at, t.sent_at, t.acknowledged_at, done_at)

    @staticmethod
    def _notif_row(n: Notification) -> tuple:
        trav = n.recipient_type == "passenger"
        ch = "ops_app" if n.channel in ("ops-app", "ops_app") else n.channel
        return (n.id, n.incident_id, "traveller" if trav else "staff", n.recipient_id if trav else None,
                None if trav else n.recipient_id, ch, n.language, n.subject, n.body, n.source, n.delivery_status,
                n.created_at, n.created_at if n.delivery_status == "delivered" else None)

    @staticmethod
    def _offer_row(o: RebookingOffer, notification_id: Optional[str]) -> tuple:
        return (o.id, o.incident_id, o.booking_id, o.passenger_id, notification_id, _j(o.keep_legs), _j(o.legs),
                o.mode_summary, o.est_arrival, o.is_assigned, o.status)

    def _plan_rows(self, incident_id: str, p, first: bool) -> dict:
        a = p.assessment
        services = set(self.store.services)
        rows: dict[str, Any] = {
            "version": (incident_id, p.version, p.created_at, _j(p.trigger_event_ids), a.model_dump_json(),
                        round(a.detection_confidence, 2), p.work_order.id if p.work_order else None,
                        p.recommended_option_id, p.recommendation_rationale, p.controller_note,
                        _j(p.diff_from_previous) if p.diff_from_previous else None),
            "report": (incident_id, p.version, _j(p.impact.summary), p.impact.narrative, _j(p.impact.key_risks),
                       p.impact.narrative_source),
            "options": [], "actions": [], "first": first,
        }
        for rank, o in enumerate(p.options, 1):
            c, m = o.confidence, o.metrics
            rows["options"].append((o.id, incident_id, p.version, o.code, o.name, o.strategy, rank, round(o.utility, 2),
                                    m.model_dump_json(), round(m.total_cost, 2), round(c.total, 2), round(c.detection, 2),
                                    round(c.feasibility, 2), round(c.estimate_certainty, 2), round(c.model_assessment, 2),
                                    m.constraint_violations, _j(o.pros), _j(o.cons), o.explanation, o.explanation_source))
            for seq, act in enumerate(o.actions):
                params = {**act.extra, "depends_on": act.depends_on, "crew_ids": act.crew_ids,
                          "to_services": act.to_services, "from_service": act.from_service}
                svc = act.service_id if act.service_id in services else None
                if act.service_id and not svc:
                    params["service_id"] = act.service_id
                rows["actions"].append((act.id, o.id, seq, act.type.value, act.description, act.assignee_role,
                                        act.station, svc, round(act.cost, 2), _j(params)))
        if first:
            imp = p.impact
            rows["impact_services"] = [(incident_id, p.version, s.service_id, s.sched_dep, s.new_dep, s.new_arr,
                                        s.delay_min, s.cancelled, s.cause, s.pax_count) for s in imp.services]
            ib: dict[str, tuple] = {}
            for x in imp.passengers:      # one row per booking (primary key)
                ib.setdefault(x.booking_id, (incident_id, p.version, x.booking_id, x.passenger_id, x.reason,
                                             x.affected_service, _j(x.priority_reasons), x.est_arrival_delay_min))
            rows["impact_bookings"] = list(ib.values())
            rows["impact_crew"] = [(incident_id, p.version, c.pairing_id, c.duty_min_planned, c.duty_min_new,
                                    c.max_duty_min, c.breach, c.breach_service) for c in imp.crew]
            ab: dict[tuple[str, str], tuple] = {}
            for o in p.options:
                for act in o.actions:
                    legs = act.extra.get("disrupted_legs") or {}
                    for bid in act.booking_ids:
                        frm = legs.get(bid) or act.from_service
                        ab.setdefault((act.id, bid), (act.id, bid, frm if frm in services else None,
                                      _j(act.to_services or ([act.extra["bus_id"]] if act.extra.get("bus_id") else []))))
            rows["action_bookings"] = list(ab.values())
        return rows

    # ---------------------------------------------------------------- writer thread
    def _write_loop(self) -> None:
        """Single writer: batches commit in order. A failed batch blocks later ones (to keep FK order) and is
        retried every 2 s; after 5 failed attempts it is dropped and logged so the app keeps persisting."""
        conn: Optional[psycopg.Connection] = None
        backlog: list[dict] = []
        while True:
            try:
                item = self._q.get(timeout=2)
            except queue.Empty:
                item = "tick"
            stop = item is None
            if isinstance(item, dict):
                backlog.append(item)
            try:
                while backlog:
                    b = backlog[0]
                    try:
                        if conn is None or conn.closed:
                            conn = self._connect()
                        with conn.transaction():
                            self._apply(conn.cursor(), b)
                    except Exception as e:
                        b["_attempts"] = b.get("_attempts", 0) + 1
                        self.last_error = f"{type(e).__name__}: {e}"[:500]
                        log.error("persistence write failed (attempt %d): %s", b["_attempts"], self.last_error)
                        try:
                            if conn is not None:
                                conn.close()
                        except Exception:
                            pass
                        conn = None
                        if b["_attempts"] >= 5:
                            log.error("dropping a batch after 5 failed attempts")
                            backlog.pop(0)
                            continue
                        break
                    backlog.pop(0)
                    self.batches += 1
                    self.last_write = datetime.now(timezone.utc).isoformat()
                    self.last_error = None
            finally:
                if item != "tick":
                    self._q.task_done()
            if stop:
                if conn is not None:
                    conn.close()
                return

    def _apply(self, cur, b: dict) -> None:
        if b.get("reset"):
            return self._apply_reset(cur, b)
        run = b["run_id"]
        if b["incidents"]:
            cur.executemany(
                "INSERT INTO incidents(id,title,state,severity,location,asset_id,segment_id,escalated,replan_pending,"
                "approved_plan_version,created_at,run_id,snapshot) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (id) DO UPDATE SET title=excluded.title, state=excluded.state, severity=excluded.severity, "
                "escalated=excluded.escalated, replan_pending=excluded.replan_pending, "
                "approved_plan_version=excluded.approved_plan_version, snapshot=excluded.snapshot",
                [r[:13] for r in b["incidents"]])
        if b["services_new"]:
            cur.executemany(
                "INSERT INTO services(id,mode,operator,vehicle_id,origin,destination,sched_dep,sched_arr,est_dep,est_arr,"
                "capacity,booked,status,created_by_incident) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,0,%s,%s) "
                "ON CONFLICT (id) DO UPDATE SET est_dep=excluded.est_dep, est_arr=excluded.est_arr, "
                "status=excluded.status, capacity=GREATEST(services.capacity, excluded.capacity), "
                "created_by_incident=COALESCE(excluded.created_by_incident, services.created_by_incident)",
                [r[:11] + r[12:] for r in b["services_new"]])
        if b["services_upd"]:
            cur.executemany("UPDATE services SET est_dep=%s, est_arr=%s, status=%s, capacity=%s WHERE id=%s",
                            b["services_upd"])
        if b["assets"]:
            cur.executemany("UPDATE assets SET health=%s, status=%s WHERE id=%s", b["assets"])
        if b["work_orders"]:
            cur.executemany(
                "INSERT INTO work_orders(id,incident_id,asset_id,fault_code,probable_cause,recommended_team,parts,priority,"
                "repair_p50_min,repair_p90_min,repair_window_start,repair_end_p50,repair_end_p90,confidence,status,"
                "reasoning_source,run_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (id) DO UPDATE SET incident_id=COALESCE(excluded.incident_id, work_orders.incident_id), "
                "probable_cause=excluded.probable_cause, recommended_team=excluded.recommended_team, parts=excluded.parts, "
                "priority=excluded.priority, repair_p50_min=excluded.repair_p50_min, repair_p90_min=excluded.repair_p90_min, "
                "repair_window_start=excluded.repair_window_start, repair_end_p50=excluded.repair_end_p50, "
                "repair_end_p90=excluded.repair_end_p90, confidence=excluded.confidence, status=excluded.status, "
                "reasoning_source=excluded.reasoning_source",
                [r + (run,) for r in b["work_orders"]])
        for p in b["plans"]:
            self._apply_plan(cur, p)
        if b["incidents"]:
            cur.executemany("UPDATE incidents SET approved_option_id=%s WHERE id=%s",
                            [(r[13], r[0]) for r in b["incidents"]])
        if b["bookings"]:
            cur.executemany("UPDATE bookings SET status=%s WHERE id=%s", [(s, i) for i, s, _ in b["bookings"]])
            ids = [i for i, _, _ in b["bookings"]]
            active = defaultdict(list)
            for bid, sid in cur.execute("SELECT booking_id, service_id FROM booking_legs WHERE is_active AND "
                                        "booking_id = ANY(%s) ORDER BY booking_id, seq", (ids,)).fetchall():
                active[bid].append(sid)
            moved = [(i, legs) for i, _, legs in b["bookings"] if active.get(i) != legs]
            if moved:
                cur.execute("UPDATE booking_legs SET is_active=false, replaced_at=now() WHERE is_active AND "
                            "booking_id = ANY(%s)", ([i for i, _ in moved],))
                cur.executemany("INSERT INTO booking_legs(booking_id,seq,service_id) VALUES (%s,%s,%s)",
                                [(i, n, s) for i, legs in moved for n, s in enumerate(legs)])
        if b["tasks"]:
            cur.executemany(
                "INSERT INTO tasks(id,incident_id,version,action_id,role,station,title,detail,stage,status,created_at,"
                "sent_at,acknowledged_at,done_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (id) DO UPDATE SET status=excluded.status, sent_at=excluded.sent_at, "
                "acknowledged_at=excluded.acknowledged_at, done_at=excluded.done_at, "
                "escalated_at=CASE WHEN excluded.status='escalated' THEN COALESCE(tasks.escalated_at, now()) "
                "ELSE tasks.escalated_at END",
                b["tasks"])
            cur.executemany("INSERT INTO task_dependencies(task_id,depends_on_task_id) VALUES (%s,%s) "
                            "ON CONFLICT DO NOTHING", b["task_deps"])
        if b["notifications"]:
            cur.executemany(
                "INSERT INTO notifications(id,incident_id,recipient_type,traveller_id,recipient_role,channel,language,"
                "subject,body,content_source,delivery_status,created_at,delivered_at) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING",
                b["notifications"])
        if b["offers"]:
            cur.executemany(
                "INSERT INTO rebooking_offers(id,incident_id,booking_id,traveller_id,notification_id,keep_service_ids,"
                "offered_service_ids,summary,est_arrival,is_assigned,status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (id) DO UPDATE SET status=excluded.status, "
                "notification_id=COALESCE(excluded.notification_id, rebooking_offers.notification_id), "
                "accepted_at=CASE WHEN excluded.status='accepted' THEN COALESCE(rebooking_offers.accepted_at, now()) "
                "ELSE rebooking_offers.accepted_at END",
                b["offers"])
        if b["reserves"]:
            cur.executemany("UPDATE reserve_roster SET called_out_incident=%s, called_out_at=now() "
                            "WHERE team_code=%s AND called_out_incident IS NULL", b["reserves"])
        if b["decisions"]:
            cur.executemany(
                "INSERT INTO decisions(incident_id,version,type,controller_id,option_id,excluded_action_ids,reason,decided_at) "
                "SELECT %s,%s,%s,COALESCE((SELECT id FROM staff WHERE id=%s),'STF-CONTROLLER'),%s,%s,%s,%s",
                b["decisions"])
        if b["audit"]:
            cur.executemany(
                "INSERT INTO audit_log(at,incident_id,actor,action,details,client_uid) "
                "SELECT %s,%s,%s,%s,%s,%s WHERE EXISTS (SELECT 1 FROM incidents WHERE id=%s) "
                "ON CONFLICT (client_uid) DO NOTHING",
                [r + (r[1],) for r in b["audit"]])
        if b.get("engine"):
            self._set_meta(cur, "engine", {"run_id": run}, b["engine"])

    @staticmethod
    def _apply_plan(cur, p: dict) -> None:
        cur.execute(
            "INSERT INTO plan_versions(incident_id,version,created_at,trigger_event_ids,assessment,detection_confidence,"
            "work_order_id,recommended_option_id,recommendation_rationale,controller_note,diff_from_previous) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (incident_id, version) DO UPDATE SET "
            "assessment=excluded.assessment, recommended_option_id=excluded.recommended_option_id, "
            "recommendation_rationale=excluded.recommendation_rationale, controller_note=excluded.controller_note",
            p["version"])
        cur.execute(
            "INSERT INTO impact_reports(incident_id,version,summary,narrative,key_risks,narrative_source) "
            "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (incident_id, version) DO UPDATE SET narrative=excluded.narrative, "
            "key_risks=excluded.key_risks, narrative_source=excluded.narrative_source", p["report"])
        cur.executemany(
            "INSERT INTO recovery_options(id,incident_id,version,code,name,strategy,rank,utility,metrics,total_cost,"
            "confidence_total,confidence_detection,confidence_feasibility,confidence_estimate,confidence_model,"
            "constraint_violations,pros,cons,explanation,explanation_source) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO UPDATE SET "
            "pros=excluded.pros, cons=excluded.cons, explanation=excluded.explanation, "
            "explanation_source=excluded.explanation_source, confidence_model=excluded.confidence_model, "
            "confidence_total=excluded.confidence_total, rank=excluded.rank, utility=excluded.utility",
            p["options"])
        cur.executemany(
            "INSERT INTO plan_actions(id,option_id,seq,type,description,assignee_role,station,service_id,cost,params) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO UPDATE SET description=excluded.description",
            p["actions"])
        if p["first"]:
            cur.executemany(
                "INSERT INTO impact_services(incident_id,version,service_id,sched_dep,new_dep,new_arr,delay_min,cancelled,"
                "cause,pax_count) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", p["impact_services"])
            if p["impact_bookings"]:
                with cur.copy("COPY impact_bookings (incident_id,version,booking_id,traveller_id,reason,"
                              "affected_service_id,priority_reasons,est_arrival_delay_min) FROM STDIN") as cp:
                    for r in p["impact_bookings"]:
                        cp.write_row(r)
            cur.executemany(
                "INSERT INTO impact_crew(incident_id,version,pairing_id,duty_min_planned,duty_min_new,max_duty_min,breach,"
                "breach_service_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", p["impact_crew"])
            if p["action_bookings"]:
                with cur.copy("COPY action_bookings (action_id,booking_id,from_service_id,new_service_ids) FROM STDIN") as cp:
                    for r in p["action_bookings"]:
                        cp.write_row(r)

    # ================================================================== reset (new simulation run)
    def reset_run(self, store) -> None:
        """Called after the in-memory store was regenerated: start run N+1 and restore seed values in the DB."""
        self.run_id += 1
        self._audit_cache.clear()
        self._plans_written.clear()
        self._q.put({"reset": True, "run_id": self.run_id,
                     "services": [(s.est_dep, s.est_arr, s.status, s.capacity, s.id) for s in store.services.values()],
                     "bookings": [(b.id, b.status, list(b.legs)) for b in store.bookings.values()],
                     "booked": [(s.booked, s.id) for s in store.services.values()],
                     "assets": [(a.health, a.status, a.id) for a in store.assets.values()]})
        self.store = store
        self._baseline()

    def _apply_reset(self, cur, b: dict) -> None:
        cur.executemany("UPDATE services SET est_dep=%s, est_arr=%s, status=%s, capacity=%s WHERE id=%s", b["services"])
        cur.executemany("UPDATE bookings SET status=%s WHERE id=%s", [(s, i) for i, s, _ in b["bookings"]])
        cur.execute("ALTER TABLE booking_legs DISABLE TRIGGER trg_booking_legs_booked")
        try:
            cur.execute("UPDATE booking_legs SET is_active=false, replaced_at=now() WHERE is_active")
            with cur.copy("COPY booking_legs (booking_id, seq, service_id) FROM STDIN") as cp:
                for bid, _, legs in b["bookings"]:
                    for i, sid in enumerate(legs):
                        cp.write_row((bid, i, sid))
            cur.executemany("UPDATE services SET booked=%s WHERE id=%s", b["booked"])
            cur.execute("UPDATE services SET booked=0 WHERE created_by_incident IS NOT NULL")
        finally:
            cur.execute("ALTER TABLE booking_legs ENABLE TRIGGER trg_booking_legs_booked")
        cur.executemany("UPDATE assets SET health=%s, status=%s WHERE id=%s", b["assets"])
        cur.execute("UPDATE reserve_roster SET called_out_incident=NULL, called_out_at=NULL")
        self._set_meta(cur, "run_id", b["run_id"])
        cur.execute("DELETE FROM app_meta WHERE key='engine'")

    # ================================================================== status & shutdown
    def status(self) -> dict:
        return {"backend": "postgres", "run_id": self.run_id, "pending_batches": self._q.qsize(),
                "batches_written": self.batches, "last_write": self.last_write, "error": self.last_error}

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    def close(self) -> None:
        if self._writer and self._writer.is_alive():
            try:
                self._enqueue(self.collect())
            except Exception:
                log.exception("final collect failed")
            self._q.put(None)
            self._writer.join(timeout=15)
        with self._rlock:
            self._rconn.close()
