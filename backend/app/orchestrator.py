"""Incident orchestrator: the deterministic state machine that runs the agents.

  feed event ─► detect ─► WATCH ──(corroboration)──► VERIFIED ─► triage ─► impact
      ─► recovery options ─► plan review ─► AWAITING_APPROVAL ─(controller)─►
      EXECUTING ─► MONITORING ─► RESOLVED
                     ▲                    │
                     └──── re-plan ◄──────┘  (new information on an open incident)

All state changes happen under a single asyncio lock (one writer), are
written to the audit log and broadcast on the event bus.
"""
from __future__ import annotations

import asyncio
import logging
from collections import deque
from datetime import datetime, timedelta
from typing import Optional

from .agents import comms
from .agents.reasoning import narrate_impact, review_plans, review_triage, verify_detection
from .bus import EventBus
from .config import Settings
from .domain import (
    AuditEntry, Decision, DecisionType, DisruptionAssessment, FeedEvent, FeedKind, Incident,
    IncidentState, PlanVersion, utcnow,
)
from .engines import detection
from .engines.impact import Effect, analyze
from .engines.recovery import RecoveryContext, generate_options, rank, score_confidence
from .engines.triage import build_work_order
from .execution import Executor
from .llm.client import LLMClient
from .persistence import Persistence
from .store import OpsStore

log = logging.getLogger("orchestrator")

OPEN_STATES = {IncidentState.WATCH, IncidentState.VERIFIED, IncidentState.ANALYZED,
               IncidentState.AWAITING_APPROVAL, IncidentState.EXECUTING, IncidentState.MONITORING}


class DecisionError(Exception):
    pass


class Orchestrator:
    def __init__(self, store: OpsStore, bus: EventBus, llm: LLMClient, db: Persistence, settings: Settings):
        self.store, self.bus, self.llm, self.db, self.s = store, bus, llm, db, settings
        self.lock = asyncio.Lock()
        self.queue: asyncio.Queue[FeedEvent] = asyncio.Queue()
        self.incidents: dict[str, Incident] = {}
        self.events: deque[FeedEvent] = deque(maxlen=1000)
        self.effects: dict[tuple[str, int], dict[str, Effect]] = {}
        self.watch_events: dict[str, FeedEvent] = {}        # incident id -> triggering event
        self.watch_conf: dict[str, float] = {}
        self.sim_now: Optional[datetime] = None             # simulation clock = latest feed timestamp
        self.executor = Executor(store, bus.publish)
        self._tasks: list[asyncio.Task] = []
        self.processed = 0
        self.errors = 0

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._tasks = [asyncio.create_task(self._worker(), name="orchestrator-worker"),
                       asyncio.create_task(self._monitor(), name="orchestrator-monitor")]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def submit(self, ev: FeedEvent) -> None:
        await self.queue.put(ev)

    async def drain(self) -> None:
        """Wait until all queued events are processed (used by tests / scenario runner)."""
        await self.queue.join()

    async def _worker(self) -> None:
        while True:
            ev = await self.queue.get()
            try:
                async with self.lock:
                    await self._process(ev)
                self.processed += 1
            except Exception:  # never let one bad event kill the pipeline
                self.errors += 1
                log.exception("failed to process event %s", ev.id)
                self.bus.publish("error", {"event_id": ev.id, "message": "event processing failed; see server log"})
            finally:
                self.queue.task_done()

    async def _monitor(self) -> None:
        while True:
            await asyncio.sleep(2)
            try:
                async with self.lock:
                    self._check_timers()
            except Exception:
                log.exception("monitor tick failed")

    # ------------------------------------------------------------------ helpers
    def _audit(self, inc: Incident, actor: str, action: str, **details) -> None:
        self.db.audit(AuditEntry(incident_id=inc.id, actor=actor, action=action, details=details))

    def _set_state(self, inc: Incident, state: IncidentState, actor: str = "system", **details) -> None:
        prev = inc.state
        inc.state = state
        inc.updated_at = utcnow()
        self._audit(inc, actor, f"state:{prev.value}->{state.value}", **details)
        self.db.save_incident(inc)
        self.bus.publish("incident.state", {"id": inc.id, "from": prev.value, "to": state.value,
                                            "title": inc.title, "severity": inc.severity.value, **details})

    def _match_open(self, ev: FeedEvent, a: Optional[DisruptionAssessment]) -> Optional[Incident]:
        for inc in self.incidents.values():
            if inc.state not in OPEN_STATES:
                continue
            if ev.asset_id and inc.asset_id == ev.asset_id:
                return inc
            if ev.kind == FeedKind.WEATHER and inc.asset_id is None and inc.segment is None \
                    and inc.location == ev.location:
                return inc
        return None

    @staticmethod
    def _title(a: DisruptionAssessment) -> str:
        if a.disruption_type == "rail_segment_failure":
            return f"Rail {a.segment} blocked ({a.asset_id})"
        if a.disruption_type == "runway_failure":
            return f"Runway capacity loss at {a.location} ({a.asset_id})"
        if a.disruption_type == "service_failure":
            return f"Service disruption {a.service_id}"
        return f"Airport capacity reduced at {a.location}"

    # ------------------------------------------------------------------ event processing
    def now(self) -> datetime:
        return self.sim_now or utcnow()

    def _services_in_open_incidents(self) -> set[str]:
        out: set[str] = set()
        for inc in self.incidents.values():
            if inc.state in OPEN_STATES and inc.current_plan:
                out.update(s.service_id for s in inc.current_plan.impact.services)
        return out

    async def _process(self, ev: FeedEvent) -> None:
        self.sim_now = max(self.sim_now, ev.received_at) if self.sim_now else ev.received_at
        self.events.append(ev)
        self.bus.publish("feed.event", ev.model_dump(mode="json"))
        recent = list(self.events)

        # Asset back in service.
        if ev.kind == FeedKind.ASSET_HEALTH and ev.asset_status == "ok" and ev.asset_id in self.store.assets:
            asset = self.store.assets[ev.asset_id]
            asset.status, asset.health = "ok", ev.health or 1.0
            for wo in self.store.work_orders.values():
                if wo.asset_id == asset.id and wo.status != "closed":
                    wo.status = "closed"
            inc = self._match_open(ev, None)
            if inc:
                inc.event_ids.append(ev.id)
                self._audit(inc, "feed", "asset_restored", asset_id=asset.id)
                self.bus.publish("incident.asset_restored", {"id": inc.id, "asset_id": asset.id})
                if inc.state == IncidentState.EXECUTING:
                    self._set_state(inc, IncidentState.MONITORING, reason="asset restored")
            return

        a = detection.assess(ev, recent, self.store)

        # Status reports corroborate incidents still on WATCH.
        if ev.kind == FeedKind.SERVICE_STATUS:
            for inc in list(self.incidents.values()):
                if inc.state == IncidentState.WATCH and inc.id in self.watch_events:
                    src = self.watch_events[inc.id]
                    re_a = detection.assess(src, recent, self.store, now=src.received_at)
                    if re_a and re_a.detection_confidence > self.watch_conf.get(inc.id, 0):
                        inc.event_ids.append(ev.id)
                        self._audit(inc, "agent:detection", "corroborated", by=ev.id,
                                    confidence=re_a.detection_confidence)
                        await self._on_assessment(inc, src, re_a)
                        return
            if a is None or ev.service_id in self._services_in_open_incidents():
                return   # already covered by an open incident

        if a is None:
            return
        if ev.kind == FeedKind.ASSET_HEALTH and ev.asset_id in self.store.assets and a.disruption_type != "minor":
            asset = self.store.assets[ev.asset_id]
            if asset.status != "under_repair":
                asset.status = "failed" if (ev.asset_status == "failed" or (ev.health or 1) < 0.3) else "degraded"
            if ev.health is not None:
                asset.health = ev.health

        existing = self._match_open(ev, a)
        if existing:
            await self._on_update(existing, ev, a)
            return

        inc = Incident(state=IncidentState.WATCH, title=self._title(a), severity=a.severity,
                       location=a.location, asset_id=a.asset_id, segment=a.segment, event_ids=[ev.id])
        self.incidents[inc.id] = inc
        self.watch_events[inc.id] = ev
        self._audit(inc, "agent:detection", "detected", event=ev.model_dump(mode="json"),
                    assessment=a.model_dump(mode="json"))
        self.db.save_incident(inc)
        self.bus.publish("incident.detected", {"id": inc.id, "title": inc.title, "severity": inc.severity.value,
                                               "confidence": a.detection_confidence})
        await self._on_assessment(inc, ev, a)

    async def _on_assessment(self, inc: Incident, ev: FeedEvent, a: DisruptionAssessment) -> None:
        """Decide WATCH / DISMISSED / VERIFIED, then run the pipeline."""
        summaries = [f"{e.received_at:%H:%M} {e.kind.value} {e.source} {e.location or ''} {e.asset_id or ''} "
                     f"{e.service_id or ''} {e.phenomenon or ''} {e.reported_status or ''} {e.reported_delay_min or ''}"
                     for e in self.events if e.received_at >= ev.received_at - timedelta(hours=2)]
        a = await verify_detection(self.llm, a, summaries)
        inc.severity = a.severity
        if not a.is_genuine:
            if a.asset_id and a.disruption_type == "minor":
                wo = build_work_order(self.store.assets[a.asset_id], ev.fault_code, ev.received_at, a.severity)
                self.store.work_orders[wo.id] = wo
                self.bus.publish("work_order.created", wo.model_dump(mode="json"))
            self._set_state(inc, IncidentState.DISMISSED, actor="agent:detection", reason=a.reasoning)
            return
        if a.detection_confidence < self.s.genuine_threshold:
            self._audit(inc, "agent:detection", "watch", confidence=a.detection_confidence,
                        threshold=self.s.genuine_threshold, reasoning=a.reasoning)
            self.bus.publish("incident.watch", {"id": inc.id, "confidence": a.detection_confidence,
                                                "reasoning": a.reasoning})
            self.watch_conf[inc.id] = a.detection_confidence
            return
        self._set_state(inc, IncidentState.VERIFIED, actor="agent:detection",
                        confidence=a.detection_confidence, reasoning=a.reasoning)
        await self._plan(inc, a, [ev.id], now=ev.received_at)

    async def _on_update(self, inc: Incident, ev: FeedEvent, a: DisruptionAssessment) -> None:
        inc.event_ids.append(ev.id)
        if inc.state == IncidentState.WATCH:
            await self._on_assessment(inc, ev, a)
            return
        prev = inc.current_plan.assessment if inc.current_plan else None
        changed = prev is None or (
            abs((a.window_end - prev.window_end).total_seconds()) >= 15 * 60
            or abs(a.capacity_factor - prev.capacity_factor) >= 0.1
            or a.disruption_type != prev.disruption_type)
        if not changed:
            self._audit(inc, "agent:detection", "corroborating_update", event_id=ev.id)
            self.bus.publish("incident.corroborated", {"id": inc.id, "event_id": ev.id})
            return
        # Keep the original start (impact is computed against the live, already-updated schedule).
        if prev:
            a.window_start = min(prev.window_start, a.window_start)
            a.detection_confidence = max(a.detection_confidence, prev.detection_confidence)
        self._audit(inc, "agent:detection", "replan_triggered", event_id=ev.id,
                    new_window_end=a.window_end.isoformat(),
                    old_window_end=prev.window_end.isoformat() if prev else None)
        self.bus.publish("incident.replan", {"id": inc.id, "event_id": ev.id})
        if inc.state in (IncidentState.EXECUTING, IncidentState.MONITORING):
            inc.replan_pending = True
        await self._plan(inc, a, [ev.id], now=ev.received_at)

    # ------------------------------------------------------------------ planning
    async def _plan(self, inc: Incident, a: DisruptionAssessment, trigger: list[str], now: datetime,
                    note: Optional[str] = None) -> None:
        wo = None
        if a.asset_id:
            asset = self.store.assets[a.asset_id]
            fault = next((e.fault_code for e in reversed(self.events) if e.asset_id == a.asset_id and e.fault_code), None)
            eta = next((e.repair_eta for e in reversed(self.events) if e.asset_id == a.asset_id and e.repair_eta), None)
            existing = next((w for w in self.store.work_orders.values()
                             if w.asset_id == a.asset_id and w.status != "closed"), None)
            start = existing.repair_window_start if existing else a.window_start
            wo = build_work_order(asset, fault, start, a.severity, eta)
            if existing:
                wo.id, wo.status = existing.id, existing.status
            telemetry = [f"{e.received_at:%H:%M} health={e.health} status={e.asset_status} {e.fault_code or ''}"
                         for e in self.events if e.asset_id == a.asset_id]
            wo = await review_triage(self.llm, wo, asset.fault_history, telemetry)
            self.store.work_orders[wo.id] = wo
            self.bus.publish("work_order.created" if not existing else "work_order.updated", wo.model_dump(mode="json"))
            self._audit(inc, "agent:triage", "work_order", work_order=wo.model_dump(mode="json"))
            a.window_end = wo.repair_window_end_p50

        impact, effects = analyze(a, self.store)
        await narrate_impact(self.llm, impact, a)
        self._audit(inc, "agent:impact", "impact_analyzed", summary=impact.summary, source=impact.narrative_source)
        if inc.state != IncidentState.ANALYZED and inc.state in (IncidentState.VERIFIED,):
            self._set_state(inc, IncidentState.ANALYZED, actor="agent:impact", summary=impact.summary)

        ctx = RecoveryContext(self.store, a, impact, effects, now, wo)
        options = generate_options(ctx)

        def rescore(opt, robustness: float) -> None:
            score_confidence(ctx, opt, robustness)

        rec_id, rationale = await review_plans(self.llm, options, impact, note, rescore)
        rank(options)   # confidences may have changed
        version = len(inc.plans) + 1
        plan = PlanVersion(version=version, trigger_event_ids=trigger, assessment=a, impact=impact, work_order=wo,
                           options=options, recommended_option_id=rec_id, recommendation_rationale=rationale,
                           controller_note=note)
        if inc.plans:
            plan.diff_from_previous = self._diff(inc.plans[-1], plan)
        inc.plans.append(plan)
        inc.severity = a.severity
        self.effects[(inc.id, version)] = effects
        self._audit(inc, "agent:planner", "plan_proposed", version=version, recommended=rec_id,
                    options=[{"id": o.id, "code": o.code, "utility": o.utility, "confidence": o.confidence.total,
                              "cost": o.metrics.total_cost} for o in options])
        self._set_state(inc, IncidentState.AWAITING_APPROVAL, actor="agent:planner", plan_version=version,
                        recommended_option=rec_id)
        self.bus.publish("plan.proposed", {"id": inc.id, "version": version, "recommended_option_id": rec_id,
                                           "options": [{"id": o.id, "code": o.code, "name": o.name,
                                                        "utility": o.utility, "confidence": o.confidence.total}
                                                       for o in options]})

    @staticmethod
    def _diff(old: PlanVersion, new: PlanVersion) -> dict:
        keys = ["services_affected", "services_cancelled", "pax_affected", "pax_needing_reaccommodation",
                "crew_duty_breaches", "max_delay_min"]
        old_rec = next(o for o in old.options if o.id == old.recommended_option_id)
        new_rec = next(o for o in new.options if o.id == new.recommended_option_id)
        return {
            "window_end": {"old": old.assessment.window_end.isoformat(), "new": new.assessment.window_end.isoformat()},
            "impact_delta": {k: new.impact.summary.get(k, 0) - old.impact.summary.get(k, 0) for k in keys},
            "recommended": {"old": f"{old_rec.code} {old_rec.name}", "new": f"{new_rec.code} {new_rec.name}",
                            "changed": old_rec.code != new_rec.code},
            "new_services": sorted({s.service_id for s in new.impact.services}
                                   - {s.service_id for s in old.impact.services}),
        }

    # ------------------------------------------------------------------ controller decisions
    async def decide(self, incident_id: str, d: Decision) -> Incident:
        async with self.lock:
            inc = self.incidents.get(incident_id)
            if inc is None:
                raise KeyError(incident_id)
            actor = f"controller:{d.controller}"
            plan = inc.current_plan

            if d.type == DecisionType.RESOLVE:
                if inc.state not in (IncidentState.EXECUTING, IncidentState.MONITORING):
                    raise DecisionError(f"cannot resolve from state {inc.state.value}")
                self._set_state(inc, IncidentState.RESOLVED, actor=actor, reason=d.reason)
                return inc

            if inc.state != IncidentState.AWAITING_APPROVAL or plan is None:
                raise DecisionError(f"incident is {inc.state.value}, not awaiting approval")

            if d.type == DecisionType.REJECT:
                if not d.reason:
                    raise DecisionError("a reason is required to reject")
                self._set_state(inc, IncidentState.REJECTED, actor=actor, reason=d.reason, plan_version=plan.version)
                return inc

            if d.type == DecisionType.REQUEST_REANALYSIS:
                self._audit(inc, actor, "reanalysis_requested", note=d.reason, plan_version=plan.version)
                self._set_state(inc, IncidentState.VERIFIED, actor=actor, reason="re-analysis requested")
                await self._plan(inc, plan.assessment.model_copy(), [], now=self.now(), note=d.reason)
                return inc

            option_id = d.option_id or plan.recommended_option_id
            option = next((o for o in plan.options if o.id == option_id), None)
            if option is None:
                raise DecisionError(f"unknown option {option_id}")
            if d.type == DecisionType.APPROVE and option.id != plan.recommended_option_id:
                raise DecisionError("approving a non-recommended option is an OVERRIDE (reason required)")
            if d.type == DecisionType.OVERRIDE:
                if not d.reason:
                    raise DecisionError("a reason is required to override")
                if option.id == plan.recommended_option_id:
                    raise DecisionError("override must select a non-recommended option")
            excluded = set(d.excluded_action_ids)
            unknown = excluded - {a.id for a in option.actions}
            if unknown:
                raise DecisionError(f"excluded actions not in option: {sorted(unknown)}")
            if option.metrics.constraint_violations:
                raise DecisionError("option violates hard constraints and cannot be executed")

            self._audit(inc, actor, d.type.value, plan_version=plan.version, option_id=option.id,
                        option=f"{option.code} {option.name}", excluded_actions=sorted(excluded), reason=d.reason)
            inc.approved_plan_version, inc.approved_option_id = plan.version, option.id
            inc.escalated = False
            inc.replan_pending = False
            self._set_state(inc, IncidentState.EXECUTING, actor=actor, option=option.code)

            langs = {self.store.passengers[p.passenger_id].language for p in plan.impact.passengers} or {"en"}
            context = f"{plan.assessment.reasoning} Chosen recovery: {option.name}."
            templates, source = await comms.build_templates(self.llm, langs, context)
            result = self.executor.execute(inc, plan, option, self.effects.get((inc.id, plan.version), {}),
                                           excluded, templates, source, now=self.now())
            self._audit(inc, "system", "executed", **result)
            self.bus.publish("plan.executed", {"id": inc.id, "version": plan.version, **result})
            self._set_state(inc, IncidentState.MONITORING, actor="system", **result)
            return inc

    # ------------------------------------------------------------------ tasks & offers
    async def ack_task(self, task_id: str, done: bool = False) -> dict:
        async with self.lock:
            t = self.store.tasks.get(task_id)
            if t is None:
                raise KeyError(task_id)
            if t.status == "blocked":
                raise DecisionError("task is blocked by unfinished dependencies")
            t.status = "done" if done else "acknowledged"
            t.acknowledged_at = t.acknowledged_at or utcnow()
            self.bus.publish("task.updated", t.model_dump(mode="json"))
            released = self.executor.unblock_tasks()
            return {"task": t.model_dump(mode="json"), "released": [r.id for r in released]}

    async def accept_offer(self, offer_id: str):
        async with self.lock:
            return self.executor.accept_offer(offer_id)

    # ------------------------------------------------------------------ timers
    def _check_timers(self) -> None:
        now = utcnow()
        for inc in self.incidents.values():
            if inc.state == IncidentState.WATCH and (now - inc.created_at).total_seconds() > self.s.watch_timeout_s:
                self._set_state(inc, IncidentState.DISMISSED, actor="agent:detection",
                                reason="no corroboration within watch window")
            elif (inc.state == IncidentState.AWAITING_APPROVAL and not inc.escalated
                  and inc.severity.value in ("P1", "P2") and inc.current_plan
                  and (now - inc.current_plan.created_at).total_seconds() > self.s.approval_escalation_s):
                inc.escalated = True
                self._audit(inc, "system", "escalated", reason="approval overdue")
                self.db.save_incident(inc)
                self.bus.publish("incident.escalated", {"id": inc.id, "title": inc.title,
                                                        "severity": inc.severity.value})
        for t in self.store.tasks.values():
            if t.status == "sent" and t.sent_at and (now - t.sent_at).total_seconds() > self.s.task_ack_timeout_s:
                t.status = "escalated"
                self.bus.publish("task.escalated", t.model_dump(mode="json"))

