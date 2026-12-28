"""Which rules a search was run with. Some are part of the search itself: Google leaves out flights with more stops, and a
round trip lists return flights for only a few departures. Loosening one of those later can't bring back what was left out,
so the page has to say that a new search is needed."""
from __future__ import annotations

from collections.abc import Iterable

from pydantic import BaseModel, Field

from flightlens.config import LegPrefs, TimeWindow, TripConfig


class Asked(BaseModel):
    """The rules that decide which round trips are listed. The one-way searches only know the number of stops."""
    legs: list[LegPrefs]
    max_stops: int
    max_duration_hours: float | None = None
    exclude_carriers: list[str] = Field(default_factory=list)
    only_carriers: list[str] = Field(default_factory=list)


def asked(trip: TripConfig) -> Asked:
    p, legs = trip.prefs, [trip.tour.there, trip.tour.home] if trip.tour else [trip.outbound, trip.return_]
    return Asked(legs=legs, max_stops=p.max_stops, max_duration_hours=p.max_duration_hours, exclude_carriers=p.exclude_carriers,
                 only_carriers=p.only_carriers)


def _wider(now: TimeWindow | None, then: TimeWindow | None) -> bool:
    a, b = now or TimeWindow(), then or TimeWindow()
    return bool(b.start and (not a.start or a.start < b.start) or b.end and (not a.end or a.end > b.end))


def _looser_leg(now: LegPrefs, then: LegPrefs) -> bool:
    return _wider(now.depart_between, then.depart_between) or _wider(now.arrive_between, then.arrive_between) \
        or then.arrive_same_day and not now.arrive_same_day


def looser(now: Asked, query: dict) -> bool:
    """Whether flights this search left out may fit now. `query`: what was saved with it. One that says nothing about its rules
    was asked for every flight, or is older than this."""
    if query.get("max_stops") is not None and now.max_stops > query["max_stops"]:
        return True
    if not query.get("rules"):
        return False
    then = Asked.model_validate(query["rules"])
    hours, limit = now.max_duration_hours, then.max_duration_hours
    return (now.max_stops > then.max_stops or limit is not None and (hours is None or hours > limit)
            or bool(set(then.exclude_carriers) - set(now.exclude_carriers))
            or bool(then.only_carriers) and not (now.only_carriers and set(now.only_carriers) <= set(then.only_carriers))
            or any(map(_looser_leg, now.legs, then.legs)))


def needs_search(trip: TripConfig, queries: Iterable[dict]) -> bool:
    now = asked(trip)
    return any(looser(now, q) for q in queries)
