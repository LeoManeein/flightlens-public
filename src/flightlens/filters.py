"""Hard-constraint evaluation. Every rejection carries a human-readable reason."""
from __future__ import annotations

from pydantic import BaseModel

from flightlens.airports import same_city
from flightlens.carry_on import CarryOnRules
from flightlens.config import LegPrefs, TripPrefs
from flightlens.models import CarryOn, CashOffer, Itinerary, hours_there
from flightlens.scoring import TripValue, trip_value
from flightlens.workdays import WorkCalendar


class Evaluation(BaseModel):
    offer: CashOffer
    reasons: list[str]
    carry_on: CarryOn
    carry_on_blocked: bool = False  # rejected by the carry-on rules table (a fare check may still clear it)
    value: TripValue | None = None

    @property
    def rank_cost(self) -> float:
        return self.value.effective_cost if self.value else self.offer.price

    @property
    def passes(self) -> bool:
        return not self.reasons


def evaluate_itinerary(it: Itinerary, leg: LegPrefs, prefs: TripPrefs) -> list[str]:
    reasons = []
    where = f"{it.origin}→{it.destination}"
    if leg.depart_between and not leg.depart_between.contains(it.depart.time()):
        reasons.append(f"{where} departs {it.depart:%H:%M}, outside {leg.depart_between.describe()}")
    if leg.arrive_between and not leg.arrive_between.contains(it.arrive.time()):
        reasons.append(f"{where} arrives {it.arrive:%H:%M}, outside {leg.arrive_between.describe()}")
    if leg.arrive_same_day and it.arrive.date() != it.depart.date():
        reasons.append(f"{where} arrives next day ({it.arrive:%a %H:%M})")
    if it.stops > prefs.max_stops:
        reasons.append(f"{where} has {it.stops} stops (max {prefs.max_stops})")
    if prefs.max_duration_hours is not None and it.duration_min > prefs.max_duration_hours * 60:
        reasons.append(f"{where} takes {it.duration_min / 60:.1f}h (max {prefs.max_duration_hours:g}h)")
    return reasons


def airlines_allowed(it: Itinerary, prefs: TripPrefs) -> bool:
    return not set(prefs.exclude_carriers) & set(it.carriers) and not prefs.other_airlines(it.sellers)


def evaluate_offer(offer: CashOffer, legs: list[LegPrefs], prefs: TripPrefs, rules: CarryOnRules,
                   cal: WorkCalendar | None = None) -> Evaluation:
    reasons: list[str] = []
    for it, leg in zip(offer.itineraries, legs, strict=True):
        reasons += evaluate_itinerary(it, leg, prefs)
    if not offer.flyable:  # not a rule of the trip, so nothing can loosen it (ruled_out.py)
        landed, leaves = offer.itineraries[0].destination, offer.itineraries[-1].origin
        reasons.append(f"flies home from {leaves} before landing {'there' if landed == leaves else f'in {landed}'}")
    elif prefs.min_hours_at_destination and len(offer.itineraries) >= 2:
        out, back = offer.itineraries[0], offer.itineraries[-1]
        hours = hours_there(out, back)
        if hours < prefs.min_hours_at_destination:
            reasons.append(f"only {hours:.0f}h in {out.destination} (min {prefs.min_hours_at_destination:g}h)")
    if prefs.same_home_airport and len(offer.itineraries) >= 2 and offer.itineraries[0].origin != offer.itineraries[-1].destination:
        reasons.append(f"leaves from {offer.itineraries[0].origin} but lands back at {offer.itineraries[-1].destination}")
    if not prefs.other_city_home and len(offer.itineraries) >= 2:
        landed, leaves = offer.itineraries[0].destination, offer.itineraries[-1].origin
        if not same_city(landed, leaves):
            reasons.append(f"lands at {landed} but flies home from {leaves}, another city")
    for c in offer.carriers:
        if c in prefs.exclude_carriers:
            reasons.append(f"excluded carrier {c}")
    for c in prefs.other_airlines(list(dict.fromkeys(c for it in offer.itineraries for c in it.sellers))):
        reasons.append(f"{c} isn't one of your airlines ({', '.join(prefs.only_carriers)})")
    carry_on = rules.for_offer(offer)
    blocked = prefs.carry_on_required and carry_on == CarryOn.EXCLUDED
    if blocked:
        bad = [c for c, bag in rules.by_carrier(offer).items() if bag == CarryOn.EXCLUDED]
        reasons.append(f"lowest fare on {', '.join(bad)} excludes a full carry-on (basic economy) — higher fare needed")
    value = trip_value(offer, cal, prefs) if cal and offer.flyable else None
    return Evaluation(offer=offer, reasons=reasons, carry_on=carry_on, carry_on_blocked=blocked, value=value)
