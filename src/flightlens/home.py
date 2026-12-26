"""Run the free Fli searches on a home computer. Since 2026-12-16 Google answers the server's address with blank pages,
while the same searches work from home (docs/providers.md).

Server: `HomeFirst` hands each search to `QUEUE` while a helper is connected. The deployed server never contacts Google
itself: without a helper its searches fail as "couldn't check". Automatic runs wait for the helper first (scheduler.py), then
use the SerpApi backup. FlightLens run locally searches from the computer it is on.
Home: `flightlens home` asks the server for work, runs it and sends the answer back. It only makes outgoing requests,
and its Access token reaches nothing but the two /api/home routes it uses (web/api.py). The queue is in memory:
searches belong to a running job, and a restart ends those anyway.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from datetime import date, datetime
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from flightlens.config import LegPrefs, TripPrefs
from flightlens.models import SearchOutcome, SellerConfidence
from flightlens.providers.base import CashProvider

ONLINE_FOR_S = 30.0       # connected if it asked for work this recently (it asks every few seconds)
STEADY_FOR_S = 90.0       # a sleeping Mac wakes for up to a minute at a time, too short for a run
ANSWER_TIMEOUT_S = 120.0  # Fli's own retries included
RESEND_AFTER_S = (2, 5, 10)  # a finished answer is sent again after a blip, well within the time the server waits
AWAKE_FOR_S = 300         # one search holds sleep off this long at most, so nothing is left behind if the helper stops


class HomeOffline(Exception):
    """The deployed server was about to contact Google itself."""

    def __init__(self):
        super().__init__("the home computer isn't connected, and the server never searches Google itself")


def on_server() -> bool:
    """The deployed server, which can't be opened without Cloudflare Access (deploy/compose.server.yml)."""
    return os.environ.get("FLIGHTLENS_REQUIRE_ACCESS") == "1"


def never_on_server() -> None:
    """Google blocks the server's address after a few searches (docs/providers.md). There is no setting to turn this off."""
    if on_server():
        raise HomeOffline


class HomeSearch(BaseModel):
    kind: Literal["one_way", "round_trip"]
    origin: str
    dest: str
    day: date
    ret_day: date | None = None
    max_stops: int
    out_leg: LegPrefs | None = None
    ret_leg: LegPrefs | None = None
    top_n: int = 5
    prefs: TripPrefs | None = None

    def mismatch(self, out: SearchOutcome) -> str | None:
        """Why an answer can't be used for this search, if it can't."""
        days = [self.day] + ([self.ret_day] if self.ret_day else [])
        route = (out.query.get("origin"), out.query.get("dest"))  # an answer with no flights has only this to go by
        flown = [[i.depart.date() for i in o.itineraries] for o in out.offers]
        if out.kind != self.kind or route != (self.origin, self.dest) or any(f != days for f in flown):
            return "the answer is for a different search"
        if any(o.seller != SellerConfidence.UNKNOWN for o in out.offers):
            return "a search can't say who sells a fare"
        return None


class _Pending:
    def __init__(self, search: HomeSearch):
        self.search, self.taken, self.answer = search, False, None


class HomeQueue:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock, self._cond = clock, threading.Condition()
        self._pending: dict[str, _Pending] = {}
        self._asked: float | None = None
        self._since: float | None = None  # in touch without a break since then
        self.last_seen: datetime | None = None

    def _online(self) -> bool:
        busy = any(p.taken for p in self._pending.values())  # it doesn't ask while it searches
        return busy or (self._asked is not None and self._clock() - self._asked <= ONLINE_FOR_S)

    def _seen(self) -> None:
        if self._since is None or not self._online():
            self._since = self._clock()
        self._asked, self.last_seen = self._clock(), datetime.now()

    def online(self) -> bool:
        with self._cond:
            return self._online()

    def steady(self) -> bool:
        """Connected long enough to start a run, not just woken for a moment."""
        with self._cond:
            return self._online() and self._since is not None and self._clock() - self._since >= STEADY_FOR_S

    def next(self) -> dict | None:
        with self._cond:
            self._seen()
            for id_, p in self._pending.items():
                if not p.taken:
                    p.taken = True
                    return {"id": id_, "search": p.search.model_dump(mode="json")}
        return None

    def search(self, id_: str) -> HomeSearch | None:
        with self._cond:
            p = self._pending.get(id_)
            return p.search if p and p.answer is None else None

    def answer(self, id_: str, outcome: SearchOutcome) -> bool:
        """False if nobody is waiting for it any more. Times are set here, so the home clock can't make a price look newer."""
        now = datetime.now()
        with self._cond:
            p = self._pending.get(id_)
            if p is None or p.answer is not None:
                return False
            self._seen()
            p.answer = outcome.model_copy(update={
                "observed_at": now, "offers": [o.model_copy(update={"observed_at": now}) for o in outcome.offers]})
            self._cond.notify_all()
            return True

    def ask(self, search: HomeSearch, timeout: float) -> SearchOutcome | None:
        with self._cond:
            id_ = uuid.uuid4().hex  # never reused, so an answer from before a restart matches nothing
            p = self._pending[id_] = _Pending(search)
            try:
                self._cond.wait_for(lambda: p.answer is not None, timeout)
            finally:
                del self._pending[id_]
            if p.answer is None:
                self._asked = None  # gone: later searches don't wait for it until it asks again
            return p.answer


QUEUE = HomeQueue()


def run_search(provider: CashProvider, s: HomeSearch) -> SearchOutcome:
    if s.kind == "one_way":
        return provider.search_one_way(s.origin, s.dest, s.day, max_stops=s.max_stops)
    return provider.search_round_trip(s.origin, s.dest, s.day, s.ret_day, max_stops=s.max_stops, out_leg=s.out_leg,
                                      ret_leg=s.ret_leg, top_n=s.top_n, prefs=s.prefs)


class HomeFirst:
    """The home computer's answer when it is connected, otherwise a search from here, which the deployed server refuses."""

    def __init__(self, local: CashProvider, queue: HomeQueue | None = None, timeout: float = ANSWER_TIMEOUT_S):
        self.name, self._local, self._queue, self._timeout = local.name, local, queue or QUEUE, timeout
        self.from_home, self._gave_up = 0, False

    def _run(self, s: HomeSearch) -> SearchOutcome:
        if not self._gave_up and self._queue.online():
            if out := self._queue.ask(s, self._timeout):
                self.from_home += 1
                return out
            self._gave_up = True  # for this run: a helper that takes work but never delivers would stall every search
        return run_search(self._local, s)

    def search_one_way(self, origin: str, dest: str, day: date, *, max_stops: int) -> SearchOutcome:
        return self._run(HomeSearch(kind="one_way", origin=origin, dest=dest, day=day, max_stops=max_stops))

    def search_round_trip(self, origin: str, dest: str, out_day: date, ret_day: date, *, max_stops: int,
                          out_leg: LegPrefs | None = None, ret_leg: LegPrefs | None = None, top_n: int = 5,
                          prefs: TripPrefs | None = None) -> SearchOutcome:
        return self._run(HomeSearch(kind="round_trip", origin=origin, dest=dest, day=out_day, ret_day=ret_day,
                                    max_stops=max_stops, out_leg=out_leg, ret_leg=ret_leg, top_n=top_n, prefs=prefs))


# ---- the home side -------------------------------------------------------------------------------

class HomeError(Exception):
    pass


class HomeUnreachable(HomeError):
    pass


def connect(url: str, client_id: str | None, client_secret: str | None) -> httpx.Client:
    u = urlsplit(url)
    if u.scheme != "https" and u.hostname not in ("127.0.0.1", "localhost"):
        raise HomeError("FLIGHTLENS_URL must start with https://, or the token would be sent unencrypted")
    headers = {"CF-Access-Client-Id": client_id, "CF-Access-Client-Secret": client_secret} if client_id and client_secret else {}
    return httpx.Client(base_url=url, headers=headers, timeout=30)


class KeepAwake:
    """Holds off idle sleep on a Mac while it searches. Closing the lid still wins."""

    def __init__(self, start: Callable[[list[str]], object] = subprocess.Popen, clock: Callable[[], float] = time.monotonic,
                 platform: str = sys.platform):
        self._start, self._clock, self._mac, self._last = start, clock, platform == "darwin", None

    def __call__(self) -> None:
        if not self._mac or (self._last is not None and self._clock() - self._last < AWAKE_FOR_S / 2):
            return
        try:
            self._start(["/usr/bin/caffeinate", "-i", "-s", "-t", str(AWAKE_FOR_S)])
        except OSError:
            return  # the search matters more
        self._last = self._clock()


class Helper:
    def __init__(self, http: httpx.Client, provider: CashProvider, sleep: Callable[[float], None] = time.sleep,
                 keep_awake: Callable[[], None] = lambda: None):
        self._http, self._provider, self._sleep, self._keep_awake = http, provider, sleep, keep_awake

    def _call(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            r = self._http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise HomeUnreachable(f"can't reach the server ({type(e).__name__})") from None
        if r.is_redirect or r.status_code in (401, 403):
            raise HomeError("the server's sign-in refused this computer's token")
        return r

    def step(self) -> bool:
        """Do one search if there is one. True if there was."""
        r = self._call("GET", "/api/home/next")
        if r.status_code != 200:
            raise HomeError(f"the server answered HTTP {r.status_code}")
        if not (work := r.json()):
            return False
        self._keep_awake()
        out = run_search(self._provider, HomeSearch.model_validate(work["search"]))
        self._send(f"/api/home/searches/{work['id']}", out.model_dump_json())
        return True

    def _send(self, path: str, body: str) -> None:
        for wait in (*RESEND_AFTER_S, None):
            try:
                r = self._call("POST", path, content=body, headers={"Content-Type": "application/json"})
                if r.status_code in (200, 409):  # 409: it already has this answer, or stopped waiting
                    return
                error = HomeError(f"the server refused an answer (HTTP {r.status_code})")
                if r.status_code < 500:
                    raise error
            except HomeUnreachable as e:
                error = e
            if wait is None:
                raise error
            self._sleep(wait)

    def run(self, say: Callable[[str], None]) -> None:
        said, quick = None, 0
        while True:
            try:
                worked = self.step()
                status, quick = "connected", 15 if worked else max(0, quick - 1)
                wait = 0.2 if worked else 1 if quick else 5  # a run asks for one search after another
            except HomeError as e:
                status, wait = f"{e}; trying again every 30 s", 30
            if status != said:
                say(status)
                said = status
            self._sleep(wait)
