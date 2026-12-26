"""Fli (Google Flights, unofficial) — free discovery provider.

Verified 2026-12-04: search + time windows work; bags/basic-economy filters are ignored by
Google's search transport; booking options (seller) are blocked (fli#223). So Fli prices are
LIVE_SEARCH with seller UNKNOWN.
"""
from __future__ import annotations

import functools
import json
import logging
import math
import random
import threading
import time
from datetime import date, datetime

from fli.models import Airport, MaxStops, PassengerInfo, SeatType, SortBy, TripType
from fli.models.google_flights.base import FlightResult, FlightSegment, TimeRestrictions
from fli.models.google_flights.flights import FlightSearchFilters
from fli.search import SearchFlights, SearchParseError, _tfs, flights
from fli.search.client import Client

from flightlens.config import LegPrefs, TimeWindow, split_airports
from flightlens.home import HomeOffline, never_on_server
from flightlens.models import CashOffer, Freshness, Itinerary, SearchOutcome, Segment, Ticketing

# Google localizes by IP; pin the locale so a server in another country returns the same USD prices.
LOCALE = {"currency": "USD", "country": "US", "language": "en"}
# Google throttles a burst from one IP (2026-12-06: 33 back-to-back searches from one server, 7 came back
# as ErrorResponse after the first ~17). Space requests out; Fli's own retry only waits ~2 s in total.
MIN_GAP_S, MAX_GAP_S = 2.0, 4.0


log = logging.getLogger(__name__)
_extract_payload, _fetch_payload = _tfs.extract_payload, flights.fetch_payload
_unreadable = threading.local()  # start of the unreadable answer to the current page; Fli fetches return flights in threads


def _results_only(html: str):
    """Google can send an error, or something else unreadable, where the results go. Fli 0.11.1 then takes it for
    results: it skips its own retry and reports a changed format. None makes it retry."""
    payload = _extract_payload(html)
    if payload is None:
        return None
    try:  # the same read Fli does next; real "no flights" answers have null here and pass
        for part in (payload[2], payload[3]):
            if isinstance(part, list):
                iter(part[0])
    except (IndexError, KeyError, TypeError):
        _unreadable.answer = json.dumps(payload)[:200]
        log.warning("Google's answer has no readable flight results: %s", _unreadable.answer)
        return None
    return payload


def _fetch_or_show(client, url: str):
    """Fli's page fetch, but when every try fails the error carries what Google sent, for the alert and the dashboard."""
    _unreadable.answer = None
    payload = _fetch_payload(client, url)
    if payload is None and _unreadable.answer:
        raise SearchParseError(f"no ds:1 payload. Google sent: {_unreadable.answer}")
    return payload


_tfs.extract_payload = _results_only
flights.fetch_payload = _fetch_or_show


def _refused_on_server(send):
    @functools.wraps(send)
    def guarded(*args, **kw):
        never_on_server()
        return send(*args, **kw)
    return guarded


# Every request Fli makes goes through these two, so nothing can reach Google from the deployed server.
Client.get, Client.post = _refused_on_server(Client.get), _refused_on_server(Client.post)


def _reason(e: Exception) -> str:
    if isinstance(e, HomeOffline):
        return f"Not searched: {e}."
    if isinstance(e, SearchParseError) and "no ds:1 payload" in str(e):
        _, found, answer = str(e).partition("Google sent: ")
        return ("Google didn't return results. It usually means it is limiting requests from this address or checking "
                f"for bots; try again in a few minutes. ({type(e).__name__})" + (f" Google sent: {answer}" if found else ""))
    return f"{type(e).__name__}: {e}"


class Pacer:
    """Keeps a random 2–4 s gap between the starts of consecutive requests. Thread-safe."""

    def __init__(self, min_gap=MIN_GAP_S, max_gap=MAX_GAP_S, *, clock=time.monotonic, sleep=time.sleep,
                 rand=random.uniform):
        self.min_gap, self.max_gap = min_gap, max_gap
        self._clock, self._sleep, self._rand = clock, sleep, rand
        self._lock = threading.Lock()
        self._last: float | None = None

    def wait(self) -> None:
        with self._lock:
            if self._last is not None:
                remaining = self._last + self._rand(self.min_gap, self.max_gap) - self._clock()
                if remaining > 0:
                    self._sleep(remaining)
            self._last = self._clock()


# One pacer per process: concurrent jobs share the server's IP, so they share the gap too.
_PACER = Pacer()

_STOPS = {0: MaxStops.NON_STOP, 1: MaxStops.ONE_STOP_OR_FEWER, 2: MaxStops.TWO_OR_FEWER_STOPS}


def _code(enum_member) -> str:
    return enum_member.name.lstrip("_")


def _itinerary(r: FlightResult) -> Itinerary:
    return Itinerary(
        duration_min=r.duration,
        segments=[
            Segment(carrier=_code(leg.airline), flight_number=leg.flight_number,
                    origin=_code(leg.departure_airport), destination=_code(leg.arrival_airport),
                    depart=leg.departure_datetime, arrive=leg.arrival_datetime, duration_min=leg.duration,
                    operating_carrier=_code(leg.operating_airline) if leg.operating_airline else None,
                    aircraft=leg.aircraft)
            for leg in r.legs
        ],
    )


def offer_from_fli(rows: list[FlightResult], observed_at: datetime) -> CashOffer:
    """One-way: [row]. Round trip: [outbound, return] — the last row's price is the journey total."""
    return CashOffer(
        itineraries=[_itinerary(r) for r in rows],
        price=rows[-1].price,
        currency=rows[-1].currency or "USD",
        ticketing=Ticketing.SINGLE_TICKET,
        provider="fli",
        observed_at=observed_at,
        freshness=Freshness.LIVE_SEARCH,
    )


def _restrictions(depart: TimeWindow | None, arrive: TimeWindow | None = None) -> TimeRestrictions | None:
    """Widen to whole hours (Google filters by hour); exact minutes are re-checked locally."""
    def lo(t):
        return t.hour if t and t.hour > 0 else None

    def hi(t):
        h = math.ceil(t.hour + t.minute / 60) if t else None
        return h if h is not None and 0 < h <= 23 else None

    tr = TimeRestrictions(earliest_departure=lo(depart.start) if depart else None,
                          latest_departure=hi(depart.end) if depart else None,
                          earliest_arrival=lo(arrive.start) if arrive else None,
                          latest_arrival=hi(arrive.end) if arrive else None)
    return tr if any(v is not None for v in tr.model_dump().values()) else None


def _leg_restrictions(leg: LegPrefs | None) -> TimeRestrictions | None:
    return _restrictions(leg.depart_between, leg.arrive_between) if leg else None


class FliProvider:
    name = "fli"

    def __init__(self, client: SearchFlights | None = None, pacer: Pacer | None = None):
        self.client = client or SearchFlights()
        self.pacer = pacer or _PACER

    def _segment(self, o: str, d: str, day: date, tr: TimeRestrictions | None = None) -> FlightSegment:
        return FlightSegment(departure_airport=[[Airport[c], 0] for c in split_airports(o)],
                             arrival_airport=[[Airport[c], 0] for c in split_airports(d)],
                             travel_date=day.isoformat(), time_restrictions=tr)

    def _filters(self, trip_type, segments, max_stops) -> FlightSearchFilters:
        return FlightSearchFilters(trip_type=trip_type, passenger_info=PassengerInfo(adults=1),
                                   flight_segments=segments, stops=_STOPS.get(max_stops, MaxStops.ANY),
                                   seat_type=SeatType.ECONOMY, sort_by=SortBy.CHEAPEST)

    def search_one_way(self, origin, dest, day, *, max_stops) -> SearchOutcome:
        query = {"origin": origin, "dest": dest, "date": day.isoformat(), "max_stops": max_stops}
        try:
            f = self._filters(TripType.ONE_WAY, [self._segment(origin, dest, day)], max_stops)
            never_on_server()  # before waiting for a turn
            self.pacer.wait()
            rows = self.client.search(f, **LOCALE) or []
            now = datetime.now()
            offers = [offer_from_fli([r], now) for r in rows if r.price is not None]
            return SearchOutcome.success(self.name, "one_way", query, offers)
        except Exception as e:  # noqa: BLE001 — any provider failure is a SOURCE_ERROR, not "no flights"
            return SearchOutcome.failure(self.name, "one_way", query, _reason(e))

    def search_round_trip(self, origin, dest, out_day, ret_day, *, max_stops, out_leg: LegPrefs | None = None,
                          ret_leg: LegPrefs | None = None, top_n=5) -> SearchOutcome:
        query = {"origin": origin, "dest": dest, "out": out_day.isoformat(), "ret": ret_day.isoformat(),
                 "max_stops": max_stops, "top_n": top_n}
        try:
            segs = [self._segment(origin, dest, out_day, _leg_restrictions(out_leg)),
                    self._segment(dest, origin, ret_day, _leg_restrictions(ret_leg))]
            never_on_server()
            self.pacer.wait()
            combos = self.client.search(self._filters(TripType.ROUND_TRIP, segs, max_stops), top_n=top_n, **LOCALE) or []
            now = datetime.now()
            offers = [offer_from_fli(list(c), now) for c in combos if c[-1].price is not None]
            return SearchOutcome.success(self.name, "round_trip", query, offers)
        except Exception as e:  # noqa: BLE001
            return SearchOutcome.failure(self.name, "round_trip", query, _reason(e))
