"""Domain model shared by engines, agents, orchestrator and API."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


# ---------------------------------------------------------------------------
# Network & operations data
# ---------------------------------------------------------------------------

class Mode(str, Enum):
    FLIGHT = "flight"
    TRAIN = "train"
    BUS = "bus"


class City(BaseModel):
    code: str
    name: str
    lat: float
    lon: float
    has_airport: bool = True
    has_rail: bool = True
    is_hub: bool = False


class Service(BaseModel):
    id: str                      # e.g. AX101 / RL2203
    mode: Mode
    operator: str                # AX (own airline), PZ (partner), RL (rail)
    origin: str
    destination: str
    sched_dep: datetime
    sched_arr: datetime
    est_dep: datetime
    est_arr: datetime
    capacity: int
    booked: int = 0
    status: Literal["scheduled", "delayed", "cancelled", "departed", "arrived"] = "scheduled"
    segments: list[str] = Field(default_factory=list)   # rail track segments / runway ids used
    tail_or_unit: Optional[str] = None
    # Real airport/station and operator name when loaded from the database (origin/destination are cities).
    origin_loc: Optional[str] = None
    destination_loc: Optional[str] = None
    operator_name: Optional[str] = None

    @property
    def seats_free(self) -> int:
        return max(0, self.capacity - self.booked)

    @property
    def delay_min(self) -> int:
        return int((self.est_arr - self.sched_arr).total_seconds() // 60)


class Passenger(BaseModel):
    id: str
    name: str
    language: Literal["en", "es", "fr", "de", "hi"] = "en"
    channel: Literal["sms", "email", "app"] = "app"
    contact: str
    tier: Literal["standard", "premium"] = "standard"
    prm: bool = False                 # passenger with reduced mobility
    unaccompanied_minor: bool = False
    medical: bool = False
    party_id: Optional[str] = None    # travelling group / family

    @property
    def is_priority(self) -> bool:
        return self.prm or self.unaccompanied_minor or self.medical or self.tier == "premium"

    @property
    def priority_reasons(self) -> list[str]:
        r = []
        if self.prm:
            r.append("PRM")
        if self.unaccompanied_minor:
            r.append("UM")
        if self.medical:
            r.append("MEDICAL")
        if self.tier == "premium":
            r.append("PREMIUM")
        return r


class Booking(BaseModel):
    id: str
    passenger_id: str
    legs: list[str]                    # ordered service ids
    origin: str
    destination: str
    status: Literal["confirmed", "disrupted", "reaccommodated", "self_rebooked"] = "confirmed"


class CrewMember(BaseModel):
    id: str
    name: str
    role: Literal["captain", "first_officer", "cabin", "driver", "conductor"]
    base: str
    is_reserve: bool = False
    assigned_pairing: Optional[str] = None


class CrewPairing(BaseModel):
    id: str
    crew_ids: list[str]
    services: list[str]                # ordered service ids flown/driven by this crew
    mode: Mode
    report_offset_min: int = 60        # report time before first departure
    release_offset_min: int = 30       # release after last arrival
    max_duty_min: int = 13 * 60        # max flight duty period (flight) / shift (rail)


class Asset(BaseModel):
    id: str
    kind: Literal["runway", "ils", "signal", "switch", "jet_bridge", "power"]
    location: str                       # city code
    segment: Optional[str] = None       # rail segment id for signals/switches
    health: float = 1.0                 # 0..1
    status: Literal["ok", "degraded", "failed", "under_repair"] = "ok"
    criticality: Literal["low", "medium", "high"] = "medium"
    fault_history: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Feed events
# ---------------------------------------------------------------------------

class FeedKind(str, Enum):
    WEATHER = "weather"
    ASSET_HEALTH = "asset_health"
    SERVICE_STATUS = "service_status"


class FeedEvent(BaseModel):
    id: str = Field(default_factory=lambda: new_id("EVT"))
    kind: FeedKind
    source: str                         # e.g. "open-meteo", "simulator", "met-office-sim", "scada"
    received_at: datetime = Field(default_factory=utcnow)
    location: Optional[str] = None      # city code
    # weather
    phenomenon: Optional[Literal["thunderstorm", "snow", "fog", "wind", "ice"]] = None
    intensity: Optional[float] = None   # 0..1
    capacity_factor: Optional[float] = None   # 0 = full closure, 0.5 = half rate
    window_start: Optional[datetime] = None
    window_end: Optional[datetime] = None
    # asset health
    asset_id: Optional[str] = None
    health: Optional[float] = None
    fault_code: Optional[str] = None
    asset_status: Optional[Literal["ok", "degraded", "failed", "under_repair"]] = None
    repair_eta: Optional[datetime] = None     # field-team update ("repair extended")
    # service status
    service_id: Optional[str] = None
    reported_delay_min: Optional[int] = None
    reported_status: Optional[Literal["delayed", "cancelled", "on_time"]] = None
    note: Optional[str] = None


# ---------------------------------------------------------------------------
# Incident lifecycle
# ---------------------------------------------------------------------------

class IncidentState(str, Enum):
    WATCH = "watch"                       # detected, not yet corroborated
    VERIFIED = "verified"
    ANALYZED = "analyzed"
    AWAITING_APPROVAL = "awaiting_approval"
    EXECUTING = "executing"
    MONITORING = "monitoring"
    RESOLVED = "resolved"
    REJECTED = "rejected"
    DISMISSED = "dismissed"               # judged not genuine


class Severity(str, Enum):
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"
    P4 = "P4"


class DisruptionAssessment(BaseModel):
    disruption_type: Literal["airport_capacity", "runway_failure", "rail_segment_failure", "service_failure", "minor"]
    location: Optional[str] = None
    asset_id: Optional[str] = None
    segment: Optional[str] = None
    service_id: Optional[str] = None          # for service_failure
    service_cancelled: bool = False
    capacity_factor: float = 0.0
    window_start: datetime
    window_end: datetime
    severity: Severity
    detection_confidence: float
    corroborating_sources: list[str] = Field(default_factory=list)
    is_genuine: bool
    reasoning: str = ""
    reasoning_source: Literal["rules", "llm"] = "rules"


class ServiceImpact(BaseModel):
    service_id: str
    mode: Mode
    origin: str
    destination: str
    sched_dep: datetime
    new_dep: Optional[datetime]
    new_arr: Optional[datetime]
    delay_min: int
    cancelled: bool
    cause: Literal["direct", "knock_on"]
    pax_count: int


class PaxImpact(BaseModel):
    passenger_id: str
    booking_id: str
    name: str
    priority_reasons: list[str]
    reason: Literal["cancelled", "missed_connection", "delayed"]
    affected_service: str
    final_destination: str
    est_arrival_delay_min: Optional[int]   # None if stranded


class CrewImpact(BaseModel):
    pairing_id: str
    crew_ids: list[str]
    mode: Mode
    duty_min_planned: int
    duty_min_new: int
    max_duty_min: int
    breach: bool
    breach_service: Optional[str] = None


class ImpactReport(BaseModel):
    services: list[ServiceImpact]
    passengers: list[PaxImpact]
    crew: list[CrewImpact]
    summary: dict[str, Any]
    narrative: str = ""
    key_risks: list[str] = Field(default_factory=list)
    narrative_source: Literal["rules", "llm"] = "rules"


class WorkOrder(BaseModel):
    id: str = Field(default_factory=lambda: new_id("WO"))
    asset_id: str
    fault_code: str
    probable_cause: str
    recommended_team: str
    parts: list[str] = Field(default_factory=list)
    priority: Severity
    repair_p50_min: int
    repair_p90_min: int
    repair_window_start: datetime
    repair_window_end_p50: datetime
    repair_window_end_p90: datetime
    confidence: float
    status: Literal["open", "dispatched", "in_progress", "closed"] = "open"
    reasoning_source: Literal["rules", "llm"] = "rules"


class ActionType(str, Enum):
    REBOOK = "rebook"
    REROUTE_PARTNER = "reroute_partner"
    ALT_MODE_RAIL = "alt_mode_rail"
    BUS_BRIDGE = "bus_bridge"
    HOLD_SERVICE = "hold_service"
    RESERVE_CREW = "reserve_crew"
    CANCEL_SERVICE = "cancel_service"
    HOTEL = "hotel"
    MEAL_VOUCHER = "meal_voucher"
    DISPATCH_MAINTENANCE = "dispatch_maintenance"


class PlanAction(BaseModel):
    id: str = Field(default_factory=lambda: new_id("ACT"))
    type: ActionType
    description: str
    passenger_ids: list[str] = Field(default_factory=list)
    booking_ids: list[str] = Field(default_factory=list)
    from_service: Optional[str] = None
    to_services: list[str] = Field(default_factory=list)
    service_id: Optional[str] = None
    crew_ids: list[str] = Field(default_factory=list)
    cost: float = 0.0
    assignee_role: str = "ops_control"
    station: Optional[str] = None
    depends_on: list[str] = Field(default_factory=list)
    extra: dict[str, Any] = Field(default_factory=dict)   # structured params (bus spec, hold minutes, team id)


class OptionMetrics(BaseModel):
    pax_disrupted: int
    pax_reaccommodated: int
    pax_unaccommodated: int
    priority_pax_protected: int
    priority_pax_total: int
    avg_arrival_delay_min: float           # over re-accommodated passengers
    avg_delay_incl_overnight_min: float    # stranded pax counted as OVERNIGHT_DELAY_MIN
    total_cost: float
    crew_breaches_total: int
    crew_breaches_resolved: int
    services_cancelled: int
    constraint_violations: int
    feasibility: float          # share of required actions that pass all constraints


class ConfidenceBreakdown(BaseModel):
    detection: float
    feasibility: float
    estimate_certainty: float
    model_assessment: float
    total: float


class RecoveryOption(BaseModel):
    id: str
    code: Literal["A", "B", "C", "D"]
    name: str
    strategy: str
    actions: list[PlanAction]
    metrics: OptionMetrics
    utility: float = 0.0                  # higher is better (for ranking)
    confidence: ConfidenceBreakdown
    pros: list[str] = Field(default_factory=list)
    cons: list[str] = Field(default_factory=list)
    explanation: str = ""
    explanation_source: Literal["rules", "llm"] = "rules"


class PlanVersion(BaseModel):
    version: int
    created_at: datetime = Field(default_factory=utcnow)
    trigger_event_ids: list[str]
    assessment: DisruptionAssessment
    impact: ImpactReport
    work_order: Optional[WorkOrder] = None
    options: list[RecoveryOption]
    recommended_option_id: str
    recommendation_rationale: str
    diff_from_previous: Optional[dict[str, Any]] = None
    controller_note: Optional[str] = None
    # Background AI review: "off" (no provider), "pending", "done", "partial" (some calls failed / timed out).
    ai_status: Literal["off", "pending", "done", "partial"] = "off"
    ai_notes: list[str] = Field(default_factory=list)   # advisory flags from the AI (never auto-applied)


class DecisionType(str, Enum):
    APPROVE = "approve"
    OVERRIDE = "override"              # choose a non-recommended option
    REJECT = "reject"
    REQUEST_REANALYSIS = "request_reanalysis"
    RESOLVE = "resolve"


class Decision(BaseModel):
    type: DecisionType
    controller: str
    option_id: Optional[str] = None
    excluded_action_ids: list[str] = Field(default_factory=list)
    reason: Optional[str] = None


class AuditEntry(BaseModel):
    at: datetime = Field(default_factory=utcnow)
    incident_id: str
    actor: str                          # "system", "agent:<name>", "controller:<name>"
    action: str
    details: dict[str, Any] = Field(default_factory=dict)


class Incident(BaseModel):
    id: str = Field(default_factory=lambda: new_id("INC"))
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    state: IncidentState
    title: str
    severity: Severity
    location: Optional[str] = None
    asset_id: Optional[str] = None
    segment: Optional[str] = None
    event_ids: list[str] = Field(default_factory=list)
    plans: list[PlanVersion] = Field(default_factory=list)
    approved_plan_version: Optional[int] = None
    approved_option_id: Optional[str] = None
    escalated: bool = False
    replan_pending: bool = False

    @property
    def current_plan(self) -> Optional[PlanVersion]:
        return self.plans[-1] if self.plans else None


# ---------------------------------------------------------------------------
# Execution artefacts
# ---------------------------------------------------------------------------

class StaffTask(BaseModel):
    id: str = Field(default_factory=lambda: new_id("TSK"))
    incident_id: str
    plan_version: int
    action_id: Optional[str] = None
    role: str
    station: Optional[str] = None
    title: str
    detail: str
    order: int
    depends_on: list[str] = Field(default_factory=list)
    status: Literal["blocked", "sent", "acknowledged", "done", "escalated"] = "blocked"
    created_at: datetime = Field(default_factory=utcnow)
    sent_at: Optional[datetime] = None
    acknowledged_at: Optional[datetime] = None


class RebookingOffer(BaseModel):
    id: str = Field(default_factory=lambda: new_id("OFR"))
    incident_id: str
    booking_id: str
    passenger_id: str
    keep_legs: list[str] = Field(default_factory=list)   # legs before the disruption point (unchanged)
    legs: list[str]                                       # replacement legs offered
    mode_summary: str
    est_arrival: datetime
    is_assigned: bool = False          # the option the plan already assigned
    status: Literal["open", "accepted", "expired", "unavailable"] = "open"


class Notification(BaseModel):
    id: str = Field(default_factory=lambda: new_id("NTF"))
    incident_id: str
    recipient_type: Literal["passenger", "staff"]
    recipient_id: str
    channel: str
    language: str
    subject: str
    body: str
    offer_ids: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utcnow)
    delivery_status: Literal["queued", "delivered", "failed"] = "queued"
    source: Literal["rules", "llm"] = "rules"
