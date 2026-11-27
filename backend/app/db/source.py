"""Build the engines' world (network, travellers, bookings, crew, assets) from the Supabase `public` schema.

The engines think in cities (so an airport and a station in the same city are alternatives for each other):
London = LHR + EUS, Manchester = MAN + MPC, Glasgow = GLA + GLC. Each service keeps its real airport/station
in `origin_loc` / `destination_loc`. Operators map to the engines' roles: own airline / partner airline / rail.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

import psycopg

from ..domain import Asset, Booking, City, CrewMember, CrewPairing, Mode, Passenger, Service

CITY_CODE = {"London": "LON", "Manchester": "MAN", "Edinburgh": "EDI", "Glasgow": "GLA", "Birmingham": "BHM",
             "Crewe": "CRE"}
HUB_CITIES = {"LON", "MAN"}
MODE = {"air": Mode.FLIGHT, "rail": Mode.TRAIN, "road": Mode.BUS}
CREW_ROLE = {"pilot": "captain", "first_officer": "first_officer", "cabin_crew": "cabin", "train_driver": "driver",
             "conductor": "conductor"}
ASSET_KIND = {"signal": "signal", "track_circuit": "signal", "switch": "switch", "catenary": "power",
              "power": "power", "runway": "runway", "ils": "ils", "gate": "jet_bridge", "jet_bridge": "jet_bridge",
              "taxiway": "jet_bridge", "baggage_system": "jet_bridge"}
HEALTH = {"healthy": (1.0, "ok"), "ok": (1.0, "ok"), "degraded": (0.6, "degraded"), "failed": (0.1, "failed"),
          "under_repair": (0.3, "under_repair")}
LANGS = {"en", "es", "fr", "de", "hi"}


@dataclass
class Refs:
    """Business keys <-> database ids, for write-through."""
    location: dict[str, int] = field(default_factory=dict)        # location code -> id
    location_city: dict[str, str] = field(default_factory=dict)   # location code -> city code
    city_location: dict[str, int] = field(default_factory=dict)   # city code -> a location id (coaches, tasks)
    service: dict[str, int] = field(default_factory=dict)         # service_no -> id
    booking: dict[str, int] = field(default_factory=dict)         # reference -> id
    traveller: dict[str, int] = field(default_factory=dict)       # passenger id -> id
    staff: dict[str, int] = field(default_factory=dict)           # crew id -> id
    asset: dict[str, int] = field(default_factory=dict)           # code -> id
    segment: dict[str, int] = field(default_factory=dict)         # code -> id
    pairing: dict[str, int] = field(default_factory=dict)         # code -> id
    reserve_rows: dict[str, list[int]] = field(default_factory=dict)  # team id -> reserve_roster ids


class SourceData:
    """Same shape as seed.SeedData, plus database references and road times."""

    def __init__(self) -> None:
        self.cities: dict[str, City] = {}
        self.services: dict[str, Service] = {}
        self.passengers: dict[str, Passenger] = {}
        self.bookings: dict[str, Booking] = {}
        self.crew: dict[str, CrewMember] = {}
        self.pairings: dict[str, CrewPairing] = {}
        self.reserve_teams: dict[str, list[str]] = {}
        self.assets: dict[str, Asset] = {}
        self.road_min: dict[frozenset, int] = {}
        self.refs = Refs()
        self.ops_date: date | None = None


def city_code(name: str | None, fallback: str) -> str:
    return CITY_CODE.get(name or "", (name or fallback)[:3].upper())


def road_minutes(a: City, b: City) -> int:
    """Coach time from straight-line distance: x1.3 for roads, 70 km/h average."""
    r = 6371.0
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dp, dl = p2 - p1, math.radians(b.lon - a.lon)
    km = 2 * r * math.asin(math.sqrt(math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2))
    return int(round(km * 1.3 / 70 * 60))


def load(conn: psycopg.Connection, operators: dict[str, str]) -> SourceData:
    """operators: operator name -> internal code (AX own airline, PZ partner, RL rail)."""
    d = SourceData()
    q = lambda sql: conn.execute(sql).fetchall()  # noqa: E731

    # ------------------------------------------------------------------ places
    locs = q("SELECT id, code, name, type, city, latitude, longitude FROM locations ORDER BY id")
    by_city: dict[str, list] = defaultdict(list)
    for lid, code, name, typ, city, lat, lon in locs:
        cc = city_code(city, code)
        by_city[cc].append((lid, code, typ, float(lat or 0), float(lon or 0)))
        d.refs.location[code] = lid
        d.refs.location_city[code] = cc
    for cc, ls in by_city.items():
        d.cities[cc] = City(code=cc, name=next((c for c, v in CITY_CODE.items() if v == cc), cc),
                            lat=sum(x[3] for x in ls) / len(ls), lon=sum(x[4] for x in ls) / len(ls),
                            has_airport=any(x[2] == "airport" for x in ls), has_rail=any(x[2] == "station" for x in ls),
                            is_hub=cc in HUB_CITIES)
        d.refs.city_location[cc] = next((x[0] for x in ls if x[2] == "station"), ls[0][0])
    codes = list(d.cities.values())
    for i, a in enumerate(codes):
        for b in codes[i + 1:]:
            d.road_min[frozenset({a.code, b.code})] = road_minutes(a, b)
    loc_code = {lid: code for lid, code, *_ in locs}
    seg = {sid: code for sid, code in q("SELECT id, code FROM segments")}
    d.refs.segment = {code: sid for sid, code in seg.items()}

    # ------------------------------------------------------------------ services
    vehicles = {vid: code for vid, code in q("SELECT id, code FROM vehicles")}
    segs: dict[int, list[str]] = defaultdict(list)
    for sid, sgid in q("SELECT service_id, segment_id FROM service_segments ORDER BY service_id, sequence"):
        segs[sid].append(seg[sgid])
    rows = q("SELECT id, service_no, mode, operator, origin_id, destination_id, scheduled_departure, scheduled_arrival, "
             "estimated_departure, estimated_arrival, status, vehicle_id, capacity, booked_count "
             "FROM services WHERE created_by_incident_id IS NULL ORDER BY scheduled_departure, id")
    for sid, no, mode, op, o, dst, sd, sa, ed, ea, status, vid, cap, booked in rows:
        m = MODE.get(mode, Mode.FLIGHT)
        internal = operators.get(op or "", "COACH" if m == Mode.BUS else ("RL" if m == Mode.TRAIN else "PZ"))
        d.services[no] = Service(
            id=no, mode=m, operator=internal, operator_name=op, origin=d.refs.location_city[loc_code[o]],
            destination=d.refs.location_city[loc_code[dst]], origin_loc=loc_code[o], destination_loc=loc_code[dst],
            sched_dep=sd, sched_arr=sa, est_dep=ed or sd, est_arr=ea or sa, capacity=cap, booked=booked,
            status=status if status in ("scheduled", "delayed", "cancelled", "departed", "arrived") else "scheduled",
            segments=segs.get(sid, []) if m == Mode.TRAIN else [], tail_or_unit=vehicles.get(vid))
        d.refs.service[no] = sid
    if d.services:
        d.ops_date = min(s.sched_dep for s in d.services.values()).date()
    svc_no = {sid: no for no, sid in d.refs.service.items()}

    # ------------------------------------------------------------------ travellers & bookings
    for tid, name, email, phone, lang, channel, tier, needs, party in q(
            "SELECT id, full_name, email, phone, preferred_language, preferred_channel, priority_tier, special_needs, "
            "party_id FROM travellers ORDER BY id"):
        ch = {"sms": "sms", "email": "email"}.get(channel or "", "app")
        n = (needs or "").lower()
        pid = f"T{tid}"
        d.passengers[pid] = Passenger(
            id=pid, name=name, language=lang if lang in LANGS else "en", channel=ch,
            contact=(phone if ch == "sms" and phone else email), tier="premium" if tier in ("vip", "priority") else "standard",
            prm=any(k in n for k in ("wheelchair", "mobility", "visual", "assistance")), medical="medical" in n,
            party_id=f"PTY{party}" if party else None)
        d.refs.traveller[pid] = tid
    legs: dict[int, list[str]] = defaultdict(list)
    for bid, sid in q("SELECT booking_id, service_id FROM booking_legs WHERE status='confirmed' ORDER BY booking_id, leg_seq"):
        if sid in svc_no:
            legs[bid].append(svc_no[sid])
    for bid, ref, tid, status in q("SELECT id, reference, traveller_id, status FROM bookings ORDER BY id"):
        ls = legs.get(bid)
        if not ls or f"T{tid}" not in d.passengers:
            continue
        d.bookings[ref] = Booking(id=ref, passenger_id=f"T{tid}", legs=ls, origin=d.services[ls[0]].origin,
                                  destination=d.services[ls[-1]].destination,
                                  status=status if status in ("confirmed", "disrupted", "reaccommodated", "self_rebooked") else "confirmed")
        d.refs.booking[ref] = bid

    # ------------------------------------------------------------------ crew, pairings, reserves
    rules = {(r, m): (v, p or {}) for r, m, v, p in q("SELECT rule_type, scope_mode, value_minutes, params FROM transit_rules")}
    staff_city: dict[int, str] = {}
    for sid, name, role, base, is_res in q("SELECT id, full_name, role, base_location_id, is_reserve FROM staff ORDER BY id"):
        staff_city[sid] = d.refs.location_city.get(loc_code.get(base, ""), "LON")
        if role in CREW_ROLE:
            cid = f"S{sid}"
            d.crew[cid] = CrewMember(id=cid, name=name, role=CREW_ROLE[role], base=staff_city[sid], is_reserve=is_res)
            d.refs.staff[cid] = sid
    members: dict[int, list[str]] = defaultdict(list)
    for pid, sid in q("SELECT pairing_id, staff_id FROM pairing_members ORDER BY pairing_id, id"):
        if f"S{sid}" in d.crew:
            members[pid].append(f"S{sid}")
    psvc: dict[int, list[str]] = defaultdict(list)
    for pid, sid in q("SELECT pairing_id, service_id FROM pairing_services ORDER BY pairing_id, sequence"):
        if sid in svc_no:
            psvc[pid].append(svc_no[sid])
    for pid, code, mode, rep, rel in q("SELECT id, code, mode, report_time, release_time FROM crew_pairings ORDER BY id"):
        services = psvc.get(pid)
        if not services:
            continue
        m = MODE.get(mode, Mode.FLIGHT)
        v, p = rules.get(("max_duty", mode), (780 if m == Mode.FLIGHT else 600, {}))
        extra = max(0, len(services) - int(p.get("free_legs", 99)))
        first, last = d.services[services[0]], d.services[services[-1]]
        d.pairings[code] = CrewPairing(
            id=code, crew_ids=members.get(pid, []), services=services, mode=m,
            report_offset_min=int((first.sched_dep - rep).total_seconds() // 60) if rep else 60,
            release_offset_min=int((rel - last.sched_arr).total_seconds() // 60) if rel else 30,
            max_duty_min=int(v - extra * int(p.get("penalty_per_extra_leg_min", 0))))
        d.refs.pairing[code] = pid
        for c in d.pairings[code].crew_ids:
            d.crew[c].assigned_pairing = code
    teams: dict[tuple[str, bool], list[tuple[int, str]]] = defaultdict(list)
    for rid, sid in q("SELECT id, staff_id FROM reserve_roster ORDER BY id"):
        cid = f"S{sid}"
        if cid in d.crew:
            teams[(d.crew[cid].base, d.crew[cid].role in ("driver", "conductor"))].append((rid, cid))
    for (city, rail), people in teams.items():
        if rail:
            tid = f"RSV-RAIL-{city}"
            d.reserve_teams[tid] = [c for _, c in people]
            d.refs.reserve_rows[tid] = [r for r, _ in people]
        else:
            for i in range(0, len(people), 3):          # one flight-deck + cabin team per three reserves
                tid = f"RSV-{city}-{i // 3 + 1}"
                d.reserve_teams[tid] = [c for _, c in people[i:i + 3]]
                d.refs.reserve_rows[tid] = [r for r, _ in people[i:i + 3]]

    # ------------------------------------------------------------------ assets
    seg_from = {sid: loc_code[f] for sid, f in q("SELECT id, from_location_id FROM segments")}
    for aid, code, typ, lid, sgid, health in q(
            "SELECT id, code, asset_type, location_id, segment_id, health_status FROM assets ORDER BY id"):
        kind = ASSET_KIND.get(typ or "", "ils" if code.startswith("ILS") else "jet_bridge")
        loc = d.refs.location_city.get(loc_code.get(lid, "") or seg_from.get(sgid, ""), "LON")
        h, st = HEALTH.get(health or "healthy", (1.0, "ok"))
        d.assets[code] = Asset(id=code, kind=kind, location=loc, segment=seg.get(sgid), health=h, status=st,
                               criticality="high" if kind in ("signal", "power", "switch", "runway") else "medium")
        d.refs.asset[code] = aid
    return d
