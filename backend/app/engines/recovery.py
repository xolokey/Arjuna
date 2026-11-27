"""Recovery plan generation under cost, inventory and transit-rule constraints.

Each strategy (A/B/C/D) is solved greedily against its *own copy* of seat
inventory, priority parties first, keeping travelling parties together:

  A  Protect on own network     — same operator & mode, cheapest, slowest
  B  Reroute incl. partner      — adds partner flights and air<->rail swaps
  C  Alternate mode             — rail for flight pax, coaches (bus bridge)
  D  Hold connections           — only when there are missed connections;
                                   hold outbound flights <= 30 min, rest as A

All options share the crew-recovery step (reserve crews, else cancellation).
`validate_option` independently re-checks every constraint.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Optional

from ..domain import (
    ActionType, ConfidenceBreakdown, DisruptionAssessment, ImpactReport, Mode,
    OptionMetrics, PlanAction, RecoveryOption, Service, WorkOrder, new_id,
)
from ..seed import MCT_MIN
from ..store import OpsStore
from .impact import Effect, eff_times

# --- cost model (EUR) --------------------------------------------------------
COST_REBOOK_OWN = 25
COST_PARTNER_SEAT = 180
COST_RAIL_SEAT = 60
COST_AIR_FOR_RAIL_PAX = 120
COST_COACH = 1800
COACH_SEATS = 50
COST_HOTEL = 120
COST_MEAL = 15
COST_RESERVE_CREW = 900
COST_HOLD_FIXED = 500
COST_HOLD_PER_PAX_MIN = 0.3
COMP_FLIGHT = 250          # delay >= 3h or cancellation (simplified EU261)
COMP_RAIL_60 = 20
COMP_RAIL_120 = 40
MAX_HOLD_MIN = 30
COACH_MOBILISE_MIN = 60
MAX_COACH_ROAD_MIN = 420
OVERNIGHT_DELAY_MIN = 16 * 60   # stranded until first service next morning

PRIORITY_WEIGHT = {"UM": 100, "MEDICAL": 80, "PRM": 60, "PREMIUM": 20}


@dataclass
class Party:
    key: str
    booking_ids: list[str]
    pax_ids: list[str]
    legs: list[str]
    disrupted_leg: str
    from_loc: str
    to_loc: str
    available_at: datetime
    orig_final_arr: datetime
    mode: Mode
    priority: int
    has_um: bool
    has_prm: bool
    reason: str

    @property
    def size(self) -> int:
        return len(self.pax_ids)


@dataclass
class Itinerary:
    legs: list[str]
    dep: datetime
    arr: datetime
    kind: str                      # "own", "partner", "rail", "air", "coach"
    cost_per_pax: float


@dataclass
class Plan:
    """Working state for one option."""
    inventory: dict[str, int]
    assignments: list[tuple[Party, Itinerary]] = field(default_factory=list)
    unaccommodated: list[Party] = field(default_factory=list)
    protected_by_hold: list[Party] = field(default_factory=list)
    holds: dict[str, int] = field(default_factory=dict)
    coaches: dict[tuple, dict] = field(default_factory=dict)
    actions: list[PlanAction] = field(default_factory=list)
    crew_resolved: int = 0
    crew_breaches: int = 0
    cancelled_services: list[str] = field(default_factory=list)
    cost: float = 0.0


class RecoveryContext:
    def __init__(self, store: OpsStore, assessment: DisruptionAssessment, impact: ImpactReport,
                 effects: dict[str, Effect], now: datetime, work_order: Optional[WorkOrder] = None):
        self.store, self.a, self.impact, self.effects = store, assessment, impact, effects
        self.now, self.work_order = now, work_order
        self.by_origin: dict[str, list[Service]] = defaultdict(list)
        for s in store.services.values():
            if s.mode == Mode.BUS:
                continue
            dep, _, cancelled = eff_times(s.id, effects, store)
            if not cancelled and s.status not in ("cancelled", "departed", "arrived"):
                self.by_origin[s.origin].append(s)
        for lst in self.by_origin.values():
            lst.sort(key=lambda s: eff_times(s.id, effects, store)[0])

    def times(self, sid: str) -> tuple[datetime, datetime]:
        d, a, _ = eff_times(sid, self.effects, self.store)
        return d, a

    def base_inventory(self) -> dict[str, int]:
        inv = {}
        for s in self.store.services.values():
            _, _, cancelled = eff_times(s.id, self.effects, self.store)
            inv[s.id] = 0 if cancelled or s.status == "cancelled" else s.seats_free
        return inv


# ---------------------------------------------------------------------------
# Party construction
# ---------------------------------------------------------------------------

def build_parties(ctx: RecoveryContext, extra_cancelled: set[str] | None = None) -> list[Party]:
    store, effects = ctx.store, ctx.effects
    extra_cancelled = extra_cancelled or set()
    mct = timedelta(minutes=MCT_MIN)
    affected: dict[str, tuple[str, str]] = {}   # booking -> (reason, disrupted leg)
    for p in ctx.impact.passengers:
        if p.reason in ("cancelled", "missed_connection"):
            affected[p.booking_id] = (p.reason, p.affected_service)
    for sid in extra_cancelled:
        for bid in store.bookings_by_service.get(sid, []):
            if bid not in affected:
                affected[bid] = ("cancelled", sid)
            elif store.bookings[bid].legs.index(sid) < store.bookings[bid].legs.index(affected[bid][1]):
                affected[bid] = ("cancelled", sid)

    groups: dict[tuple, list[str]] = defaultdict(list)
    for bid in affected:
        b = store.bookings[bid]
        pax = store.passengers[b.passenger_id]
        groups[(pax.party_id or bid, tuple(b.legs), affected[bid][1])].append(bid)

    parties = []
    for (pkey, legs, leg), bids in groups.items():
        k = list(legs).index(leg)
        svc = store.services[leg]
        if k == 0:
            available = max(svc.sched_dep, ctx.now)
        else:
            _, prev_arr = ctx.times(legs[k - 1])
            available = max(prev_arr + mct, ctx.now)
        pax_ids = [store.bookings[b].passenger_id for b in bids]
        reasons = [r for pid in pax_ids for r in store.passengers[pid].priority_reasons]
        parties.append(Party(
            key=f"{pkey}:{leg}", booking_ids=bids, pax_ids=pax_ids, legs=list(legs), disrupted_leg=leg,
            from_loc=svc.origin, to_loc=store.services[legs[-1]].destination, available_at=available,
            orig_final_arr=store.services[legs[-1]].sched_arr, mode=svc.mode,
            priority=sum(PRIORITY_WEIGHT.get(r, 0) for r in reasons),
            has_um=any(store.passengers[p].unaccompanied_minor for p in pax_ids),
            has_prm=any(store.passengers[p].prm for p in pax_ids),
            reason=affected[bids[0]][0],
        ))
    parties.sort(key=lambda p: (-p.priority, p.available_at, p.key))
    return parties


# ---------------------------------------------------------------------------
# Itinerary search
# ---------------------------------------------------------------------------

def find_itineraries(ctx: RecoveryContext, frm: str, to: str, after: datetime, size: int,
                     inventory: dict[str, int], allow: Callable[[Service], bool],
                     limit: int = 3, horizon_h: int = 16) -> list[tuple[list[str], datetime, datetime]]:
    """Direct and one-stop itineraries with `size` free seats, earliest arrival first."""
    mct = timedelta(minutes=MCT_MIN)
    latest = after + timedelta(hours=horizon_h)
    results: list[tuple[list[str], datetime, datetime]] = []
    for s1 in ctx.by_origin.get(frm, []):
        d1, a1 = ctx.times(s1.id)
        if d1 < after or d1 > latest or not allow(s1) or inventory.get(s1.id, 0) < size:
            continue
        if s1.destination == to:
            results.append(([s1.id], d1, a1))
            continue
        for s2 in ctx.by_origin.get(s1.destination, []):
            if s2.destination != to or not allow(s2) or inventory.get(s2.id, 0) < size:
                continue
            d2, a2 = ctx.times(s2.id)
            if d2 >= a1 + mct:
                results.append(([s1.id, s2.id], d1, a2))
                break   # by_origin sorted by departure: first feasible is earliest
    results.sort(key=lambda r: (r[2], len(r[0])))
    return results[:limit]


def _allow(ops: set[str], modes: set[Mode], no_partner: bool) -> Callable[[Service], bool]:
    def f(s: Service) -> bool:
        if no_partner and s.operator == "PZ":
            return False
        return s.operator in ops and s.mode in modes
    return f


def _itin_kind_cost(ctx: RecoveryContext, party: Party, legs: list[str]) -> tuple[str, float]:
    svcs = [ctx.store.services[s] for s in legs]
    if any(s.operator == "PZ" for s in svcs):
        return "partner", COST_PARTNER_SEAT
    if party.mode == Mode.FLIGHT and all(s.mode == Mode.TRAIN for s in svcs):
        return "rail", COST_RAIL_SEAT
    if party.mode == Mode.TRAIN and any(s.mode == Mode.FLIGHT for s in svcs):
        return "air", COST_AIR_FOR_RAIL_PAX
    return "own", COST_REBOOK_OWN


def _try_assign(ctx: RecoveryContext, plan: Plan, party: Party, allow: Callable[[Service], bool]) -> bool:
    found = find_itineraries(ctx, party.from_loc, party.to_loc, party.available_at, party.size,
                             plan.inventory, allow, limit=1)
    if not found:
        return False
    legs, dep, arr = found[0]
    kind, cpp = _itin_kind_cost(ctx, party, legs)
    for sid in legs:
        plan.inventory[sid] -= party.size
    plan.assignments.append((party, Itinerary(legs, dep, arr, kind, cpp)))
    return True


def _try_coach(ctx: RecoveryContext, plan: Plan, party: Party) -> bool:
    road = ctx.store.road_min.get(frozenset({party.from_loc, party.to_loc}))
    if road is None or road > MAX_COACH_ROAD_MIN:
        return False
    earliest = max(party.available_at, ctx.now + timedelta(minutes=COACH_MOBILISE_MIN))
    # Coaches leave on the half hour; parties share coaches.
    dep = earliest + timedelta(minutes=(30 - earliest.minute % 30) % 30)
    dep = dep.replace(second=0, microsecond=0)
    key = (party.from_loc, party.to_loc, dep)
    group = plan.coaches.setdefault(key, {"pax": 0, "coaches": 0, "accessible": False,
                                          "arr": dep + timedelta(minutes=road), "parties": []})
    while group["pax"] + party.size > group["coaches"] * COACH_SEATS:
        group["coaches"] += 1
    group["pax"] += party.size
    group["accessible"] = group["accessible"] or party.has_prm
    group["parties"].append(party)
    return True


# ---------------------------------------------------------------------------
# Crew recovery (shared)
# ---------------------------------------------------------------------------

def _crew_recovery(ctx: RecoveryContext, plan: Plan) -> set[str]:
    """Assign reserve crews to breached pairings; cancel what cannot be covered."""
    store = ctx.store
    used = set(store.reserves_used)
    cancelled: set[str] = set()
    breaches = [c for c in ctx.impact.crew if c.breach]
    breaches.sort(key=lambda c: -sum(store.services[s].booked for s in
                                      store.pairings[c.pairing_id].services))
    plan.crew_breaches = len(breaches)
    for c in breaches:
        pairing = store.pairings[c.pairing_id]
        idx = pairing.services.index(c.breach_service)
        remaining = [s for s in pairing.services[idx:] if not eff_times(s, ctx.effects, store)[2]]
        base = store.services[pairing.services[0]].origin
        team = None
        for tid in store.reserve_teams:
            if tid in used:
                continue
            rail = pairing.mode == Mode.TRAIN
            if (rail and tid == f"RSV-RAIL-{base}") or (not rail and tid.startswith(f"RSV-{base}-")):
                team = tid
                break
        if team:
            used.add(team)
            plan.crew_resolved += 1
            plan.cost += COST_RESERVE_CREW
            plan.actions.append(PlanAction(
                type=ActionType.RESERVE_CREW, assignee_role="crew_scheduling", station=base,
                description=(f"Call out reserve crew {team} at {base} to operate {', '.join(remaining)} "
                             f"(pairing {pairing.id} would reach {c.duty_min_new} min vs limit {c.max_duty_min})."),
                crew_ids=store.reserve_teams[team], to_services=remaining, cost=COST_RESERVE_CREW,
                extra={"team_id": team, "pairing_id": pairing.id, "released_crew": pairing.crew_ids},
            ))
        else:
            cancelled.update(remaining)
            for sid in remaining:
                plan.actions.append(PlanAction(
                    type=ActionType.CANCEL_SERVICE, service_id=sid, assignee_role="ops_control",
                    station=store.services[sid].origin,
                    description=f"Cancel {sid}: crew pairing {pairing.id} out of duty hours, no reserve crew at {base}.",
                ))
    plan.cancelled_services = sorted(cancelled)
    for sid in cancelled:
        plan.inventory[sid] = 0
    return cancelled


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

def _own_allow(party: Party) -> Callable[[Service], bool]:
    if party.mode == Mode.TRAIN:
        return _allow({"RL"}, {Mode.TRAIN}, True)
    return _allow({"AX"}, {Mode.FLIGHT}, True)


def strategy_a(ctx: RecoveryContext, plan: Plan, parties: list[Party]) -> None:
    for p in parties:
        if not _try_assign(ctx, plan, p, _own_allow(p)):
            plan.unaccommodated.append(p)


def strategy_b(ctx: RecoveryContext, plan: Plan, parties: list[Party]) -> None:
    for p in parties:
        if p.mode == Mode.TRAIN:
            allow = _allow({"RL", "AX", "PZ"}, {Mode.TRAIN, Mode.FLIGHT}, p.has_um)
        else:
            # Unaccompanied minors are never handed to a partner carrier.
            allow = _allow({"AX", "PZ"}, {Mode.FLIGHT}, p.has_um)
        if not _try_assign(ctx, plan, p, allow):
            plan.unaccommodated.append(p)


def strategy_c(ctx: RecoveryContext, plan: Plan, parties: list[Party]) -> None:
    rail_only = _allow({"RL"}, {Mode.TRAIN}, True)
    for p in parties:
        if p.mode == Mode.FLIGHT:
            ok = _try_assign(ctx, plan, p, rail_only)
            if not ok:
                # Coach only if it beats waiting for the own network by > 1h.
                own = find_itineraries(ctx, p.from_loc, p.to_loc, p.available_at, p.size,
                                       plan.inventory, _own_allow(p), limit=1)
                road = ctx.store.road_min.get(frozenset({p.from_loc, p.to_loc}))
                coach_arr = (max(p.available_at, ctx.now + timedelta(minutes=COACH_MOBILISE_MIN))
                             + timedelta(minutes=road + 30)) if road else None
                if coach_arr and (not own or own[0][2] > coach_arr + timedelta(hours=1)):
                    ok = _try_coach(ctx, plan, p)
                if not ok:
                    ok = _try_assign(ctx, plan, p, _own_allow(p))
        else:
            ok = _try_coach(ctx, plan, p) or _try_assign(ctx, plan, p, rail_only)
        if not ok:
            plan.unaccommodated.append(p)


def strategy_d(ctx: RecoveryContext, plan: Plan, parties: list[Party]) -> None:
    store = ctx.store
    mct = timedelta(minutes=MCT_MIN)
    needed: dict[str, int] = defaultdict(int)
    candidates: dict[str, list[Party]] = defaultdict(list)
    for p in parties:
        if p.reason != "missed_connection":
            continue
        k = p.legs.index(p.disrupted_leg)
        _, prev_arr = ctx.times(p.legs[k - 1])
        dep, _ = ctx.times(p.disrupted_leg)
        hold = int(((prev_arr + mct) - dep).total_seconds() // 60) + 1
        if 0 < hold <= MAX_HOLD_MIN:
            needed[p.disrupted_leg] = max(needed[p.disrupted_leg], hold)
            candidates[p.disrupted_leg].append(p)
    # Do not hold if the extra minutes push that service's crew over the limit.
    for sid, hold in list(needed.items()):
        pid = store.pairing_by_service.get(sid)
        if pid:
            ci = next((c for c in ctx.impact.crew if c.pairing_id == pid), None)
            p = store.pairings[pid]
            duty = ci.duty_min_new if ci else (
                (store.services[p.services[-1]].sched_arr - store.services[p.services[0]].sched_dep)
                .total_seconds() // 60 + p.report_offset_min + p.release_offset_min)
            if duty + hold > p.max_duty_min:
                del needed[sid]
    protected = set()
    for sid, hold in needed.items():
        svc = store.services[sid]
        plan.holds[sid] = hold
        cost = COST_HOLD_FIXED + COST_HOLD_PER_PAX_MIN * svc.booked * hold
        plan.cost += cost
        ps = candidates[sid]
        protected.update(p.key for p in ps)
        plan.protected_by_hold.extend(ps)
        plan.actions.append(PlanAction(
            type=ActionType.HOLD_SERVICE, service_id=sid, station=svc.origin, assignee_role="hub_control",
            description=(f"Hold {sid} {svc.origin}->{svc.destination} by {hold} min to protect "
                         f"{sum(p.size for p in ps)} connecting passengers."),
            passenger_ids=[x for p in ps for x in p.pax_ids], booking_ids=[b for p in ps for b in p.booking_ids],
            cost=round(cost, 2), extra={"hold_min": hold},
        ))
    strategy_a(ctx, plan, [p for p in parties if p.key not in protected])


STRATEGIES = {
    "A": ("Protect on own network", "Rebook onto the next own-operator services with free seats.", strategy_a),
    "B": ("Reroute incl. partner & alternate hubs",
          "Use partner-carrier seats and air/rail swaps to get people moving sooner.", strategy_b),
    "C": ("Alternate mode (rail / coach bridge)",
          "Move flight passengers to rail and run coach bridges where faster.", strategy_c),
    "D": ("Hold connections + protect on own network",
          "Hold outbound services up to 30 min for connecting passengers; rebook the rest.", strategy_d),
}


# ---------------------------------------------------------------------------
# Option assembly, metrics, validation, scoring
# ---------------------------------------------------------------------------

def _compensation(party: Party, arr: Optional[datetime]) -> float:
    if arr is None:
        delay = 24 * 60
    else:
        delay = (arr - party.orig_final_arr).total_seconds() / 60
    if party.mode == Mode.FLIGHT:
        return COMP_FLIGHT * party.size if delay >= 180 else 0.0
    if delay >= 120:
        return COMP_RAIL_120 * party.size
    if delay >= 60:
        return COMP_RAIL_60 * party.size
    return 0.0


def _finalise(ctx: RecoveryContext, code: str, plan: Plan, parties: list[Party]) -> RecoveryOption:
    store = ctx.store
    name, strategy, _ = STRATEGIES[code]
    actions = list(plan.actions)
    delays: list[float] = []
    prio_total = sum(1 for p in parties for x in p.pax_ids if store.passengers[x].is_priority)
    prio_ok = 0

    # Group rebookings into actions by (kind, from leg, new legs).
    grouped: dict[tuple, list[tuple[Party, Itinerary]]] = defaultdict(list)
    for party, it in plan.assignments:
        grouped[(it.kind, party.disrupted_leg, tuple(it.legs))].append((party, it))
        delays.extend([(it.arr - party.orig_final_arr).total_seconds() / 60] * party.size)
        prio_ok += sum(1 for x in party.pax_ids if store.passengers[x].is_priority)
        plan.cost += it.cost_per_pax * party.size + _compensation(party, it.arr)
        if (it.dep - party.available_at) >= timedelta(hours=2):
            plan.cost += COST_MEAL * party.size
    type_by_kind = {"own": ActionType.REBOOK, "partner": ActionType.REROUTE_PARTNER,
                    "rail": ActionType.ALT_MODE_RAIL, "air": ActionType.REROUTE_PARTNER}
    role_by_kind = {"own": "customer_service", "partner": "partner_desk", "rail": "rail_liaison",
                    "air": "customer_service"}
    for (kind, leg, legs), items in sorted(grouped.items()):
        n = sum(p.size for p, _ in items)
        cpp = items[0][1].cost_per_pax
        actions.append(PlanAction(
            type=type_by_kind[kind], from_service=leg, to_services=list(legs),
            station=store.services[leg].origin, assignee_role=role_by_kind[kind],
            passenger_ids=[x for p, _ in items for x in p.pax_ids],
            booking_ids=[b for p, _ in items for b in p.booking_ids],
            cost=round(cpp * n, 2),
            description=f"Move {n} pax from {leg} to {' + '.join(legs)} (arr {items[0][1].arr:%H:%M}).",
        ))
    for (frm, to, dep), g in sorted(plan.coaches.items(), key=lambda kv: kv[0][2]):
        bus_id = f"BUS-{frm}{to}-{dep:%H%M}"
        cost = COST_COACH * g["coaches"]
        plan.cost += cost
        for party in g["parties"]:
            delays.extend([(g["arr"] - party.orig_final_arr).total_seconds() / 60] * party.size)
            prio_ok += sum(1 for x in party.pax_ids if store.passengers[x].is_priority)
            plan.cost += _compensation(party, g["arr"])
        actions.append(PlanAction(
            type=ActionType.BUS_BRIDGE, to_services=[bus_id], station=frm, assignee_role="ground_transport",
            passenger_ids=[x for p in g["parties"] for x in p.pax_ids],
            booking_ids=[b for p in g["parties"] for b in p.booking_ids],
            from_service=None, cost=cost,
            description=(f"Dispatch {g['coaches']} coach(es){' incl. accessible coach' if g['accessible'] else ''} "
                         f"{frm}->{to} dep {dep:%H:%M}, arr {g['arr']:%H:%M} for {g['pax']} pax."),
            extra={"bus_id": bus_id, "origin": frm, "destination": to, "dep": dep.isoformat(),
                   "arr": g["arr"].isoformat(), "coaches": g["coaches"], "accessible": g["accessible"],
                   "disrupted_legs": {b: p.disrupted_leg for p in g["parties"] for b in p.booking_ids}},
        ))
    for party in plan.protected_by_hold:
        prio_ok += sum(1 for x in party.pax_ids if store.passengers[x].is_priority)
        delays.extend([max(0.0, (ctx.times(party.legs[-1])[1] - party.orig_final_arr).total_seconds() / 60
                           + plan.holds.get(party.disrupted_leg, 0))] * party.size)
    if plan.unaccommodated:
        n = sum(p.size for p in plan.unaccommodated)
        hotel = COST_HOTEL * n + COST_MEAL * n
        plan.cost += hotel + sum(_compensation(p, None) for p in plan.unaccommodated)
        by_station: dict[str, list[Party]] = defaultdict(list)
        for p in plan.unaccommodated:
            by_station[p.from_loc].append(p)
        for st, ps in sorted(by_station.items()):
            k = sum(p.size for p in ps)
            actions.append(PlanAction(
                type=ActionType.HOTEL, station=st, assignee_role="customer_service",
                passenger_ids=[x for p in ps for x in p.pax_ids], booking_ids=[b for p in ps for b in p.booking_ids],
                cost=(COST_HOTEL + COST_MEAL) * k,
                description=f"No same-day option for {k} pax at {st}: hotel + meal vouchers, protect on first service tomorrow.",
            ))
    if ctx.work_order:
        wo = ctx.work_order
        actions.insert(0, PlanAction(
            type=ActionType.DISPATCH_MAINTENANCE, assignee_role="maintenance_control", station=ctx.a.location,
            description=(f"Dispatch {wo.recommended_team} to {wo.asset_id} ({wo.probable_cause}); "
                         f"work order {wo.id}, est. repair {wo.repair_window_end_p50:%H:%M} (p90 {wo.repair_window_end_p90:%H:%M})."),
            extra={"work_order_id": wo.id},
        ))

    pax_disrupted = sum(p.size for p in parties)
    pax_unacc = sum(p.size for p in plan.unaccommodated)
    metrics = OptionMetrics(
        pax_disrupted=pax_disrupted,
        pax_reaccommodated=pax_disrupted - pax_unacc,
        pax_unaccommodated=pax_unacc,
        priority_pax_protected=prio_ok, priority_pax_total=prio_total,
        avg_arrival_delay_min=round(sum(delays) / len(delays), 1) if delays else 0.0,
        avg_delay_incl_overnight_min=round((sum(delays) + OVERNIGHT_DELAY_MIN * pax_unacc)
                                           / max(1, len(delays) + pax_unacc), 1),
        total_cost=round(plan.cost, 2),
        crew_breaches_total=plan.crew_breaches, crew_breaches_resolved=plan.crew_resolved,
        services_cancelled=len(plan.cancelled_services) + sum(
            1 for s in ctx.impact.services if s.cancelled),
        constraint_violations=0,
        feasibility=round((pax_disrupted - pax_unacc + plan.crew_resolved)
                          / max(1, pax_disrupted + plan.crew_breaches), 3),
    )
    opt = RecoveryOption(id=f"OPT-{code}-{new_id('')[1:]}", code=code, name=name, strategy=strategy,  # type: ignore[arg-type]
                         actions=actions, metrics=metrics,
                         confidence=ConfidenceBreakdown(detection=0, feasibility=0, estimate_certainty=0,
                                                        model_assessment=0, total=0))
    opt.metrics.constraint_violations = len(validate_option(ctx, opt))
    return opt


def validate_option(ctx: RecoveryContext, opt: RecoveryOption) -> list[str]:
    """Independent re-check of every hard constraint. Returns violation messages."""
    store = ctx.store
    problems: list[str] = []
    base = ctx.base_inventory()
    for a in opt.actions:
        if a.type == ActionType.CANCEL_SERVICE and a.service_id:
            base[a.service_id] = 0
    used: dict[str, int] = defaultdict(int)
    mct = timedelta(minutes=MCT_MIN)
    for a in opt.actions:
        if a.type in (ActionType.REBOOK, ActionType.REROUTE_PARTNER, ActionType.ALT_MODE_RAIL):
            for sid in a.to_services:
                used[sid] += len(a.passenger_ids)
            for i in range(len(a.to_services) - 1):
                _, arr = ctx.times(a.to_services[i])
                dep, _ = ctx.times(a.to_services[i + 1])
                if arr + mct > dep:
                    problems.append(f"{a.id}: MCT violated between {a.to_services[i]} and {a.to_services[i + 1]}")
            if a.type == ActionType.REROUTE_PARTNER and any(
                    store.passengers[p].unaccompanied_minor for p in a.passenger_ids) and any(
                    store.services[s].operator == "PZ" for s in a.to_services):
                problems.append(f"{a.id}: unaccompanied minor placed on partner carrier")
        if a.type == ActionType.BUS_BRIDGE:
            if any(store.passengers[p].prm for p in a.passenger_ids) and not a.extra.get("accessible"):
                problems.append(f"{a.id}: PRM passenger on coach without accessible vehicle")
            if len(a.passenger_ids) > a.extra.get("coaches", 0) * COACH_SEATS:
                problems.append(f"{a.id}: coach capacity exceeded")
    for sid, n in used.items():
        if n > base.get(sid, 0):
            problems.append(f"capacity exceeded on {sid}: {n} > {base.get(sid, 0)} free")
    # Party integrity: members of a travelling party on the same itinerary stay together.
    where: dict[str, str] = {}
    for a in opt.actions:
        for b in a.booking_ids:
            if b in where and where[b] != a.id:
                problems.append(f"booking {b} assigned by two actions")
            where[b] = a.id
    by_party: dict[tuple, set[str]] = defaultdict(set)
    for b, aid in where.items():
        bk = store.bookings[b]
        party = store.passengers[bk.passenger_id].party_id
        if party:
            by_party[(party, tuple(bk.legs))].add(aid)
    problems.extend(f"party {k[0]} split across actions" for k, aids in by_party.items() if len(aids) > 1)
    return problems


def _estimate_certainty(ctx: RecoveryContext, opt: RecoveryOption) -> float:
    a = ctx.a
    if a.disruption_type in ("airport_capacity",):
        window_h = (a.window_end - a.window_start).total_seconds() / 3600
        base = 0.75 if window_h < 3 else 0.65
    elif ctx.work_order:
        wo = ctx.work_order
        base = max(0.3, min(0.95, 1 - (wo.repair_p90_min - wo.repair_p50_min) / max(1, wo.repair_p90_min)))
    else:
        base = 0.85
    kinds = {x.type for x in opt.actions}
    if ActionType.BUS_BRIDGE in kinds:
        base -= 0.05          # road-time variance
    if ActionType.REROUTE_PARTNER in kinds:
        base -= 0.05          # partner seats not yet confirmed
    if ActionType.HOLD_SERVICE in kinds:
        base -= 0.05          # hold may slip
    # Tight inventory: options that fill services to the last seat are fragile.
    tight = sum(1 for x in opt.actions if x.to_services and x.type != ActionType.BUS_BRIDGE
                and any(ctx.store.services[s].seats_free and len(x.passenger_ids) >= ctx.store.services[s].seats_free * 0.9
                        for s in x.to_services if s in ctx.store.services))
    base -= min(0.1, 0.02 * tight)
    return round(max(0.2, min(0.95, base)), 2)


RULE_MODEL_ASSESSMENT = {"A": 0.8, "B": 0.75, "C": 0.7, "D": 0.65}


def score_confidence(ctx: RecoveryContext, opt: RecoveryOption, model_assessment: Optional[float] = None) -> None:
    det = ctx.a.detection_confidence
    feas = opt.metrics.feasibility if opt.metrics.constraint_violations == 0 else opt.metrics.feasibility * 0.5
    est = _estimate_certainty(ctx, opt)
    mod = model_assessment if model_assessment is not None else RULE_MODEL_ASSESSMENT[opt.code]
    total = 0.30 * det + 0.35 * feas + 0.20 * est + 0.15 * mod
    opt.confidence = ConfidenceBreakdown(detection=round(det, 2), feasibility=round(feas, 2),
                                         estimate_certainty=est, model_assessment=round(mod, 2),
                                         total=round(total, 2))


def rank(options: list[RecoveryOption]) -> None:
    max_cost = max((o.metrics.total_cost for o in options), default=1) or 1
    max_delay = max((o.metrics.avg_delay_incl_overnight_min for o in options), default=1) or 1
    for o in options:
        m = o.metrics
        unacc = m.pax_unaccommodated / max(1, m.pax_disrupted)
        prio_gap = 1 - (m.priority_pax_protected / m.priority_pax_total if m.priority_pax_total else 1)
        crew_gap = 1 - (m.crew_breaches_resolved / m.crew_breaches_total if m.crew_breaches_total else 1)
        o.utility = round(100 - 30 * m.total_cost / max_cost - 25 * m.avg_delay_incl_overnight_min / max_delay
                          - 30 * unacc - 10 * prio_gap - 5 * crew_gap - 20 * min(1, m.constraint_violations), 2)
    options.sort(key=lambda o: (-o.utility, -o.confidence.total))


def explain_rules(options: list[RecoveryOption]) -> None:
    """Deterministic pros/cons by comparing options with each other."""
    if not options:
        return
    cheapest = min(options, key=lambda o: o.metrics.total_cost)
    fastest = min(options, key=lambda o: o.metrics.avg_delay_incl_overnight_min)
    most = max(options, key=lambda o: o.metrics.pax_reaccommodated)
    for o in options:
        m = o.metrics
        pros, cons = [], []
        if o is cheapest:
            pros.append(f"Lowest cost (EUR {m.total_cost:,.0f})")
        if o is fastest:
            pros.append(f"Shortest average delay incl. stranded pax ({m.avg_delay_incl_overnight_min:.0f} min)")
        if o is most:
            pros.append(f"Re-accommodates the most passengers today ({m.pax_reaccommodated}/{m.pax_disrupted})")
        if m.priority_pax_total and m.priority_pax_protected == m.priority_pax_total:
            pros.append("All priority passengers (PRM/UM/medical/premium) protected")
        if m.crew_breaches_total and m.crew_breaches_resolved == m.crew_breaches_total:
            pros.append("All crew duty-limit breaches covered by reserve crews")
        if m.pax_unaccommodated:
            cons.append(f"{m.pax_unaccommodated} pax need overnight accommodation")
        if o is not cheapest:
            cons.append(f"EUR {m.total_cost - cheapest.metrics.total_cost:,.0f} more than cheapest option")
        if o is not fastest:
            cons.append(f"+{m.avg_delay_incl_overnight_min - fastest.metrics.avg_delay_incl_overnight_min:.0f} min "
                        f"average delay (incl. stranded pax) vs fastest")
        if m.crew_breaches_total > m.crew_breaches_resolved:
            cons.append(f"{m.crew_breaches_total - m.crew_breaches_resolved} crew breach(es) force cancellations")
        if m.constraint_violations:
            cons.append(f"{m.constraint_violations} constraint violation(s) - not executable as is")
        kinds = {a.type for a in o.actions}
        if ActionType.REROUTE_PARTNER in kinds:
            cons.append("Depends on partner seat confirmation")
        if ActionType.BUS_BRIDGE in kinds:
            cons.append("Coach journey times depend on road traffic")
        o.pros, o.cons = pros, cons
        o.explanation = (f"{o.name}: {o.strategy} Moves {m.pax_reaccommodated} of {m.pax_disrupted} disrupted "
                         f"passengers today with an average arrival delay of {m.avg_arrival_delay_min:.0f} min "
                         f"at an estimated cost of EUR {m.total_cost:,.0f}. Confidence {o.confidence.total:.2f}.")
        o.explanation_source = "rules"


def generate_options(ctx: RecoveryContext) -> list[RecoveryOption]:
    options = []
    has_missed = any(p.reason == "missed_connection" for p in ctx.impact.passengers)
    for code in ("A", "B", "C", "D"):
        if code == "D" and not has_missed:
            continue
        plan = Plan(inventory=ctx.base_inventory())
        extra_cancel = _crew_recovery(ctx, plan)
        parties = build_parties(ctx, extra_cancel)
        STRATEGIES[code][2](ctx, plan, parties)
        opt = _finalise(ctx, code, plan, parties)
        score_confidence(ctx, opt)
        options.append(opt)
    rank(options)
    explain_rules(options)
    return options
