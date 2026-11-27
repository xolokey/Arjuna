"""LLM reasoning agents layered on top of the deterministic engines.

Each agent receives facts computed by the engines, asks the LLM for judgement /
explanation in a strict JSON schema, validates the answer against hard guards,
and falls back to the rule-based result on any failure. The returned objects
record whether the reasoning came from "llm" or "rules".
"""
from __future__ import annotations

import json
import logging
from typing import Optional

from pydantic import BaseModel, Field

from ..domain import (
    DisruptionAssessment, ImpactReport, RecoveryOption, WorkOrder,
)
from ..llm.client import LLMClient, LLMUnavailable

log = logging.getLogger("agents")

SYSTEM = ("You are an operations-control analyst for an airline and rail network. You reason only from the "
          "facts provided, never invent flights, numbers or passengers, and answer in concise, factual English.")


# ---------------------------------------------------------------------------
# Detection verifier
# ---------------------------------------------------------------------------

class DetectionReview(BaseModel):
    is_genuine: bool
    confidence_adjustment: float = Field(ge=-0.2, le=0.2)
    reasoning: str = Field(max_length=600)


async def verify_detection(llm: LLMClient, a: DisruptionAssessment,
                           event_summaries: list[str]) -> tuple[DisruptionAssessment, Optional[str]]:
    """Second opinion on a detection. Advisory: it adjusts confidence (+/-0.2) and may raise a
    'possible false alarm' note for the controller, but never dismisses an incident by itself."""
    if not llm.enabled:
        return a, None
    prompt = (
        "Double-check this disruption alert: genuine operational disruption, or likely false alarm / data glitch? "
        "Adjust confidence by at most +/-0.2.\n"
        f"Alert: {a.disruption_type} at {a.segment or a.location}, capacity {int(a.capacity_factor * 100)}%, "
        f"{a.window_start:%H:%M}-{a.window_end:%H:%M} UTC, severity {a.severity.value}, "
        f"confidence {a.detection_confidence}, corroboration {a.corroborating_sources or 'none'}.\n"
        f"Rule reasoning: {a.reasoning}\n"
        "Recent feed events:\n- " + "\n- ".join(event_summaries[-6:] or ["(none)"])
    )
    try:
        r = await llm.json(SYSTEM, prompt, DetectionReview)
    except LLMUnavailable:
        return a, None
    out = a.model_copy()
    out.detection_confidence = round(max(0.0, min(0.99, a.detection_confidence + r.confidence_adjustment)), 2)
    out.reasoning = f"{a.reasoning} | Analyst review: {r.reasoning}"
    out.reasoning_source = "llm"
    note = None if r.is_genuine else f"AI analyst suggests this may be a false alarm: {r.reasoning}"
    return out, note


# ---------------------------------------------------------------------------
# Impact narrator
# ---------------------------------------------------------------------------

class ImpactNarrative(BaseModel):
    narrative: str = Field(max_length=900)
    key_risks: list[str] = Field(max_length=5)


def narrate_rules(report: ImpactReport, a: DisruptionAssessment) -> None:
    s = report.summary
    report.narrative = (
        f"{a.severity.value} {a.disruption_type.replace('_', ' ')} at {a.location or a.segment}: "
        f"{s['services_affected']} services affected ({s['services_cancelled']} cancelled, {s['services_delayed']} delayed; "
        f"{s['knock_on']} via knock-on). {s['pax_affected']} passengers affected, "
        f"{s['pax_needing_reaccommodation']} need re-accommodation ({s['pax_missed_connection']} missed connections). "
        f"{s['priority_pax']} priority passengers. {s['crew_duty_breaches']} crew duty breach(es)."
    )
    risks = []
    if s["crew_duty_breaches"]:
        risks.append(f"{s['crew_duty_breaches']} crew pairing(s) exceed duty limits - further cancellations without reserves")
    if s["pax_missed_connection"]:
        risks.append(f"{s['pax_missed_connection']} passengers miss connections at hub")
    pb = s.get("priority_breakdown", {})
    if pb.get("UM") or pb.get("MEDICAL") or pb.get("PRM"):
        risks.append(f"Vulnerable passengers: UM {pb.get('UM', 0)}, medical {pb.get('MEDICAL', 0)}, PRM {pb.get('PRM', 0)}")
    if s["max_delay_min"] >= 120:
        risks.append(f"Delays up to {s['max_delay_min']} min - compensation exposure")
    report.key_risks = risks
    report.narrative_source = "rules"


async def narrate_impact(llm: LLMClient, report: ImpactReport, a: DisruptionAssessment) -> None:
    narrate_rules(report, a)
    if not llm.enabled:
        return
    top = sorted(report.services, key=lambda x: (-x.pax_count))[:8]
    services = "; ".join(f"{x.service_id} {x.origin}-{x.destination} "
                         f"{'CANCELLED' if x.cancelled else f'+{x.delay_min}m'} {x.cause} {x.pax_count}pax" for x in top)
    breaches = "; ".join(f"{c.pairing_id} {c.duty_min_new}/{c.max_duty_min}min from {c.breach_service}"
                         for c in report.crew if c.breach) or "none"
    prompt = (
        "Write a short situation summary (max 120 words) for the duty operations controller, and up to 5 key "
        "operational risks, most urgent first.\n"
        f"Disruption: {a.reasoning}\nImpact: {json.dumps(report.summary, separators=(',', ':'))}\n"
        f"Largest affected services: {services}\nCrew breaches: {breaches}"
    )
    try:
        r = await llm.json(SYSTEM, prompt, ImpactNarrative)
    except LLMUnavailable:
        return
    report.narrative, report.key_risks, report.narrative_source = r.narrative, r.key_risks, "llm"


# ---------------------------------------------------------------------------
# Triage reviewer
# ---------------------------------------------------------------------------

class TriageReview(BaseModel):
    probable_cause: str = Field(max_length=300)
    checks: list[str] = Field(max_length=5)


async def review_triage(llm: LLMClient, wo: WorkOrder, history: list[str], telemetry: list[str]) -> WorkOrder:
    if not llm.enabled:
        return wo
    prompt = (
        "Review this automatically created infrastructure work order. Refine the probable cause using the fault "
        "history and telemetry, and list up to 5 concrete diagnostic checks for the field team. Do not change "
        "time estimates.\n\n"
        f"Work order: asset {wo.asset_id}, fault {wo.fault_code}, cause '{wo.probable_cause}', "
        f"team {wo.recommended_team}, parts {wo.parts}\n"
        f"Asset fault history: {history or 'none'}\nRecent telemetry: {telemetry[-4:]}"
    )
    try:
        r = await llm.json(SYSTEM, prompt, TriageReview)
    except LLMUnavailable:
        return wo
    out = wo.model_copy()
    out.probable_cause = r.probable_cause
    out.parts = wo.parts + [f"CHECK: {c}" for c in r.checks]
    out.reasoning_source = "llm"
    return out


# ---------------------------------------------------------------------------
# Plan reviewer (trade-off explanations, robustness, recommendation)
# ---------------------------------------------------------------------------

class OptionReview(BaseModel):
    code: str
    pros: list[str] = Field(max_length=5)
    cons: list[str] = Field(max_length=5)
    explanation: str = Field(max_length=700)
    robustness: float = Field(ge=0, le=1)


class PlanReview(BaseModel):
    options: list[OptionReview]
    recommended_code: str
    rationale: str = Field(max_length=800)


def recommend_rules(options: list[RecoveryOption]) -> tuple[str, str]:
    best = options[0]
    runner = options[1] if len(options) > 1 else None
    why = (f"Option {best.code} ({best.name}) has the best balance of cost, delay, stranded passengers and "
           f"priority protection (utility {best.utility:.1f}, confidence {best.confidence.total:.2f}).")
    if runner:
        why += (f" Runner-up {runner.code} ({runner.name}): utility {runner.utility:.1f}, "
                f"cost EUR {runner.metrics.total_cost:,.0f} vs EUR {best.metrics.total_cost:,.0f}.")
    return best.id, why


async def review_plans(llm: LLMClient, options: list[RecoveryOption], impact: ImpactReport,
                       controller_note: Optional[str], rescore) -> tuple[str, str]:
    """Returns (recommended_option_id, rationale). Mutates option explanations in place."""
    rec_id, rationale = recommend_rules(options)
    if not llm.enabled:
        return rec_id, rationale
    lines = []
    for o in options:
        m = o.metrics
        lines.append(
            f"{o.code} '{o.name}': {o.strategy} rebooked {m.pax_reaccommodated}/{m.pax_disrupted}, "
            f"stranded {m.pax_unaccommodated}, avg delay {m.avg_delay_incl_overnight_min:.0f}min, "
            f"cost EUR {m.total_cost:,.0f}, priority {m.priority_pax_protected}/{m.priority_pax_total}, "
            f"crew {m.crew_breaches_resolved}/{m.crew_breaches_total}, violations {m.constraint_violations}, "
            f"score {o.utility:.0f}, actions {','.join(sorted({a.type.value for a in o.actions}))}")
    s = impact.summary
    prompt = (
        "Compare these recovery options for the operations controller. For each option (use its code) give pros, "
        "cons, a plain-language trade-off explanation (max 60 words) and a robustness score 0-1 (how likely it "
        "survives if conditions worsen). Then recommend one option code and say why (max 80 words).\n"
        + (f"Controller note to take into account: {controller_note}\n" if controller_note else "")
        + f"Impact: {s['services_affected']} services ({s['services_cancelled']} cancelled), "
          f"{s['pax_affected']} travellers, {s['pax_needing_reaccommodation']} need rebooking, "
          f"{s['crew_duty_breaches']} crew breaches.\nOptions:\n" + "\n".join(lines)
    )
    try:
        r = await llm.json(SYSTEM, prompt, PlanReview)
    except LLMUnavailable:
        return rec_id, rationale
    by_code = {o.code: o for o in options}
    for rv in r.options:
        o = by_code.get(rv.code)
        if not o:
            continue
        o.pros, o.cons, o.explanation, o.explanation_source = rv.pros, rv.cons, rv.explanation, "llm"
        rescore(o, rv.robustness)
    # Guard: accept the LLM's pick only if it is executable and close to the best utility.
    best_util = max(o.utility for o in options)
    pick = by_code.get(r.recommended_code)
    if pick and pick.metrics.constraint_violations == 0 and pick.utility >= best_util - 10:
        return pick.id, r.rationale
    return rec_id, rationale + " (Model suggestion outside guard-rails; rule ranking kept.)"
