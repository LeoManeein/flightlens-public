"""Shared builders. Routes, flight numbers and fares are invented. Dates are in 2038 (same calendar as 2027)
because searches skip past dates, so near-term dates would make the suite expire."""
from datetime import datetime

import httpx
import pytest

from flightlens.models import CashOffer, Freshness, Itinerary, Segment, Ticketing


def seg(code: str, origin: str, dest: str, dep: str, arr: str) -> Segment:
    carrier, number = code[:2], code[2:]
    d, a = datetime.fromisoformat(dep), datetime.fromisoformat(arr)
    return Segment(carrier=carrier, flight_number=number, origin=origin, destination=dest,
                   depart=d, arrive=a, duration_min=int((a - d).total_seconds() // 60) or 1)


def itin(*segments: Segment, duration_min: int | None = None) -> Itinerary:
    dur = duration_min or int((segments[-1].arrive - segments[0].depart).total_seconds() // 60)
    return Itinerary(segments=list(segments), duration_min=dur)


def offer(*itins: Itinerary, price: float, ticketing=Ticketing.SINGLE_TICKET) -> CashOffer:
    return CashOffer(itineraries=list(itins), price=price, ticketing=ticketing, provider="test",
                     observed_at=datetime(2026, 12, 4, 12), freshness=Freshness.LIVE_SEARCH)


@pytest.fixture(autouse=True)
def no_live_serpapi(monkeypatch):
    """SerpApi can't be reached unless a test stands in for it."""
    monkeypatch.setattr("flightlens.verify.serpapi.new_http", lambda: httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(503))))


@pytest.fixture
def morning_out() -> Itinerary:
    # BOS 08:15 -> ORD 12:05 (MT), ORD 14:15 -> DEN 15:00 (PT); 525 min door to door
    return itin(seg("WS100", "BOS", "ORD", "2038-01-08T08:15", "2038-01-08T12:05"),
                seg("WS200", "ORD", "DEN", "2038-01-08T14:15", "2038-01-08T15:00"), duration_min=525)


@pytest.fixture
def daytime_return() -> Itinerary:
    # DEN 07:00 -> SLC, SLC 09:10 -> BOS 16:49... arrives before 17:00
    return itin(seg("AS700", "DEN", "SLC", "2038-01-10T07:00", "2038-01-10T08:08"),
                seg("AS800", "SLC", "BOS", "2038-01-10T09:10", "2038-01-10T17:30"), duration_min=450)
