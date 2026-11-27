from datetime import datetime, timezone

import pytest

from app.domain import ActionType, FeedEvent, FeedKind, Mode, PlanAction
from app.engines.detection import assess
from app.engines.impact import analyze
from app.engines.recovery import RecoveryContext, generate_options, validate_option
from app.engines.triage import build_work_order, estimate_repair
from app.seed import MCT_MIN, generate

from .conftest import OPS_DATE


def T(h, m=0):
    return datetime(OPS_DATE.year, OPS_DATE.month, OPS_DATE.day, h, m, tzinfo=timezone.utc)


def storm(received=T(13, 0), source="met-office-sim", intensity=0.85):
    return FeedEvent(kind=FeedKind.WEATHER, source=source, location="LON", phenomenon="thunderstorm",
                     intensity=intensity, window_start=T(13, 30), window_end=T(17, 30), received_at=received)


# ------------------------------------------------------------------ seed
def test_seed_is_deterministic_and_consistent():
    a, b = generate(OPS_DATE, 42), generate(OPS_DATE, 42)
    assert [s.model_dump() for s in a.services.values()] == [s.model_dump() for s in b.services.values()]
    assert 50 <= len(a.services) <= 100
    for s in a.services.values():
        assert 0 < s.booked <= s.capacity
        assert s.sched_arr > s.sched_dep
    for bk in a.bookings.values():
        legs = [a.services[x] for x in bk.legs]
        for x, y in zip(legs, legs[1:]):
            assert x.destination == y.origin
            assert (y.sched_dep - x.sched_arr).total_seconds() / 60 >= MCT_MIN
    booked = {sid: 0 for sid in a.services}
    for bk in a.bookings.values():
        for sid in bk.legs:
            booked[sid] += 1
    assert all(booked[s.id] == s.booked for s in a.services.values())
    for p in a.pairings.values():
        first, last = a.services[p.services[0]], a.services[p.services[-1]]
        duty = (last.sched_arr - first.sched_dep).total_seconds() / 60 + p.report_offset_min + p.release_offset_min
        assert duty <= p.max_duty_min, p.id


# ------------------------------------------------------------------ detection
def test_low_trust_weather_needs_corroboration(store):
    a = assess(storm(source="open-meteo", intensity=0.75), [], store)
    assert a.is_genuine and a.detection_confidence < 0.6
    dep = next(s for s in store.services.values() if s.origin == "LON" and s.mode == Mode.FLIGHT)
    status = FeedEvent(kind=FeedKind.SERVICE_STATUS, source="ops-status", service_id=dep.id,
                       reported_status="delayed", reported_delay_min=40, received_at=T(13, 5))
    a2 = assess(storm(source="open-meteo", intensity=0.75), [status], store)
    assert a2.detection_confidence > a.detection_confidence
    assert any(c.startswith("status:") for c in a2.corroborating_sources)


def test_irrelevant_events_ignored(store):
    assert assess(FeedEvent(kind=FeedKind.ASSET_HEALTH, source="scada", asset_id="SIG-WC1-01", health=0.95,
                            asset_status="ok"), [], store) is None
    assert assess(FeedEvent(kind=FeedKind.ASSET_HEALTH, source="scada", asset_id="NOPE"), [], store) is None
    light = assess(FeedEvent(kind=FeedKind.WEATHER, source="met-office-sim", location="LON", phenomenon="wind",
                             intensity=0.2, capacity_factor=0.95), [], store)
    assert light.is_genuine is False


# ------------------------------------------------------------------ triage
def test_repair_estimates(store):
    asset = store.assets["SIG-WC1-01"]           # has a fault history -> wider tail
    p50, p90, conf = estimate_repair(asset, "SIG_TRACK_CIRCUIT", T(9))
    assert p90 > p50 > 0 and 0 < conf < 1
    p50b, p90b, confb = estimate_repair(asset, "SIG_TRACK_CIRCUIT", T(9), eta_override=T(14))
    assert p50b == 300 and p90b >= p50b and confb == 0.85
    wo = build_work_order(store.assets["SW-HS1-01"], None, T(9), severity=assess(
        FeedEvent(kind=FeedKind.ASSET_HEALTH, source="scada", asset_id="SW-HS1-01", asset_status="failed"),
        [], store).severity)
    assert wo.fault_code == "SW_POINT_FAIL" and wo.repair_window_end_p90 >= wo.repair_window_end_p50


# ------------------------------------------------------------------ impact
def test_storm_impact_cascades(store):
    rep, effects = analyze(assess(storm(), [], store), store)
    s = rep.summary
    assert s["knock_on"] > 0, "delays must propagate along aircraft rotations"
    assert s["services_cancelled"] > 0
    assert s["pax_missed_connection"] > 0
    assert s["crew_duty_breaches"] >= 1
    # Knock-on cancellations only where the aircraft never arrived.
    for sid, eff in effects.items():
        if eff.cause == "knock_on" and eff.cancelled:
            unit = store.services[sid].tail_or_unit
            seq = store.services_by_unit[unit]
            prev = seq[seq.index(sid) - 1]
            assert effects.get(prev) and effects[prev].cancelled


def test_rail_failure_only_hits_segment(store):
    a = assess(FeedEvent(kind=FeedKind.ASSET_HEALTH, source="scada", asset_id="SIG-WC1-01", health=0.1,
                         asset_status="failed", received_at=T(9, 40)), [], store)
    rep, _ = analyze(a, store)
    assert rep.services and all("SEG-WC1" in store.services[s.service_id].segments for s in rep.services)


# ------------------------------------------------------------------ recovery
@pytest.fixture
def storm_ctx(store):
    a = assess(storm(), [], store)
    rep, eff = analyze(a, store)
    return RecoveryContext(store, a, rep, eff, T(13))


def test_options_are_valid_and_differ(storm_ctx):
    opts = generate_options(storm_ctx)
    assert len(opts) >= 2
    assert len({o.code for o in opts}) == len(opts)
    for o in opts:
        assert validate_option(storm_ctx, o) == []
        assert o.metrics.pax_reaccommodated + o.metrics.pax_unaccommodated == o.metrics.pax_disrupted
        assert 0 <= o.confidence.total <= 1
        c = o.confidence
        assert abs(c.total - (0.3 * c.detection + 0.35 * c.feasibility + 0.2 * c.estimate_certainty
                              + 0.15 * c.model_assessment)) < 0.011
    assert opts == sorted(opts, key=lambda o: -o.utility)
    # Each disrupted booking is handled exactly once per option.
    for o in opts:
        seen = [b for a in o.actions for b in a.booking_ids]
        assert len(seen) == len(set(seen))


def test_unaccompanied_minors_never_on_partner(storm_ctx):
    for o in generate_options(storm_ctx):
        for a in o.actions:
            if any(storm_ctx.store.services[s].operator == "PZ" for s in a.to_services if s in storm_ctx.store.services):
                assert not any(storm_ctx.store.passengers[p].unaccompanied_minor for p in a.passenger_ids)


def test_validator_catches_overbooking(storm_ctx):
    opt = generate_options(storm_ctx)[0]
    full = min((s for s in storm_ctx.store.services.values() if s.mode != Mode.BUS), key=lambda s: s.seats_free)
    pax = list(storm_ctx.store.passengers)[:full.seats_free + 10]
    opt.actions.append(PlanAction(type=ActionType.REBOOK, description="bad", passenger_ids=pax,
                                  to_services=[full.id], from_service=full.id))
    assert any("capacity exceeded" in v for v in validate_option(storm_ctx, opt))


def test_crew_breach_gets_reserve(storm_ctx):
    opts = generate_options(storm_ctx)
    for o in opts:
        assert o.metrics.crew_breaches_resolved == o.metrics.crew_breaches_total >= 1
        assert any(a.type == ActionType.RESERVE_CREW for a in o.actions)
