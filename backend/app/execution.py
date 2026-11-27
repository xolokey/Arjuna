"""Execution of an approved recovery option.

Applies the plan to the ops store (service changes, rebookings, coaches,
reserve crews, maintenance dispatch), creates ordered staff tasks with
dependencies, and sends personalised passenger notifications with
self-service rebooking offers.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Optional

from .agents.comms import T, render
from .domain import (
    ActionType, Incident, Mode, Notification, PlanAction, PlanVersion, RebookingOffer,
    RecoveryOption, Service, StaffTask, utcnow,
)
from .engines.impact import Effect
from .engines.recovery import RecoveryContext, find_itineraries
from .store import OpsStore

log = logging.getLogger("execution")

# Task ordering: 1 = network/ops decisions, 2 = resource mobilisation, 3 = customer-facing.
ORDER = {
    ActionType.DISPATCH_MAINTENANCE: 1, ActionType.RESERVE_CREW: 1, ActionType.CANCEL_SERVICE: 1,
    ActionType.HOLD_SERVICE: 1, ActionType.BUS_BRIDGE: 2, ActionType.REROUTE_PARTNER: 2,
    ActionType.ALT_MODE_RAIL: 2, ActionType.REBOOK: 3, ActionType.HOTEL: 3, ActionType.MEAL_VOUCHER: 3,
}
REASON_TEXT = {
    "en": {"airport_capacity": "severe weather", "runway_failure": "a runway closure",
           "rail_segment_failure": "an infrastructure fault on the line", "service_failure": "an operational issue"},
    "es": {"airport_capacity": "condiciones meteorológicas adversas", "runway_failure": "el cierre de una pista",
           "rail_segment_failure": "una avería en la infraestructura de la línea",
           "service_failure": "una incidencia operativa"},
    "fr": {"airport_capacity": "conditions météo sévères", "runway_failure": "la fermeture d'une piste",
           "rail_segment_failure": "un incident d'infrastructure sur la ligne",
           "service_failure": "un incident d'exploitation"},
    "de": {"airport_capacity": "Unwetter", "runway_failure": "eine Pistensperrung",
           "rail_segment_failure": "eine Infrastrukturstörung auf der Strecke",
           "service_failure": "eine Betriebsstörung"},
    "hi": {"airport_capacity": "खराब मौसम", "runway_failure": "रनवे बंद होने",
           "rail_segment_failure": "रेल लाइन में तकनीकी खराबी", "service_failure": "परिचालन समस्या"},
}


def reason_text(lang: str, disruption_type: str) -> str:
    table = REASON_TEXT.get(lang, REASON_TEXT["en"])
    return table.get(disruption_type, table["service_failure"])


class Executor:
    def __init__(self, store: OpsStore, publish) -> None:
        self.store = store
        self.publish = publish

    # ------------------------------------------------------------------
    def apply_service_effects(self, effects: dict[str, Effect], option: RecoveryOption,
                              excluded: set[str]) -> None:
        for sid, eff in effects.items():
            svc = self.store.services[sid]
            if eff.cancelled:
                svc.status = "cancelled"
            else:
                svc.est_dep, svc.est_arr = eff.new_dep, eff.new_arr
                if svc.delay_min > 0 and svc.status == "scheduled":
                    svc.status = "delayed"
        for a in option.actions:
            if a.id in excluded:
                continue
            if a.type == ActionType.CANCEL_SERVICE and a.service_id:
                self.store.services[a.service_id].status = "cancelled"
            elif a.type == ActionType.HOLD_SERVICE and a.service_id:
                svc = self.store.services[a.service_id]
                hold = timedelta(minutes=int(a.extra.get("hold_min", 0)))
                svc.est_dep += hold
                svc.est_arr += hold
                svc.status = "delayed"

    def execute(self, inc: Incident, plan: PlanVersion, option: RecoveryOption, effects: dict[str, Effect],
                excluded: set[str], templates: T, template_source: dict[str, str],
                now: datetime) -> dict:
        store = self.store
        self.apply_service_effects(effects, option, excluded)
        stats = defaultdict(int)
        case_by_booking: dict[str, tuple[str, dict]] = {}
        failed_bookings: list[str] = []

        for a in option.actions:
            if a.id in excluded:
                stats["actions_excluded"] += 1
                continue
            if a.type in (ActionType.REBOOK, ActionType.REROUTE_PARTNER, ActionType.ALT_MODE_RAIL):
                for bid in a.booking_ids:
                    b = store.bookings[bid]
                    if a.from_service not in b.legs:
                        failed_bookings.append(bid)
                        continue
                    keep = b.legs[:b.legs.index(a.from_service)]
                    if store.move_booking(bid, keep + a.to_services):
                        stats["pax_rebooked"] += 1
                        case_by_booking[bid] = ("rebooked", {"legs": a.to_services})
                    else:
                        failed_bookings.append(bid)
            elif a.type == ActionType.BUS_BRIDGE:
                x = a.extra
                bus = Service(
                    id=x["bus_id"], mode=Mode.BUS, operator="COACH", origin=x["origin"], destination=x["destination"],
                    sched_dep=datetime.fromisoformat(x["dep"]), sched_arr=datetime.fromisoformat(x["arr"]),
                    est_dep=datetime.fromisoformat(x["dep"]), est_arr=datetime.fromisoformat(x["arr"]),
                    capacity=int(x["coaches"]) * 50,
                )
                if bus.id in store.services:   # same coach slot reused by a re-plan: add capacity
                    store.services[bus.id].capacity += bus.capacity
                else:
                    store.add_bus_service(bus)
                for bid in a.booking_ids:
                    b = store.bookings[bid]
                    leg = x["disrupted_legs"].get(bid)
                    if leg not in b.legs:
                        failed_bookings.append(bid)
                        continue
                    keep = b.legs[:b.legs.index(leg)]
                    if store.move_booking(bid, keep + [bus.id]):
                        stats["pax_on_coach"] += 1
                        case_by_booking[bid] = ("coach", {"legs": [bus.id]})
                    else:
                        failed_bookings.append(bid)
                stats["coaches"] += int(x["coaches"])
            elif a.type == ActionType.HOTEL:
                for bid in a.booking_ids:
                    store.bookings[bid].status = "disrupted"
                    case_by_booking[bid] = ("hotel", {})
                stats["pax_hotel"] += len(a.booking_ids)
            elif a.type == ActionType.HOLD_SERVICE:
                for bid in a.booking_ids:
                    case_by_booking[bid] = ("held", {"service": a.service_id})
                stats["services_held"] += 1
            elif a.type == ActionType.RESERVE_CREW:
                store.reserves_used[a.extra["team_id"]] = inc.id
                stats["reserve_crews"] += 1
            elif a.type == ActionType.CANCEL_SERVICE:
                stats["services_cancelled_crew"] += 1
            elif a.type == ActionType.DISPATCH_MAINTENANCE:
                wo = store.work_orders.get(a.extra.get("work_order_id", ""))
                if wo:
                    wo.status = "dispatched"
                    store.assets[wo.asset_id].status = "under_repair"

        # Inventory moved since planning: re-solve the few bookings that failed, live.
        if failed_bookings:
            ctx = RecoveryContext(store, plan.assessment, plan.impact, {}, now)
            for bid in failed_bookings:
                b = store.bookings[bid]
                p = store.passengers[b.passenger_id]
                disrupted = next((s for s in b.legs if store.services[s].status == "cancelled"), b.legs[0])
                keep = b.legs[:b.legs.index(disrupted)]
                frm = store.services[disrupted].origin
                found = find_itineraries(ctx, frm, b.destination, now, 1,
                                         {sid: s.seats_free for sid, s in store.services.items()},
                                         lambda s: s.mode != Mode.BUS and not (p.unaccompanied_minor and s.operator == "PZ"),
                                         limit=1)
                if found and store.move_booking(bid, keep + found[0][0]):
                    stats["pax_rebooked_live"] += 1
                    case_by_booking[bid] = ("rebooked", {"legs": found[0][0]})
                else:
                    b.status = "disrupted"
                    stats["pax_hotel"] += 1
                    case_by_booking[bid] = ("hotel", {})

        tasks = self._create_tasks(inc, plan.version, option, excluded)
        notes, offers = self._notify_passengers(inc, plan, case_by_booking, templates, template_source, now)
        return dict(stats=dict(stats), tasks=len(tasks), notifications=notes, offers=offers,
                               failed_then_resolved=len(failed_bookings))

    # ------------------------------------------------------------------
    def _create_tasks(self, inc: Incident, version: int, option: RecoveryOption,
                      excluded: set[str]) -> list[StaffTask]:
        created: list[StaffTask] = []
        first_stage: dict[Optional[str], list[str]] = defaultdict(list)
        actions = sorted((a for a in option.actions if a.id not in excluded), key=lambda a: ORDER.get(a.type, 3))
        for a in actions:
            order = ORDER.get(a.type, 3)
            deps = []
            if order == 3:
                # Customer-facing work waits for network decisions at the same station.
                deps = first_stage.get(a.station, []) + first_stage.get(None, [])
            t = StaffTask(
                incident_id=inc.id, plan_version=version, action_id=a.id, role=a.assignee_role,
                station=a.station, title=f"{a.type.value.replace('_', ' ').capitalize()} · {a.station or 'network'}", detail=a.description,
                order=order, depends_on=deps, status="blocked" if deps else "sent",
                sent_at=None if deps else utcnow(),
            )
            if order == 1:
                first_stage[a.station].append(t.id)
            self.store.tasks[t.id] = t
            created.append(t)
            if t.status == "sent":
                self._notify_staff(t)
        return created

    def _notify_staff(self, t: StaffTask) -> None:
        n = Notification(
            incident_id=t.incident_id, recipient_type="staff", recipient_id=f"{t.role}@{t.station or 'HQ'}",
            channel="ops-app", language="en", subject=t.title, body=t.detail,
            delivery_status="delivered",
        )
        self.store.notifications[n.id] = n
        self.publish("task.sent", t.model_dump(mode="json"))

    def unblock_tasks(self) -> list[StaffTask]:
        released = []
        for t in self.store.tasks.values():
            if t.status != "blocked":
                continue
            if all(self.store.tasks[d].status in ("acknowledged", "done") for d in t.depends_on):
                t.status, t.sent_at = "sent", utcnow()
                self._notify_staff(t)
                released.append(t)
        return released

    # ------------------------------------------------------------------
    def _describe(self, legs: list[str]) -> tuple[str, Optional[datetime]]:
        parts, arr = [], None
        for sid in legs:
            s = self.store.services[sid]
            parts.append(f"{s.id} {s.origin}-{s.destination} dep {s.est_dep:%H:%M}")
            arr = s.est_arr
        return " + ".join(parts), arr

    def make_offers(self, inc: Incident, booking_id: str, assigned_legs: Optional[list[str]],
                    keep: list[str], frm: str, now: datetime, plan: PlanVersion) -> list[RebookingOffer]:
        store = self.store
        b = store.bookings[booking_id]
        p = store.passengers[b.passenger_id]
        out = []
        if assigned_legs:
            desc, arr = self._describe(assigned_legs)
            out.append(RebookingOffer(incident_id=inc.id, booking_id=booking_id, passenger_id=p.id,
                                      keep_legs=keep, legs=assigned_legs, mode_summary=desc,
                                      est_arrival=arr or now, is_assigned=True, status="accepted"))
        ctx = RecoveryContext(store, plan.assessment, plan.impact, {}, now)
        inv = {sid: s.seats_free for sid, s in store.services.items()}
        found = find_itineraries(ctx, frm, b.destination, now + timedelta(minutes=30), 1, inv,
                                 lambda s: s.mode != Mode.BUS and not (p.unaccompanied_minor and s.operator == "PZ"),
                                 limit=4)
        for legs, _, arr in found:
            if assigned_legs and legs == assigned_legs:
                continue
            desc, _ = self._describe(legs)
            out.append(RebookingOffer(incident_id=inc.id, booking_id=booking_id, passenger_id=p.id,
                                      keep_legs=keep, legs=legs, mode_summary=desc, est_arrival=arr))
            if len(out) >= 4:
                break
        for o in out:
            store.offers[o.id] = o
        return out

    def _notify_passengers(self, inc: Incident, plan: PlanVersion, case_by_booking: dict[str, tuple[str, dict]],
                           templates: T, template_source: dict[str, str], now: datetime) -> tuple[int, int]:
        store = self.store
        affected = {p.booking_id: p for p in plan.impact.passengers}
        bookings = set(affected) | set(case_by_booking)
        n_notes = n_offers = 0
        for bid in sorted(bookings):
            b = store.bookings[bid]
            pax = store.passengers[b.passenger_id]
            case, info = case_by_booking.get(bid, ("delayed", {}))
            pi = affected.get(bid)
            orig_leg = pi.affected_service if pi else b.legs[0]
            osvc = store.services.get(orig_leg)
            service_txt = f"{orig_leg} {osvc.origin}-{osvc.destination}" if osvc else orig_leg
            itinerary, arrival = "", None
            offer_ids: list[str] = []
            if case in ("rebooked", "coach"):
                itinerary, arrival = self._describe(info["legs"])
            elif case == "held":
                _, arrival = self._describe(b.legs)
                service_txt = info["service"]
            else:
                _, arrival = self._describe(b.legs)
            if case in ("rebooked", "coach", "hotel"):
                legs_now = b.legs
                assigned = info.get("legs")
                keep = legs_now[:legs_now.index(assigned[0])] if assigned and assigned[0] in legs_now else \
                    legs_now[:legs_now.index(orig_leg)] if orig_leg in legs_now else []
                offers = self.make_offers(inc, bid, assigned if case == "rebooked" else None, keep,
                                          store.services[orig_leg].origin if orig_leg in store.services else b.origin,
                                          now, plan)
                offer_ids = [o.id for o in offers]
                n_offers += len(offers)
            subject, body = render(
                templates, pax.language, case, name=pax.name.split()[0], service=service_txt,
                reason=reason_text(pax.language, plan.assessment.disruption_type),
                itinerary=itinerary or "-", arrival=f"{arrival:%H:%M} UTC" if arrival else "tomorrow",
                options_link=f"/travellers/{pax.id}/offers",
            )
            n = Notification(incident_id=inc.id, recipient_type="passenger", recipient_id=pax.id,
                             channel=pax.channel, language=pax.language, subject=subject, body=body,
                             offer_ids=offer_ids, delivery_status="delivered",
                             source="llm" if template_source.get(pax.language) == "llm" else "rules")
            store.notifications[n.id] = n
            n_notes += 1
        self.publish("notifications.sent", {"incident_id": inc.id, "passengers": n_notes, "offers": n_offers})
        return n_notes, n_offers

    # ------------------------------------------------------------------
    def accept_offer(self, offer_id: str) -> RebookingOffer:
        store = self.store
        o = store.offers.get(offer_id)
        if o is None:
            raise KeyError(offer_id)
        if o.status == "accepted":
            return o
        if o.status != "open":
            raise ValueError(f"offer is {o.status}")
        if not store.move_booking(o.booking_id, o.keep_legs + o.legs, status="self_rebooked"):
            o.status = "unavailable"
            raise ValueError("seats no longer available on this option")
        o.status = "accepted"
        for other in store.offers.values():
            if other.booking_id == o.booking_id and other.id != o.id and other.status in ("open", "accepted"):
                other.status = "expired"
        self.publish("offer.accepted", o.model_dump(mode="json"))
        return o
