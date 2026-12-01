"""Write-through persistence into the Supabase `public` schema (the app's only database).

Reference data (network, travellers, bookings, crew, assets) is read by app/db/source.py. This module mirrors every
operational change back into the same tables and restores the current simulation run after a restart.

Write path (never blocks requests or the orchestrator): bus event / save_incident / audit -> collect() on the event
loop diffs the in-memory store against fingerprints and builds plain rows -> one writer thread applies each batch in
a single transaction, in foreign-key order. The database may be far away, so writes are pipelined (executemany)
and ids are resolved with set-based lookups instead of row-by-row round trips.

Each engine object keeps its full JSON in a `details` column for exact reload; the relational columns (status,
links, times) are kept current for reporting and other tools.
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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import psycopg
from psycopg.types.json import Jsonb

from ..domain import AuditEntry, Decision, Incident, Mode, Notification, RebookingOffer, Service, StaffTask, WorkOrder
from .source import load as load_source

log = logging.getLogger("persistence.supabase")
MIGRATIONS = Path(__file__).resolve().parent / "migrations_public"

# Engine task roles <-> the staff roles in the database.
ROLE_TO_DB = {"ground_transport": "ground_transport", "customer_service": "ground_staff",
              "maintenance_control": "engineer"}          # everything else is handled by controllers
DB_TO_ROLE = {"ground_transport": "ground_transport", "ground_staff": "customer_service", "engineer": "maintenance_control"}
HEALTH_OUT = {"ok": "healthy", "degraded": "degraded", "failed": "failed", "under_repair": "under_repair"}
INCIDENT_SEVERITY = {"P1": "critical", "P2": "high", "P3": "medium", "P4": "low"}


def _j(v: Any) -> Jsonb:
    return Jsonb(json.loads(json.dumps(v, default=str)))


class SupabasePersistence:
    backend = "supabase"

    def __init__(self, url: str, connect_timeout: int, operators: dict[str, str]) -> None:
        self.url, self.timeout, self.operators = url, connect_timeout, operators
        self._rconn = self._connect()
        self._rlock = threading.Lock()
        self._migrate()
        self.run_id: int = int(self._meta("run_id") or 1)
        self._audit_cache: dict[str, list[dict]] = defaultdict(list)
        self._pending_audit: list[dict] = []
        self._pending_decisions: list[dict] = []
        self._dirty_incidents: set[str] = set()
        self._plans_written: dict[tuple[str, int], str] = {}
        self._fp: dict[str, dict] = {}
        self._notif_ids: set[str] = set()
        self._event_ids: set[str] = set()
        self._engine_fp: Any = None
        self._q: "queue.Queue[Optional[dict]]" = queue.Queue()
        self.last_error: Optional[str] = None
        self.last_write: Optional[str] = None
        self.batches = 0
        self._writer: Optional[threading.Thread] = None
        self._tasks: list[asyncio.Task] = []
        self._kick: Optional[asyncio.Event] = None
        self.store = self.orch = None

    # ================================================================== connection, schema, metadata
    def _connect(self) -> psycopg.Connection:
        return psycopg.connect(self.url, connect_timeout=self.timeout, autocommit=True)

    def _migrate(self) -> None:
        for f in sorted(MIGRATIONS.glob("*.sql")):
            lines = [ln for ln in f.read_text().splitlines() if not ln.strip().startswith("--")]
            with self._rconn.transaction():
                for st in (s.strip() for s in "\n".join(lines).split(";") if s.strip()):
                    self._rconn.execute(st)
        log.info("supabase schema ready (%s)", ", ".join(p.name for p in sorted(MIGRATIONS.glob("*.sql"))))

    def _meta(self, key: str) -> Any:
        with self._rlock:
            r = self._rconn.execute("SELECT value FROM app_meta WHERE key=%s", (key,)).fetchone()
        return r[0] if r else None

    @staticmethod
    def _set_meta(cur, key: str, value: Any = None, blob: Optional[bytes] = None) -> None:
        cur.execute("INSERT INTO app_meta(key, value, blob, updated_at) VALUES (%s,%s,%s,now()) "
                    "ON CONFLICT (key) DO UPDATE SET value=excluded.value, blob=excluded.blob, updated_at=now()",
                    (key, None if value is None else _j(value), blob))

    # ================================================================== reference data
    def load_reference(self):
        """Loader for OpsStore: the network, travellers, bookings, crew and assets as they are in the database."""
        with self._rlock:
            return load_source(self._rconn, self.operators)

    def ensure_baseline(self) -> None:
        """Remember the database's own state once, so Reset can put it back after demo runs."""
        if self._meta("baseline"):
            return
        with self._rlock:
            c = self._rconn
            base = {
                "services": [list(r) for r in c.execute(
                    "SELECT id, estimated_departure::text, estimated_arrival::text, status, capacity, booked_count "
                    "FROM services WHERE created_by_incident_id IS NULL").fetchall()],
                "legs": [r[0] for r in c.execute("SELECT id FROM booking_legs WHERE status='confirmed'").fetchall()],
                "bookings": [list(r) for r in c.execute("SELECT id, status FROM bookings").fetchall()],
                "assets": [list(r) for r in c.execute("SELECT id, health_status FROM assets").fetchall()],
                "reserves": [list(r) for r in c.execute("SELECT id, status FROM reserve_roster").fetchall()],
            }
            with c.transaction():
                self._set_meta(c.cursor(), "baseline", base)
                self._set_meta(c.cursor(), "run_id", self.run_id)
        log.info("captured the database baseline for Reset (%d legs)", len(base["legs"]))

    # ================================================================== accounts
    def find_login(self, email: str) -> Optional[dict]:
        with self._rlock:
            r = self._rconn.execute(
                "SELECT u.id, u.email, u.password_hash, u.full_name, u.role, s.id, s.role, l.code, t.id "
                "FROM users u LEFT JOIN staff s ON s.user_id = u.id LEFT JOIN locations l ON l.id = s.base_location_id "
                "LEFT JOIN travellers t ON t.user_id = u.id WHERE lower(u.email) = lower(%s) LIMIT 1",
                (email.strip(),)).fetchone()
        if not r:
            return None
        uid, mail, pw, name, urole, sid, srole, base, tid = r
        city = self.store.refs.location_city.get(base) if (self.store and base) else None
        if urole in ("controller", "admin") or srole == "controller":
            kind, role = "controller", "controller"
        elif srole == "engineer":
            kind, role = "technician", "technician"
        elif urole == "traveller" or tid:
            kind, role = "traveller", None
        else:
            kind, role = "staff", DB_TO_ROLE.get(srole or "", srole)
        return {"user_id": uid, "email": mail, "password_hash": pw, "name": name, "is_active": True, "kind": kind,
                "role": role, "station": city, "staff_id": f"S{sid}" if sid else None,
                "passenger_id": f"T{tid}" if tid else None}

    def touch_login(self, user_id: int) -> None:
        with self._rlock:
            self._rconn.execute("UPDATE users SET last_login_at=now() WHERE id=%s", (user_id,))

    def ensure_users(self, accounts: list[dict], password_hash: str) -> int:
        return 0                          # people come from the database's users table

    def demo_accounts(self) -> list[dict]:
        """A handful of real accounts for the login screen's one-click list."""
        with self._rlock:
            rows = self._rconn.execute(
                "SELECT DISTINCT ON (k) u.email, u.full_name, k, l.code FROM ("
                "  SELECT u.id, CASE WHEN u.role IN ('controller','admin') THEN 'controller' ELSE s.role END "
                "    || '@' || COALESCE(l.code,'') AS k FROM users u LEFT JOIN staff s ON s.user_id=u.id "
                "    LEFT JOIN locations l ON l.id = s.base_location_id) x "
                "JOIN users u ON u.id = x.id LEFT JOIN staff s ON s.user_id=u.id "
                "LEFT JOIN locations l ON l.id = s.base_location_id "
                "WHERE k IN ('controller@LHR','controller@MAN','engineer@LHR','ground_transport@MAN',"
                "            'ground_transport@LHR','ground_staff@LHR','ground_staff@MAN') "
                "ORDER BY k, u.id").fetchall()
            trav = self._rconn.execute(
                "SELECT u.email, u.full_name FROM users u JOIN travellers t ON t.user_id = u.id "
                "WHERE u.role='traveller' ORDER BY u.id LIMIT 1").fetchall()
        label = {"controller": "Controller", "engineer": "Engineer", "ground_transport": "Coach coordinator",
                 "ground_staff": "Ground staff"}
        out = []
        for email, name, k, loc in rows:
            role, _, base = k.partition("@")
            out.append({"email": email, "name": f"{label.get(role, role)} · {name}", "role": role, "station": base or None})
        out += [{"email": e, "name": f"Traveller · {n}", "role": "traveller", "station": None} for e, n in trav]
        return out

    # ================================================================== Persistence API used by the orchestrator
    def audit(self, e: AuditEntry) -> None:
        row = {"at": e.at.isoformat(), "actor": e.actor, "action": e.action, "details": e.details}
        self._audit_cache[e.incident_id].append(json.loads(json.dumps(row, default=str)))
        self._pending_audit.append({"key": str(uuid.uuid4()), "incident": e.incident_id, "actor": e.actor,
                                    "action": e.action, "details": e.details, "at": e.at})
        self._dirty_incidents.add(e.incident_id)
        self._wake()

    def audit_for(self, incident_id: str) -> list[dict]:
        return list(self._audit_cache.get(incident_id, []))

    def save_incident(self, inc: Incident) -> None:
        self._dirty_incidents.add(inc.id)
        self._wake()

    def record_decision(self, incident_id: str, version: Optional[int], d: Decision, who: Any = None) -> None:
        if version is None:
            return
        inc = self.orch.incidents.get(incident_id) if self.orch else None
        self._pending_decisions.append({
            "incident": incident_id, "version": version, "type": d.type.value, "reason": d.reason,
            "excluded": list(d.excluded_action_ids), "user_id": getattr(who, "user_id", None),
            "details": {"controller": d.controller, "option_id": d.option_id or (inc.approved_option_id if inc else None)}})
        self._wake()

    # ================================================================== reload after restart
    def load_into(self, store, orch) -> bool:
        self.store, self.orch = store, orch
        run = self.run_id
        with self._rlock:
            c = self._rconn
            q = lambda sql, *a: c.execute(sql, a).fetchall()  # noqa: E731
            incs = [Incident.model_validate(r[0]["engine"]) for r in
                    q("SELECT details FROM incidents WHERE run_id=%s AND details ? 'engine' ORDER BY id", run)]
            ids = [i.id for i in incs]
            for no, sd, sa, ed, ea, st, cap, bk, o, dst in q(
                    "SELECT s.service_no, s.scheduled_departure, s.scheduled_arrival, s.estimated_departure, "
                    "s.estimated_arrival, s.status, s.capacity, s.booked_count, lo.code, ld.code FROM services s "
                    "JOIN incidents i ON i.id = s.created_by_incident_id JOIN locations lo ON lo.id = s.origin_id "
                    "JOIN locations ld ON ld.id = s.destination_id WHERE i.run_id = %s", run):
                lc = store.refs.location_city
                store.services[no] = Service(id=no, mode=Mode.BUS, operator="COACH", operator_name="Coach",
                                             origin=lc[o], destination=lc[dst], origin_loc=o, destination_loc=dst,
                                             sched_dep=sd, sched_arr=sa, est_dep=ed or sd, est_arr=ea or sa,
                                             capacity=cap, booked=bk, status=st)
            for (d,) in q("SELECT w.details FROM work_orders w JOIN incidents i ON i.id = w.incident_id "
                          "WHERE i.run_id=%s AND w.details ? 'engine'", run):
                wo = WorkOrder.model_validate(d["engine"])
                store.work_orders[wo.id] = wo
            for d, status in q("SELECT t.details, t.status FROM tasks t JOIN incidents i ON i.id = t.incident_id "
                               "WHERE i.run_id=%s AND t.details ? 'engine'", run):
                t = StaffTask.model_validate({**d["engine"], "status": status})
                store.tasks[t.id] = t
            for (d,) in q("SELECT n.details FROM notifications n JOIN incidents i ON i.id = n.incident_id "
                          "WHERE i.run_id=%s AND n.details ? 'engine' ORDER BY n.id", run):
                n = Notification.model_validate(d["engine"])
                store.notifications[n.id] = n
            for d, status in q("SELECT o.details, o.status FROM rebooking_offers o JOIN incidents i ON i.id = o.incident_id "
                               "WHERE i.run_id=%s AND o.details ? 'engine' ORDER BY o.id", run):
                o = RebookingOffer.model_validate({**d["engine"], "status": status})
                store.offers[o.id] = o
            for ref, at, actor, action, details in q(
                    "SELECT i.reference, a.created_at, a.actor, a.action, a.details FROM audit_log a "
                    "JOIN incidents i ON a.entity_type='incident' AND a.entity_id = i.id WHERE i.run_id=%s ORDER BY a.id", run):
                self._audit_cache[ref].append({"at": at.isoformat(), "actor": actor, "action": action, "details": details})
            eng = c.execute("SELECT value, blob FROM app_meta WHERE key='engine'").fetchone()
        store._rebuild_indexes()
        for inc in incs:
            orch.incidents[inc.id] = inc
        if eng and eng[1] and (eng[0] or {}).get("run_id") == run:
            st = pickle.loads(eng[1])
            orch.effects, orch.templates = st["effects"], st["templates"]
            orch.events.extend(st["events"])
            orch.watch_events, orch.watch_conf, orch.sim_now = st["watch_events"], st["watch_conf"], st["sim_now"]
            store.reserves_used.update(st.get("reserves_used", {}))
        for inc in incs:
            for p in inc.plans:
                self._plans_written[(inc.id, p.version)] = self._plan_hash(p)
        log.info("resumed run %s: %d incidents, %d tasks, %d notifications, %d offers",
                 run, len(incs), len(store.tasks), len(store.notifications), len(store.offers))
        return bool(incs)

    # ================================================================== write-behind loop
    def start(self, store, orch, bus) -> None:
        self.store, self.orch = store, orch
        self._baseline()
        with self._rlock:
            self._load_staff_ids(self._rconn)
        self._kick = asyncio.Event()
        self._writer = threading.Thread(target=self._write_loop, name="supabase-writer", daemon=True)
        self._writer.start()
        self._tasks = [asyncio.create_task(self._sync_loop(), name="supabase-sync"),
                       asyncio.create_task(self._bus_listener(bus), name="supabase-bus")]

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
            if q not in bus._subs:
                q = bus.subscribe()

    async def _sync_loop(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self._kick.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass
            self._kick.clear()
            await asyncio.sleep(0.3)
            try:
                self._enqueue(self.collect())
            except Exception as e:
                self.last_error = f"collect: {e}"
                log.exception("persistence collect failed")

    def _enqueue(self, batch: Optional[dict]) -> None:
        if batch:
            self._q.put(batch)

    async def flush(self) -> None:
        self._enqueue(self.collect())
        await asyncio.get_running_loop().run_in_executor(None, self._q.join)

    def checkpoint(self) -> None:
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
        self._event_ids = {e.id for e in self.orch.events}
        self._engine_fp = self._engine_key()

    def _engine_key(self) -> tuple:
        o = self.orch
        return (len(o.effects), len(o.templates), len(o.events), o.events[-1].id if o.events else None,
                tuple(o.watch_events), o.sim_now, tuple(sorted(self.store.reserves_used.items())))

    @staticmethod
    def _plan_hash(p) -> str:
        return str(hash(p.model_dump_json(exclude={"impact": {"passengers"}})))

    # ---------------------------------------------------------------- collect (event loop): plain rows only
    def collect(self) -> Optional[dict]:
        st, orch = self.store, self.orch
        if st is None:
            return None
        refs = st.refs
        new = self._fps()
        changed = {k: [i for i, v in new[k].items() if self._fp.get(k, {}).get(i) != v] for k in new}
        self._fp = new
        new_notifs = [n for nid, n in st.notifications.items() if nid not in self._notif_ids]
        self._notif_ids.update(n.id for n in new_notifs)
        new_events = [e for e in orch.events if e.id not in self._event_ids]
        self._event_ids.update(e.id for e in new_events)
        audits, self._pending_audit = self._pending_audit, []
        decisions, self._pending_decisions = self._pending_decisions, []
        dirty, self._dirty_incidents = self._dirty_incidents, set()
        dirty.update(st.tasks[i].incident_id for i in changed["tasks"] if i in st.tasks)
        dirty.update(n.incident_id for n in new_notifs)
        dirty.update(st.offers[i].incident_id for i in changed["offers"] if i in st.offers)

        bus_owner, wo_owner = {}, {}
        for inc in orch.incidents.values():
            for p in inc.plans:
                if p.work_order:
                    wo_owner.setdefault(p.work_order.id, inc.id)
                for o in p.options:
                    for a in o.actions:
                        if a.extra.get("bus_id"):
                            bus_owner.setdefault(a.extra["bus_id"], inc.id)
        dirty.update(i for i in bus_owner.values())
        incs = [orch.incidents[i] for i in dirty if i in orch.incidents]
        b: dict[str, Any] = {"run_id": self.run_id}
        b["incidents"] = [{
            "ref": i.id, "status": i.state.value, "severity": INCIDENT_SEVERITY.get(i.severity.value, "medium"),
            "type": i.plans[-1].assessment.disruption_type if i.plans else "watch",
            "location": refs.city_location.get(i.location or ""), "segment": refs.segment.get(i.segment or ""),
            "asset": refs.asset.get(i.asset_id or ""), "opened": i.created_at,
            "resolved": i.updated_at if i.state.value in ("resolved", "rejected", "dismissed") else None,
            "details": {"title": i.title, "severity_level": i.severity.value, "engine": i.model_dump(mode="json")},
        } for i in incs]
        b["events"] = [{
            "ref": e.id, "source": e.source, "type": e.kind.value + (f":{e.phenomenon}" if e.phenomenon else ""),
            "location": refs.city_location.get(e.location or ""), "asset": refs.asset.get(e.asset_id or ""),
            "payload": e.model_dump(mode="json"), "at": e.received_at} for e in new_events]
        b["incident_events"] = [(i.id, ev, "trigger" if n == 0 else "update") for i in incs for n, ev in enumerate(i.event_ids)]
        b["services_new"] = [{
            "no": s.id, "origin": refs.city_location.get(s.origin), "destination": refs.city_location.get(s.destination),
            "sd": s.sched_dep, "sa": s.sched_arr, "ed": s.est_dep, "ea": s.est_arr, "status": s.status,
            "capacity": s.capacity, "incident": bus_owner.get(s.id)}
            for s in (st.services[i] for i in changed["services"] if i in st.services) if s.id not in refs.service]
        b["services_upd"] = [(s.est_dep, s.est_arr, s.status, s.capacity, s.id) for s in
                             (st.services[i] for i in changed["services"] if i in st.services) if s.id in refs.service]
        b["assets"] = [(HEALTH_OUT.get(st.assets[i].status, "healthy"), i) for i in changed["assets"] if i in st.assets]
        wos = {w: st.work_orders[w] for w in changed["work_orders"] if w in st.work_orders}
        plans = []
        for inc in incs:
            for p in inc.plans:
                if p.work_order and p.work_order.id not in wos and p.work_order.id not in st.work_orders:
                    wos[p.work_order.id] = p.work_order
                h, key = self._plan_hash(p), (inc.id, p.version)
                if self._plans_written.get(key) != h:
                    plans.append(self._plan_rows(inc, p, first=key not in self._plans_written))
                    self._plans_written[key] = h
        b["work_orders"] = [{"ref": w.id, "incident": wo_owner.get(w.id), "status": w.status,
                             "details": {"engine": w.model_dump(mode="json"), "asset": w.asset_id,
                                         "priority": w.priority.value}} for w in wos.values()]
        b["plans"] = plans
        b["bookings"] = [(i, st.bookings[i].status, [refs.service.get(x) for x in st.bookings[i].legs])
                         for i in changed["bookings"] if i in st.bookings]
        tasks = [st.tasks[i] for i in changed["tasks"] if i in st.tasks]
        b["tasks"] = [{"code": t.id, "incident": t.incident_id, "role": ROLE_TO_DB.get(t.role, "controller"),
                       "location": refs.city_location.get(t.station or ""), "title": t.title, "status": t.status,
                       "details": {"engine": t.model_dump(mode="json"), "queue": f"{t.role}@{t.station or ''}"}}
                      for t in tasks]
        b["task_deps"] = [(t.id, d) for t in tasks for d in t.depends_on]
        staff_for = self._staff_lookup()
        offer_notif = {oid: n.id for n in new_notifs for oid in n.offer_ids}
        b["notifications"] = []
        for n in new_notifs:
            trav = refs.traveller.get(n.recipient_id) if n.recipient_type == "passenger" else None
            staff = None if trav else staff_for(n.recipient_id)
            if not (trav or staff):
                continue                     # a queue with nobody on duty: the task row carries it
            b["notifications"].append({"incident": n.incident_id, "trav": trav, "staff": staff, "channel": n.channel,
                                       "status": n.delivery_status, "subject": n.subject, "body": n.body,
                                       "sent": n.created_at, "language": n.language,
                                       "details": {"engine_id": n.id, "engine": n.model_dump(mode="json")}})
        b["offers"] = [{"id": o.id, "incident": o.incident_id, "booking": refs.booking.get(o.booking_id), "status": o.status,
                        "type": "assigned" if o.is_assigned else "alternative_service",
                        "legs": [refs.service.get(x) for x in o.legs],
                        "details": {"engine_id": o.id, "engine": o.model_dump(mode="json"),
                                    "notification": offer_notif.get(o.id), "summary": o.mode_summary}}
                       for o in (st.offers[i] for i in changed["offers"] if i in st.offers)]
        b["reserves"] = [refs.reserve_rows.get(team, []) for team in changed["reserves"] if team in st.reserves_used]
        b["decisions"] = decisions
        b["audit"] = audits
        b["ops_day_end"] = datetime.combine(st.ops_date, datetime.max.time(), tzinfo=timezone.utc)
        ek = self._engine_key()
        if ek != self._engine_fp:
            self._engine_fp = ek
            b["engine"] = pickle.dumps({"effects": orch.effects, "templates": orch.templates, "events": list(orch.events),
                                        "watch_events": orch.watch_events, "watch_conf": orch.watch_conf,
                                        "sim_now": orch.sim_now, "reserves_used": dict(st.reserves_used)})
        return b if any(v for k, v in b.items() if k not in ("run_id", "ops_day_end")) else None

    def _staff_lookup(self):
        cache: dict[str, Optional[int]] = {}

        def find(queue_id: str) -> Optional[int]:
            if queue_id not in cache:
                role, _, city = queue_id.partition("@")
                db_role = ROLE_TO_DB.get(role, "controller")
                locs = [lid for code, lid in self.store.refs.location.items() if self.store.refs.location_city.get(code) == city]
                ids = getattr(self, "_staff_ids", {})
                # Nobody with that role at that station: the duty controller receives it (every message needs a person).
                cache[queue_id] = ids.get((db_role, tuple(sorted(locs)))) or ids.get("controller")
            return cache[queue_id]
        return find

    def _plan_rows(self, inc: Incident, p, first: bool) -> dict:
        refs = self.store.refs
        rows: dict[str, Any] = {
            "incident": inc.id, "version": p.version, "created": p.created_at, "first": first,
            "status": "approved" if inc.approved_plan_version == p.version else "proposed",
            "assessment": p.assessment.model_dump(mode="json"),
            "changes": p.diff_from_previous or {}, "recommended": p.recommended_option_id,
            "summary": p.impact.summary,
            "options": [{"id": o.id, "name": f"{o.code} · {o.name}",
                         "status": "approved" if inc.approved_option_id == o.id else
                                   ("recommended" if o.id == p.recommended_option_id else "proposed"),
                         "details": {"engine_id": o.id, "code": o.code, "strategy": o.strategy,
                                     "metrics": o.metrics.model_dump(), "confidence": o.confidence.model_dump(),
                                     "utility": o.utility, "pros": o.pros, "cons": o.cons, "explanation": o.explanation,
                                     "explanation_source": o.explanation_source}} for o in p.options],
            "actions": [{"id": a.id, "option": o.id, "type": a.type.value, "details": {
                "engine_id": a.id, "description": a.description, "assignee_role": a.assignee_role, "station": a.station,
                "cost": a.cost, "service_id": a.service_id, "from_service": a.from_service, "to_services": a.to_services,
                "passengers": len(a.passenger_ids), "extra": a.extra}} for o in p.options for a in o.actions],
        }
        if first:
            imp = p.impact
            rows["impact_services"] = [(refs.service.get(s.service_id), "cancelled" if s.cancelled else f"delayed_{s.cause}",
                                        s.model_dump(mode="json")) for s in imp.services if s.service_id in refs.service]
            seen = set()
            rows["impact_bookings"] = []
            for x in imp.passengers:
                if x.booking_id in refs.booking and x.booking_id not in seen:
                    seen.add(x.booking_id)
                    rows["impact_bookings"].append((refs.booking[x.booking_id], x.reason, x.model_dump(mode="json")))
            rows["impact_crew"] = [(refs.staff.get(c.crew_ids[0]) if c.crew_ids else None,
                                    "duty_breach" if c.breach else "duty_extended", c.model_dump(mode="json"))
                                   for c in imp.crew]
        return rows

    # ---------------------------------------------------------------- writer thread
    @staticmethod
    def _merge(into: dict, b: dict) -> bool:
        """Append batch `b` to the not-yet-attempted batch `into`. Every list is rows applied in order (upserts or
        new rows), so concatenating equals applying both batches in turn; the engine snapshot is newest-wins."""
        if into.get("_attempts") or into.get("run_id") != b.get("run_id"):
            return False
        for k, v in b.items():
            into[k] = into.get(k, []) + v if isinstance(v, list) else v
        # Bookings rewrite their legs against the database state, so only the latest itinerary per booking may stay.
        into["bookings"] = list({r[0]: r for r in into.get("bookings", [])}.values())
        return True

    def _write_loop(self) -> None:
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
            # Coalesce everything else already queued into one transaction: with a far-away database every
            # commit costs many round trips, and one batch per 0.3 s of activity would build a backlog of minutes.
            drained = 0
            while not stop:
                try:
                    nxt = self._q.get_nowait()
                except queue.Empty:
                    break
                drained += 1
                if nxt is None:
                    stop = True
                elif not (backlog and self._merge(backlog[-1], nxt)):
                    backlog.append(nxt)
            try:
                while backlog:
                    b = backlog[0]
                    try:
                        if conn is None or conn.closed:
                            conn = self._connect()
                            self._load_staff_ids(conn)
                        t0 = time.time()
                        with conn.transaction():
                            self._apply(conn.cursor(), b)
                        log.debug("batch committed in %.0f ms", (time.time() - t0) * 1000)
                    except Exception as e:
                        b["_attempts"] = b.get("_attempts", 0) + 1
                        self.last_error = f"{type(e).__name__}: {e}"[:500]
                        log.error("write to Supabase failed (attempt %d): %s", b["_attempts"], self.last_error)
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
                for _ in range(drained + (item != "tick")):
                    self._q.task_done()
            if stop:
                if conn is not None:
                    conn.close()
                return

    def _load_staff_ids(self, conn) -> None:
        ids: dict[tuple[str, tuple], int] = {}
        rows = conn.execute("SELECT id, role, base_location_id FROM staff ORDER BY id").fetchall()
        refs = self.store.refs
        by_city = defaultdict(list)
        for code, lid in refs.location.items():
            by_city[refs.location_city[code]].append(lid)
        for sid, role, base in rows:
            for city, lids in by_city.items():
                if base in lids:
                    ids.setdefault((role, tuple(sorted(lids))), sid)
            if role == "controller":
                ids.setdefault("controller", sid)
        self._staff_ids = ids

    def _apply(self, cur, b: dict) -> None:
        run = b["run_id"]
        # -- incidents first: everything else hangs off them
        if b["incidents"]:
            cur.executemany(
                "INSERT INTO incidents(reference,status,severity,incident_type,location_id,segment_id,asset_id,opened_at,"
                "resolved_at,details,run_id) VALUES (%(ref)s,%(status)s,%(severity)s,%(type)s,%(location)s,%(segment)s,"
                "%(asset)s,%(opened)s,%(resolved)s,%(details)s,%(run)s) ON CONFLICT (reference) DO UPDATE SET "
                "status=excluded.status, severity=excluded.severity, incident_type=excluded.incident_type, "
                "resolved_at=excluded.resolved_at, details=excluded.details",
                [{**r, "details": _j(r["details"]), "run": run} for r in b["incidents"]])
        inc_refs = {r["ref"] for r in b["incidents"]} | {p["incident"] for p in b["plans"]} | \
            {t["incident"] for t in b["tasks"]} | {n["incident"] for n in b["notifications"]} | \
            {o["incident"] for o in b["offers"]} | {a["incident"] for a in b["audit"]} | \
            {d["incident"] for d in b["decisions"]} | {w["incident"] for w in b["work_orders"] if w["incident"]} | \
            {s["incident"] for s in b["services_new"] if s["incident"]}
        inc_id = dict(cur.execute("SELECT reference, id FROM incidents WHERE reference = ANY(%s)",
                                  (list(inc_refs),)).fetchall()) if inc_refs else {}
        # -- feed events and their links
        if b["events"]:
            cur.executemany(
                "INSERT INTO feed_events(source,source_ref,event_type,location_id,asset_id,payload,occurred_at) "
                "SELECT %(source)s::varchar,%(ref)s::varchar,%(type)s::varchar,%(location)s::bigint,%(asset)s::bigint,"
                "%(payload)s::jsonb,%(at)s::timestamptz WHERE NOT EXISTS (SELECT 1 FROM feed_events WHERE source_ref=%(ref)s::varchar)",
                [{**e, "payload": _j(e["payload"])} for e in b["events"]])
        if b["incident_events"]:
            cur.executemany(
                "INSERT INTO incident_events(incident_id,feed_event_id,role) SELECT %s::bigint, f.id, %s::varchar FROM feed_events f "
                "WHERE f.source_ref=%s::varchar ON CONFLICT (incident_id, feed_event_id) DO NOTHING",
                [(inc_id[i], role, ev) for i, ev, role in b["incident_events"] if i in inc_id])
        # -- fleet
        if b["services_new"]:
            cur.executemany(
                "INSERT INTO services(service_no,mode,operator,origin_id,destination_id,scheduled_departure,scheduled_arrival,"
                "estimated_departure,estimated_arrival,status,capacity,booked_count,created_by_incident_id) VALUES "
                "(%(no)s,'road','Coach',%(origin)s,%(destination)s,%(sd)s,%(sa)s,%(ed)s,%(ea)s,%(status)s,%(capacity)s,0,%(inc)s) "
                "ON CONFLICT (service_no) DO UPDATE SET capacity=GREATEST(services.capacity, excluded.capacity), "
                "status=excluded.status, estimated_departure=excluded.estimated_departure, "
                "estimated_arrival=excluded.estimated_arrival",
                [{**s, "inc": inc_id.get(s["incident"])} for s in b["services_new"]])
            for no, sid in cur.execute("SELECT service_no, id FROM services WHERE service_no = ANY(%s)",
                                       ([s["no"] for s in b["services_new"]],)).fetchall():
                self.store.refs.service[no] = sid
        if b["services_upd"]:
            cur.executemany("UPDATE services SET estimated_departure=%s, estimated_arrival=%s, status=%s, capacity=%s "
                            "WHERE service_no=%s", b["services_upd"])
        if b["assets"]:
            cur.executemany("UPDATE assets SET health_status=%s WHERE code=%s", b["assets"])
        # -- work orders, plans, options, actions, impact
        if b["work_orders"]:
            cur.executemany(
                "INSERT INTO work_orders(reference,incident_id,status,details) VALUES (%(ref)s,%(inc)s,%(status)s,%(details)s) "
                "ON CONFLICT (reference) DO UPDATE SET status=excluded.status, details=excluded.details, "
                "incident_id=COALESCE(excluded.incident_id, work_orders.incident_id)",
                [{**w, "inc": inc_id.get(w["incident"]), "details": _j(w["details"])} for w in b["work_orders"]])
        for p in b["plans"]:
            self._apply_plan(cur, p, inc_id)
        # -- bookings: moved itineraries replace legs (the booked_count trigger keeps seats right)
        if b["bookings"]:
            refs = self.store.refs
            cur.executemany("UPDATE bookings SET status=%s WHERE reference=%s", [(s, r) for r, s, _ in b["bookings"]])
            ids = [refs.booking[r] for r, _, _ in b["bookings"] if r in refs.booking]
            active = defaultdict(list)
            for bid, sid in cur.execute("SELECT booking_id, service_id FROM booking_legs WHERE status='confirmed' "
                                        "AND booking_id = ANY(%s) ORDER BY booking_id, leg_seq", (ids,)).fetchall():
                active[bid].append(sid)
            moved = [(refs.booking[r], legs) for r, _, legs in b["bookings"]
                     if r in refs.booking and None not in legs and active.get(refs.booking[r]) != legs]
            if moved:
                cur.execute("UPDATE booking_legs SET status='replaced' WHERE status='confirmed' AND booking_id = ANY(%s)",
                            ([m[0] for m in moved],))
                cur.executemany(
                    "INSERT INTO booking_legs(booking_id,service_id,leg_seq,status) SELECT %s::bigint,%s::bigint,"
                    "COALESCE((SELECT max(leg_seq) FROM booking_legs WHERE booking_id=%s::bigint),0)+1,'confirmed'",
                    [(bid, sid, bid) for bid, legs in moved for sid in legs])
        # -- execution
        if b["tasks"]:
            cur.executemany(
                "INSERT INTO tasks(task_code,incident_id,assignee_role,location_id,title,status,details) VALUES "
                "(%(code)s,%(inc)s,%(role)s,%(location)s,%(title)s,%(status)s,%(details)s) ON CONFLICT (task_code) DO UPDATE "
                "SET status=excluded.status, details=excluded.details",
                [{**t, "inc": inc_id.get(t["incident"]), "details": _j(t["details"])} for t in b["tasks"]])
            if b["task_deps"]:
                cur.executemany(
                    "INSERT INTO task_dependencies(task_id,depends_on_task_id) SELECT a.id, d.id FROM tasks a, tasks d "
                    "WHERE a.task_code=%s AND d.task_code=%s ON CONFLICT DO NOTHING", b["task_deps"])
        if b["notifications"]:
            cur.executemany(
                "INSERT INTO notifications(traveller_id,staff_id,channel,status,subject,body,sent_at,incident_id,language,"
                "details,created_at) SELECT %(trav)s::bigint,%(staff)s::bigint,%(channel)s::varchar,%(status)s::varchar,"
                "%(subject)s::varchar,%(body)s::text,%(sent)s::timestamptz,%(inc)s::bigint,%(language)s::varchar,"
                "%(details)s::jsonb,%(sent)s::timestamptz WHERE NOT EXISTS (SELECT 1 FROM notifications "
                "WHERE incident_id=%(inc)s::bigint AND details->>'engine_id'=%(eid)s::text)",
                [{**n, "inc": inc_id.get(n["incident"]), "eid": n["details"]["engine_id"], "details": _j(n["details"])}
                 for n in b["notifications"]])
        if b["offers"]:
            cur.executemany(
                "WITH u AS (UPDATE rebooking_offers SET status=%(status)s::varchar, details=%(details)s::jsonb "
                "WHERE incident_id=%(inc)s::bigint AND details->>'engine_id'=%(id)s::text RETURNING id) "
                "INSERT INTO rebooking_offers(booking_id,incident_id,status,offer_type,details,expires_at) "
                "SELECT %(booking)s::bigint,%(inc)s::bigint,%(status)s::varchar,%(type)s::varchar,%(details)s::jsonb,"
                "%(exp)s::timestamptz WHERE NOT EXISTS (SELECT 1 FROM u)",
                [{**o, "inc": inc_id.get(o["incident"]), "details": _j(o["details"]), "exp": b["ops_day_end"]}
                 for o in b["offers"]])
            cur.executemany(
                "INSERT INTO offer_legs(offer_id,service_id,leg_seq) SELECT o.id, %s::bigint, %s::int FROM rebooking_offers o "
                "WHERE o.incident_id=%s::bigint AND o.details->>'engine_id'=%s::text AND NOT EXISTS "
                "(SELECT 1 FROM offer_legs l WHERE l.offer_id=o.id AND l.leg_seq=%s::int)",
                [(sid, n + 1, inc_id.get(o["incident"]), o["id"], n + 1) for o in b["offers"]
                 for n, sid in enumerate(o["legs"]) if sid])
        if b["reserves"]:
            cur.executemany("UPDATE reserve_roster SET status='called_out' WHERE id = ANY(%s)", [(r,) for r in b["reserves"]])
        if b["decisions"]:
            cur.executemany(
                "INSERT INTO decisions(incident_id,plan_version_id,decision_type,status,reason,excluded_actions,decided_by,details) "
                "SELECT %(inc)s::bigint, pv.id, %(type)s::varchar, 'applied', %(reason)s::text, %(excluded)s::jsonb, "
                "%(user)s::bigint, %(details)s::jsonb FROM plan_versions pv WHERE pv.incident_id=%(inc)s::bigint "
                "AND pv.version_number=%(version)s::int",
                [{**d, "inc": inc_id.get(d["incident"]), "excluded": _j(d["excluded"]), "user": d["user_id"],
                  "details": _j(d["details"])} for d in b["decisions"] if d["incident"] in inc_id])
        if b["audit"]:
            cur.executemany(
                "INSERT INTO audit_log(actor,action,entity_type,entity_id,details,idempotency_key,created_at) "
                "VALUES (%(actor)s,%(action)s,'incident',%(inc)s,%(details)s,%(key)s,%(at)s) "
                "ON CONFLICT (idempotency_key) DO NOTHING",
                [{**a, "inc": inc_id[a["incident"]], "details": _j({"incident": a["incident"], **a["details"]})}
                 for a in b["audit"] if a["incident"] in inc_id])
        if b.get("engine"):
            self._set_meta(cur, "engine", {"run_id": run}, b["engine"])

    def _apply_plan(self, cur, p: dict, inc_id: dict) -> None:
        iid = inc_id.get(p["incident"])
        if iid is None:
            return
        pv = cur.execute(
            "INSERT INTO plan_versions(incident_id,version_number,status,assessment,changes_from_previous,created_at,"
            "previous_version_id) VALUES (%s,%s,%s,%s,%s,%s,(SELECT id FROM plan_versions WHERE incident_id=%s::bigint AND "
            "version_number=%s::int)) ON CONFLICT (incident_id, version_number) DO UPDATE SET status=excluded.status, "
            "assessment=excluded.assessment, changes_from_previous=excluded.changes_from_previous RETURNING id",
            (iid, p["version"], p["status"], _j(p["assessment"]), _j(p["changes"]), p["created"], iid, p["version"] - 1)
        ).fetchone()[0]
        cur.executemany(
            "WITH u AS (UPDATE recovery_options SET name=%(name)s::varchar, status=%(status)s::varchar, "
            "details=%(details)s::jsonb WHERE plan_version_id=%(pv)s::bigint AND details->>'engine_id'=%(id)s::text "
            "RETURNING id) INSERT INTO recovery_options(incident_id,plan_version_id,name,status,details) "
            "SELECT %(inc)s::bigint,%(pv)s::bigint,%(name)s::varchar,%(status)s::varchar,%(details)s::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM u)",
            [{**o, "pv": pv, "inc": iid, "details": _j(o["details"])} for o in p["options"]])
        opt = dict(cur.execute("SELECT details->>'engine_id', id FROM recovery_options WHERE plan_version_id=%s",
                               (pv,)).fetchall())
        cur.execute("UPDATE plan_versions SET recommended_option_id=%s WHERE id=%s", (opt.get(p["recommended"]), pv))
        cur.executemany(
            "WITH u AS (UPDATE plan_actions SET status=%(status)s::varchar, details=%(details)s::jsonb "
            "WHERE plan_version_id=%(pv)s::bigint AND details->>'engine_id'=%(id)s::text RETURNING id) "
            "INSERT INTO plan_actions(plan_version_id,recovery_option_id,action_type,status,details) "
            "SELECT %(pv)s::bigint,%(opt)s::bigint,%(type)s::varchar,%(status)s::varchar,%(details)s::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM u)",
            [{**a, "pv": pv, "opt": opt.get(a["option"]), "status": p["status"], "details": _j(a["details"])}
             for a in p["actions"]])
        rep = cur.execute(
            "INSERT INTO impact_reports(incident_id,plan_version_id,status,summary) VALUES (%s,%s,'complete',%s) "
            "ON CONFLICT (plan_version_id) DO UPDATE SET summary=excluded.summary RETURNING id",
            (iid, pv, _j(p["summary"]))).fetchone()[0]
        if p["first"]:
            cur.executemany("INSERT INTO impact_services(impact_report_id,service_id,impact_type,snapshot) VALUES (%s,%s,%s,%s)",
                            [(rep, s, t, _j(x)) for s, t, x in p["impact_services"]])
            cur.executemany("INSERT INTO impact_bookings(impact_report_id,booking_id,impact_type,snapshot) VALUES (%s,%s,%s,%s)",
                            [(rep, bk, t, _j(x)) for bk, t, x in p["impact_bookings"]])
            cur.executemany("INSERT INTO impact_crew(impact_report_id,staff_id,impact_type,snapshot) VALUES (%s,%s,%s,%s)",
                            [(rep, s, t, _j(x)) for s, t, x in p["impact_crew"]])

    # ================================================================== reset: back to the database baseline, new run
    def reset_run(self, store) -> None:
        """Called (synchronously) before the store reloads: finish pending writes, restore the baseline, run N+1."""
        t0 = time.time()
        self._q.join()
        log.info("reset: pending writes flushed in %.1fs", time.time() - t0)
        base = self._meta("baseline")
        with self._rlock, self._rconn.transaction():
            c = self._rconn
            if base:
                keep = base["legs"]
                c.execute("UPDATE booking_legs SET status='replaced' WHERE status='confirmed' AND NOT (id = ANY(%s))", (keep,))
                c.execute("UPDATE booking_legs SET status='confirmed' WHERE id = ANY(%s) AND status <> 'confirmed'", (keep,))
                # One set-based UPDATE per table (the database is remote: a statement per row took ~1 min).
                cols = lambda rows: [list(col) for col in zip(*rows)]  # noqa: E731  (rows -> column arrays)
                if base["services"]:
                    c.execute("UPDATE services s SET estimated_departure=b.dep, estimated_arrival=b.arr, status=b.st, "
                              "capacity=b.cap, booked_count=b.bk FROM unnest(%s::bigint[], %s::timestamptz[], "
                              "%s::timestamptz[], %s::text[], %s::int[], %s::int[]) AS b(id, dep, arr, st, cap, bk) "
                              "WHERE s.id = b.id", cols(base["services"]))
                for table, col, key in (("bookings", "status", "bookings"), ("assets", "health_status", "assets"),
                                        ("reserve_roster", "status", "reserves")):
                    if base[key]:
                        c.execute(f"UPDATE {table} t SET {col}=b.v FROM unnest(%s::bigint[], %s::text[]) AS b(id, v) "
                                  f"WHERE t.id = b.id AND t.{col} IS DISTINCT FROM b.v", cols(base[key]))
                c.execute("UPDATE services SET status='cancelled', booked_count=0 WHERE created_by_incident_id IS NOT NULL")
            self.run_id += 1
            self._set_meta(c.cursor(), "run_id", self.run_id)
            c.execute("DELETE FROM app_meta WHERE key='engine'")
        self._audit_cache.clear()
        self._plans_written.clear()
        log.info("reset: baseline restored, run %s started", self.run_id)

    def after_reset(self, store) -> None:
        self.store = store
        self._baseline()

    # ================================================================== status & shutdown
    def status(self) -> dict:
        return {"backend": "supabase", "run_id": self.run_id, "pending_batches": self._q.qsize(),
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
            self._writer.join(timeout=30)
        with self._rlock:
            self._rconn.close()
