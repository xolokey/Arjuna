"""FastAPI application: REST + Server-Sent Events + WebSocket."""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .bus import EventBus
from .config import Settings, get_settings
from .domain import Decision, FeedEvent, FeedKind, IncidentState
from .feeds.scenarios import SCENARIOS, run_scenario
from .feeds.weather import WeatherPoller
from .llm.client import build_comms_llm, build_llm
from .orchestrator import DecisionError, Orchestrator
from .persistence import Persistence
from .store import OpsStore

class RepairUpdate(BaseModel):
    eta_minutes: int = Field(gt=0, le=24 * 60, description="Minutes from now (simulation clock)")
    note: Optional[str] = None


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    s = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store = OpsStore(s.resolved_ops_date(), s.seed)
        bus = EventBus()
        db = Persistence(s.db_path)
        orch = Orchestrator(store, bus, build_llm(s), db, s, comms_llm=build_comms_llm(s))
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
        db.close()

    app = FastAPI(title="AI Disruption Recovery & Asset Response Orchestrator", version="0.1.0", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

    def orch(request: Request) -> Orchestrator:
        return request.app.state.orch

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
        }

    @app.get("/ops/services")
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

    @app.get("/ops/services/{service_id}")
    async def service(request: Request, service_id: str):
        st = request.app.state.store
        sv = st.services.get(service_id)
        if sv is None:
            raise HTTPException(404, "service not found")
        return {**sv.model_dump(mode="json"), "delay_min": sv.delay_min, "seats_free": sv.seats_free,
                "crew_pairing": st.pairing_by_service.get(service_id),
                "bookings": len(st.bookings_by_service.get(service_id, []))}

    @app.get("/ops/assets")
    async def assets(request: Request):
        return [a.model_dump(mode="json") for a in request.app.state.store.assets.values()]

    @app.get("/ops/work-orders")
    async def work_orders(request: Request):
        return [w.model_dump(mode="json") for w in request.app.state.store.work_orders.values()]

    # ---------------------------------------------------------------- feeds & scenarios
    @app.post("/feeds/events", status_code=202)
    async def ingest(request: Request, ev: FeedEvent):
        await orch(request).submit(ev)
        return {"accepted": ev.id}

    @app.get("/scenarios")
    async def scenarios():
        return [{"name": k, "description": v[0]} for k, v in SCENARIOS.items()]

    @app.post("/scenarios/{name}/run", status_code=202)
    async def run(request: Request, name: str, speed: float = Query(1.0, gt=0, le=100), wait: bool = False):
        if name not in SCENARIOS:
            raise HTTPException(404, f"unknown scenario {name}")
        o = orch(request)
        task = asyncio.create_task(run_scenario(name, request.app.state.store, o.submit, speed))
        request.app.state.scenario_tasks.add(task)
        task.add_done_callback(request.app.state.scenario_tasks.discard)
        if wait:
            await task
            await o.drain()
        return {"scenario": name, "started": True, "completed": wait}

    @app.post("/simulation/reset")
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

    @app.get("/incidents")
    async def incidents(request: Request, state: Optional[IncidentState] = None):
        incs = sorted(orch(request).incidents.values(), key=lambda i: i.created_at, reverse=True)
        return [_summary(i) for i in incs if state is None or i.state == state]

    @app.get("/incidents/{incident_id}")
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

    @app.get("/incidents/{incident_id}/passengers")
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
    async def decision(request: Request, incident_id: str, d: Decision):
        try:
            inc = await orch(request).decide(incident_id, d)
        except KeyError:
            raise HTTPException(404, "incident not found")
        except DecisionError as e:
            raise HTTPException(409, str(e))
        return _summary(inc)

    @app.get("/incidents/{incident_id}/audit")
    async def audit(request: Request, incident_id: str):
        get_incident(request, incident_id)
        return request.app.state.db.audit_for(incident_id)

    @app.get("/incidents/{incident_id}/tasks")
    async def tasks(request: Request, incident_id: str):
        get_incident(request, incident_id)
        ts = [t for t in request.app.state.store.tasks.values() if t.incident_id == incident_id]
        return [t.model_dump(mode="json") for t in sorted(ts, key=lambda t: (t.plan_version, t.order, t.created_at))]

    @app.get("/incidents/{incident_id}/notifications")
    async def notifications(request: Request, incident_id: str, recipient_type: Optional[str] = None,
                            limit: int = Query(100, le=1000), offset: int = 0):
        get_incident(request, incident_id)
        ns = [n for n in request.app.state.store.notifications.values()
              if n.incident_id == incident_id and (recipient_type is None or n.recipient_type == recipient_type)]
        return {"total": len(ns), "items": [n.model_dump(mode="json") for n in ns[offset:offset + limit]]}

    @app.get("/incidents/{incident_id}/notifications/stats")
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
    STAFF_ROLES = {
        "maintenance_control": "Maintenance control", "crew_scheduling": "Crew scheduling",
        "hub_control": "Hub control", "ops_control": "Ops control", "ground_transport": "Coach coordinator",
        "partner_desk": "Partner desk", "rail_liaison": "Rail liaison", "customer_service": "Customer service",
    }

    @app.get("/staff/roles")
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
                         status: Optional[str] = None):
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

    @app.post("/work-orders/{wo_id}/start")
    async def wo_start(request: Request, wo_id: str):
        wo = _work_order(request, wo_id)
        if wo.status == "closed":
            raise HTTPException(409, "work order is closed")
        wo.status = "in_progress"
        request.app.state.bus.publish("work_order.updated", wo.model_dump(mode="json"))
        return wo.model_dump(mode="json")

    @app.post("/work-orders/{wo_id}/repair-update", status_code=202)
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

    @app.post("/work-orders/{wo_id}/restore", status_code=202)
    async def wo_restore(request: Request, wo_id: str):
        wo = _work_order(request, wo_id)
        o = orch(request)
        ev = FeedEvent(kind=FeedKind.ASSET_HEALTH, source="field-team", asset_id=wo.asset_id, health=1.0,
                       asset_status="ok", received_at=o.now() + timedelta(minutes=5),
                       note="Repaired and tested by technician")
        await o.submit(ev)
        return {"accepted": ev.id}

    # ---------------------------------------------------------------- traveller directory (demo sign-in)
    @app.get("/travellers")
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
    @app.post("/tasks/{task_id}/ack")
    async def ack(request: Request, task_id: str):
        try:
            return await orch(request).ack_task(task_id)
        except KeyError:
            raise HTTPException(404, "task not found")
        except DecisionError as e:
            raise HTTPException(409, str(e))

    @app.post("/tasks/{task_id}/done")
    async def done(request: Request, task_id: str):
        try:
            return await orch(request).ack_task(task_id, done=True)
        except KeyError:
            raise HTTPException(404, "task not found")
        except DecisionError as e:
            raise HTTPException(409, str(e))

    # ---------------------------------------------------------------- travellers (self-service)
    @app.get("/travellers/{passenger_id}")
    async def traveller(request: Request, passenger_id: str):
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
    async def traveller_notifications(request: Request, passenger_id: str):
        ns = [n for n in request.app.state.store.notifications.values()
              if n.recipient_type == "passenger" and n.recipient_id == passenger_id]
        return [n.model_dump(mode="json") for n in sorted(ns, key=lambda n: n.created_at, reverse=True)]

    @app.get("/travellers/{passenger_id}/offers")
    async def traveller_offers(request: Request, passenger_id: str):
        st = request.app.state.store
        out = []
        for o in st.offers.values():
            if o.passenger_id != passenger_id:
                continue
            seats = min((st.services[s].seats_free for s in o.legs), default=0)
            out.append({**o.model_dump(mode="json"), "seats_available": seats})
        return out

    @app.post("/offers/{offer_id}/accept")
    async def accept(request: Request, offer_id: str):
        try:
            o = await orch(request).accept_offer(offer_id)
        except KeyError:
            raise HTTPException(404, "offer not found")
        except ValueError as e:
            raise HTTPException(409, str(e))
        return o.model_dump(mode="json")

    # ---------------------------------------------------------------- real-time
    @app.get("/events/recent")
    async def recent(request: Request, limit: int = Query(100, le=1000)):
        return request.app.state.bus.recent(limit)

    @app.get("/events/stream")
    async def stream(request: Request):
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
                    yield f"id: {msg['seq']}\nevent: {msg['type']}\ndata: {json.dumps(msg, default=str)}\n\n"
            finally:
                bus.unsubscribe(q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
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
