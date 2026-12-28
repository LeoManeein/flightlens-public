"""Normalized, provider-independent flight models.

Itineraries (what you fly) are kept separate from offers (what it costs, who sells it,
how fresh the price is). Times are airport-local, as every provider reports them.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum
from functools import cached_property
from typing import Any

from pydantic import BaseModel, Field

from flightlens.airports import same_city


class Freshness(StrEnum):
    """Where a price came from and how current it is."""

    LIVE_SEARCH = "live_search"
    CACHED = "cached"
    USER_REPORTED = "user_reported"
    ESTIMATED = "estimated"


class SellerConfidence(StrEnum):
    """How sure we are that the fare is sold airline-direct (orthogonal to freshness)."""

    UNKNOWN = "unknown"
    THIRD_PARTY = "third_party"
    AIRLINE_SELLER_QUOTED = "airline_seller_quoted"
    AIRLINE_VERIFIED = "airline_verified"


class CarryOn(StrEnum):
    INCLUDED = "included"
    UNKNOWN = "unknown"
    EXCLUDED = "excluded"


class Ticketing(StrEnum):
    SINGLE_TICKET = "single_ticket"
    SEPARATE_TICKETS = "separate_tickets"


class SearchStatus(StrEnum):
    OK = "ok"
    NO_RESULTS = "no_results"
    SOURCE_ERROR = "source_error"


class Segment(BaseModel):
    carrier: str
    flight_number: str
    origin: str
    destination: str
    depart: datetime  # local to origin
    arrive: datetime  # local to destination
    duration_min: int
    operating_carrier: str | None = None
    aircraft: str | None = None

    @property
    def code(self) -> str:
        return f"{self.carrier}{self.flight_number}"


class Itinerary(BaseModel):
    """One direction of travel: an ordered list of segments."""

    segments: list[Segment]
    duration_min: int

    @property
    def origin(self) -> str:
        return self.segments[0].origin

    @property
    def destination(self) -> str:
        return self.segments[-1].destination

    @property
    def depart(self) -> datetime:
        return self.segments[0].depart

    @property
    def arrive(self) -> datetime:
        return self.segments[-1].arrive

    @property
    def stops(self) -> int:
        return len(self.segments) - 1

    @property
    def carriers(self) -> list[str]:
        out: list[str] = []
        for s in self.segments:
            for c in (s.carrier, s.operating_carrier):
                if c and c not in out:
                    out.append(c)
        return out

    @property
    def sellers(self) -> list[str]:
        """The airlines whose flight numbers these are, whoever flies the plane."""
        return list(dict.fromkeys(s.carrier for s in self.segments))

    @cached_property  # a trip with several stops asks for it hundreds of thousands of times. `segments` never change
    def key(self) -> str:
        return "|".join(f"{s.code}@{s.depart:%Y-%m-%dT%H:%M}" for s in self.segments)

    def summary(self) -> str:
        via = "/".join(s.destination for s in self.segments[:-1])
        stops = "nonstop" if not self.stops else f"{self.stops} stop{'s' if self.stops > 1 else ''} ({via})"
        next_day = f" +{(self.arrive.date() - self.depart.date()).days}" if self.arrive.date() > self.depart.date() else ""
        return (f"{' '.join(s.code for s in self.segments)}  {self.origin} {self.depart:%a %b %d %H:%M} → "
                f"{self.destination} {self.arrive:%H:%M}{next_day}  {stops}, {self.duration_min // 60}h{self.duration_min % 60:02d}")


def _duration_fits(it: Itinerary) -> bool:
    """The duration agrees with the local times: clocks differ by whole quarter hours, and by at most 26 hours."""
    clocks = (it.arrive - it.depart) - timedelta(minutes=it.duration_min)
    return it.duration_min > 0 and abs(clocks) <= timedelta(hours=26) and not clocks % timedelta(minutes=15)


def _time_there(out: Itinerary, back: Itinerary) -> timedelta | None:
    """From landing there to flying home, negative if it leaves first. None: can't be known.
    Airports of one city share a clock. Otherwise the durations put both moments on the clock at home, if the trip ends in the
    city it started from. That clock may change during the trip, which makes this an hour off. It can only turn the order
    around for stays under an hour, too short to get from one city to another."""
    if same_city(out.destination, back.origin):
        return back.depart - out.arrive
    if not same_city(out.origin, back.destination) or not (_duration_fits(out) and _duration_fits(back)):
        return None
    return (back.arrive - timedelta(minutes=back.duration_min)) - (out.depart + timedelta(minutes=out.duration_min))


def lands_in_time(out: Itinerary, back: Itinerary) -> bool:
    """The flight home leaves after the flight there has landed, or the order can't be known."""
    there = _time_there(out, back)
    return there is None or there > timedelta(0)


def hours_there(out: Itinerary, back: Itinerary) -> float:
    """Hours from landing there to flying home. If they can't be known, what the local times say, but never below zero."""
    there = _time_there(out, back)
    return (max(back.depart - out.arrive, timedelta(0)) if there is None else there).total_seconds() / 3600


class CashOffer(BaseModel):
    """A price for a whole journey (one itinerary per direction)."""

    itineraries: list[Itinerary]
    price: float
    currency: str = "USD"
    ticketing: Ticketing
    provider: str
    observed_at: datetime
    freshness: Freshness
    seller: SellerConfidence = SellerConfidence.UNKNOWN
    seller_name: str | None = None
    booking_url: str | None = None

    @cached_property  # as above. A copy keeps it, so never give one other `itineraries`
    def key(self) -> str:
        return " || ".join(i.key for i in self.itineraries)

    @property
    def flyable(self) -> bool:
        """False for a round trip whose flight home leaves before the flight there has landed."""
        return len(self.itineraries) < 2 or lands_in_time(self.itineraries[0], self.itineraries[-1])

    @property
    def carriers(self) -> list[str]:
        out: list[str] = []
        for i in self.itineraries:
            out += [c for c in i.carriers if c not in out]
        return out


class SearchOutcome(BaseModel):
    """Result of one provider call. A SOURCE_ERROR must never be read as 'no flights'."""

    provider: str
    kind: str  # one_way | round_trip
    query: dict[str, Any]
    status: SearchStatus
    offers: list[CashOffer] = Field(default_factory=list)
    error: str | None = None
    observed_at: datetime = Field(default_factory=datetime.now)

    @classmethod
    def success(cls, provider: str, kind: str, query: dict, offers: list[CashOffer]) -> SearchOutcome:
        status = SearchStatus.OK if offers else SearchStatus.NO_RESULTS
        return cls(provider=provider, kind=kind, query=query, status=status, offers=offers)

    @classmethod
    def failure(cls, provider: str, kind: str, query: dict, message: str) -> SearchOutcome:
        return cls(provider=provider, kind=kind, query=query, status=SearchStatus.SOURCE_ERROR, error=message)
