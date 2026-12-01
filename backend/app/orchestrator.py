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
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Optional

from .agents import comms
from .agents.reasoning import (
    narrate_impact, narrate_rules, recommend_rules, review_plans, review_triage, verify_detection,
)
from .bus import EventBus
from .config import Settings
from .domain import (
    AuditEntry, Decision, DecisionType, DisruptionAssessment, FeedEvent, FeedKind, Incident,
    IncidentState, PlanVersion, utcnow,
)
from .engines import detection
from .engines.impact import Effect, analyze
from .engines.recovery import RecoveryContext, generate_options, rank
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
    def __init__(self, store: OpsStore, bus: EventBus, llm: LLMClient, db: Persistence, settings: Settings,
                 comms_llm: Optional[LLMClient] = None):
        self.store, self.bus, self.llm, self.db, self.s = store, bus, llm, db, settings
        self.comms_llm = comms_llm or llm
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
        self._enrichment: set[asyncio.Task] = set()                 # background AI reviews in flight
        self.templates: dict[tuple[str, int], tuple[dict, dict]] = {}  # (incident, version) -> AI message templates
        self.processed = 0
        self.errors = 0

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._tasks = [asyncio.create_task(self._worker(), name="orchestrator-worker"),
                       asyncio.create_task(self._monitor(), name="orchestrator-monitor")]

    async def stop(self) -> None:
        for t in [*self._tasks, *self._enrichment]:
            t.cancel()
        await asyncio.gather(*self._tasks, *self._enrichment, return_exceptions=True)

    async def submit(self, ev: FeedEvent) -> None:
        await self.queue.put(ev)

    async def drain(self) -> None:
        """Wait until all queued events are processed and background AI reviews have finished
        (used by tests / the scenario runner's wait=true)."""
        await self.queue.join()
        while self._enrichment:
            await asyncio.gather(*list(self._enrichment), return_exceptions=True)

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
        """Decide WATCH / DISMISSED / VERIFIED, then run the pipeline.

        Decisions here are rule-based and instant; the AI second opinion runs in the background
        after the plan is published (see _enrich) and is advisory only."""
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
            self.store.work_orders[wo.id] = wo
            self.bus.publish("work_order.created" if not existing else "work_order.updated", wo.model_dump(mode="json"))
            self._audit(inc, "agent:triage", "work_order", work_order=wo.model_dump(mode="json"))
            a.window_end = wo.repair_window_end_p50

        impact, effects = analyze(a, self.store)
        narrate_rules(impact, a)
        self._audit(inc, "agent:impact", "impact_analyzed", summary=impact.summary, source=impact.narrative_source)
        if inc.state != IncidentState.ANALYZED and inc.state in (IncidentState.VERIFIED,):
            self._set_state(inc, IncidentState.ANALYZED, actor="agent:impact", summary=impact.summary)

        ctx = RecoveryContext(self.store, a, impact, effects, now, wo)
        options = generate_options(ctx)

        rec_id, rationale = recommend_rules(options)
        version = len(inc.plans) + 1
        plan = PlanVersion(version=version, trigger_event_ids=trigger, assessment=a, impact=impact, work_order=wo,
                           options=options, recommended_option_id=rec_id, recommendation_rationale=rationale,
                           controller_note=note, ai_status="pending" if self.llm.enabled else "off")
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
        if self.llm.enabled:
            task = asyncio.create_task(self._enrich(inc.id, version), name=f"enrich-{inc.id}-v{version}")
            self._enrichment.add(task)
            task.add_done_callback(self._enrichment.discard)

    # ------------------------------------------------------------------ background AI review
    async def _enrich(self, incident_id: str, version: int) -> None:
        """Run the AI agents for one plan version in parallel, outside the lock, within a time budget,
        then apply whatever finished. The controller can decide at any time; nothing here blocks."""
        inc = self.incidents[incident_id]
        plan = inc.plans[version - 1]
        a = plan.assessment.model_copy(deep=True)
        impact = plan.impact.model_copy(deep=True)
        options = [o.model_copy(deep=True) for o in plan.options]
        wo = plan.work_order.model_copy(deep=True) if plan.work_order else None
        summaries = [f"{e.received_at:%H:%M} {e.kind.value} {e.source} {e.location or ''} {e.asset_id or ''} "
                     f"{e.service_id or ''} {e.phenomenon or ''} {e.reported_status or ''} {e.reported_delay_min or ''}"
                     .strip() for e in self.events if e.received_at >= a.window_start - timedelta(hours=2)]
        history = self.store.assets[wo.asset_id].fault_history if wo else []
        telemetry = [f"{e.received_at:%H:%M} health={e.health} status={e.asset_status} {e.fault_code or ''}"
                     for e in self.events if wo and e.asset_id == wo.asset_id]
        langs = {self.store.passengers[p.passenger_id].language for p in impact.passengers} or {"en"}
        robustness: dict[str, float] = {}

        jobs = {
            "detection": asyncio.create_task(verify_detection(self.llm, a, summaries)),
            "narrative": asyncio.create_task(narrate_impact(self.llm, impact, a)),
            "plans": asyncio.create_task(review_plans(self.llm, options, impact, plan.controller_note,
                                                      lambda o, r: robustness.__setitem__(o.code, r))),
            "templates": asyncio.create_task(comms.build_templates(self.comms_llm, langs, a.reasoning)),
        }
        if wo:
            jobs["triage"] = asyncio.create_task(review_triage(self.llm, wo, history, telemetry))
        started = utcnow()
        done, pending = await asyncio.wait(jobs.values(), timeout=self.s.llm_enrich_budget_s)
        for t in pending:
            t.cancel()
        results = {k: t.result() for k, t in jobs.items() if t in done and t.exception() is None}

        async with self.lock:
            applied = self._apply_enrichment(inc, plan, results, impact, options, robustness)
            plan.ai_status = "done" if len(applied) == len(jobs) and not pending else "partial"
            self._audit(inc, "agent:ai-review", "ai_review", version=version, applied=applied,
                        skipped=sorted(set(jobs) - set(applied)),
                        seconds=round((utcnow() - started).total_seconds(), 1), notes=plan.ai_notes)
            self.db.save_incident(inc)
            self.bus.publish("plan.enriched", {"id": inc.id, "version": version, "status": plan.ai_status,
                                               "applied": applied, "notes": plan.ai_notes,
                                               "recommended_option_id": plan.recommended_option_id})

    def _apply_enrichment(self, inc: Incident, plan: PlanVersion, results: dict, impact, options,
                          robustness: dict[str, float]) -> list[str]:
        applied: list[str] = []
        is_open_decision = (inc.state == IncidentState.AWAITING_APPROVAL and plan is inc.current_plan)
        if "detection" in results:
            reviewed, note = results["detection"]
            if reviewed.reasoning_source == "llm":
                plan.assessment.detection_confidence = reviewed.detection_confidence
                plan.assessment.reasoning = reviewed.reasoning
                plan.assessment.reasoning_source = "llm"
                if note:
                    plan.ai_notes.append(note)
                applied.append("detection")
        if "narrative" in results and impact.narrative_source == "llm":
            plan.impact.narrative, plan.impact.key_risks = impact.narrative, impact.key_risks
            plan.impact.narrative_source = "llm"
            applied.append("narrative")
        if "triage" in results and plan.work_order:
            wo = results["triage"]
            if wo.reasoning_source == "llm":
                plan.work_order.probable_cause, plan.work_order.parts = wo.probable_cause, wo.parts
                plan.work_order.reasoning_source = "llm"
                live = self.store.work_orders.get(plan.work_order.id)
                if live:
                    live.probable_cause, live.parts, live.reasoning_source = wo.probable_cause, wo.parts, "llm"
                    self.bus.publish("work_order.updated", live.model_dump(mode="json"))
                applied.append("triage")
        if "plans" in results:
            rec_id, rationale = results["plans"]
            by_code = {o.code: o for o in options}
            for o in plan.options:
                src = by_code.get(o.code)
                if src and src.explanation_source == "llm":
                    o.pros, o.cons, o.explanation, o.explanation_source = src.pros, src.cons, src.explanation, "llm"
                c = o.confidence
                c.detection = plan.assessment.detection_confidence
                if o.code in robustness:
                    c.model_assessment = round(robustness[o.code], 2)
                c.total = round(0.30 * c.detection + 0.35 * c.feasibility + 0.20 * c.estimate_certainty
                                + 0.15 * c.model_assessment, 2)
            rank(plan.options)
            # The AI may change the recommendation only while the decision is still open.
            if is_open_decision and rec_id in {o.id for o in plan.options}:
                plan.recommended_option_id, plan.recommendation_rationale = rec_id, rationale
            applied.append("plans")
        if "templates" in results:
            templates, source = results["templates"]
            self.templates[(inc.id, plan.version)] = (templates, source)
            if any(v == "llm" for v in source.values()):
                applied.append("templates")
        return applied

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

            # Messages go out immediately: AI-written templates if the background review produced them,
            # otherwise the validated built-in templates. Execution never waits on the LLM.
            langs = {self.store.passengers[p.passenger_id].language for p in plan.impact.passengers} or {"en"}
            templates, source = self.templates.get((inc.id, plan.version)) or comms.builtin_templates(langs)
            result = self.executor.execute(inc, plan, option, self.effects.get((inc.id, plan.version), {}),
                                           excluded, templates, source, now=self.now())
            self._audit(inc, "system", "executed", **result)
            self.bus.publish("plan.executed", {"id": inc.id, "version": plan.version, **result})
            self._set_state(inc, IncidentState.MONITORING, actor="system", **result)
            return inc

    # ------------------------------------------------------------------ simulation reset
    async def reset(self) -> dict:
        """Back to a clean ops day: used between demo runs. The audit log and earlier runs are kept."""
        for t in list(self._enrichment):
            t.cancel()
        await asyncio.gather(*list(self._enrichment), return_exceptions=True)
        async with self.lock:
            dropped = 0
            while not self.queue.empty():
                self.queue.get_nowait()
                self.queue.task_done()
                dropped += 1
            closed = len(self.incidents)
            t0 = time.monotonic()
            self.db.checkpoint()          # persist the outgoing run before memory is cleared
            self.incidents.clear()
            self.events.clear()
            self.effects.clear()
            self.watch_events.clear()
            self.watch_conf.clear()
            self.templates.clear()
            self.sim_now = None
            self.db.reset_run(self.store)  # database back to its baseline, new run (earlier runs stay as history)
            t1 = time.monotonic()
            self.store.reset()             # reload the world (from the database when it is the source)
            t2 = time.monotonic()
            self.db.after_reset(self.store)
            log.info("reset timing: flush+baseline %.1fs, reload %.1fs, rebaseline %.1fs", t1 - t0, t2 - t1, time.monotonic() - t2)
            self.bus.publish("system.reset", {"incidents_cleared": closed, "queued_events_dropped": dropped,
                                              "ops": self.store.stats()})
            return {"incidents_cleared": closed, "queued_events_dropped": dropped}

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

