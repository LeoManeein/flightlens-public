"""Watched flights and the 'price to beat' (best known price for the trip, from any source)."""
from __future__ import annotations

from datetime import datetime, timedelta

from flightlens.config import WatchedOption
from flightlens.models import CashOffer

CHECK_VALID = timedelta(hours=48)   # an airline-direct check counts as current for this long


def flights_text(offer: CashOffer) -> str:
    return " / ".join(" ".join(s.code for s in it.segments) for it in offer.itineraries)


def option_key(depart: str, ret: str, flights: str) -> str:
    """One choice of flights. The dates count: the same flight numbers fly every week."""
    return f"{depart} {ret} {flights}"


def matches_watch(offer: CashOffer, w: WatchedOption) -> bool:
    its = offer.itineraries
    if [s.code for s in its[0].segments] != w.out_flights or its[0].depart.date() != w.out_date:
        return False
    if not w.ret_flights:
        return len(its) == 1
    return (len(its) == 2 and [s.code for s in its[1].segments] == w.ret_flights
            and its[1].depart.date() == w.ret_date)


def price_to_beat(quotes: list[dict], checks: list[dict], now: datetime) -> dict | None:
    """Lowest of: prices you recorded (kept until deleted) and airline-direct checks from the last 48 h."""
    cands = [{"price": q["price"], "seller": q["seller"], "source": "user_reported", "at": q["created_at"],
              "depart": q["depart"], "ret": q["ret"], "flights": q.get("flights"), "note": q.get("note")} for q in quotes]
    cands += [{"price": c["verified_price"], "seller": c["sellers"], "source": "airline_direct", "at": c.get("priced_at", c["checked_at"]),
               "depart": c["depart"], "ret": c["ret"], "flights": c["flights"], "note": None}
              for c in checks if c["verified_price"] is not None and now - datetime.fromisoformat(c["checked_at"]) <= CHECK_VALID]
    return min(cands, key=lambda c: c["price"], default=None)
