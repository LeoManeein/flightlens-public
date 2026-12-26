"""Trip value: PTO used, time at the destination and an effective cost that trades them off
against price using the trip's own $ values (TripPrefs.pto_day_cost / extra_day_value)."""
from __future__ import annotations

from pydantic import BaseModel

from flightlens.config import TripPrefs
from flightlens.models import CashOffer, Itinerary, hours_there
from flightlens.workdays import WorkCalendar


class TripValue(BaseModel):
    pto_days: int
    stay_hours: float | None      # landing at the destination → departing it
    days_there: int | None        # calendar days at the destination, landing day and leaving day included
    effective_cost: float         # price + PTO cost − value of time there; lower is better


def trip_value(offer: CashOffer, cal: WorkCalendar, prefs: TripPrefs) -> TripValue:
    return value_of(offer.itineraries, offer.price, cal, prefs)


def value_of(itineraries: list[Itinerary], price: float, cal: WorkCalendar, prefs: TripPrefs) -> TripValue:
    out, last = itineraries[0], itineraries[-1]
    # A one-way alone doesn't say whether it starts or ends the trip, so its travel day always counts.
    round_trip = len(itineraries) >= 2
    pto = cal.trip_pto_days(out.depart, last.arrive) if round_trip else cal.pto_days(out.depart.date(), last.arrive.date())
    stay = hours_there(out, last) if round_trip else None
    # Flying home from another time zone can leave on an earlier date than it landed.
    days = max((last.depart.date() - out.arrive.date()).days + 1, 1) if round_trip else None
    effective = price + pto * prefs.pto_day_cost - (prefs.extra_day_value * stay / 24 if stay else 0)
    return TripValue(pto_days=pto, stay_hours=stay, days_there=days, effective_cost=round(effective, 2))
