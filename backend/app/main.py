"""FastAPI application: REST + Server-Sent Events + WebSocket."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Callable, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .auth import COOKIE, STAFF_ROLES, Principal, SessionSigner, demo_accounts, hash_password, kind_for_role, verify_password
from .bus import EventBus
from .config import Settings, get_settings
from .domain import Decision, FeedEvent, FeedKind, IncidentState
from .feeds.scenarios import run_scenario, scenarios_for
from .feeds.weather import WeatherPoller
from .llm.client import build_comms_llm, build_llm
from .orchestrator import DecisionError, Orchestrator
from .persistence import Persistence
from .store import OpsStore

class LoginBody(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class TravellerLoginBody(BaseModel):
    booking_ref: str = Field(min_length=2, max_length=32)
    surname: str = Field(min_length=1, max_length=100)


class RepairUpdate(BaseModel):
    eta_minutes: int = Field(gt=0, le=24 * 60, description="Minutes from now (simulation clock)")
    note: Optional[str] = None


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")


def _safe(err: Exception) -> str:
    """Error text without credentials (connection strings can appear in driver messages)."""
    return re.sub(r"://[^@\s]+@", "://***@", f"{type(err).__name__}: {err}")[:300]


def open_persistence(s: Settings):
    """Supabase (the app's database) when configured and reachable, otherwise the local SQLite fallback
    with the built-in demo world."""
    if s.data_source == "supabase":
        if not s.database_url:
            return Persistence(s.db_path, reason="DATABASE_URL not set: running on the built-in demo world")
        try:
            from .db.pg_public import SupabasePersistence
            return SupabasePersistence(s.database_url, s.db_connect_timeout_s, s.operator_map())
        except Exception as e:  # unreachable / bad credentials / no IPv4 route ...
            reason = _safe(e)
            log.error("Supabase unavailable, running on the built-in demo world with SQLite: %s", reason)
            return Persistence(s.db_path, reason=f"Supabase unavailable: {reason}")
    return Persistence(s.db_path, reason=None)


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    s = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = open_persistence(s)
        loader = None
        if hasattr(db, "load_reference"):
            db.ensure_baseline()
            loader = db.load_reference
        store = OpsStore(s.resolved_ops_date(), s.seed, loader=loader)
        bus = EventBus()
        orch = Orchestrator(store, bus, build_llm(s), db, s, comms_llm=build_comms_llm(s))
        if db.load_into(store, orch):
            log.info("resumed the current run from %s", db.backend)
        if s.demo_accounts:
            db.ensure_users(demo_accounts(sorted(store.cities)), hash_password(s.demo_password))
        db.start(store, orch, bus)
        orch.start()
        app.state.store, app.state.bus, app.state.orch, app.state.db = store, bus, orch, db
        app.state.background = []
        app.state.scenario_tasks = set()
        app.state.weather = None
        if s.enable_live_weather:
            app.state.weather = WeatherPoller(store, orch.submit, s.weather_poll_interval_s)
            app.state.background.append(asyncio.create_task(app.state.weather.run()))
        yield
        for t in [*app.state.background, *app.state.scenario_tasks]:
            t.cancel()
        await orch.stop()
        await db.stop()
        db.close()

    app = FastAPI(title="AI Disruption Recovery & Asset Response Orchestrator", version="0.1.0", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

    def orch(request: Request) -> Orchestrator:
        return request.app.state.orch

    # ---------------------------------------------------------------- authentication
    signer = SessionSigner(s.session_secret, s.session_hours)
    if s.auth_required and signer.generated:
        log.warning("SESSION_SECRET not set: sessions are signed with a random key and end when the server restarts")
    dev = Principal(kind="controller", name="Developer", staff_id="STF-CONTROLLER", role="controller", station="LON")

    def principal(request: Request) -> Principal:
        if not s.auth_required:
            return dev
        p = signer.read(request.cookies.get(COOKIE))
        if p is None:
            raise HTTPException(401, "Please sign in")
        return p

    def require(*kinds: str) -> Callable:
        def dep(p: Principal = Depends(principal)) -> Principal:
            if p.kind not in kinds:
                raise HTTPException(403, "Your account does not have access to this")
            return p
        return dep

    controller_only = Depends(require("controller"))
    field_or_controller = require("controller", "technician")

    def own_queue(p: Principal) -> tuple[str, str]:
        """Staff see only their own role@station; technicians the maintenance-control queue at their base."""
        if p.kind == "technician":
            return "maintenance_control", p.station or ""
        return p.role or "", p.station or ""

    def may_see_traveller(p: Principal, passenger_id: str) -> None:
        if p.kind == "controller" or (p.kind == "traveller" and p.passenger_id == passenger_id):
            return
        raise HTTPException(403, "You can only see your own trip")

    def set_session(response: Response, p: Principal) -> None:
        response.set_cookie(COOKIE, signer.issue(p), max_age=s.session_hours * 3600, httponly=True,
                            samesite="lax", secure=s.cookie_secure, path="/")

    @app.post("/auth/login")
    def login(body: LoginBody, request: Request, response: Response):
        db = request.app.state.db
        u = db.find_login(body.email)
        if not u or not u["is_active"] or not verify_password(body.password, u["password_hash"]):
            raise HTTPException(401, "Incorrect email or password")
        # Travellers have no staff role: they may sign in with email + password when linked to a traveller record.
        if u.get("kind") == "traveller":
            if not u.get("passenger_id") or u["passenger_id"] not in request.app.state.store.passengers:
                raise HTTPException(403, "No trip is linked to this account. Sign in with your booking reference.")
        elif not u["role"]:
            raise HTTPException(403, "This account has no role yet. Ask an administrator.")
        p = Principal(kind=u.get("kind") or kind_for_role(u["role"]), name=u["name"], user_id=u["user_id"],
                      staff_id=u["staff_id"], email=u["email"], role=u["role"], station=u["station"],
                      passenger_id=u.get("passenger_id"))
        db.touch_login(u["user_id"])
        set_session(response, p)
        return {"user": p.public()}

    @app.post("/auth/traveller-login")
    async def traveller_login(body: TravellerLoginBody, request: Request, response: Response):
        st = request.app.state.store
        b = st.bookings.get(body.booking_ref.strip().upper())
        pax = st.passengers.get(b.passenger_id) if b else None
        if pax is None or pax.name.split()[-1].casefold() != body.surname.strip().casefold():
            raise HTTPException(401, "We couldn't find a booking with that reference and surname")
        p = Principal(kind="traveller", name=pax.name, passenger_id=pax.id)
        set_session(response, p)
        return {"user": p.public()}

    @app.post("/auth/logout")
    async def logout(response: Response):
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.get("/auth/me")
    async def me(request: Request):
        # 200 with user=null when signed out (a 401 here would only add console noise on the login page).
        p = dev if not s.auth_required else signer.read(request.cookies.get(COOKIE))
        return {"user": p.public() if p else None, "auth_required": s.auth_required}

    @app.get("/auth/demo-accounts")
    def demo(request: Request):   # sync: db.demo_accounts() is a blocking query, so run it in the threadpool
        if not s.demo_accounts:
            raise HTTPException(404, "demo accounts are disabled")
        st = request.app.state.store
        shown = {("ground_transport", "MAN"), ("customer_service", "LON"), ("crew_scheduling", None),
                 ("hub_control", "LON")}
        db = request.app.state.db
        staff = db.demo_accounts() if hasattr(db, "demo_accounts") else [
            {k: a[k] for k in ("email", "name", "role", "station")} for a in demo_accounts(sorted(st.cities))
            if a["role"] in ("controller", "technician") or (a["role"], a["station"]) in shown]
        corridor = "BHM-CRE" if st.refs is not None else "SEG-WC1"
        # Sample travellers on the London-Manchester rail corridor (hit by the main demo scenario).
        trav: list[dict] = []
        for b in st.bookings.values():
            if any(corridor in st.services[x].segments for x in b.legs):
                p = st.passengers[b.passenger_id]
                if not any(t["language"] == p.language for t in trav):
                    trav.append({"booking_ref": b.id, "surname": p.name.split()[-1], "name": p.name,
                                 "language": p.language, "route": f"{b.origin} → {b.destination}"})
            if len(trav) >= 3:
                break
        return {"password": s.demo_password, "staff": staff, "travellers": trav}

    def get_incident(request: Request, incident_id: str):
        inc = orch(request).incidents.get(incident_id)
        if inc is None:
            raise HTTPException(404, f"incident {incident_id} not found")
        return inc

    # ---------------------------------------------------------------- health / ops data
    @app.get("/health")
    async def health(request: Request):
        o = orch(request)
        w = request.app.state.weather
        return {
            "status": "ok", "llm": o.llm.status(),
            "llm_comms": o.comms_llm.status() if o.comms_llm is not o.llm else None,
            "queue_depth": o.queue.qsize(), "events_processed": o.processed,
            "processing_errors": o.errors, "subscribers": request.app.state.bus.subscriber_count,
            "sim_clock": o.sim_now.isoformat() if o.sim_now else None,
            "live_weather": None if w is None else {"last_poll": w.last_poll, "last_error": w.last_error},
            "ops": request.app.state.store.stats(),
            "persistence": request.app.state.db.status(),
        }

    @app.get("/ops/services", dependencies=[controller_only])
    async def services(request: Request, location: Optional[str] = None, mode: Optional[str] = None,
                       status: Optional[str] = None):
        out = []
        for sv in sorted(request.app.state.store.services.values(), key=lambda x: x.sched_dep):
            if location and location not in (sv.origin, sv.destination):
                continue
            if mode and sv.mode.value != mode:
                continue
            if status and sv.status != status:
                continue
            out.append({**sv.model_dump(mode="json"), "delay_min": sv.delay_min, "seats_free": sv.seats_free})
        return out

    @app.get("/ops/services/{service_id}", dependencies=[controller_only])
    async def service(request: Request, service_id: str):
        st = request.app.state.store
        sv = st.services.get(service_id)
        if sv is None:
            raise HTTPException(404, "service not found")
        return {**sv.model_dump(mode="json"), "delay_min": sv.delay_min, "seats_free": sv.seats_free,
                "crew_pairing": st.pairing_by_service.get(service_id),
                "bookings": len(st.bookings_by_service.get(service_id, []))}

    @app.get("/ops/assets", dependencies=[controller_only])
    async def assets(request: Request):
        return [a.model_dump(mode="json") for a in request.app.state.store.assets.values()]

    @app.get("/ops/work-orders", dependencies=[Depends(field_or_controller)])
    async def work_orders(request: Request):
        return [w.model_dump(mode="json") for w in request.app.state.store.work_orders.values()]

    # ---------------------------------------------------------------- feeds & scenarios
    @app.post("/feeds/events", status_code=202, dependencies=[controller_only])
    async def ingest(request: Request, ev: FeedEvent):
        await orch(request).submit(ev)
        return {"accepted": ev.id}

    @app.get("/scenarios", dependencies=[controller_only])
    async def scenarios(request: Request):
        return [{"name": k, "description": v[0]} for k, v in scenarios_for(request.app.state.store).items()]

    @app.post("/scenarios/{name}/run", status_code=202, dependencies=[controller_only])
    async def run(request: Request, name: str, speed: float = Query(1.0, gt=0, le=100), wait: bool = False):
        if name not in scenarios_for(request.app.state.store):
            raise HTTPException(404, f"unknown scenario {name}")
        o = orch(request)
        task = asyncio.create_task(run_scenario(name, request.app.state.store, o.submit, speed))
        request.app.state.scenario_tasks.add(task)
        task.add_done_callback(request.app.state.scenario_tasks.discard)
        if wait:
            await task
            await o.drain()
        return {"scenario": name, "started": True, "completed": wait}

    @app.post("/simulation/reset", dependencies=[controller_only])
    async def reset_simulation(request: Request):
        """Stop running scenarios and start a fresh ops day (same schedule and travellers)."""
        for t in list(request.app.state.scenario_tasks):
            t.cancel()
        await asyncio.gather(*list(request.app.state.scenario_tasks), return_exceptions=True)
        result = await orch(request).reset()
        return {"reset": True, **result}

    # ---------------------------------------------------------------- incidents
    def _summary(inc) -> dict:
        p = inc.current_plan
        return {
            "id": inc.id, "title": inc.title, "state": inc.state.value, "severity": inc.severity.value,
            "location": inc.location, "asset_id": inc.asset_id, "created_at": inc.created_at,
            "updated_at": inc.updated_at, "escalated": inc.escalated, "replan_pending": inc.replan_pending,
            "plan_versions": len(inc.plans), "approved_option_id": inc.approved_option_id,
            "impact": p.impact.summary if p else None,
            "recommended_option_id": p.recommended_option_id if p else None,
        }

    @app.get("/incidents", dependencies=[controller_only])
    async def incidents(request: Request, state: Optional[IncidentState] = None):
        incs = sorted(orch(request).incidents.values(), key=lambda i: i.created_at, reverse=True)
        return [_summary(i) for i in incs if state is None or i.state == state]

    @app.get("/incidents/{incident_id}", dependencies=[controller_only])
    async def incident(request: Request, incident_id: str):
        inc = get_incident(request, incident_id)
        body = inc.model_dump(mode="json")
        # Passenger lists can be thousands long: served paginated via /passengers.
        for p in body["plans"]:
            p["impact"]["passengers"] = f"{len(p['impact']['passengers'])} passengers - see /incidents/{inc.id}/passengers"
            for o in p["options"]:
                for a in o["actions"]:
                    a["passenger_count"] = len(a.pop("passenger_ids"))
                    a["booking_count"] = len(a.pop("booking_ids"))
        return body

    @app.get("/incidents/{incident_id}/passengers", dependencies=[controller_only])
    async def incident_passengers(request: Request, incident_id: str, reason: Optional[str] = None,
                                  priority_only: bool = False, version: Optional[int] = None,
                                  limit: int = Query(100, le=1000), offset: int = 0):
        inc = get_incident(request, incident_id)
        if not inc.plans:
            return {"total": 0, "items": []}
        plan = inc.plans[(version or len(inc.plans)) - 1]
        items = [p for p in plan.impact.passengers
                 if (reason is None or p.reason == reason) and (not priority_only or p.priority_reasons)]
        return {"total": len(items), "items": [p.model_dump(mode="json") for p in items[offset:offset + limit]]}

    @app.post("/incidents/{incident_id}/decision")
    async def decision(request: Request, incident_id: str, d: Decision, p: Principal = Depends(require("controller"))):
        d.controller = p.name                 # who decided comes from the session, not the request body
        before = orch(request).incidents.get(incident_id)
        version = None
        if before is not None:
            version = (before.approved_plan_version if d.type.value == "resolve"
                       else before.current_plan.version if before.current_plan else None)
        try:
            inc = await orch(request).decide(incident_id, d)
        except KeyError:
            raise HTTPException(404, "incident not found")
        except DecisionError as e:
            raise HTTPException(409, str(e))
        request.app.state.db.record_decision(incident_id, version, d, p)
        return _summary(inc)

    @app.get("/incidents/{incident_id}/audit", dependencies=[controller_only])
    async def audit(request: Request, incident_id: str):
        get_incident(request, incident_id)
        return request.app.state.db.audit_for(incident_id)

    @app.get("/incidents/{incident_id}/tasks", dependencies=[controller_only])
    async def tasks(request: Request, incident_id: str):
        get_incident(request, incident_id)
        ts = [t for t in request.app.state.store.tasks.values() if t.incident_id == incident_id]
        return [t.model_dump(mode="json") for t in sorted(ts, key=lambda t: (t.plan_version, t.order, t.created_at))]

    @app.get("/incidents/{incident_id}/notifications", dependencies=[controller_only])
    async def notifications(request: Request, incident_id: str, recipient_type: Optional[str] = None,
                            limit: int = Query(100, le=1000), offset: int = 0):
        get_incident(request, incident_id)
        ns = [n for n in request.app.state.store.notifications.values()
              if n.incident_id == incident_id and (recipient_type is None or n.recipient_type == recipient_type)]
        return {"total": len(ns), "items": [n.model_dump(mode="json") for n in ns[offset:offset + limit]]}

    @app.get("/incidents/{incident_id}/notifications/stats", dependencies=[controller_only])
    async def notification_stats(request: Request, incident_id: str):
        get_incident(request, incident_id)
        by_lang: dict[str, int] = {}
        by_subject: dict[str, int] = {}
        by_channel: dict[str, int] = {}
        staff = passengers = offers = llm = 0
        for n in request.app.state.store.notifications.values():
            if n.incident_id != incident_id:
                continue
            if n.recipient_type == "staff":
                staff += 1
                continue
            passengers += 1
            offers += 1 if n.offer_ids else 0
            llm += 1 if n.source == "llm" else 0
            by_lang[n.language] = by_lang.get(n.language, 0) + 1
            by_subject[n.subject] = by_subject.get(n.subject, 0) + 1
            by_channel[n.channel] = by_channel.get(n.channel, 0) + 1
        return {"passengers": passengers, "staff": staff, "with_offers": offers, "llm_written": llm,
                "by_language": by_lang, "by_subject": by_subject, "by_channel": by_channel}

    # ---------------------------------------------------------------- staff directory & task queues
    @app.get("/staff/roles", dependencies=[Depends(require("controller", "staff", "technician"))])
    async def staff_roles(request: Request):
        st = request.app.state.store
        counts: dict[str, int] = {}
        for t in st.tasks.values():
            if t.status in ("sent", "acknowledged", "escalated", "blocked"):
                key = f"{t.role}@{t.station or ''}"
                counts[key] = counts.get(key, 0) + 1
        return {"roles": [{"id": k, "label": v} for k, v in STAFF_ROLES.items()],
                "stations": [{"code": c.code, "name": c.name} for c in st.cities.values()],
                "open_task_counts": counts}

    @app.get("/tasks")
    async def task_queue(request: Request, role: Optional[str] = None, station: Optional[str] = None,
                         status: Optional[str] = None,
                         p: Principal = Depends(require("controller", "staff", "technician"))):
        if p.kind != "controller":
            role, station = own_queue(p)
        st = request.app.state.store
        incs = orch(request).incidents
        out = []
        for t in st.tasks.values():
            if role and t.role != role:
                continue
            if station and (t.station or "") != station:
                continue
            if status and t.status != status:
                continue
            inc = incs.get(t.incident_id)
            out.append({**t.model_dump(mode="json"),
                        "incident_title": inc.title if inc else None,
                        "severity": inc.severity.value if inc else None,
                        "waiting_for": [{"id": d, "title": st.tasks[d].title, "status": st.tasks[d].status}
                                        for d in t.depends_on if d in st.tasks]})
        order = {"escalated": 0, "sent": 1, "blocked": 2, "acknowledged": 3, "done": 4}
        return sorted(out, key=lambda t: (order.get(t["status"], 9), t["order"], t["created_at"]))

    # ---------------------------------------------------------------- technician actions
    def _work_order(request: Request, wo_id: str):
        wo = request.app.state.store.work_orders.get(wo_id)
        if wo is None:
            raise HTTPException(404, "work order not found")
        return wo

    @app.post("/work-orders/{wo_id}/start", dependencies=[Depends(field_or_controller)])
    async def wo_start(request: Request, wo_id: str):
        wo = _work_order(request, wo_id)
        if wo.status == "closed":
            raise HTTPException(409, "work order is closed")
        wo.status = "in_progress"
        request.app.state.bus.publish("work_order.updated", wo.model_dump(mode="json"))
        return wo.model_dump(mode="json")

    @app.post("/work-orders/{wo_id}/repair-update", status_code=202, dependencies=[Depends(field_or_controller)])
    async def wo_update(request: Request, wo_id: str, body: RepairUpdate):
        wo = _work_order(request, wo_id)
        if wo.status == "closed":
            raise HTTPException(409, "work order is closed")
        o = orch(request)
        now = o.now() + timedelta(minutes=5)
        ev = FeedEvent(kind=FeedKind.ASSET_HEALTH, source="field-team", asset_id=wo.asset_id,
                       asset_status="under_repair", fault_code=wo.fault_code,
                       repair_eta=now + timedelta(minutes=body.eta_minutes), received_at=now, note=body.note)
        await o.submit(ev)
        return {"accepted": ev.id, "repair_eta": ev.repair_eta}

    @app.post("/work-orders/{wo_id}/restore", status_code=202, dependencies=[Depends(field_or_controller)])
    async def wo_restore(request: Request, wo_id: str):
        wo = _work_order(request, wo_id)
        o = orch(request)
        ev = FeedEvent(kind=FeedKind.ASSET_HEALTH, source="field-team", asset_id=wo.asset_id, health=1.0,
                       asset_status="ok", received_at=o.now() + timedelta(minutes=5),
                       note="Repaired and tested by technician")
        await o.submit(ev)
        return {"accepted": ev.id}

    # ---------------------------------------------------------------- traveller directory (demo sign-in)
    @app.get("/travellers", dependencies=[controller_only])
    async def traveller_directory(request: Request, q: Optional[str] = None, limit: int = Query(30, le=200)):
        st = request.app.state.store
        notified: dict[str, int] = {}
        for n in st.notifications.values():
            if n.recipient_type == "passenger":
                notified[n.recipient_id] = notified.get(n.recipient_id, 0) + 1
        out = []
        pool = st.passengers.values()
        if q:
            ql = q.lower()
            pool = [p for p in pool if ql in p.id.lower() or ql in p.name.lower()]
        else:
            # Prefer travellers who actually have messages, priority ones first.
            pool = sorted((st.passengers[pid] for pid in notified),
                          key=lambda p: (not p.is_priority, p.language == "en", p.id))
        for p in pool:
            out.append({"id": p.id, "name": p.name, "language": p.language, "channel": p.channel,
                        "priority": p.priority_reasons, "messages": notified.get(p.id, 0)})
            if len(out) >= limit:
                break
        return out

    # ---------------------------------------------------------------- staff tasks
    def _own_task(request: Request, task_id: str, p: Principal) -> None:
        t = request.app.state.store.tasks.get(task_id)
        if t is None:
            raise HTTPException(404, "task not found")
        if p.kind != "controller" and (t.role, t.station or "") != own_queue(p):
            raise HTTPException(403, "This task belongs to another team")

    @app.post("/tasks/{task_id}/ack")
    async def ack(request: Request, task_id: str, p: Principal = Depends(require("controller", "staff", "technician"))):
        _own_task(request, task_id, p)
        try:
            return await orch(request).ack_task(task_id)
        except KeyError:
            raise HTTPException(404, "task not found")
        except DecisionError as e:
            raise HTTPException(409, str(e))

    @app.post("/tasks/{task_id}/done")
    async def done(request: Request, task_id: str, p: Principal = Depends(require("controller", "staff", "technician"))):
        _own_task(request, task_id, p)
        try:
            return await orch(request).ack_task(task_id, done=True)
        except KeyError:
            raise HTTPException(404, "task not found")
        except DecisionError as e:
            raise HTTPException(409, str(e))

    # ---------------------------------------------------------------- travellers (self-service)
    @app.get("/travellers/{passenger_id}")
    async def traveller(request: Request, passenger_id: str, p: Principal = Depends(principal)):
        may_see_traveller(p, passenger_id)
        st = request.app.state.store
        p = st.passengers.get(passenger_id)
        if p is None:
            raise HTTPException(404, "passenger not found")
        bookings = [b for b in st.bookings.values() if b.passenger_id == passenger_id]
        return {"passenger": p.model_dump(mode="json"),
                "bookings": [{**b.model_dump(mode="json"),
                              "legs_detail": [st.services[s].model_dump(mode="json") for s in b.legs]}
                             for b in bookings]}

    @app.get("/travellers/{passenger_id}/notifications")
    async def traveller_notifications(request: Request, passenger_id: str, p: Principal = Depends(principal)):
        may_see_traveller(p, passenger_id)
        ns = [n for n in request.app.state.store.notifications.values()
              if n.recipient_type == "passenger" and n.recipient_id == passenger_id]
        return [n.model_dump(mode="json") for n in sorted(ns, key=lambda n: n.created_at, reverse=True)]

    @app.get("/travellers/{passenger_id}/offers")
    async def traveller_offers(request: Request, passenger_id: str, p: Principal = Depends(principal)):
        may_see_traveller(p, passenger_id)
        st = request.app.state.store
        out = []
        for o in st.offers.values():
            if o.passenger_id != passenger_id:
                continue
            # A leg cancelled since the offer was made (e.g. by a re-plan) means the option is gone.
            seats = min((0 if st.services[s].status == "cancelled" else st.services[s].seats_free for s in o.legs), default=0)
            out.append({**o.model_dump(mode="json"), "seats_available": seats})
        return out

    @app.post("/offers/{offer_id}/accept")
    async def accept(request: Request, offer_id: str, p: Principal = Depends(principal)):
        offer = request.app.state.store.offers.get(offer_id)
        if offer is None:
            raise HTTPException(404, "offer not found")
        may_see_traveller(p, offer.passenger_id)
        try:
            o = await orch(request).accept_offer(offer_id)
        except KeyError:
            raise HTTPException(404, "offer not found")
        except ValueError as e:
            raise HTTPException(409, str(e))
        return o.model_dump(mode="json")

    # ---------------------------------------------------------------- real-time
    @app.get("/events/recent", dependencies=[controller_only])
    async def recent(request: Request, limit: int = Query(100, le=1000)):
        return request.app.state.bus.recent(limit)

    def visible(p: Principal) -> Callable[[dict], bool]:
        """What each kind of user may receive on the live stream."""
        if p.kind == "controller":
            return lambda m: True
        if p.kind == "traveller":
            pid = p.passenger_id
            return lambda m: (m["type"] in ("notifications.sent", "plan.executed", "incident.state", "system.reset")
                              or (m["type"] == "offer.accepted" and (m["data"] or {}).get("passenger_id") == pid))
        role, station = own_queue(p)

        def staff_ok(m: dict) -> bool:
            if m["type"].startswith("task."):
                d = m["data"] or {}
                return (d.get("role"), d.get("station") or "") == (role, station)
            return m["type"] != "offer.accepted"
        return staff_ok

    @app.get("/events/stream")
    async def stream(request: Request, p: Principal = Depends(principal)):
        allow = visible(p)
        bus: EventBus = request.app.state.bus
        # Reconnecting clients send Last-Event-ID and get what they missed; new clients start live.
        header = request.headers.get("last-event-id")
        q = bus.subscribe(int(header) if header and header.isdigit() else None)

        async def gen():
            try:
                yield "retry: 2000\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        msg = await asyncio.wait_for(q.get(), timeout=15)
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    if not allow(msg):
                        continue
                    yield f"id: {msg['seq']}\nevent: {msg['type']}\ndata: {json.dumps(msg, default=str)}\n\n"
            finally:
                bus.unsubscribe(q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        p = dev if not s.auth_required else signer.read(websocket.cookies.get(COOKIE))
        if p is None or p.kind != "controller":
            await websocket.close(code=4401)
            return
        await websocket.accept()
        bus: EventBus = websocket.app.state.bus
        last = websocket.query_params.get("last_seq")
        q = bus.subscribe(int(last) if last and last.isdigit() else None)
        try:
            while True:
                msg = await q.get()
                await websocket.send_text(json.dumps(msg, default=str))
        except WebSocketDisconnect:
            pass
        finally:
            bus.unsubscribe(q)

    return app


app = create_app()
