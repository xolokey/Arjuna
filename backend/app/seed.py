"""Deterministic generator for one day of operations.

Produces ~75 flights (own airline AX + partner PZ), ~26 trains, ~10k passengers
(single-leg and connecting), crew pairings that follow aircraft / train-unit
rotations (so delays propagate realistically), reserve crews and infrastructure
assets. Same seed + date => identical data.
"""
from __future__ import annotations

import random
from datetime import date, datetime, time, timedelta, timezone

from .domain import (
    Asset, Booking, City, CrewMember, CrewPairing, Mode, Passenger, Service,
)

CITIES = [
    City(code="LON", name="London", lat=51.47, lon=-0.45, is_hub=True),
    City(code="FRA", name="Frankfurt", lat=50.03, lon=8.57, is_hub=True),
    City(code="MAN", name="Manchester", lat=53.35, lon=-2.27),
    City(code="EDI", name="Edinburgh", lat=55.95, lon=-3.36),
    City(code="PAR", name="Paris", lat=49.00, lon=2.55),
    City(code="AMS", name="Amsterdam", lat=52.31, lon=4.76),
]
HUBS = ["LON", "FRA"]

# Block times (minutes) for flights, symmetric.
FLIGHT_BLOCK = {
    frozenset({"LON", "MAN"}): 60, frozenset({"LON", "EDI"}): 85,
    frozenset({"LON", "PAR"}): 75, frozenset({"LON", "AMS"}): 70,
    frozenset({"LON", "FRA"}): 100, frozenset({"FRA", "PAR"}): 70,
    frozenset({"FRA", "AMS"}): 65, frozenset({"FRA", "MAN"}): 110,
    frozenset({"FRA", "EDI"}): 125,
}
HUB_ROUTES = {
    "LON": ["MAN", "EDI", "PAR", "AMS", "FRA"],
    "FRA": ["PAR", "AMS", "MAN", "EDI", "LON"],
}

# Rail corridors: (origin, destination) -> (minutes, ordered segment ids)
RAIL = {
    ("LON", "MAN"): (130, ["SEG-WC1", "SEG-WC2"]),
    ("MAN", "EDI"): (190, ["SEG-WC3", "SEG-WC4"]),
    ("LON", "PAR"): (140, ["SEG-HS1", "SEG-TUN", "SEG-LGVN"]),
    ("PAR", "FRA"): (230, ["SEG-LGVE", "SEG-RHN"]),
    ("PAR", "AMS"): (200, ["SEG-LGVN", "SEG-HSZ"]),
    ("FRA", "AMS"): (240, ["SEG-ICE1", "SEG-NRW"]),
}
RAIL_FREQ = {("LON", "MAN"): 4, ("LON", "PAR"): 3, ("PAR", "FRA"): 2,
             ("MAN", "EDI"): 2, ("FRA", "AMS"): 1, ("PAR", "AMS"): 1}

# Road times (minutes) used for bus bridges / substitution.
ROAD_MIN = {
    frozenset({"LON", "MAN"}): 260, frozenset({"MAN", "EDI"}): 270,
    frozenset({"LON", "EDI"}): 500, frozenset({"LON", "PAR"}): 330,
    frozenset({"PAR", "FRA"}): 340, frozenset({"PAR", "AMS"}): 300,
    frozenset({"FRA", "AMS"}): 270, frozenset({"LON", "AMS"}): 420,
    frozenset({"LON", "FRA"}): 540, frozenset({"FRA", "MAN"}): 780,
    frozenset({"FRA", "EDI"}): 1000, frozenset({"PAR", "MAN"}): 560,
    frozenset({"PAR", "EDI"}): 800, frozenset({"AMS", "MAN"}): 640,
    frozenset({"AMS", "EDI"}): 900,
}

MCT_MIN = 45          # minimum connection time at hubs
TURN_MIN = 40         # aircraft turnaround
RAIL_TURN_MIN = 30

FIRST = ["Alex", "Sam", "Maria", "Jean", "Lukas", "Priya", "Arjun", "Emma", "Noah", "Sofia",
         "Liam", "Chloe", "Ravi", "Anna", "Hugo", "Mila", "Omar", "Lea", "Ben", "Ines",
         "Karan", "Zoe", "Felix", "Nina", "Theo", "Ana", "Max", "Elena", "Leo", "Clara"]
LAST = ["Smith", "Dubois", "Müller", "Garcia", "Patel", "Jones", "Martin", "Schmidt", "Rossi",
        "Brown", "Bernard", "Fischer", "Lopez", "Sharma", "Taylor", "Moreau", "Weber", "Silva",
        "Wilson", "Laurent", "Becker", "Khan", "Evans", "Petit", "Wagner", "Singh", "Clarke"]
LANG_BY_CITY = {"LON": "en", "MAN": "en", "EDI": "en", "PAR": "fr", "FRA": "de", "AMS": "en"}


def _dt(d: date, hh: int, mm: int = 0) -> datetime:
    return datetime.combine(d, time(hh, mm), tzinfo=timezone.utc)


def _round5(t: datetime) -> datetime:
    return t - timedelta(minutes=t.minute % 5, seconds=t.second, microseconds=t.microsecond)


class SeedData:
    def __init__(self) -> None:
        self.cities: dict[str, City] = {c.code: c.model_copy() for c in CITIES}
        self.services: dict[str, Service] = {}
        self.passengers: dict[str, Passenger] = {}
        self.bookings: dict[str, Booking] = {}
        self.crew: dict[str, CrewMember] = {}
        self.pairings: dict[str, CrewPairing] = {}
        self.reserve_teams: dict[str, list[str]] = {}
        self.assets: dict[str, Asset] = {}


def generate(ops_date: date, seed: int = 42) -> SeedData:
    rng = random.Random(seed)
    data = SeedData()
    _gen_flights(data, rng, ops_date)
    _gen_partner_flights(data, rng, ops_date)
    _gen_trains(data, rng, ops_date)
    _gen_reserves(data)
    _gen_assets(data)
    _gen_bookings(data, rng)
    return data


# ---------------------------------------------------------------------------

def _gen_flights(data: SeedData, rng: random.Random, d: date) -> None:
    flight_no = 100
    tails = [("LON", 0), ("LON", 1), ("LON", 2), ("LON", 3), ("LON", 4), ("FRA", 0), ("FRA", 1), ("FRA", 2)]
    for t_idx, (hub, k) in enumerate(tails):
        tail = f"G-AX{t_idx:02d}"
        clock = _dt(d, 6, 0) + timedelta(minutes=25 * k + rng.choice([0, 5, 10]))
        routes = HUB_ROUTES[hub][k % 5:] + HUB_ROUTES[hub][:k % 5]
        r = 0
        sequence: list[str] = []
        while True:
            dest = routes[r % len(routes)]
            block = FLIGHT_BLOCK[frozenset({hub, dest})]
            if clock + timedelta(minutes=2 * block + TURN_MIN) > _dt(d, 22, 30):
                break
            for o, dd in ((hub, dest), (dest, hub)):
                sid = f"AX{flight_no}"
                flight_no += 1
                dep = _round5(clock)
                arr = dep + timedelta(minutes=block)
                cap = rng.choice([120, 150, 180])
                data.services[sid] = Service(
                    id=sid, mode=Mode.FLIGHT, operator="AX", origin=o, destination=dd,
                    sched_dep=dep, sched_arr=arr, est_dep=dep, est_arr=arr,
                    capacity=cap, tail_or_unit=tail,
                )
                sequence.append(sid)
                clock = arr + timedelta(minutes=TURN_MIN + rng.choice([0, 5, 10, 15]))
            r += 1
        _crew_for_sequence(data, sequence, hub, Mode.FLIGHT, tail)


def _duty_limit(mode: Mode, sectors: int) -> int:
    """EASA-style: max flight duty (13h) shrinks by 30 min per sector beyond two; rail shift 10h."""
    if mode != Mode.FLIGHT:
        return 10 * 60
    return max(9 * 60, 13 * 60 - 30 * max(0, sectors - 2))


def _crew_for_sequence(data: SeedData, seq: list[str], base: str, mode: Mode, unit: str) -> None:
    """Split a unit's day into crew pairings planned to within ~60-90 min of the legal duty limit.

    Busy-day rostering leaves little slack, which is exactly why weather delays
    push crews over their limits.
    """
    buffer = 60 if mode == Mode.FLIGHT else 90
    roles = ["captain", "first_officer", "cabin", "cabin"] if mode == Mode.FLIGHT else ["driver", "conductor"]
    # Sequences are out-and-back pairs from base, so crews always start/end at home.
    chunks: list[list[str]] = [[]]
    steps = [seq[k:k + 2] for k in range(0, len(seq), 2)]
    # A single out-and-back longer than a shift (e.g. long rail corridor) is crewed one leg each.
    units: list[list[str]] = []
    for pair in steps:
        span = (data.services[pair[-1]].sched_arr - data.services[pair[0]].sched_dep).total_seconds() / 60 + 90
        units.extend([[sid] for sid in pair] if span > _duty_limit(mode, len(pair)) - buffer else [pair])
    for pair in units:
        cur = chunks[-1]
        if cur:
            first = data.services[cur[0]]
            last = data.services[pair[-1]]
            duty = (last.sched_arr - first.sched_dep).total_seconds() / 60 + 90
            if duty > _duty_limit(mode, len(cur) + len(pair)) - buffer:
                chunks.append([])
        chunks[-1].extend(pair)
    for i, chunk in enumerate(c for c in chunks if c):
        pid = f"PR-{unit}-{i + 1}"
        crew_ids = []
        for j, role in enumerate(roles):
            cid = f"C-{unit}-{i + 1}-{j + 1}"
            data.crew[cid] = CrewMember(
                id=cid, name=f"{FIRST[(len(data.crew) * 7) % len(FIRST)]} {LAST[(len(data.crew) * 11) % len(LAST)]}",
                role=role, base=base, assigned_pairing=pid,
            )
            crew_ids.append(cid)
        data.pairings[pid] = CrewPairing(id=pid, crew_ids=crew_ids, services=chunk, mode=mode,
                                         max_duty_min=_duty_limit(mode, len(chunk)))


def _gen_partner_flights(data: SeedData, rng: random.Random, d: date) -> None:
    """Partner carrier PZ: inventory available for reroutes (no crew tracking)."""
    n = 800
    for (o, dd), hours in {("LON", "PAR"): [9, 15, 19], ("PAR", "LON"): [7, 12, 18],
                           ("LON", "AMS"): [10, 17], ("AMS", "LON"): [8, 14],
                           ("FRA", "EDI"): [11], ("EDI", "FRA"): [15],
                           ("FRA", "MAN"): [13], ("MAN", "FRA"): [17],
                           ("PAR", "AMS"): [10, 16], ("AMS", "PAR"): [12, 18]}.items():
        block = FLIGHT_BLOCK.get(frozenset({o, dd})) or 65
        for h in hours:
            sid = f"PZ{n}"
            n += 1
            dep = _dt(d, h, rng.choice([0, 15, 30]))
            arr = dep + timedelta(minutes=block)
            data.services[sid] = Service(
                id=sid, mode=Mode.FLIGHT, operator="PZ", origin=o, destination=dd,
                sched_dep=dep, sched_arr=arr, est_dep=dep, est_arr=arr, capacity=150,
            )


def _gen_trains(data: SeedData, rng: random.Random, d: date) -> None:
    n = 2200
    unit_idx = 0
    for (o, dd), freq in RAIL_FREQ.items():
        minutes, segs = RAIL[(o, dd)]
        start, end = 6 * 60 + 30, 20 * 60
        step = (end - start) // freq
        for k in range(freq):
            unit = f"U{unit_idx:02d}"
            unit_idx += 1
            dep = _dt(d, 0) + timedelta(minutes=start + k * step + rng.choice([0, 10, 20]))
            seq = []
            for oo, ddd, sg in ((o, dd, segs), (dd, o, list(reversed(segs)))):
                sid = f"RL{n}"
                n += 1
                dep = _round5(dep)
                arr = dep + timedelta(minutes=minutes)
                data.services[sid] = Service(
                    id=sid, mode=Mode.TRAIN, operator="RL", origin=oo, destination=ddd,
                    sched_dep=dep, sched_arr=arr, est_dep=dep, est_arr=arr,
                    capacity=220, segments=sg, tail_or_unit=unit,
                )
                seq.append(sid)
                dep = arr + timedelta(minutes=RAIL_TURN_MIN + 15)
            _crew_for_sequence(data, seq, o, Mode.TRAIN, unit)


def _gen_reserves(data: SeedData) -> None:
    for hub in HUBS:
        for t in range(2):
            tid = f"RSV-{hub}-{t + 1}"
            ids = []
            for j, role in enumerate(["captain", "first_officer", "cabin", "cabin"]):
                cid = f"{tid}-{j + 1}"
                data.crew[cid] = CrewMember(id=cid, name=f"Reserve {hub} {t + 1}.{j + 1}",
                                            role=role, base=hub, is_reserve=True)
                ids.append(cid)
            data.reserve_teams[tid] = ids
    for city in ["LON", "PAR", "MAN"]:
        tid = f"RSV-RAIL-{city}"
        ids = []
        for j, role in enumerate(["driver", "conductor"]):
            cid = f"{tid}-{j + 1}"
            data.crew[cid] = CrewMember(id=cid, name=f"Rail reserve {city}.{j + 1}",
                                        role=role, base=city, is_reserve=True)
            ids.append(cid)
        data.reserve_teams[tid] = ids


def _gen_assets(data: SeedData) -> None:
    A = data.assets
    for rid in ["RWY-LON-27L", "RWY-LON-27R"]:
        A[rid] = Asset(id=rid, kind="runway", location="LON", criticality="high")
    for rid in ["RWY-FRA-25C", "RWY-FRA-25L", "RWY-FRA-18"]:
        A[rid] = Asset(id=rid, kind="runway", location="FRA", criticality="high")
    A["ILS-LON-27L"] = Asset(id="ILS-LON-27L", kind="ils", location="LON", criticality="high",
                             fault_history=["2026-03-02 glide-slope drift", "2026-08-19 monitor alarm"])
    A["JB-LON-A12"] = Asset(id="JB-LON-A12", kind="jet_bridge", location="LON", criticality="low")
    seg_loc = {"SEG-WC1": "LON", "SEG-WC2": "MAN", "SEG-WC3": "MAN", "SEG-WC4": "EDI",
               "SEG-HS1": "LON", "SEG-TUN": "LON", "SEG-LGVN": "PAR", "SEG-LGVE": "PAR",
               "SEG-RHN": "FRA", "SEG-HSZ": "AMS", "SEG-ICE1": "FRA", "SEG-NRW": "AMS"}
    for seg, loc in seg_loc.items():
        num = seg.split("-")[1]
        A[f"SIG-{num}-01"] = Asset(id=f"SIG-{num}-01", kind="signal", location=loc, segment=seg,
                                   criticality="high",
                                   fault_history=["2026-06-11 track-circuit failure"] if seg == "SEG-WC1" else [])
        A[f"SW-{num}-01"] = Asset(id=f"SW-{num}-01", kind="switch", location=loc, segment=seg)
    A["PWR-WC1-OLE"] = Asset(id="PWR-WC1-OLE", kind="power", location="LON", segment="SEG-WC1", criticality="high")


def _new_passenger(data: SeedData, rng: random.Random, origin: str, party: str | None, solo: bool) -> Passenger:
    pid = f"P{len(data.passengers) + 1:05d}"
    lang = LANG_BY_CITY.get(origin, "en")
    roll = rng.random()
    if roll < 0.05:
        lang = "es"
    elif roll < 0.10:
        lang = "hi"
    channel = rng.choices(["app", "sms", "email"], weights=[5, 3, 2])[0]
    name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
    p = Passenger(
        id=pid, name=name, language=lang, channel=channel,
        contact=(f"+44 7700 {rng.randint(100000, 999999)}" if channel == "sms"
                 else f"{name.split()[0].lower()}.{pid.lower()}@example.com"),
        tier="premium" if rng.random() < 0.08 else "standard",
        prm=rng.random() < 0.02,
        unaccompanied_minor=solo and rng.random() < 0.005,
        medical=rng.random() < 0.01,
        party_id=party,
    )
    data.passengers[pid] = p
    return p


def _add_booking(data: SeedData, rng: random.Random, legs: list[str], party_size: int) -> None:
    first, last = data.services[legs[0]], data.services[legs[-1]]
    party = f"PTY{len(data.bookings) + 1:05d}" if party_size > 1 else None
    for _ in range(party_size):
        p = _new_passenger(data, rng, first.origin, party, solo=party_size == 1)
        bid = f"B{len(data.bookings) + 1:05d}"
        data.bookings[bid] = Booking(id=bid, passenger_id=p.id, legs=list(legs),
                                     origin=first.origin, destination=last.destination)
        for sid in legs:
            data.services[sid].booked += 1


def _gen_bookings(data: SeedData, rng: random.Random) -> None:
    svcs = sorted(data.services.values(), key=lambda s: s.sched_dep)
    target = {s.id: int(s.capacity * rng.uniform(0.72, 0.9)) for s in svcs}

    # 1) Connecting itineraries through hubs (own-airline flights only).
    for inbound in svcs:
        if inbound.mode != Mode.FLIGHT or inbound.operator != "AX" or inbound.destination not in HUBS:
            continue
        outs = [s for s in svcs if s.mode == Mode.FLIGHT and s.operator == "AX"
                and s.origin == inbound.destination and s.destination != inbound.origin
                and timedelta(minutes=MCT_MIN) <= s.sched_dep - inbound.sched_arr <= timedelta(minutes=150)]
        if not outs:
            continue
        n_conn = int(target[inbound.id] * 0.25)
        made = 0
        while made < n_conn:
            out = rng.choice(outs)
            size = rng.choices([1, 2, 3], weights=[8, 2, 1])[0]
            if (data.services[inbound.id].booked + size > target[inbound.id]
                    or data.services[out.id].booked + size > target[out.id]):
                break
            _add_booking(data, rng, [inbound.id, out.id], size)
            made += size

    # 2) Local point-to-point passengers up to target load.
    for s in svcs:
        while data.services[s.id].booked < target[s.id]:
            size = rng.choices([1, 2, 3, 4], weights=[10, 3, 1, 1])[0]
            size = min(size, target[s.id] - data.services[s.id].booked)
            _add_booking(data, rng, [s.id], size)
