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


async def verify_detection(llm: LLMClient, a: DisruptionAssessment, event_summaries: list[str]) -> DisruptionAssessment:
    if not llm.enabled:
        return a
    prompt = (
        "A monitoring rule produced this disruption assessment. Double-check it: is this a genuine operational "
        "disruption that warrants a recovery plan, or a likely false alarm / data glitch? Adjust confidence by at "
        "most +/-0.2.\n\n"
        f"Assessment: {a.model_dump_json(include={'disruption_type', 'location', 'asset_id', 'segment', 'capacity_factor', 'window_start', 'window_end', 'severity', 'detection_confidence', 'corroborating_sources', 'reasoning'})}\n"
        f"Recent related feed events:\n- " + "\n- ".join(event_summaries[-10:] or ["(none)"])
    )
    try:
        r = await llm.json(SYSTEM, prompt, DetectionReview)
    except LLMUnavailable:
        return a
    out = a.model_copy()
    out.detection_confidence = round(max(0.0, min(0.99, a.detection_confidence + r.confidence_adjustment)), 2)
    # Guard: the LLM may veto only low-corroboration, non-P1 alerts.
    if not r.is_genuine and a.severity.value != "P1" and len(a.corroborating_sources) == 0:
        out.is_genuine = False
    out.reasoning = f"{a.reasoning} | Analyst review: {r.reasoning}"
    out.reasoning_source = "llm"
    return out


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
    top = sorted(report.services, key=lambda x: (-x.pax_count))[:12]
    prompt = (
        "Write a short situation summary (max 120 words) for the duty operations controller, and list up to 5 key "
        "operational risks, ordered by urgency.\n\n"
        f"Disruption: {a.reasoning}\nImpact summary: {json.dumps(report.summary)}\n"
        f"Largest affected services: {json.dumps([x.model_dump(mode='json', include={'service_id', 'origin', 'destination', 'delay_min', 'cancelled', 'cause', 'pax_count'}) for x in top])}\n"
        f"Crew breaches: {json.dumps([c.model_dump(mode='json') for c in report.crew if c.breach])}"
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
        f"Work order: {wo.model_dump_json(include={'asset_id', 'fault_code', 'probable_cause', 'recommended_team', 'parts'})}\n"
        f"Asset fault history: {history}\nRecent telemetry: {telemetry[-5:]}"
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
    table = [{
        "code": o.code, "name": o.name, "strategy": o.strategy, "metrics": o.metrics.model_dump(),
        "utility": o.utility, "rule_pros": o.pros, "rule_cons": o.cons,
        "action_types": sorted({a.type.value for a in o.actions}),
    } for o in options]
    prompt = (
        "Compare these recovery options for the operations controller. For each option give pros, cons, a "
        "plain-language explanation of the trade-off (max 80 words) and a robustness score 0-1 (how likely the "
        "plan survives if conditions worsen). Then recommend one option and explain why in max 100 words.\n"
        + (f"\nController note to take into account: {controller_note}\n" if controller_note else "")
        + f"\nImpact: {json.dumps(impact.summary)}\nOptions: {json.dumps(table)}"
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
