"""Trip value: PTO used, time at the destination and an effective cost that trades them off
against price using the trip's own $ values (TripPrefs.pto_day_cost / extra_day_value)."""
from __future__ import annotations

from pydantic import BaseModel

from flightlens.config import TripPrefs
from flightlens.models import CashOffer
from flightlens.workdays import WorkCalendar


class TripValue(BaseModel):
    pto_days: int
    stay_hours: float | None      # landing at the destination → departing it (local times there)
    days_there: int | None        # calendar days at the destination, landing day and leaving day included
    effective_cost: float         # price + PTO cost − value of time there; lower is better


def trip_value(offer: CashOffer, cal: WorkCalendar, prefs: TripPrefs) -> TripValue:
    out = offer.itineraries[0]
    last = offer.itineraries[-1]
    pto = cal.pto_days(out.depart.date(), last.arrive.date())
    stay = (last.depart - out.arrive).total_seconds() / 3600 if len(offer.itineraries) >= 2 else None
    days = (last.depart.date() - out.arrive.date()).days + 1 if len(offer.itineraries) >= 2 else None
    effective = offer.price + pto * prefs.pto_day_cost - (prefs.extra_day_value * stay / 24 if stay else 0)
    return TripValue(pto_days=pto, stay_hours=stay, days_there=days, effective_cost=round(effective, 2))
