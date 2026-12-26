"""Minimal SerpApi Google Flights client (search, return legs, booking options).

Every call spends one search from the monthly quota, so the client counts calls and enforces
an optional budget. Errors never include the request URL (it carries the API key).
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

import httpx

from flightlens.models import CarryOn

URL = "https://serpapi.com/search.json"
logging.getLogger("httpx").setLevel(logging.WARNING)  # its request log would include the key, which is in the URL
logging.getLogger("httpcore").setLevel(logging.WARNING)


class SerpApiError(Exception):
    pass


class KeyRejected(SerpApiError):
    pass


class BudgetExceeded(SerpApiError):
    pass


def carry_on_from_baggage(items: list[str]) -> CarryOn:
    """Google Flights' per-fare baggage strings, e.g. '1 free carry-on', 'Carry-on bag: 35'."""
    text = " ".join(items).lower()
    if "free carry-on" in text:
        return CarryOn.INCLUDED
    if "carry-on" in text:
        return CarryOn.EXCLUDED
    return CarryOn.UNKNOWN


def asked_at(data: dict) -> datetime | None:
    """When Google was asked for this answer, which a cache may have kept for hours. SerpApi reports UTC; returned in
    server-local time like every other timestamp. None if it can't be read: the answer is paid for and still good."""
    raw = (data.get("search_metadata") or {}).get("created_at")
    try:
        at = datetime.fromisoformat(raw.removesuffix(" UTC"))
    except (AttributeError, ValueError):
        return None
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone().replace(tzinfo=None)


def flight_code(serp_flight_number: str) -> str:
    return re.sub(r"\s+", "", serp_flight_number)


# Google's "View more flights" (docs/providers.md, 2026-12-26). Its first page has every nonstop but few flights with a stop, and
# the whole list ends at the 300 cheapest, which can leave out a dear nonstop. So each is asked for what only it is sure to have.
WHOLE_LIST = {"show_hidden": "true"}


def listed(data: dict) -> list[dict]:
    return (data.get("best_flights") or []) + (data.get("other_flights") or [])


def new_http() -> httpx.Client:
    return httpx.Client(timeout=60)


class ResponseCache(Protocol):
    def get(self, key: str) -> dict | None: ...
    def put(self, key: str, data: dict) -> None: ...


def cache_key(params: dict) -> str:
    return json.dumps({k: v for k, v in sorted(params.items()) if k not in ("api_key", "no_cache")})


class SerpApiClient:
    """`calls` counts paid HTTP requests only; cache hits are free.

    cache:   optional response cache (FlightLens keeps one in SQLite) so the same query isn't paid twice.
    on_call: optional callback(params) invoked for every paid request (the monthly ledger). It may return a callback
             for when the request has ended.
    """

    def __init__(self, api_key: str, http: httpx.Client | None = None, max_calls: int | None = None,
                 cache: ResponseCache | None = None, on_call: Callable[[dict], Callable[[], None] | None] | None = None):
        if not api_key:
            raise SerpApiError("SERPAPI_API_KEY is not set")
        self._key = api_key
        self._http = http or new_http()
        self.max_calls = max_calls
        self.calls = 0
        self.cache_hits = 0
        self._cache = cache
        self._on_call = on_call

    def flights(self, **params) -> dict:
        """One google_flights request. Returns {} when Google has no results for the query."""
        key = cache_key(params)
        if self._cache is not None and "no_cache" not in params and (hit := self._cache.get(key)) is not None:
            self.cache_hits += 1
            return hit
        data = self._request(params)
        if self._cache is not None:
            self._cache.put(key, data)  # the cache ignores empty results
        return data

    def cached(self, **params) -> dict | None:
        """An answer already paid for, if there is one."""
        return self._cache.get(cache_key(params)) if self._cache is not None else None

    def _request(self, params: dict) -> dict:
        if self.max_calls is not None and self.calls >= self.max_calls:
            raise BudgetExceeded(f"SerpApi call budget of {self.max_calls} reached")
        self.calls += 1
        ended = self._on_call(params) if self._on_call else None
        query = {"engine": "google_flights", "hl": "en", "gl": "us", "currency": "USD", **params, "api_key": self._key}
        try:
            r = self._http.get(URL, params=query)
        except httpx.HTTPError as e:
            raise SerpApiError(f"network error: {type(e).__name__}") from None
        finally:
            if ended:
                ended()
        if r.status_code != 200:
            raise SerpApiError(f"HTTP {r.status_code}: {_safe_error(r)}")
        data = r.json()
        if err := data.get("error"):
            if "hasn't returned any results" in err:
                return {}
            raise SerpApiError(err)
        return data

    def account(self) -> dict:
        """Plan and remaining searches (free; does not count against the quota)."""
        try:
            r = self._http.get("https://serpapi.com/account.json", params={"api_key": self._key}, timeout=5)
        except httpx.HTTPError as e:
            raise SerpApiError(f"network error: {type(e).__name__}") from None
        if r.status_code in (401, 403):
            raise KeyRejected(f"HTTP {r.status_code}")
        if r.status_code != 200:
            raise SerpApiError(f"HTTP {r.status_code}")
        try:
            return dict(r.json())
        except (ValueError, TypeError):
            raise SerpApiError("the answer couldn't be read") from None


def _safe_error(r: httpx.Response) -> str:
    try:
        return str(r.json().get("error", ""))[:200]
    except ValueError:
        return r.text[:200]
