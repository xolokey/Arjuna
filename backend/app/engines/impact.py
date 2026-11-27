"""Cascading impact analysis.

1. Direct effects: services that touch the disrupted airport / rail segment
   inside the window get re-slotted (reduced capacity) or cancelled.
2. Knock-on: delays and cancellations propagate along aircraft / train-unit
   rotations (a late inbound makes the next departure late; a cancelled
   outbound strands the return leg).
3. Crew: duty periods are recomputed against legal maximums.
4. Passengers: cancelled legs, missed connections (MCT) and plain delays,
   with priority passengers flagged.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, Optional

from ..domain import (
    CrewImpact, DisruptionAssessment, ImpactReport, Mode, PaxImpact, ServiceImpact,
)
from ..seed import MCT_MIN, RAIL_TURN_MIN, TURN_MIN
from ..store import OpsStore

NORMAL_MOVEMENTS_PER_HOUR = 12
MAX_FLIGHT_DELAY_MIN = 180     # beyond this, cancel rather than delay (ground-stop policy)
MAX_TRAIN_DELAY_MIN = 90      # blocked longer than this: train terminated, pax need alternatives


@dataclass
class Effect:
    new_dep: datetime
    new_arr: datetime
    cancelled: bool
    cause: Literal["direct", "knock_on"]


def _max_delay(mode: Mode) -> int:
    return MAX_TRAIN_DELAY_MIN if mode == Mode.TRAIN else MAX_FLIGHT_DELAY_MIN


def direct_effects(a: DisruptionAssessment, store: OpsStore) -> dict[str, Effect]:
    effects: dict[str, Effect] = {}
    s, e = a.window_start, a.window_end

    if a.disruption_type in ("airport_capacity", "runway_failure"):
        loc = a.location
        moves = []   # (movement_time, service, is_departure)
        for svc in store.services.values():
            if svc.mode != Mode.FLIGHT or svc.status == "cancelled":
                continue
            if svc.origin == loc and s <= svc.est_dep < e:
                moves.append((svc.est_dep, svc, True))
            elif svc.destination == loc and s <= svc.est_arr < e:
                moves.append((svc.est_arr, svc, False))
        moves.sort(key=lambda m: m[0])
        rate = NORMAL_MOVEMENTS_PER_HOUR * a.capacity_factor
        cursor = e if rate <= 0 else s
        for when, svc, _ in moves:
            slot = max(when, cursor)
            in_window = slot < e and rate > 0
            spacing = 60 / rate if in_window else 60 / NORMAL_MOVEMENTS_PER_HOUR
            cursor = slot + timedelta(minutes=spacing)
            delay = slot - when
            if delay <= timedelta(0):
                continue
            cancelled = delay.total_seconds() / 60 > MAX_FLIGHT_DELAY_MIN
            effects[svc.id] = Effect(svc.est_dep + delay, svc.est_arr + delay, cancelled, "direct")

    elif a.disruption_type == "rail_segment_failure":
        for svc in store.services.values():
            if svc.mode != Mode.TRAIN or a.segment not in svc.segments or svc.status == "cancelled":
                continue
            if svc.est_dep < e and svc.est_arr > s:
                wait = e - max(svc.est_dep, s)
                if a.capacity_factor > 0:
                    wait = wait * (1 - a.capacity_factor)
                if wait <= timedelta(0):
                    continue
                cancelled = wait.total_seconds() / 60 > MAX_TRAIN_DELAY_MIN
                effects[svc.id] = Effect(svc.est_dep + wait, svc.est_arr + wait, cancelled, "direct")

    elif a.disruption_type == "service_failure" and a.service_id in store.services:
        svc = store.services[a.service_id]
        delay = a.window_end - a.window_start
        effects[svc.id] = Effect(svc.est_dep + delay, svc.est_arr + delay, a.service_cancelled, "direct")
    return effects


def propagate(direct: dict[str, Effect], store: OpsStore) -> dict[str, Effect]:
    """Follow each aircraft / train unit through its day."""
    effects = dict(direct)
    for unit, seq in store.services_by_unit.items():
        if not any(sid in direct for sid in seq):
            continue
        position: Optional[str] = None
        available_at: Optional[datetime] = None
        for sid in seq:
            svc = store.services[sid]
            if svc.status == "cancelled":
                continue
            turn = timedelta(minutes=RAIL_TURN_MIN if svc.mode == Mode.TRAIN else TURN_MIN)
            if position is not None and svc.origin != position:
                # The unit never got here: knock-on cancellation.
                if sid not in effects or not effects[sid].cancelled:
                    effects[sid] = Effect(svc.est_dep, svc.est_arr, True, "knock_on")
                continue
            d = effects.get(sid)
            if d and d.cancelled:
                position = svc.origin if position is None else position
                continue
            dep = d.new_dep if d else svc.est_dep
            if available_at is not None and available_at + turn > dep:
                dep = available_at + turn
            block = svc.est_arr - svc.est_dep
            arr = dep + block
            delay_min = (dep - svc.est_dep).total_seconds() / 60
            if delay_min > 0:
                cancelled = delay_min > _max_delay(svc.mode)
                cause = d.cause if d else "knock_on"
                effects[sid] = Effect(dep, arr, cancelled, cause)
                if cancelled:
                    position = svc.origin
                    continue
            position, available_at = svc.destination, arr
    return effects


def crew_impacts(effects: dict[str, Effect], store: OpsStore) -> list[CrewImpact]:
    out = []
    for p in store.pairings.values():
        if not any(sid in effects for sid in p.services):
            continue
        svcs = [store.services[s] for s in p.services]
        report = svcs[0].sched_dep - timedelta(minutes=p.report_offset_min)
        planned_end = svcs[-1].sched_arr + timedelta(minutes=p.release_offset_min)
        planned = int((planned_end - report).total_seconds() // 60)
        breach_service, new_end = None, report
        for svc in svcs:
            eff = effects.get(svc.id)
            if eff and eff.cancelled:
                continue
            arr = eff.new_arr if eff else svc.est_arr
            end = arr + timedelta(minutes=p.release_offset_min)
            new_end = max(new_end, end)
            if breach_service is None and (end - report).total_seconds() / 60 > p.max_duty_min:
                breach_service = svc.id
        new = int((new_end - report).total_seconds() // 60)
        out.append(CrewImpact(pairing_id=p.id, crew_ids=p.crew_ids, mode=p.mode, duty_min_planned=planned,
                              duty_min_new=new, max_duty_min=p.max_duty_min,
                              breach=breach_service is not None, breach_service=breach_service))
    return out


def eff_times(sid: str, effects: dict[str, Effect], store: OpsStore) -> tuple[datetime, datetime, bool]:
    e = effects.get(sid)
    svc = store.services[sid]
    if e:
        return e.new_dep, e.new_arr, e.cancelled
    return svc.est_dep, svc.est_arr, svc.status == "cancelled"


def pax_impacts(effects: dict[str, Effect], store: OpsStore) -> list[PaxImpact]:
    booking_ids = set()
    for sid in effects:
        booking_ids.update(store.bookings_by_service.get(sid, []))
    out = []
    mct = timedelta(minutes=MCT_MIN)
    for bid in sorted(booking_ids):
        b = store.bookings[bid]
        p = store.passengers[b.passenger_id]
        reason, affected = None, None
        for sid in b.legs:
            if eff_times(sid, effects, store)[2]:
                reason, affected = "cancelled", sid
                break
        if reason is None:
            for i in range(len(b.legs) - 1):
                _, arr_i, _ = eff_times(b.legs[i], effects, store)
                dep_next, _, _ = eff_times(b.legs[i + 1], effects, store)
                if arr_i + mct > dep_next:
                    reason, affected = "missed_connection", b.legs[i + 1]
                    break
        est_delay: Optional[int] = None
        if reason is None:
            last = store.services[b.legs[-1]]
            _, arr, _ = eff_times(last.id, effects, store)
            est_delay = int((arr - last.sched_arr).total_seconds() // 60)
            if est_delay < 15:
                continue
            reason = "delayed"
            affected = next((s for s in b.legs if s in effects), b.legs[-1])
        out.append(PaxImpact(passenger_id=p.id, booking_id=b.id, name=p.name,
                             priority_reasons=p.priority_reasons, reason=reason,  # type: ignore[arg-type]
                             affected_service=affected, final_destination=b.destination,
                             est_arrival_delay_min=est_delay))
    return out


def analyze(a: DisruptionAssessment, store: OpsStore) -> tuple[ImpactReport, dict[str, Effect]]:
    effects = propagate(direct_effects(a, store), store)
    services = []
    for sid, eff in sorted(effects.items(), key=lambda kv: store.services[kv[0]].sched_dep):
        svc = store.services[sid]
        delay = int((eff.new_dep - svc.est_dep).total_seconds() // 60)
        services.append(ServiceImpact(
            service_id=sid, mode=svc.mode, origin=svc.origin, destination=svc.destination,
            sched_dep=svc.sched_dep, new_dep=None if eff.cancelled else eff.new_dep,
            new_arr=None if eff.cancelled else eff.new_arr, delay_min=0 if eff.cancelled else delay,
            cancelled=eff.cancelled, cause=eff.cause, pax_count=svc.booked,
        ))
    crew = crew_impacts(effects, store)
    pax = pax_impacts(effects, store)
    reasons = Counter(p.reason for p in pax)
    prio = Counter(r for p in pax for r in p.priority_reasons)
    delays = [s.delay_min for s in services if not s.cancelled]
    summary = {
        "services_affected": len(services),
        "flights_affected": sum(1 for s in services if s.mode == Mode.FLIGHT),
        "trains_affected": sum(1 for s in services if s.mode == Mode.TRAIN),
        "services_cancelled": sum(1 for s in services if s.cancelled),
        "services_delayed": len(delays),
        "direct": sum(1 for s in services if s.cause == "direct"),
        "knock_on": sum(1 for s in services if s.cause == "knock_on"),
        "max_delay_min": max(delays, default=0),
        "avg_delay_min": round(sum(delays) / len(delays), 1) if delays else 0,
        "pax_affected": len(pax),
        "pax_cancelled": reasons.get("cancelled", 0),
        "pax_missed_connection": reasons.get("missed_connection", 0),
        "pax_delayed": reasons.get("delayed", 0),
        "pax_needing_reaccommodation": reasons.get("cancelled", 0) + reasons.get("missed_connection", 0),
        "priority_pax": sum(1 for p in pax if p.priority_reasons),
        "priority_breakdown": dict(prio),
        "crew_pairings_affected": len(crew),
        "crew_duty_breaches": sum(1 for c in crew if c.breach),
    }
    return ImpactReport(services=services, passengers=pax, crew=crew, summary=summary), effects


def effects_from_report(report: ImpactReport) -> dict[str, Effect]:
    out = {}
    for s in report.services:
        out[s.service_id] = Effect(
            new_dep=s.new_dep or s.sched_dep, new_arr=s.new_arr or s.sched_dep,
            cancelled=s.cancelled, cause=s.cause,
        )
    return out
