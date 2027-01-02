"""Trips with several stops: which flights to search, and the cheapest way to spend the nights, from stored prices.

The trip leaves home, stays in each place at least the nights asked for, and comes back. Each flight can have an exact day, a
range of days, or any day that fits. It is searched once for every day it could leave, as a one-way ticket. The flights from
and to home are also searched as a round trip, when they use the same city. All the ways to order the stops and spend the
nights are then compared from those prices, which costs nothing more. A long trip that ends in another city than it started is
also compared with going home through the first one."""
from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from functools import cached_property
from itertools import pairwise, permutations
from math import asin, cos, radians, sin, sqrt
from typing import TYPE_CHECKING, NamedTuple

from flightlens.airports import place, same_city
from flightlens.asked import asked, looser
from flightlens.carry_on import CarryOnRules
from flightlens.config import Days, LegPrefs, TripConfig, split_airports
from flightlens.filters import Evaluation, evaluate_offer
from flightlens.models import CarryOn, CashOffer, Freshness, Itinerary, Ticketing

if TYPE_CHECKING:
    from flightlens.storage import Store

GAP = timedelta(hours=3)  # least time between two separate tickets on one day: nothing protects a missed one
MAX_SEARCHES = 60         # Google may stop answering after a big burst
MAX_DAYS = 365
MAX_RANGE = 31            # days one flight can choose from
MAX_PLANS = 6000          # more take seconds to compare
FAR_KM = 3000             # going home through the first city is worth a look only when home is this far
SHOWN = 4


class Hop(NamedTuple):
    """One flight to search, or a round trip when it has a day `back`. Airports are sorted, so the order they were picked in
    doesn't matter."""
    day: date
    frm: str
    to: str
    back: date | None = None

    @property
    def paid(self) -> int:
        """Paid searches it takes on SerpApi."""
        return 2 if self.back else 1


def _by_day(h: Hop) -> tuple:
    return h.day, h.frm, h.to, h.back or date.min


@dataclass(frozen=True)
class Plan:
    order: tuple[int, ...]   # places, by their number in the trip. The first one again at the end: going home through it
    nights: tuple[int, ...]  # at each of them, in that order
    leave: date
    back: date               # the day the flight home leaves

    @property
    def id(self) -> str:
        return ".".join([f"{self.leave:%m%d}", f"{self.back:%m%d}", *(f"{i}-{n}" for i, n in zip(self.order, self.nights, strict=True))])

    @property
    def through(self) -> bool:
        return _through(self.order)


def _through(order: tuple[int, ...]) -> bool:
    return len(order) > len(set(order))


def _one_day(days: Days | None) -> bool:
    return bool(days) and days[0] == days[1]


def _leg_days(trip: TripConfig, order: tuple[int, ...]) -> list[Days | None]:
    """The days each flight may leave, in this order of the stops. None: any day that fits."""
    t, onward = trip.tour, [trip.tour.places[i].days for i in order[1:]]
    if _through(order):
        onward[-1] = None  # from the last stop to the first city, close to the flight home
    return [t.leaves, *onward, t.backs]


def least_nights(trip: TripConfig, order: tuple[int, ...]) -> list[int]:
    """The fewest nights at each stop. None are asked for where exact days on both sides settle them, or on the way home."""
    days, stops = _leg_days(trip, order), len(order) - _through(order)
    after = [*days[1:stops], days[-1]]
    least = [0 if _one_day(a) and _one_day(b) else trip.tour.places[i].nights for i, a, b in zip(order, days, after, strict=False)]
    return least + [0] * _through(order)


def _nights(n: int) -> str:
    return f"{n} night{'' if n == 1 else 's'}"


def _near(a: str, b: str) -> bool:
    return any(same_city(x, y) for x in split_airports(a) for y in split_airports(b))


def _km(a: str, b: str) -> float | None:
    p, q = place(a), place(b)
    if p["lat"] is None or q["lat"] is None:
        return None
    lat1, lat2, dlon = radians(p["lat"]), radians(q["lat"]), radians(q["lon"] - p["lon"])
    return 12742 * asin(sqrt(sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2))


def _days_later(a: str, b: str) -> int:
    """How many days after it leaves an afternoon flight usually lands, by the calendar there. Only used to lay out the days
    to search: the real landing decides how long a stay is."""
    if (km := _km(a, b)) is None:
        return 0
    return max(0, int((14 + km / 850 + 1 + (place(b)["lon"] - place(a)["lon"]) / 15) // 24))


class _Way:
    """One order of the stops: its flights, and how many days each takes."""

    def __init__(self, trip: TripConfig, order: tuple[int, ...]):
        t = trip.tour
        self.order, self.through = order, _through(order)
        stops = [None, *order, None]
        at = [",".join(sorted(split_airports(trip.origin if i is None else t.places[i].place))) for i in stops]
        self.legs: list[tuple[str, str] | None] = []  # None when the traveler gets there without a flight
        self.later: list[int] = []
        for n, (frm, to) in enumerate(pairwise(at)):
            i = stops[n + 1]
            again = self.through and n == len(order) - 1
            own = t.home_by == "own" if i is None else t.places[i].by == "own" and not again
            self.legs.append(None if own else (frm, to))
            self.later.append(int(t.places[i].overnight) if own and i is not None else 0 if own else _days_later(frm, to))
        self.days, self.least = _leg_days(trip, order), least_nights(trip, order)
        # Nights in the first city on the way home. None when exact days settle the last stop: one there would cut it short.
        self.last = range(2 if self.through and not (_one_day(self.days[-3]) and _one_day(self.days[-1])) else 1)
        self.round = (at[0], ",".join(sorted({*at[1].split(","), *at[-2].split(",")}))) \
            if self.legs[0] and self.legs[-1] and _near(at[1], at[-2]) else None

    def room(self, leave: date, back: date) -> int:
        """Nights there are for the stops."""
        return (back - leave).days - sum(self.later[:-1])

    def windows(self, leave: date, back: date, last: int) -> list[tuple[int, int]] | None:
        """The first and last day each flight can leave (as date.toordinal) for a trip between these two days, or None if it
        can't be done. Every day in them is possible. `last`: nights in the first city on the way home."""
        first, end = leave.toordinal(), back.toordinal()
        out = [(d[0].toordinal(), d[1].toordinal()) if d else (first, end) for d in self.days]
        out[0], out[-1] = (first, first), (end, end)
        if self.through:
            out[-2] = (end - self.later[-2] - last,) * 2
        gaps = [a + b for a, b in zip(self.later, self.least, strict=False)]
        for n, gap in enumerate(gaps):
            out[n + 1] = max(out[n + 1][0], out[n][0] + gap), out[n + 1][1]
        for n in range(len(gaps) - 1, -1, -1):
            out[n] = out[n][0], min(out[n][1], out[n + 1][1] - gaps[n])
        return out if all(a <= b for a, b in out) else None


def orders(trip: TripConfig) -> list[tuple[int, ...]]:
    """A trip that starts and ends in the same city keeps doing so."""
    t, n = trip.tour, len(trip.tour.places)
    ends = n > 2 and _near(t.places[0].place, t.places[-1].place)
    if not t.any_order:
        every = [tuple(range(n))]
    elif ends:
        every = [(0, *m, n - 1) for m in permutations(range(1, n - 1))]
    else:
        every = list(permutations(range(n)))
    return [o for o in every if not any(_near(t.places[a].place, t.places[b].place) for a, b in pairwise(o))
            and not (t.places[o[0]].by == "fly" and _near(trip.origin, t.places[o[0]].place))
            and not (t.home_by == "fly" and _near(trip.origin, t.places[o[-1]].place))]


def path(trip: TripConfig, order: tuple[int, ...] | None = None) -> list[dict]:
    """Every place from home and back, for the globe. `own`: the traveler gets there without a flight."""
    order = order or tuple(range(len(trip.tour.places)))
    stops = [trip.origin, *(trip.tour.places[i].place for i in order), trip.origin]
    return [{**place(p), "own": own} for p, own in zip(stops, [False, *(leg is None for leg in _Way(trip, order).legs)], strict=True)]


def _ways(trip: TripConfig) -> list[_Way]:
    """Every order, then those that go home through the first city, if that could save: home is far, the first city isn't."""
    t, base = trip.tour, orders(trip)
    more = []
    for o in base:
        first, last = t.places[o[0]], t.places[o[-1]]
        if first.by == "own" or t.home_by == "own" or _near(first.place, last.place):
            continue
        home, hop = _km(trip.origin, first.place), _km(last.place, first.place)
        if home and hop and home >= FAR_KM and hop < home / 3:
            more.append((*o, o[0]))
    return [_Way(trip, o) for o in base + more]


def _every_day(days: Days) -> list[date]:
    return [days[0] + timedelta(days=k) for k in range((days[1] - days[0]).days + 1)]


class _Fit(NamedTuple):
    """An order of the stops between two days, with the days each flight can leave."""
    way: _Way
    leave: date
    back: date
    windows: list[tuple[int, int]]


def _fits(trip: TripConfig) -> Iterator[_Fit]:
    """Everything that can be flown. The searches, the plans and their number all come from here, so they always agree."""
    leaves, backs = _every_day(trip.tour.leaves), _every_day(trip.tour.backs)
    for w in _ways(trip):
        least = sum(w.least)
        if w.room(leaves[0], backs[-1]) < least:  # checked first: many orders times many days take seconds
            continue
        for leave in leaves:
            for back in backs:
                for last in w.last if w.room(leave, back) >= least else ():
                    if windows := w.windows(leave, back, last):
                        yield _Fit(w, leave, back, windows)


def nights_to_spend(trip: TripConfig) -> int:
    """Nights between the flights from and to home, on the dates given."""
    return max((w.room(trip.tour.leave, trip.tour.back) for w in _ways(trip)), default=0)


def asked_nights(trip: TripConfig) -> int:
    return sum(p.nights for p in trip.tour.places)


def searches(trip: TripConfig, today: date | None = None, most: int | None = None) -> list[Hop]:
    """Every flight any plan could use, once each, without going through the plans. `most`: stop after one more than this."""
    found = set()
    for w, leave, back, windows in _fits(trip):
        if today and leave < today:
            continue
        for leg, (first, last) in zip(w.legs, windows, strict=True):
            for d in range(first, last + 1) if leg else ():
                found.add(Hop(date.fromordinal(d), *leg))
                if most is not None and len(found) > most:
                    return sorted(found, key=_by_day)
        if w.round:
            found.add(Hop(leave, *w.round, back))
    return sorted(found, key=_by_day)


def _count(trip: TripConfig) -> int:
    """How many plans there are, without listing them. Stops once there are too many."""
    n = 0
    for w, _, _, windows in _fits(trip):
        ways = {windows[0][0]: 1}  # ways to have each flight leave on each day
        for (first, last), later, least in zip(windows[1:], w.later, w.least, strict=False):
            ways = {d: sum(k for before, k in ways.items() if before + later + least <= d) for d in range(first, last + 1)}
        n += sum(ways.values())
        if n > MAX_PLANS:
            break
    return n


def outlook(trip: TripConfig) -> tuple[list[tuple[int, int]], list[date]]:
    """For a trip that can be searched: the fewest and most nights at each stop, and the days of a chosen range that don't fit."""
    t = trip.tour
    nights: list[list[int]] = [[] for _ in t.places]
    flown: dict[int, set[int]] = {}  # by the number of a flight, or -1 for the one home
    for w, _, _, windows in _fits(trip):
        for n, i in enumerate(w.order[:-1] if w.through else w.order):  # not the night in the first city on the way home
            (first, last), (a, b) = windows[n], windows[n + 1]
            nights[i] += max(w.least[n], a - last - w.later[n]), b - first - w.later[n]
        for n in (n for n, leg in enumerate(w.legs) if leg and w.days[n]):
            flown.setdefault(-1 if n == len(w.order) else n, set()).update(range(windows[n][0], windows[n][1] + 1))
    chosen = {-1: t.backs, 0: t.leaves, **{n: p.days for n, p in enumerate(t.places) if p.days}}
    left_out = {d for n, days in flown.items() for d in _every_day(chosen[n]) if d.toordinal() not in days}
    return [(min(some), max(some)) for some in nights], sorted(left_out)


def _city(airports: str) -> str:
    return (at := place(airports))["city"] or at["code"]


def _why_not(trip: TripConfig, w: _Way) -> str:
    """Which stop the days chosen don't work for, when nothing fits."""
    asked = asked_nights(trip)
    if not any(p.days for p in trip.tour.places):
        return f"you asked for {_nights(asked)}, but these dates leave room for {max(w.room(w.days[0][0], w.days[-1][1]), 0)}"
    earliest = w.days[0][0]
    for n, i in enumerate(w.order):
        here, days = earliest + timedelta(days=w.later[n]), w.days[n + 1]
        city, home = _city(trip.tour.places[i].place), n + 1 == len(w.order)
        if days and (most := (days[1] - here).days) < w.least[n]:
            if most >= 0:
                return f"these days leave {_nights(most)} in {city}, and you asked for at least {w.least[n]}"
            onward = "you leave for home" if home and not w.legs[-1] else "your flight home leaves" if home else \
                f"your flight to {_city(trip.tour.places[w.order[n + 1]].place)} leaves"
            return f"you’d reach {city} on {here:%a, %b} {here.day}, after {onward}"
        earliest = max(here + timedelta(days=w.least[n]), days[0] if days else date.min)
    return "these days can’t all fit with the nights you asked for"


def problem(trip: TripConfig) -> str | None:
    """Why this list of stops can't be searched, in words for the form."""
    t = trip.tour
    ranges = [(t.leave, t.leave_until), *((p.day, p.day_until) for p in t.places if p.day), (t.back, t.back_until)]
    longest = (max(t.back, t.back_until or t.back) - t.leave).days
    if not all(2000 <= d.year <= 2100 for days in ranges for d in days if d) and longest <= MAX_DAYS:
        return "check the year you leave and fly home"
    if longest > MAX_DAYS:  # also a year that is still being typed, such as 0203
        return "a trip can be at most a year long"
    if any(until and until < day for day, until in ranges):
        return "a range of days ends before it starts"
    if any((last - first).days >= MAX_RANGE for first, last in (t.leaves, t.backs, *(p.days for p in t.places if p.days))):
        return f"a flight can have at most {MAX_RANGE} days to choose from"
    if t.backs[1] <= t.leaves[0] or not t.back_until and not t.leave_until and t.back <= t.leave:
        return "you fly home before you leave"
    if not (ways := _ways(trip)):
        same = any(_near(a.place, b.place) for a, b in pairwise(t.places))
        return "two stops in a row are the same city" if same else \
            "your trip starts or ends with a stop in the city you leave from. Remove that stop"
    if not any(True for _ in _fits(trip)):
        return _why_not(trip, max(ways, key=lambda w: w.room(t.leave, t.back)))
    if len(searches(trip, most=MAX_SEARCHES)) > MAX_SEARCHES:
        return (f"this takes more than the {MAX_SEARCHES} searches allowed at once. "
                "Ask for more nights in each place, keep the order fixed, or choose fewer days for each flight")
    if _count(trip) > MAX_PLANS:
        return ("there are too many ways to spend these nights. Ask for more nights in each place, keep the order fixed, "
                "or choose fewer days for each flight")
    return None


Leg = tuple[date, Hop | None, int]  # the day, the flight to search unless there is none, and how many days later it lands


def _listed(trip: TripConfig) -> dict[Plan, tuple[list[Leg], Hop | None]]:
    """Every order of the stops with every way to spend the spare nights, on each of the days it could start and end:
    its flights, and the round trip that could replace the first and last."""
    out = {}
    for w, leave, back, windows in _fits(trip):
        legs = [{d: (day := date.fromordinal(d), Hop(day, *leg) if leg else None, later) for d in range(first, last + 1)}
                for leg, later, (first, last) in zip(w.legs, w.later, windows, strict=True)]
        chains = [(windows[0][0],)]
        for (first, last), later, least in zip(windows[1:], w.later, w.least, strict=False):
            chains = [(*c, d) for c in chains for d in range(max(first, c[-1] + later + least), last + 1)]
        both = Hop(leave, *w.round, back) if w.round else None
        for c in chains:
            p = Plan(w.order, tuple(b - a - later for (a, b), later in zip(pairwise(c), w.later, strict=False)), leave, back)
            out[p] = [leg[d] for leg, d in zip(legs, c, strict=True)], both
    return out


def plans(trip: TripConfig) -> list[Plan]:
    return list(_listed(trip))


def paid_choices(trip: TripConfig, today: date, first: set[Hop] = frozenset()) -> tuple[list[set[Hop]], set[Hop]]:
    """What a limited run should pay for first: the one-way flights of each plan. Then what may find it cheaper: round trips,
    and going home through the first city. `first`: flights to search before others, such as a watched plan's."""
    choices = [{h for _, h, _ in legs if h} for p, (legs, _) in _listed(trip).items() if not p.through and p.leave >= today]
    choices = sorted((c for c in choices if c), key=lambda c: len(first - c))
    return choices, set(searches(trip, today)) - set().union(*choices)


@dataclass
class Flight:
    """One flight that could be taken, at the airline's own price when a current check has one. The flights of a round trip
    share one ticket and its price: `side` says which of them this is."""
    evaluation: Evaluation
    price: float
    fits: bool
    check: dict | None = None
    side: int = 0

    @property
    def cost(self) -> float:
        return 0 if self.side else self.price

    @property
    def confirmed(self) -> bool:
        return bool(self.check) and self.check["price"] is not None and not self.check["outdated"]

    @property
    def offer(self) -> CashOffer:
        return self.evaluation.offer

    @property
    def it(self) -> Itinerary:
        return self.offer.itineraries[self.side]


@dataclass
class Chosen:
    """A plan with a flight for each leg. `price` is None unless every flight is known and they connect."""
    plan: Plan
    flights: list[Flight | None]
    stays: list[int]          # nights really spent at each stop
    price: float | None
    conflict: bool = False    # these flights can't all be caught
    short: bool = False       # a stay is shorter than asked, because of when the flights land

    @property
    def tickets(self) -> list[Flight]:
        return [f for f in self.flights if f and not f.side]


def _connects(ready: datetime, leaves: datetime, least: int) -> bool:
    return leaves >= ready + GAP and (leaves.date() - ready.date()).days >= least


Ways = list[list[Flight]]  # the flights to choose from for each leg


def connect(least: list[int], legs: list[Leg], options: Ways) -> tuple[float, tuple[Flight | None, ...]] | None:
    """The cheapest flights that connect, with at least these nights at each stop."""
    if (first := [some[:1] for some in options]) != options:  # the cheapest of each usually connect: no need to try them all
        if got := connect(least, legs, first):
            return got
    states: list[tuple[float, datetime | None, tuple]] = [(0, None, ())]  # cost so far, landed, flights; cheapest first
    for n, ((day, hop, later), some) in enumerate(zip(legs, options, strict=True)):
        if hop is None:  # at a time only the traveler knows
            ways = [(0.0, datetime.combine(day, time.max), datetime.combine(day + timedelta(later), time.min), None)]
        else:
            ways = [(f.cost, f.it.depart, f.it.arrive, f) for f in some]
        found = []
        for price, leave, land, f in ways:
            if before := next((s for s in states if not n or _connects(s[1], leave, least[n - 1])), None):
                found.append((before[0] + price, land, (*before[2], f)))
        states = sorted(found, key=lambda s: s[0])
    return (round(states[0][0], 2), states[0][2]) if states else None


def _stays(legs: list[Leg], flights: list[Flight | None]) -> list[int]:
    out, here = [], None
    for (day, _, later), f in zip(legs, flights, strict=True):
        if here:
            out.append(((f.it.depart.date() if f else day) - here).days)
        here = f.it.arrive.date() if f else day + timedelta(days=later)
    return out


@dataclass
class Found:
    """What one run knows: how each flight's search went, and the flights it listed."""
    id: int
    at: str
    searched: dict[Hop, tuple[str, str | None]] = field(default_factory=dict)  # → status, error
    prices: list[tuple] = field(default_factory=list)
    rounds: list[CashOffer] = field(default_factory=list)
    queries: dict[Hop, dict] = field(default_factory=dict)  # what was asked, with the rules it was asked with (asked.py)

    def state(self, hop: Hop, options: list[Flight]) -> str:
        """ok | none (nothing fits) | empty (no flights listed) | failed (unknown) | limited (left out to stay within the
        limit) | new (never searched)"""
        from flightlens.search import NOT_SEARCHED
        status, error = self.searched.get(hop, ("new", None))
        if status == "source_error":
            return "limited" if error == NOT_SEARCHED else "failed"
        return status if status == "new" else "ok" if any(f.fits for f in options) else "none" if options else "empty"


class TourPrices:
    """The stored prices of a trip with several stops, against its rules as they are now."""

    def __init__(self, s: Store, trip: TripConfig, rules: CarryOnRules, checks: dict[str, dict] | None = None,
                 recent: int | None = None, dearer: bool = False, sure: bool = False):
        """`checks`: current seller checks by flight (flights.oneway_checks). They only count for the latest run.
        `recent`: read only this many runs, when the whole history isn't needed.
        `dearer`: count flights that only need a dearer fare for the carry-on, to choose what to ask the airlines about.
        `sure`: count only flights the airlines gave a price for, so every total is confirmed."""
        self.trip, self.rules, self.checks, self.dearer, self.sure = trip, rules, checks or {}, dearer, sure
        self.runs = self._load(s, recent)
        self.now = self.runs[-1] if self.runs else None
        self._options: dict[tuple[int, bool], dict[Hop, list[Flight]]] = {}
        self._judged: dict[str, Evaluation] = {}
        self._nights: dict[tuple[int, ...], list[int]] = {}

    def _load(self, s: Store, recent: int | None) -> list[Found]:
        ids = json.dumps(sorted(s.runs_for(self.trip))[-recent if recent else None:])
        within = "(SELECT value FROM json_each(?))"
        runs = {r["id"]: Found(r["id"], r["started_at"]) for r in s.db.execute(
            f"SELECT id, started_at FROM runs WHERE id IN {within} ORDER BY id", (ids,))}  # noqa: S608
        for r in s.db.execute(f"SELECT run_id, query, status, error FROM searches WHERE run_id IN {within}", (ids,)):  # noqa: S608
            q = json.loads(r["query"])
            back = q.get("ret") and date.fromisoformat(q["ret"])
            hop = Hop(date.fromisoformat(q["date"]), q["origin"], q["dest"], back)
            runs[r["run_id"]].searched[hop] = r["status"], r["error"]
            runs[r["run_id"]].queries[hop] = q
        for r in s.db.execute(f"SELECT run_id, offer FROM offers WHERE run_id IN {within}", (ids,)):  # noqa: S608
            runs[r["run_id"]].rounds.append(CashOffer.model_validate_json(r["offer"]))
        for r in s.db.execute(f"SELECT * FROM leg_prices WHERE run_id IN {within}", (ids,)):  # noqa: S608
            runs[r["run_id"]].prices.append((r["key"], r["price"], r["provider"], r["freshness"], r["observed_at"]))
        self.its = {r["key"]: Itinerary.model_validate_json(r["body"]) for r in s.db.execute(
            f"SELECT key, body FROM itineraries WHERE key IN (SELECT key FROM leg_prices WHERE run_id IN {within})", (ids,))}  # noqa: S608
        return list(runs.values())

    def options(self, run: Found, checked: bool = True) -> dict[Hop, list[Flight]]:
        """Each search's flights, cheapest first."""
        if (run.id, checked) not in self._options:
            found: dict[Hop, list[Flight]] = {h: [] for h in run.searched}
            sides: dict[date, list] = {}
            for h in (h for h in found if not h.back):
                sides.setdefault(h.day, []).append((h, set(h.frm.split(",")), set(h.to.split(","))))
            for key, price, provider, freshness, at in run.prices:
                it = self.its[key]
                flight = None
                for h, frm, to in sides.get(it.depart.date(), []):
                    if it.origin in frm and it.destination in to:
                        flight = flight or (self._flight(it, price, provider, freshness, at, self.checks.get(key) if checked else None)
                                            if run is self.now else self._earlier(key, it, price))
                        found[h].append(flight)
            for o in run.rounds:
                out, ret = o.itineraries
                flight = self._judge(o, self.checks.get(o.key) if checked and run is self.now else None)
                for h in found:
                    if h.back and (h.day, h.back) == (out.depart.date(), ret.depart.date()) and out.origin in h.frm.split(",") \
                            and ret.destination in h.frm.split(",") and {out.destination, ret.origin} <= set(h.to.split(",")):
                        found[h].append(flight)
            if self.sure:
                found = {h: [f for f in fs if f.confirmed] for h, fs in found.items()}
            self._options[run.id, checked] = {h: sorted(fs, key=lambda f: (f.price, f.it.depart)) for h, fs in found.items()}
        return self._options[run.id, checked]

    def _flight(self, it: Itinerary, price: float, provider: str, freshness: str, at: str, check: dict | None) -> Flight:
        o = CashOffer(itineraries=[it], price=price, ticketing=Ticketing.SINGLE_TICKET, provider=provider,
                      observed_at=datetime.fromisoformat(at), freshness=Freshness(freshness))
        return self._judge(o, check)

    def _times(self, it: Itinerary) -> LegPrefs:
        """When this flight may leave and land. Going by its airports and day, not its place in the plan: the order can change,
        and a trip can pass through home halfway."""
        t, homes, day, (first, last) = self.trip.tour, self.trip.origins, it.depart.date(), self._ends
        if it.origin in homes and t.leaves[0] <= day <= t.leaves[1] and it.destination in first:
            return t.there
        return t.home if it.destination in homes and t.backs[0] <= day <= t.backs[1] and it.origin in last else t.between

    @cached_property
    def _ends(self) -> tuple[set[str], set[str]]:
        """The airports a trip can fly to first, and home from."""
        ways = _ways(self.trip)
        round_trip = {c for w in ways if w.round for c in w.round[1].split(",")}
        return tuple(round_trip | {c for w in ways if w.legs[n] for c in w.legs[n][side].split(",")} for n, side in ((0, 1), (-1, 0)))

    def _judge(self, o: CashOffer, check: dict | None) -> Flight:
        price = o.price
        e = evaluate_offer(o, [self._times(it) for it in o.itineraries], self.trip.prefs, self.rules)
        if check and self.trip.prefs.carry_on_required and check["carry_on"] == CarryOn.EXCLUDED:
            check = None  # asked before the trip needed a carry-on: what a fare with one costs is unknown
        if check:  # an airline price below today's lowest fare was asked before a rise
            check = check | {"outdated": check["price"] is not None and check["price"] < price}
        confirmed = check and check["price"] is not None and not check["outdated"]
        # The airline's price is for a fare that meets the carry-on rule, so only another broken rule still counts.
        may = confirmed or self.dearer and (not check or check["price"] is not None or check["status"] == "source_error")
        fits = e.passes or bool(may and e.carry_on_blocked and len(e.reasons) == 1)
        return Flight(e, check["price"] if confirmed else price, fits, check)

    def _earlier(self, key: str, it: Itinerary, price: float) -> Flight:
        """For what an earlier run's total was: its price, and whether it fits, which the price doesn't change."""
        if key not in self._judged:
            self._judged[key] = self._flight(it, price, "", Freshness.LIVE_SEARCH, self.now.at, None).evaluation
        e = self._judged[key]
        return Flight(e, price, e.passes)

    @cached_property
    def every(self) -> dict[Plan, tuple[list[Leg], Hop | None]]:
        return _listed(self.trip)

    def _least(self, order: tuple[int, ...]) -> list[int]:
        if order not in self._nights:
            self._nights[order] = least_nights(self.trip, order)
        return self._nights[order]

    def _open(self, day: date) -> list[Plan]:
        """Plans that could still be flown on that day, or all of them once none could."""
        return [p for p in self.every if p.leave >= day] or list(self.every)

    @cached_property
    def plans(self) -> list[Plan]:
        return self._open(date.today())

    def legs(self, plan: Plan) -> tuple[list[Leg], Hop | None]:
        """Its flights, and the round trip that could replace the first and last."""
        return self.every[plan]

    def choose(self, run: Found | None, plan: Plan, picks: set[str] = frozenset(), checked: bool = True) -> Chosen:
        """The cheapest flights for a plan. A picked flight is kept even if it breaks a rule or a connection."""
        known = self.options(run, checked) if run else {}
        (legs, both), options = self.every[plan], []
        for _, h, _ in legs:
            some = known.get(h, []) if h else []
            options.append(picks and [f for f in some if f.offer.key in picks][:1] or [f for f in some if f.fits])
        rounds, alone = known.get(both, []) if both else [], self._same_home(legs, options, picks)
        picked = [f for f in rounds if f.offer.key in picks]
        if any(f.offer.key in picks for f in options[0] + options[-1]):
            rounds = []
        ways = [[[f], *options[1:-1], [Flight(f.evaluation, f.price, f.fits, f.check, side=1)]]
                for f in picked or [f for f in rounds if f.fits]]
        ways = ways if picked else [*alone, *ways]
        # A price an airline confirmed isn't replaced by a cheaper one nobody has, which would hide what the check found.
        sure = [w for w in ways if any(f.confirmed for f in w[0]) and any(f.confirmed for f in w[-1])]
        nights = self._least(plan.order)
        for short, least in ((False, nights), (True, [0] * len(nights))):
            for some in ([sure] if sure else []) + [ways]:
                if found := [got for w in some if (got := self._cheapest(least, legs, w))]:
                    price, flights = min(found, key=lambda g: g[0])
                    return Chosen(plan, list(flights), _stays(legs, flights), price, short=short)
        best = next((w for w in ways if w[0] and w[-1]), ways[0])
        flights = [some[0] if some else None for some in best]
        missing = any(h and not f for (_, h, _), f in zip(legs, flights, strict=True))
        total = round(sum(f.cost for f in flights if f), 2)
        return Chosen(plan, flights, _stays(legs, flights), None if missing or not picks else total, conflict=not missing)

    def _same_home(self, legs: list[Leg], options: Ways, picks: set[str]) -> list[Ways]:
        """One set of options for each airport the trip could leave from, when it must land back at the same one. Two separate
        tickets know nothing of each other. A round trip has this rule already, and flights both picked by hand are kept."""
        first, last = options[0], options[-1]
        by_hand = all(any(f.offer.key in picks for f in some) for some in (first, last))
        if not self.trip.prefs.same_home_airport or not (first and last) or by_hand or not (legs[0][1] and legs[-1][1]):
            return [options]
        return [[[f for f in first if f.it.origin == home], *options[1:-1], [f for f in last if f.it.destination == home]]
                for home in dict.fromkeys(f.it.origin for f in first)]

    @staticmethod
    def _cheapest(least: list[int], legs: list[Leg], options: Ways) -> tuple | None:
        sure = [[f for f in some if f.confirmed] or some for some in options]
        return (sure != options and connect(least, legs, sure)) or connect(least, legs, options)

    def ranked(self, run: Found | None, checked: bool = True) -> list[Chosen]:
        """Every plan, cheapest first. Those that cut a stay short come after, and those without a price last."""
        return sorted((self.choose(run, p, checked=checked) for p in self.plans), key=lambda c: (c.price is None, c.short, c.price or 0))

    def best(self, run: Found | None = None, checked: bool = True, day: date | None = None) -> Chosen | None:
        """The first of `ranked`, or None if no plan has a price. Plans whose cheapest flights add up to more than the best
        so far aren't tried. `day`: count the plans that could still be flown then, not today."""
        if not (run := run or self.now):
            return None
        lowest = {h: next((f.price for f in fs if f.fits), None) for h, fs in self.options(run, checked).items()}
        bounds, every = [], self._open(day) if day else self.plans
        for n, (legs, both) in enumerate(self.every[p] for p in every):
            prices = [lowest.get(h) if h else 0 for _, h, _ in legs]
            ends = [e for e in (None if None in (prices[0], prices[-1]) else prices[0] + prices[-1], lowest.get(both)) if e is not None]
            if ends and None not in prices[1:-1]:
                bounds.append((round(min(ends) + sum(prices[1:-1]), 2), n))
        best = None
        for bound, n in sorted(bounds):
            if best and not best[0] and bound > best[1]:
                break
            c = self.choose(run, every[n], checked=checked)
            if c.price is not None and (best is None or (c.short, c.price, n) < best[:3]):
                best = (c.short, c.price, n, c)
        return best and best[3]

    def none_listed(self, run: Found | None) -> bool:
        """Every plan has a flight that this run's search worked for and listed nothing. That isn't the rules' doing."""
        if not run:
            return False
        found, plans = self.options(run, checked=False), self._open(date.fromisoformat(run.at[:10]))

        def missing(plan: Plan) -> bool:
            legs, both = self.every[plan]
            ends = {0, len(legs) - 1} if found.get(both) else set()  # a round trip has these two flights
            return any(h and n not in ends and run.state(h, found.get(h, [])) == "empty" for n, (_, h, _) in enumerate(legs))
        return all(map(missing, plans))

    def counts(self) -> dict:
        """How the latest run's searches went, for the flights the trip needs now."""
        need, rules = searches(self.trip, date.today()), asked(self.trip)
        states = [self.now.state(h, self.options(self.now).get(h, [])) if self.now else "new" for h in need]
        if self.now:  # a search with stricter rules than now may have left out a cheaper flight
            states = ["new" if s in ("ok", "none", "empty") and looser(rules, self.now.queries[h]) else s
                      for h, s in zip(need, states, strict=True)]
        return {"total": len(need), "failed": states.count("failed"), "limited": states.count("limited"), "missing": states.count("new")}

    def needs(self, day: date) -> set[Hop]:
        """What the trip, as it is now, would have searched on that day."""
        return set(searches(self.trip, day))

    def history(self) -> list[dict]:
        """The cheapest total in each run, by its search prices, in the shape of summary.run_prices. A run made before an edit
        that knows none of today's flights says nothing about this trip."""
        return self._history

    @cached_property
    def _history(self) -> list[dict]:
        need, out = set(searches(self.trip)), []
        for r in self.runs:
            known = need & r.searched.keys()
            if known:
                bad = [h for h in known if r.searched[h][0] == "source_error"]
                over = sum(r.state(h, []) == "limited" for h in bad)
                best = self.best(r, checked=False, day=date.fromisoformat(r.at[:10]))
                out.append({"id": r.id, "limited": over, "at": r.at, "price": best and best.price, "confirmed": None,
                            "failed": len(bad) == len(known), "missed": len(bad), "searched": len(known)})
        return out


def shortlist(ranked: list[Chosen]) -> list[Chosen]:
    """The cheapest plan in each order of the stops, then the next cheapest."""
    priced, seen = full(ranked), set()
    firsts = [c for c in priced if c.plan.order not in seen and not seen.add(c.plan.order)][:SHOWN]
    rest = [c for c in priced if c not in firsts][:SHOWN - len(firsts)]
    return sorted(firsts + rest, key=lambda c: c.price)


def _covers(hop: Hop, o: CashOffer) -> bool:
    """Whether that search would list these flights."""
    out, home = o.itineraries[0], o.itineraries[-1]
    frm, to, back = hop.frm.split(","), hop.to.split(","), home.depart.date() if o.itineraries[1:] else None
    if (hop.day, hop.back) != (out.depart.date(), back) or out.origin not in frm or out.destination not in to:
        return False
    return not back or home.origin in to and home.destination in frm


def price_histories(s: Store, trip: TripConfig, offers: list[CashOffer], recent: int = 60) -> dict[str, list[dict]]:
    """What each of these cost in the latest searches, oldest first, as {offer key: prices}. No price is one of two things: the
    search failed (`unknown`), or it didn't list the flight. Searches that didn't cover its day and airports are left out."""
    from flightlens.flights import _raw_key, checked_prices
    from flightlens.search import NOT_SEARCHED
    wanted = {o.key: o for o in offers}
    runs = {r["id"]: r["started_at"] for r in s.db.execute(
        "SELECT id, started_at FROM runs WHERE id IN (SELECT value FROM json_each(?)) ORDER BY id",
        (json.dumps(sorted(s.runs_for(trip))[-recent:]),))}
    ids, days = json.dumps(list(runs)), json.dumps(sorted({o.itineraries[0].depart.date().isoformat() for o in offers}))
    within = "run_id IN (SELECT value FROM json_each(?))"
    failed: dict[tuple[int, str], bool] = {}  # for each search that covered the flights
    for r in s.db.execute(f"SELECT run_id, query, status, error FROM searches WHERE {within} "  # noqa: S608
                          "AND json_extract(query, '$.date') IN (SELECT value FROM json_each(?))", (ids, days)):
        if r["status"] == "source_error" and r["error"] == NOT_SEARCHED:
            continue
        q = json.loads(r["query"])
        hop = Hop(date.fromisoformat(q["date"]), q["origin"], q["dest"], date.fromisoformat(q["ret"]) if q.get("ret") else None)
        for key in (k for k, o in wanted.items() if _covers(hop, o)):
            failed[r["run_id"], key] = r["status"] == "source_error"
    prices = {(r["run_id"], r["key"]): r["price"] for r in s.db.execute(
        f"SELECT run_id, key, MIN(price) AS price FROM leg_prices WHERE {within} "  # noqa: S608
        "AND key IN (SELECT value FROM json_each(?)) GROUP BY run_id, key", (ids, json.dumps(list(wanted))))}
    for day, back in {tuple(it.depart.date().isoformat() for it in o.itineraries) for o in offers if o.itineraries[1:]}:
        for r in s.db.execute(f"SELECT run_id, price, offer FROM offers WHERE {within} AND depart = ? AND ret = ?",  # noqa: S608
                              (ids, day, back)):
            at = r["run_id"], _raw_key(json.loads(r["offer"]))
            prices[at] = min(r["price"], prices.get(at, r["price"]))
    airline = checked_prices(s, trip.name, list(wanted), oneway=True, carry_on=trip.prefs.carry_on_required)
    return {key: [{"id": i, "started_at": at, "price": prices.get((i, key)), "airline": airline.get((i, key)),
                   "unknown": failed[i, key] and (i, key) not in prices} for i, at in runs.items() if (i, key) in failed]
            for key in wanted}


def full(ranked: list[Chosen]) -> list[Chosen]:
    """The plans with a price, without those that cut a stay short unless all do."""
    priced = [c for c in ranked if c.price is not None]
    return [c for c in priced if not c.short] or priced


def saved_through(ranked: list[Chosen], chosen: Chosen) -> float | None:
    """What going home through the first city saves over flying home from the last, when `chosen` does that."""
    if not chosen.plan.through or chosen.price is None:
        return None
    straight = next((c.price for c in full(ranked) if not c.plan.through), None)
    return round(straight - chosen.price, 2) if straight is not None and straight > chosen.price else None
