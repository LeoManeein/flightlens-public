"""SerpApi's Google Flights results as a paid backup for searches Fli couldn't answer.

A search costs 1 paid call one-way and 2 round trip (outbounds, then returns for one of them). Queries match the
seller check's first step, so its cached answers are reused both ways. The seller stays UNKNOWN: only booking
options say who sells a fare. An empty answer is a SOURCE_ERROR, because SerpApi sometimes returns nothing for
flights that exist (docs/providers.md) and Fli couldn't answer either.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from functools import cache

from fli.models import Airline

from flightlens.config import LegPrefs, TripPrefs
from flightlens.filters import evaluate_itinerary
from flightlens.models import CashOffer, Freshness, Itinerary, SearchOutcome, Segment, Ticketing
from flightlens.verify.serpapi import SerpApiClient, SerpApiError, flight_code

LIVE_FOR = timedelta(minutes=10)  # an answer older than this (from a cache) is labelled CACHED


@cache
def _airline_codes() -> dict[str, str]:
    codes: dict[str, str] = {}
    for a in Airline:
        name = a.value.lower()
        codes.setdefault(name, a.name.lstrip("_"))
        codes.setdefault(name.removesuffix(" airlines"), a.name.lstrip("_"))
    return codes


def operating_carrier(text: str | None) -> str | None:
    """'SkyWest Airlines as Alaska SkyWest' → 'OO'. A name we can't match is kept as it is, so it stays visible."""
    if not text:
        return None
    words = text.lower().split()
    for n in range(len(words), 0, -1):
        if code := _airline_codes().get(" ".join(words[:n])):
            return code
    return text


def _segment(f: dict) -> Segment:
    code = flight_code(f["flight_number"])
    carrier, number = re.fullmatch(r"([A-Z0-9]{2})(\w+)", code).groups()
    dep, arr = f["departure_airport"], f["arrival_airport"]
    return Segment(carrier=carrier, flight_number=number, origin=dep["id"], destination=arr["id"],
                   depart=datetime.fromisoformat(dep["time"]), arrive=datetime.fromisoformat(arr["time"]),
                   duration_min=f["duration"], operating_carrier=operating_carrier(f.get("plane_and_crew_by")),
                   aircraft=f.get("airplane"))


def _itinerary(row: dict) -> Itinerary:
    return Itinerary(segments=[_segment(f) for f in row["flights"]], duration_min=row["total_duration"])


def _observed(data: dict) -> datetime:
    """When Google was actually asked (SerpApi reports UTC), in server-local time like every other timestamp."""
    raw = (data.get("search_metadata") or {}).get("created_at")
    if not raw:
        return datetime.now()
    return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=UTC).astimezone().replace(tzinfo=None)


def _offer(itineraries: list[Itinerary], price: float, observed_at: datetime) -> CashOffer:
    fresh = datetime.now() - observed_at <= LIVE_FOR
    return CashOffer(itineraries=itineraries, price=float(price), ticketing=Ticketing.SINGLE_TICKET, provider="serpapi",
                     observed_at=observed_at, freshness=Freshness.LIVE_SEARCH if fresh else Freshness.CACHED)


class SerpApiProvider:
    name = "serpapi"

    def __init__(self, client: SerpApiClient, max_searches: int, exclude_carriers: Iterable[str] = ()):
        """At most `max_searches` paid calls, however many the shared client still allows."""
        self._client, self._stop_at, self._exclude = client, client.calls + max_searches, set(exclude_carriers)

    def _ask(self, needed: int = 1, **params) -> tuple[list[dict], datetime]:
        """Priced rows, asking once more past SerpApi's cache if the first answer is empty."""
        for extra in ({}, {"no_cache": "true"}):
            if self._client.calls + needed > self._stop_at:
                raise SerpApiError("this run's paid-search limit is used up")
            data = self._client.flights(**params, **extra)
            rows = [r for r in (data.get("best_flights") or []) + (data.get("other_flights") or [])
                    if r.get("price") is not None and r.get("flights")]
            if rows:
                return rows, _observed(data)
        raise SerpApiError("no flights returned, which SerpApi sometimes does for flights that exist")

    def search_one_way(self, origin: str, dest: str, day: date, *, max_stops: int) -> SearchOutcome:
        query = {"origin": origin, "dest": dest, "date": day.isoformat()}
        try:
            rows, at = self._ask(departure_id=origin, arrival_id=dest, outbound_date=day.isoformat(), type="2")
            return SearchOutcome.success(self.name, "one_way", query, [_offer([_itinerary(r)], r["price"], at) for r in rows])
        except Exception as e:  # noqa: BLE001 — any failure is a SOURCE_ERROR, not "no flights"
            return SearchOutcome.failure(self.name, "one_way", query, _reason(e))

    def search_round_trip(self, origin: str, dest: str, out_day: date, ret_day: date, *, max_stops: int,
                          out_leg: LegPrefs | None = None, ret_leg: LegPrefs | None = None, top_n: int = 5) -> SearchOutcome:
        """Returns for one outbound only, the cheapest that fits the rules: each further one is another paid call."""
        query = {"origin": origin, "dest": dest, "out": out_day.isoformat(), "ret": ret_day.isoformat()}
        params = {"departure_id": origin, "arrival_id": dest, "outbound_date": out_day.isoformat(), "type": "1",
                  "return_date": ret_day.isoformat()}
        try:
            rows, _ = self._ask(needed=2, **params)
            prefs = TripPrefs(max_stops=max_stops)
            fits = [(r, it) for r in rows if r.get("departure_token")
                    and not evaluate_itinerary(it := _itinerary(r), out_leg or LegPrefs(), prefs)
                    and not self._exclude & set(it.carriers)]
            if not fits:
                return SearchOutcome.success(self.name, "round_trip", query, [])
            row, out = min(fits, key=lambda f: f[0]["price"])
            returns, at = self._ask(**params, departure_token=row["departure_token"])
            return SearchOutcome.success(self.name, "round_trip", query,
                                         [_offer([out, _itinerary(r)], r["price"], at) for r in returns])
        except Exception as e:  # noqa: BLE001
            return SearchOutcome.failure(self.name, "round_trip", query, _reason(e))


def _reason(e: Exception) -> str:
    return (str(e) if isinstance(e, SerpApiError) else f"unreadable answer ({type(e).__name__})")[:150]
