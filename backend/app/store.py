"""In-memory operations data store (the 'ops system of record' for the demo).

All mutations go through the orchestrator's single worker, so no locking is
needed for writes; readers (API) only get consistent snapshots via copies.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any, Callable, Optional

from .domain import (
    Asset, Booking, City, CrewMember, CrewPairing, Notification, Passenger,
    RebookingOffer, Service, StaffTask, WorkOrder,
)
from .seed import ROAD_MIN, generate


class OpsStore:
    def __init__(self, ops_date: date, seed: int = 42, loader: Optional[Callable[[], Any]] = None) -> None:
        """loader: returns a SeedData-like object (e.g. from the database); default = generated demo world."""
        self.seed = seed
        self.loader = loader
        self._load(ops_date, seed)

    def reset(self) -> None:
        """Regenerate the ops day in place: schedule, bookings, crews, assets; drop all recovery state."""
        self._load(self.ops_date, self.seed)

    def _load(self, ops_date: date, seed: int) -> None:
        data = self.loader() if self.loader else generate(ops_date, seed)
        self.ops_date = getattr(data, "ops_date", None) or ops_date
        self.road_min: dict[frozenset, int] = getattr(data, "road_min", None) or ROAD_MIN   # coach road minutes
        self.refs = getattr(data, "refs", None)          # database ids (None for the generated world)
        self.cities: dict[str, City] = data.cities
        self.services: dict[str, Service] = data.services
        self.passengers: dict[str, Passenger] = data.passengers
        self.bookings: dict[str, Booking] = data.bookings
        self.crew: dict[str, CrewMember] = data.crew
        self.pairings: dict[str, CrewPairing] = data.pairings
        self.reserve_teams: dict[str, list[str]] = data.reserve_teams
        self.reserves_used: dict[str, str] = {}          # team id -> incident id
        self.assets: dict[str, Asset] = data.assets
        self.work_orders: dict[str, WorkOrder] = {}
        self.tasks: dict[str, StaffTask] = {}
        self.notifications: dict[str, Notification] = {}
        self.offers: dict[str, RebookingOffer] = {}
        self._rebuild_indexes()

    # -- indexes -----------------------------------------------------------
    def _rebuild_indexes(self) -> None:
        self.bookings_by_service: dict[str, list[str]] = defaultdict(list)
        for b in self.bookings.values():
            for sid in b.legs:
                self.bookings_by_service[sid].append(b.id)
        self.pairing_by_service: dict[str, str] = {}
        for p in self.pairings.values():
            for sid in p.services:
                self.pairing_by_service[sid] = p.id
        self.services_by_unit: dict[str, list[str]] = defaultdict(list)
        for s in sorted(self.services.values(), key=lambda s: s.sched_dep):
            if s.tail_or_unit:
                self.services_by_unit[s.tail_or_unit].append(s.id)

    # -- booking mutations ---------------------------------------------------
    def move_booking(self, booking_id: str, new_legs: list[str], status: str = "reaccommodated") -> bool:
        """Atomically move a booking's remaining journey onto new legs.

        Keeps legs already flown (not in the disrupted part) is the caller's
        responsibility: new_legs is the full new itinerary. Returns False (and
        changes nothing) if any new leg lacks a free seat.
        """
        b = self.bookings[booking_id]
        old = set(b.legs)
        added = [sid for sid in new_legs if sid not in old]
        for sid in added:
            svc = self.services.get(sid)
            if svc is None or svc.status == "cancelled" or svc.seats_free < 1:
                return False
        for sid in b.legs:
            if sid not in new_legs:
                self.services[sid].booked = max(0, self.services[sid].booked - 1)
                if booking_id in self.bookings_by_service[sid]:
                    self.bookings_by_service[sid].remove(booking_id)
        for sid in added:
            self.services[sid].booked += 1
            self.bookings_by_service[sid].append(booking_id)
        b.legs = list(new_legs)
        b.status = status  # type: ignore[assignment]
        return True

    def add_bus_service(self, svc: Service) -> None:
        self.services[svc.id] = svc

    def free_reserve_team(self, base: str, mode_rail: bool) -> str | None:
        for tid in self.reserve_teams:
            if tid in self.reserves_used:
                continue
            if mode_rail and tid.startswith("RSV-RAIL-") and tid.endswith(base):
                return tid
            if not mode_rail and tid.startswith(f"RSV-{base}-"):
                return tid
        return None

    def stats(self) -> dict:
        return {
            "ops_date": self.ops_date.isoformat(),
            "services": len(self.services),
            "flights": sum(1 for s in self.services.values() if s.mode.value == "flight"),
            "trains": sum(1 for s in self.services.values() if s.mode.value == "train"),
            "buses": sum(1 for s in self.services.values() if s.mode.value == "bus"),
            "passengers": len(self.passengers),
            "bookings": len(self.bookings),
            "connecting_bookings": sum(1 for b in self.bookings.values() if len(b.legs) > 1),
            "crew": len(self.crew),
            "pairings": len(self.pairings),
            "assets": len(self.assets),
        }
