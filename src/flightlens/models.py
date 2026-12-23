"""Normalized, provider-independent flight models.

Itineraries (what you fly) are kept separate from offers (what it costs, who sells it,
how fresh the price is). Times are airport-local, as every provider reports them.
"""
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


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
    def key(self) -> str:
        return "|".join(f"{s.code}@{s.depart:%Y-%m-%dT%H:%M}" for s in self.segments)

    def summary(self) -> str:
        via = "/".join(s.destination for s in self.segments[:-1])
        stops = "nonstop" if not self.stops else f"{self.stops} stop{'s' if self.stops > 1 else ''} ({via})"
        next_day = f" +{(self.arrive.date() - self.depart.date()).days}" if self.arrive.date() > self.depart.date() else ""
        return (f"{' '.join(s.code for s in self.segments)}  {self.origin} {self.depart:%a %b %d %H:%M} → "
                f"{self.destination} {self.arrive:%H:%M}{next_day}  {stops}, {self.duration_min // 60}h{self.duration_min % 60:02d}")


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

    @property
    def key(self) -> str:
        return " || ".join(i.key for i in self.itineraries)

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
