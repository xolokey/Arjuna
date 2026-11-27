"""Infrastructure fault triage: probable cause, repair-window estimate, work order."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from ..domain import Asset, Severity, WorkOrder


@dataclass(frozen=True)
class FaultProfile:
    probable_cause: str
    team: str
    parts: tuple[str, ...]
    p50_min: int
    p90_min: int


# Mean-time-to-repair table (minutes include mobilisation of the field team).
FAULTS: dict[str, FaultProfile] = {
    "SIG_TRACK_CIRCUIT": FaultProfile("Track-circuit failure (insulated rail joint / bonding)", "Signalling S&T team",
                                      ("track circuit receiver", "IRJ kit"), 120, 240),
    "SIG_POWER": FaultProfile("Loss of signalling power supply", "Signalling S&T team + power engineer",
                              ("signal power module",), 90, 180),
    "SIG_LAMP": FaultProfile("Signal head lamp/LED failure", "Signalling S&T team", ("LED signal head",), 45, 90),
    "SW_POINT_FAIL": FaultProfile("Points failed to detect (obstruction or motor fault)", "Track & points team",
                                  ("point motor", "detection rods"), 90, 210),
    "OLE_DAMAGE": FaultProfile("Overhead line equipment damage", "OLE emergency team",
                               ("contact wire", "dropper set"), 240, 480),
    "RWY_SURFACE_DAMAGE": FaultProfile("Runway surface damage / FOD", "Airfield maintenance",
                                       ("asphalt patch kit",), 90, 180),
    "RWY_LIGHTING": FaultProfile("Runway edge/centreline lighting circuit failure", "Airfield electrical team",
                                 ("CCR regulator", "light fittings"), 120, 240),
    "ILS_GS_FAULT": FaultProfile("ILS glide-slope transmitter fault", "Navaids engineering",
                                 ("GS transmitter card",), 180, 360),
    "JB_HYDRAULIC": FaultProfile("Jet-bridge hydraulic failure", "Ground equipment team", ("hydraulic pump",), 60, 120),
    "SIG-LOSS-OF-DETECTION": FaultProfile("Loss of train detection (track circuit / axle counter fault)",
                                          "Signalling S&T team", ("track circuit receiver", "axle counter head"), 120, 240),
    "ENGINE_CHECK": FaultProfile("Aircraft engine check failed (unscheduled maintenance)", "Line maintenance engineers",
                                 ("borescope inspection kit",), 180, 360),
}

DEFAULT_BY_KIND = {
    "signal": "SIG_TRACK_CIRCUIT", "switch": "SW_POINT_FAIL", "power": "OLE_DAMAGE",
    "runway": "RWY_SURFACE_DAMAGE", "ils": "ILS_GS_FAULT", "jet_bridge": "JB_HYDRAULIC",
}


def resolve_fault(asset: Asset, fault_code: str | None) -> tuple[str, FaultProfile, bool]:
    """Return (fault_code, profile, known) — known=False when we fell back to a default."""
    if fault_code and fault_code in FAULTS:
        return fault_code, FAULTS[fault_code], True
    code = DEFAULT_BY_KIND.get(asset.kind, "SIG_TRACK_CIRCUIT")
    return code, FAULTS[code], False


def estimate_repair(asset: Asset, fault_code: str | None, start: datetime,
                    eta_override: datetime | None = None) -> tuple[int, int, float]:
    """(p50_min, p90_min, confidence)."""
    code, prof, known = resolve_fault(asset, fault_code)
    p50, p90 = prof.p50_min, prof.p90_min
    confidence = 0.8 if known else 0.55
    # Chronic asset: a previous similar fault widens the tail.
    if asset.fault_history:
        p90 = int(p90 * 1.2)
        confidence -= 0.05
    if eta_override is not None:
        p50 = max(15, int((eta_override - start).total_seconds() // 60))
        p90 = max(p90 if p90 > p50 else 0, int(p50 * 1.3))
        confidence = 0.85   # field team estimate is the best information we have
    return p50, p90, round(confidence, 2)


def build_work_order(asset: Asset, fault_code: str | None, start: datetime, severity: Severity,
                     eta_override: datetime | None = None) -> WorkOrder:
    code, prof, _ = resolve_fault(asset, fault_code)
    p50, p90, conf = estimate_repair(asset, fault_code, start, eta_override)
    return WorkOrder(
        asset_id=asset.id, fault_code=code, probable_cause=prof.probable_cause,
        recommended_team=prof.team, parts=list(prof.parts), priority=severity,
        repair_p50_min=p50, repair_p90_min=p90, repair_window_start=start,
        repair_window_end_p50=start + timedelta(minutes=p50),
        repair_window_end_p90=start + timedelta(minutes=p90), confidence=conf,
    )
