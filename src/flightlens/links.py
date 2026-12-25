"""Google Flights booking-page links for exact flights (no network, no SerpApi cost).

The page lists every seller (airline and agencies) for those flights with their fares and a
"Continue" button. Built with Fli's deterministic `tfs` token. One link per ticket: separate
tickets are bought separately.
"""
from __future__ import annotations

from fli.search._proto import LegSpec, build_tfs_token, passenger_codes

from flightlens.models import CashOffer, Itinerary, Ticketing

BASE = "https://www.google.com/travel/flights/booking?tfs="


def _legs(it: Itinerary) -> list[LegSpec]:
    return [LegSpec(origin=s.origin, dep_date=s.depart.date().isoformat(), dest=s.destination,
                    airline=s.carrier, flight_number=s.flight_number) for s in it.segments]


def _url(its: list[Itinerary]) -> str:
    token = build_tfs_token([_legs(i) for i in its], is_one_way=len(its) == 1, passengers=passenger_codes(None), seat=1)
    return f"{BASE}{token}&curr=USD&hl=en&gl=us"


def booking_links(offer: CashOffer) -> list[dict]:
    its = offer.itineraries
    if offer.ticketing == Ticketing.SINGLE_TICKET and len(its) == 2:
        codes = " / ".join(" ".join(s.code for s in i.segments) for i in its)
        route = (f"{its[0].origin}⇄{its[0].destination}" if (its[1].origin, its[1].destination) == (its[0].destination, its[0].origin)
                 else f"{its[0].origin}→{its[0].destination}, {its[1].origin}→{its[1].destination}")
        return [{"label": f"Round trip {route} ({codes})", "url": _url(its)}]
    return [{"label": f"{i.origin}→{i.destination} {i.depart:%b} {i.depart.day} ({' '.join(s.code for s in i.segments)})",
             "url": _url([i])} for i in its]
