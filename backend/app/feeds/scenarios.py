"""Scripted, replayable feed scenarios for demos and tests.

Each step is (seconds after start, FeedEvent). Event timestamps live on the
simulated ops day so the schedule, impact and offers line up.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta, timezone
from typing import Callable

from ..domain import FeedEvent, FeedKind, Mode
from ..store import OpsStore

log = logging.getLogger("scenarios")
Step = tuple[float, FeedEvent]


def _t(store: OpsStore, hh: int, mm: int = 0) -> datetime:
    return datetime.combine(store.ops_date, time(hh, mm), tzinfo=timezone.utc)


def _first_departure(store: OpsStore, origin: str, after: datetime, mode: Mode, segment: str | None = None) -> str:
    cands = sorted((s for s in store.services.values()
                    if s.origin == origin and s.mode == mode and s.sched_dep >= after
                    and (segment is None or segment in s.segments)), key=lambda s: s.sched_dep)
    return cands[0].id


def storm_hub(store: OpsStore) -> list[Step]:
    """Thunderstorm closes LON hub 13:30-17:30. A low-trust forecast is corroborated by live delays."""
    delayed = _first_departure(store, "LON", _t(store, 13, 0), Mode.FLIGHT)
    return [
        (0, FeedEvent(kind=FeedKind.WEATHER, source="open-meteo", location="LON", phenomenon="thunderstorm",
                      intensity=0.75, window_start=_t(store, 13, 30), window_end=_t(store, 17, 30),
                      received_at=_t(store, 13, 0), note="Convective cells approaching from SW")),
        (2, FeedEvent(kind=FeedKind.SERVICE_STATUS, source="ops-status", service_id=delayed, reported_status="delayed",
                      reported_delay_min=35, received_at=_t(store, 13, 5), note="ATC flow restriction")),
        (4, FeedEvent(kind=FeedKind.WEATHER, source="met-office-sim", location="LON", phenomenon="thunderstorm",
                      intensity=0.85, window_start=_t(store, 13, 30), window_end=_t(store, 17, 30),
                      received_at=_t(store, 13, 8), note="Amber warning: thunderstorms, lightning, hail")),
    ]


def rail_signal_failure(store: OpsStore) -> list[Step]:
    """Track-circuit failure on SEG-WC1 (London - Manchester corridor)."""
    train = _first_departure(store, "LON", _t(store, 9, 0), Mode.TRAIN, "SEG-WC1")
    return [
        (0, FeedEvent(kind=FeedKind.ASSET_HEALTH, source="asset-telemetry", asset_id="SIG-WC1-01", health=0.1,
                      asset_status="failed", fault_code="SIG_TRACK_CIRCUIT", received_at=_t(store, 9, 40),
                      note="Track circuit showing occupied with no train")),
        (2, FeedEvent(kind=FeedKind.SERVICE_STATUS, source="ops-status", service_id=train, reported_status="delayed",
                      reported_delay_min=25, received_at=_t(store, 9, 45), note="Held at signal")),
    ]


def rail_repair_extended(store: OpsStore) -> list[Step]:
    """Field team reports the SEG-WC1 repair will take until 14:30 (run after rail_signal_failure)."""
    return [
        (0, FeedEvent(kind=FeedKind.ASSET_HEALTH, source="field-team", asset_id="SIG-WC1-01",
                      asset_status="under_repair", fault_code="SIG_TRACK_CIRCUIT", repair_eta=_t(store, 14, 30),
                      received_at=_t(store, 10, 30), note="Damaged cable found; replacement needed")),
    ]


def rail_restored(store: OpsStore) -> list[Step]:
    return [(0, FeedEvent(kind=FeedKind.ASSET_HEALTH, source="field-team", asset_id="SIG-WC1-01", health=1.0,
                          asset_status="ok", received_at=_t(store, 14, 20), note="Signal tested and back in use"))]


def false_alarm(store: OpsStore) -> list[Step]:
    """Uncorroborated low-trust fog forecast at EDI: stays on WATCH, then dismissed."""
    return [(0, FeedEvent(kind=FeedKind.WEATHER, source="open-meteo", location="EDI", phenomenon="fog",
                          intensity=0.75, window_start=_t(store, 7, 0), window_end=_t(store, 9, 0),
                          received_at=_t(store, 6, 30)))]


def runway_failure(store: OpsStore) -> list[Step]:
    return [(0, FeedEvent(kind=FeedKind.ASSET_HEALTH, source="scada", asset_id="RWY-LON-27R", health=0.2,
                          asset_status="failed", fault_code="RWY_LIGHTING", received_at=_t(store, 16, 0),
                          note="Centreline lighting circuit tripped"))]


def jet_bridge(store: OpsStore) -> list[Step]:
    return [(0, FeedEvent(kind=FeedKind.ASSET_HEALTH, source="scada", asset_id="JB-LON-A12", health=0.1,
                          asset_status="failed", fault_code="JB_HYDRAULIC", received_at=_t(store, 11, 0)))]


SCENARIOS: dict[str, tuple[str, Callable[[OpsStore], list[Step]]]] = {
    "storm_hub": ("Thunderstorm closes LON hub 13:30-17:30 (forecast corroborated by live delays)", storm_hub),
    "rail_signal_failure": ("Signal failure blocks London-Manchester rail corridor", rail_signal_failure),
    "rail_repair_extended": ("Field team extends SEG-WC1 repair to 14:30 (triggers re-plan)", rail_repair_extended),
    "rail_restored": ("SEG-WC1 signal back in service", rail_restored),
    "false_alarm": ("Uncorroborated fog forecast at EDI (dismissed after watch window)", false_alarm),
    "runway_failure": ("Runway 27R lighting failure at LON (capacity reduced)", runway_failure),
    "jet_bridge": ("Jet-bridge fault: maintenance work order only, no network impact", jet_bridge),
}


# ---------------------------------------------------------------------------- scenarios on the Supabase network
def _first_on_segment(store: OpsStore, segment: str, after: datetime) -> str:
    cands = sorted((s for s in store.services.values() if segment in s.segments and s.sched_dep >= after),
                   key=lambda s: s.sched_dep)
    return cands[0].id


def signal_fault_bhm_cre(store: OpsStore) -> list[Step]:
    """SIG-204 loses train detection on Birmingham - Crewe; a held Pennine Rail train confirms it."""
    train = _first_on_segment(store, "BHM-CRE", _t(store, 8, 30))
    return [
        (0, FeedEvent(kind=FeedKind.ASSET_HEALTH, source="asset-telemetry", asset_id="SIG-204", health=0.1,
                      asset_status="failed", fault_code="SIG-LOSS-OF-DETECTION", received_at=_t(store, 9, 0),
                      note="Loss of train detection between Birmingham and Crewe")),
        (2, FeedEvent(kind=FeedKind.SERVICE_STATUS, source="ops-status", service_id=train, reported_status="delayed",
                      reported_delay_min=25, received_at=_t(store, 9, 5), note="Held at SIG-204")),
    ]


def signal_repair_extended(store: OpsStore) -> list[Step]:
    """Engineers report the SIG-204 repair will take until 15:30 (run after signal_fault_bhm_cre)."""
    return [(0, FeedEvent(kind=FeedKind.ASSET_HEALTH, source="field-team", asset_id="SIG-204",
                          asset_status="under_repair", fault_code="SIG-LOSS-OF-DETECTION", repair_eta=_t(store, 15, 30),
                          received_at=_t(store, 10, 30), note="Cable damage found; replacement needed"))]


def signal_restored(store: OpsStore) -> list[Step]:
    return [(0, FeedEvent(kind=FeedKind.ASSET_HEALTH, source="field-team", asset_id="SIG-204", health=1.0,
                          asset_status="ok", received_at=_t(store, 15, 0), note="Signal tested and back in use"))]


def thunderstorm_lhr(store: OpsStore) -> list[Step]:
    """Thunderstorm closes Heathrow runways 14:00-17:00: forecast on watch until delays and the Met Office confirm."""
    delayed = _first_departure(store, "LON", _t(store, 13, 0), Mode.FLIGHT)
    return [
        (0, FeedEvent(kind=FeedKind.WEATHER, source="open-meteo", location="LON", phenomenon="thunderstorm",
                      intensity=0.75, window_start=_t(store, 14, 0), window_end=_t(store, 17, 0),
                      received_at=_t(store, 13, 30), note="Convective cells approaching Heathrow")),
        (2, FeedEvent(kind=FeedKind.SERVICE_STATUS, source="ops-status", service_id=delayed, reported_status="delayed",
                      reported_delay_min=35, received_at=_t(store, 13, 35), note="ATC flow restriction")),
        (4, FeedEvent(kind=FeedKind.WEATHER, source="met-office-sim", location="LON", phenomenon="thunderstorm",
                      intensity=0.85, window_start=_t(store, 14, 0), window_end=_t(store, 17, 0),
                      received_at=_t(store, 13, 40), note="Regional radar confirms storm over Heathrow")),
    ]


def aircraft_unserviceable_sl201(store: OpsStore) -> list[Step]:
    """Aircraft G-DM02 fails its engine check: SL201 Heathrow - Edinburgh cancelled."""
    return [(0, FeedEvent(kind=FeedKind.SERVICE_STATUS, source="ops-status", service_id="SL201",
                          reported_status="cancelled", received_at=_t(store, 6, 0),
                          note="G-DM02 unserviceable: engine check"))]


def fog_edi_false_alarm(store: OpsStore) -> list[Step]:
    return [(0, FeedEvent(kind=FeedKind.WEATHER, source="open-meteo", location="EDI", phenomenon="fog",
                          intensity=0.75, window_start=_t(store, 7, 0), window_end=_t(store, 9, 0),
                          received_at=_t(store, 6, 30)))]


def runway_failure_man(store: OpsStore) -> list[Step]:
    return [(0, FeedEvent(kind=FeedKind.ASSET_HEALTH, source="scada", asset_id="RWY-MAN-05L", health=0.2,
                          asset_status="failed", fault_code="RWY_LIGHTING", received_at=_t(store, 16, 0),
                          note="Centreline lighting circuit tripped"))]


def gate_fault_lhr(store: OpsStore) -> list[Step]:
    return [(0, FeedEvent(kind=FeedKind.ASSET_HEALTH, source="scada", asset_id="GATE-LHR-A12", health=0.1,
                          asset_status="failed", fault_code="JB_HYDRAULIC", received_at=_t(store, 11, 0)))]


DB_SCENARIOS: dict[str, tuple[str, Callable[[OpsStore], list[Step]]]] = {
    "signal_fault_bhm_cre": ("SIG-204 signal fault blocks Birmingham - Crewe (09:00)", signal_fault_bhm_cre),
    "signal_repair_extended": ("Engineers extend the SIG-204 repair to 15:30 (triggers re-plan)", signal_repair_extended),
    "thunderstorm_lhr": ("Thunderstorm closes Heathrow 14:00-17:00 (forecast confirmed by delays)", thunderstorm_lhr),
    "signal_restored": ("SIG-204 back in service (15:00), then resolve", signal_restored),
    "aircraft_unserviceable_sl201": ("G-DM02 unserviceable: SL201 Heathrow - Edinburgh cancelled", aircraft_unserviceable_sl201),
    "fog_edi_false_alarm": ("Uncorroborated fog forecast at Edinburgh (dismissed after watch window)", fog_edi_false_alarm),
    "runway_failure_man": ("Runway 05L lighting failure at Manchester (capacity reduced)", runway_failure_man),
    "gate_fault_lhr": ("Gate A12 fault at Heathrow: work order only, no network impact", gate_fault_lhr),
}


def scenarios_for(store: OpsStore) -> dict[str, tuple[str, Callable[[OpsStore], list[Step]]]]:
    """Scenarios that match the loaded world: the database network or the generated demo network."""
    return DB_SCENARIOS if getattr(store, "refs", None) is not None else SCENARIOS


async def run_scenario(name: str, store: OpsStore, submit, speed: float = 1.0) -> int:
    steps = scenarios_for(store)[name][1](store)
    start = asyncio.get_running_loop().time()
    for delay, ev in steps:
        wait = start + delay / max(speed, 0.01) - asyncio.get_running_loop().time()
        if wait > 0:
            await asyncio.sleep(wait)
        await submit(ev)
    return len(steps)
