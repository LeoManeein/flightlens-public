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
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime

from fli.models import Airport, MaxStops, PassengerInfo, SeatType, SortBy, TripType
from fli.models.google_flights.base import FlightResult, FlightSegment, TimeRestrictions
from fli.models.google_flights.flights import FlightSearchFilters
from fli.search import SearchFlights, SearchParseError, _tfs, flights
from fli.search.client import Client

from flightlens.config import LegPrefs, TimeWindow, TripPrefs, split_airports
from flightlens.filters import airlines_allowed, evaluate_itinerary
from flightlens.home import HomeOffline, never_on_server
from flightlens.models import CashOffer, Freshness, Itinerary, SearchOutcome, Segment, Ticketing

# Google localizes by IP; pin the locale so a server in another country returns the same USD prices.
LOCALE = {"currency": "USD", "country": "US", "language": "en"}
# Google throttles a burst from one IP (2026-12-06: 33 back-to-back searches from one server, 7 came back
# as ErrorResponse after the first ~17). Space requests out; Fli's own retry only waits ~2 s in total.
MIN_GAP_S, MAX_GAP_S = 2.0, 4.0
# Google's page lists about 9 flights until "View more flights" is pressed. This is what pressing it adds to the address
# (docs/providers.md). Without it the app missed 117 of 126 flights in one search, with it a search is still one request.
EVERY_FLIGHT = "tfu=EgYIABABGAA"
# Even then Google stops at 300, keeping the cheapest. A list this long gets the nonstops and other shorter flights added.
FULL_LIST = 290
AFTER_WORK = 18  # the hour from which leaving takes no day off, unless someone's work calendar says otherwise
# Returns kept for each departure of a round trip: those that fit the rules, and a few that show why others don't.
KEEP_FITTING, KEEP_OTHERS = 40, 5


log = logging.getLogger(__name__)
_extract_payload, _fetch_payload, _page_url = _tfs.extract_payload, flights.fetch_payload, _tfs.page_url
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


def _full_page_url(*args, **kw) -> str:
    return f"{_page_url(*args, **kw)}&{EVERY_FLIGHT}"


_tfs.extract_payload = _results_only
flights.page_url = _full_page_url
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
_FEWER_STOPS = {MaxStops.ANY: MaxStops.TWO_OR_FEWER_STOPS, MaxStops.TWO_OR_FEWER_STOPS: MaxStops.ONE_STOP_OR_FEWER,
                MaxStops.ONE_STOP_OR_FEWER: MaxStops.NON_STOP}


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


class _Search(SearchFlights):
    """Fli asks for the return flights of the cheapest few departures. These are the cheapest that fit the trip's rules, so a full
    list doesn't spend them on long flights nobody can take, with one after work
    (`_with_an_evening`). If none fits, they are the cheapest, to show why."""

    def __init__(self):
        super().__init__()
        self.fits: Callable[[Itinerary], bool] | None = None

    def _fetch_flights(self, filters, *, tracker=None, **kw):
        listed = []

        class Count:
            def record(self, rows: int) -> None:
                listed.append(rows)
                if tracker is not None:
                    tracker.record(rows)
        found = super()._fetch_flights(filters, tracker=Count(), **kw)
        fewer = _FEWER_STOPS.get(filters.stops)
        if fewer is None or not listed or listed[0] < FULL_LIST:
            return found
        more = self._fetch_flights(filters.model_copy(update={"stops": fewer}), **kw | {"capture_session": False})
        every = {_itinerary(f).key: f for f in [*(more or []), *(found or [])]}
        return sorted(every.values(), key=lambda f: (f.price is None, f.price or 0)) or None

    def _expand_multi_leg(self, flights, filters, *, top_n, **kw):
        fitting = [f for f in flights if self.fits(_itinerary(f))] if self.fits else flights
        return super()._expand_multi_leg(_with_an_evening(fitting, top_n) or flights, filters, top_n=top_n, **kw)


def _with_an_evening(fitting: list[FlightResult], top_n: int) -> list[FlightResult]:
    """Leaving after work saves a day off, so it can be the best trip without being among the cheapest departures. When none of those
    does, the cheapest that leaves then takes the last place. It takes no request more."""
    def after_work(f: FlightResult) -> bool:
        leaves = f.legs[0].departure_datetime
        return leaves.weekday() < 5 and leaves.hour >= AFTER_WORK
    first, rest = fitting[:top_n], fitting[top_n:]
    late = next((f for f in rest if after_work(f) and f.price is not None), None)
    return fitting if late is None or top_n < 2 or any(map(after_work, first)) else [*first[:-1], late]


def _fits(leg: LegPrefs | None, max_stops: int, prefs: TripPrefs | None) -> Callable[[Itinerary], bool]:
    prefs = prefs or TripPrefs(max_stops=max_stops)
    return lambda it: not evaluate_itinerary(it, leg or LegPrefs(), prefs) and airlines_allowed(it, prefs)


def _worth_keeping(offers: list[CashOffer], fits: Callable[[Itinerary], bool]) -> list[CashOffer]:
    """A long-haul round trip can list hundreds of returns for each departure, and all of them are saved."""
    kept, seen = [], Counter()
    for o in sorted(offers, key=lambda o: o.price):
        group = o.itineraries[0].key, fits(o.itineraries[1])
        seen[group] += 1
        if seen[group] <= (KEEP_FITTING if group[1] else KEEP_OTHERS):
            kept.append(o)
    return kept


def _as_asked(offers: list[CashOffer], *legs: tuple[str, str, date]) -> list[CashOffer]:
    """Only flights on the route and day asked for, priced in dollars. Google has always answered with those, but a wrong one
    would be shown as a real price. If none is right, the answer isn't usable."""
    def right(o: CashOffer) -> bool:
        return o.currency == LOCALE["currency"] and o.price > 0 and all(
            it.origin in split_airports(a) and it.destination in split_airports(b) and it.depart.date() == day
            for it, (a, b, day) in zip(o.itineraries, legs, strict=True))
    good = [o for o in offers if right(o)]
    if len(good) < len(offers):
        log.warning("Left out %d of %d flights that aren't what was asked for", len(offers) - len(good), len(offers))
    if offers and not good:
        raise SearchParseError("Google answered with flights for another route, day or currency")
    return good


class FliProvider:
    name = "fli"

    def __init__(self, client: SearchFlights | None = None, pacer: Pacer | None = None):
        self.client = client or _Search()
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
            offers = _as_asked([offer_from_fli([r], now) for r in rows if r.price is not None], (origin, dest, day))
            return SearchOutcome.success(self.name, "one_way", query, offers)
        except Exception as e:  # noqa: BLE001 — any provider failure is a SOURCE_ERROR, not "no flights"
            return SearchOutcome.failure(self.name, "one_way", query, _reason(e))

    def search_round_trip(self, origin, dest, out_day, ret_day, *, max_stops, out_leg: LegPrefs | None = None,
                          ret_leg: LegPrefs | None = None, top_n=5, prefs: TripPrefs | None = None) -> SearchOutcome:
        query = {"origin": origin, "dest": dest, "out": out_day.isoformat(), "ret": ret_day.isoformat(),
                 "max_stops": max_stops, "top_n": top_n}
        try:
            segs = [self._segment(origin, dest, out_day, _leg_restrictions(out_leg)),
                    self._segment(dest, origin, ret_day, _leg_restrictions(ret_leg))]
            never_on_server()
            self.pacer.wait()
            self.client.fits = _fits(out_leg, max_stops, prefs)
            combos = self.client.search(self._filters(TripType.ROUND_TRIP, segs, max_stops), top_n=top_n, **LOCALE) or []
            now = datetime.now()
            offers = _as_asked([offer_from_fli(list(c), now) for c in combos if c[-1].price is not None],
                               (origin, dest, out_day), (dest, origin, ret_day))
            offers = _worth_keeping(offers, _fits(ret_leg, max_stops, prefs))
            return SearchOutcome.success(self.name, "round_trip", query, offers)
        except Exception as e:  # noqa: BLE001
            return SearchOutcome.failure(self.name, "round_trip", query, _reason(e))
