"""Rule-based disruption detection and corroboration.

Turns one feed event (plus recent history) into a DisruptionAssessment with a
severity and a detection confidence. Sources corroborate each other: a weather
warning is far more credible when flights at that airport are already reporting
delays, and an asset alarm is more credible when trains on that segment stall.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Iterable, Optional

from ..domain import DisruptionAssessment, FeedEvent, FeedKind, Mode, Severity
from ..store import OpsStore
from .triage import estimate_repair

SOURCE_TRUST = {
    "simulator": 0.55, "met-office-sim": 0.6, "open-meteo": 0.5,
    "scada": 0.7, "asset-telemetry": 0.65, "ops-status": 0.6, "field-team": 0.85,
    # source names used in the Supabase feed_events
    "weather": 0.5, "met_office": 0.6, "asset_health": 0.65, "operations": 0.6,
}
CORROBORATION_WINDOW = timedelta(hours=2)


def _weather_capacity(phenomenon: str, intensity: float) -> float:
    if phenomenon == "thunderstorm":
        return 0.0 if intensity >= 0.7 else 0.5
    if phenomenon == "snow":
        return 0.3 if intensity >= 0.6 else 0.6
    if phenomenon == "fog":
        return 0.4 if intensity >= 0.7 else 0.7
    if phenomenon == "wind":
        return 0.4 if intensity >= 0.7 else 0.75
    if phenomenon == "ice":
        return 0.3
    return 1.0


def _severity(capacity_factor: float, window_min: float, high_criticality: bool = True) -> Severity:
    if capacity_factor <= 0.05 and window_min >= 120 and high_criticality:
        return Severity.P1
    if capacity_factor <= 0.4:
        return Severity.P2
    if capacity_factor <= 0.75:
        return Severity.P3
    return Severity.P4


def _related(ev: FeedEvent, other: FeedEvent, store: OpsStore, segment: Optional[str]) -> bool:
    if other.id == ev.id:
        return False
    if abs((other.received_at - ev.received_at).total_seconds()) > CORROBORATION_WINDOW.total_seconds():
        return False
    if other.kind == FeedKind.SERVICE_STATUS and other.service_id in store.services:
        svc = store.services[other.service_id]
        if (other.reported_delay_min or 0) < 15 and other.reported_status != "cancelled":
            return False
        if segment:
            return segment in svc.segments
        return ev.location in (svc.origin, svc.destination) and svc.mode == Mode.FLIGHT
    if other.kind == ev.kind == FeedKind.WEATHER:
        return other.location == ev.location and other.source != ev.source
    if other.kind == ev.kind == FeedKind.ASSET_HEALTH:
        return other.asset_id == ev.asset_id
    return False


def corroborate(ev: FeedEvent, recent: Iterable[FeedEvent], store: OpsStore,
                segment: Optional[str] = None) -> tuple[float, list[str]]:
    bonus, sources = 0.0, []
    status_hits = 0
    for other in recent:
        if not _related(ev, other, store, segment):
            continue
        if other.kind == FeedKind.SERVICE_STATUS:
            if status_hits < 2:
                bonus += 0.15
                status_hits += 1
                sources.append(f"status:{other.service_id}")
        elif other.kind == FeedKind.WEATHER:
            bonus += 0.2
            sources.append(f"weather:{other.source}")
        else:
            bonus += 0.1
            sources.append(f"telemetry:{other.source}")
    return bonus, sources


def assess(ev: FeedEvent, recent: list[FeedEvent], store: OpsStore,
           now: Optional[datetime] = None) -> Optional[DisruptionAssessment]:
    """Return an assessment, or None if the event carries no disruption signal."""
    now = now or ev.received_at
    trust = SOURCE_TRUST.get(ev.source, 0.5)

    if ev.kind == FeedKind.WEATHER:
        if not ev.location or ev.location not in store.cities or not ev.phenomenon:
            return None
        intensity = ev.intensity if ev.intensity is not None else 0.5
        cap = ev.capacity_factor if ev.capacity_factor is not None else _weather_capacity(ev.phenomenon, intensity)
        start = ev.window_start or now
        end = ev.window_end or start + timedelta(hours=2)
        window_min = (end - start).total_seconds() / 60
        bonus, sources = corroborate(ev, recent, store)
        conf = min(0.99, trust + bonus + (0.1 if intensity >= 0.8 else 0.0))
        sev = _severity(cap, window_min)
        material = cap < 0.85
        return DisruptionAssessment(
            disruption_type="airport_capacity" if material else "minor", location=ev.location,
            capacity_factor=cap, window_start=start, window_end=end, severity=sev,
            detection_confidence=round(conf, 2), corroborating_sources=sources, is_genuine=material,
            reasoning=(f"{ev.phenomenon} (intensity {intensity:.1f}) at {ev.location}: airport capacity "
                       f"reduced to {int(cap * 100)}% from {start:%H:%M} to {end:%H:%M} UTC. "
                       f"Source '{ev.source}' trust {trust:.2f}; {len(sources)} corroborating signal(s)."),
        )

    if ev.kind == FeedKind.ASSET_HEALTH:
        asset = store.assets.get(ev.asset_id or "")
        if asset is None:
            return None
        # "under_repair" with a new ETA (field-team update) means the asset is still out of service.
        failed = (ev.asset_status in ("failed", "under_repair")
                  or (ev.health is not None and ev.health < 0.3))
        degraded = ev.asset_status == "degraded" or (ev.health is not None and ev.health < 0.6)
        if not (failed or degraded):
            return None
        p50, p90, _ = estimate_repair(asset, ev.fault_code, now, ev.repair_eta)
        start, end = now, now + timedelta(minutes=p50)
        bonus, sources = corroborate(ev, recent, store, segment=asset.segment)
        conf = min(0.99, trust + bonus + (0.1 if failed else 0.0))
        high = asset.criticality == "high"
        if asset.kind in ("signal", "switch", "power"):
            cap = 0.0 if failed else 0.5
            sev = _severity(cap, p50, high)
            return DisruptionAssessment(
                disruption_type="rail_segment_failure", location=asset.location, asset_id=asset.id,
                segment=asset.segment, capacity_factor=cap, window_start=start, window_end=end,
                severity=sev, detection_confidence=round(conf, 2), corroborating_sources=sources,
                is_genuine=True,
                reasoning=(f"{asset.kind} {asset.id} on {asset.segment} reported "
                           f"{'FAILED' if failed else 'degraded'}"
                           f"{f' (health {ev.health})' if ev.health is not None else ''}; line capacity "
                           f"{int(cap * 100)}% until est. repair {end:%H:%M} UTC (p90 +{p90 - p50} min)."),
            )
        if asset.kind in ("runway", "ils"):
            n_rwy = sum(1 for a in store.assets.values() if a.kind == "runway" and a.location == asset.location)
            if asset.kind == "runway":
                cap = (n_rwy - 1) / n_rwy if failed else 0.85
            else:
                cap = 0.7 if failed else 0.9
            material = cap < 0.85
            return DisruptionAssessment(
                disruption_type="runway_failure" if material else "minor", location=asset.location,
                asset_id=asset.id, capacity_factor=round(cap, 2), window_start=start, window_end=end,
                severity=_severity(cap, p50, high), detection_confidence=round(conf, 2),
                corroborating_sources=sources, is_genuine=material,
                reasoning=(f"{asset.kind} {asset.id} at {asset.location} {'failed' if failed else 'degraded'}; "
                           f"{n_rwy} runway(s) at airport, capacity {int(cap * 100)}% until ~{end:%H:%M} UTC."),
            )
        # Low-criticality equipment (e.g. jet bridge): handled by a work order, no network plan.
        return DisruptionAssessment(
            disruption_type="minor", location=asset.location, asset_id=asset.id, capacity_factor=1.0,
            window_start=start, window_end=end, severity=Severity.P4, detection_confidence=round(conf, 2),
            corroborating_sources=sources, is_genuine=False,
            reasoning=f"{asset.kind} {asset.id} fault has no network capacity impact; maintenance only.",
        )

    if ev.kind == FeedKind.SERVICE_STATUS:
        svc = store.services.get(ev.service_id or "")
        if svc is None:
            return None
        cancelled = ev.reported_status == "cancelled"
        delay = ev.reported_delay_min or 0
        if not cancelled and delay < 60:
            return None
        start = svc.sched_dep
        end = svc.sched_dep + timedelta(minutes=delay if not cancelled else 0)
        return DisruptionAssessment(
            disruption_type="service_failure", location=svc.origin, capacity_factor=1.0,
            service_id=svc.id, service_cancelled=cancelled,
            window_start=start, window_end=max(end, start), severity=Severity.P3 if cancelled else Severity.P4,
            detection_confidence=round(min(0.99, trust + 0.15), 2), corroborating_sources=[],
            is_genuine=True,
            reasoning=(f"{svc.id} {svc.origin}->{svc.destination} reported "
                       f"{'CANCELLED' if cancelled else f'delayed {delay} min'} by '{ev.source}'"
                       f"{': ' + ev.note if ev.note else ''}."),
        )
    return None
