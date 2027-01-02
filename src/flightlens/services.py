"""Operations shared by the CLI, the scheduler and the web API.

A "job" (search, verify, or track = search then verify) is recorded in `job_runs` with its status,
a one-line summary and how many SerpApi calls it spent, so every run can be monitored.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import traceback
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from dotenv import dotenv_values

from flightlens import accounts, flexible, keys
from flightlens.alerts import NullNotifier, money
from flightlens.budget import BudgetSettings, BudgetStatus, budget_status
from flightlens.carry_on import CarryOnRules
from flightlens.config import WINDOWS, TripConfig
from flightlens.dates import expand_date_pairs, possible
from flightlens.filters import Evaluation, evaluate_offer
from flightlens.models import CashOffer, Itinerary
from flightlens.providers.serpapi_provider import SerpApiProvider
from flightlens.search import NOT_SEARCHED, PARTLY, RETRY_AFTER_S, PairStatus, TripSearchResult, plan_paid, run_trip_search
from flightlens.storage import Store
from flightlens.tour import Chosen, TourPrices, searches
from flightlens.verify.serpapi import KeyRejected, SerpApiClient, SerpApiError, asked_at
from flightlens.verify.verifier import Verification, VerifyStatus, calls_needed, select_candidates, select_categories, verify_offer
from flightlens.workdays import WorkCalendar

if TYPE_CHECKING:
    from flightlens.flights import Flights
    from flightlens.tour_watch import Watched

log = logging.getLogger(__name__)
CACHE_TTL = timedelta(hours=3)
BACKUP_MAX_SEARCHES = 10  # paid SerpApi searches one run may spend filling in for a failed free search
CHECK_WINDOW = timedelta(hours=48)  # seller checks shown and counted as current
MIN_VERIFY_CALLS = 2  # one one-way ticket
SPREAD_MINUTES = 30  # friends' runs start within this long after an exact time they chose
KEEP_FOR_CHECK = 4    # a friend's search leaves this many of the run's paid searches to confirm one option


@dataclass(frozen=True)
class Paths:
    root: Path
    person: str = ""  # an invited friend's id (accounts.py); empty for the owner

    @property
    def db(self) -> Path:
        data = self.root / "data"
        return data / "people" / f"{self.person}.db" if self.person else data / "flightlens.db"

    @property
    def accounts(self) -> Path:
        return self.root / "data" / "accounts.db"

    @property
    def trips_yaml(self) -> Path:
        return self.root / "config" / "trips.yaml"

    @property
    def carry_on_yaml(self) -> Path:
        return self.root / "config" / "carry_on.yaml"

    @property
    def env(self) -> Path:
        return self.root / ".env"

    @classmethod
    def default(cls) -> Paths:
        return cls(Path(os.environ.get("FLIGHTLENS_HOME", Path.cwd())))


def open_store(paths: Paths) -> Store:
    return Store(paths.db)


def all_trips(store: Store, paths: Paths) -> dict[str, TripConfig]:
    return store.trips(seed=None if paths.person else paths.trips_yaml)  # the starting trips are the owner's


def prepare_stores(paths: Paths) -> None:
    """At startup: close out runs a stopped process left behind, and seed the owner's trips on first start. A friend whose
    data can't be read is skipped; if the owner's can't, the server doesn't start, so a deploy is rolled back."""
    for person in accounts.everyone(paths):
        try:
            store = open_store(person)
            interrupted = store.mark_interrupted_jobs()
            if person.person and interrupted:
                tell_owner(person, interrupted[-1], datetime.now())  # once a day per friend, so one of them is enough
            all_trips(store, person)
        except Exception as e:  # noqa: BLE001
            if not person.person:
                raise
            log.error("could not read the data of friend %s: %s", person.person, type(e).__name__)


def rules(paths: Paths) -> CarryOnRules:
    return CarryOnRules.load(paths.carry_on_yaml)


def work_calendar(store: Store) -> WorkCalendar:
    return WorkCalendar.model_validate(store.get_setting("calendar", {}))


def budget_settings(store: Store) -> BudgetSettings:
    return BudgetSettings.model_validate(store.get_setting("budget", {}))


def start_time(paths: Paths, trip: str, hhmm: str) -> time:
    """When an automatic run starts. In a part of the day (config.WINDOWS), each trip gets its own fixed minute. At an exact time,
    the owner's start on time, and friends' at a fixed minute soon after it, on the same day."""
    spot = zlib.crc32(f"{paths.person}/{trip}".encode())
    if hhmm in WINDOWS:
        opens, closes = (t.hour * 60 + t.minute for t in WINDOWS[hhmm])
        return time(*divmod(opens + spot % (closes - opens), 60))
    t = time.fromisoformat(hhmm)
    if not paths.person:
        return t
    minute = t.hour * 60 + t.minute + spot % SPREAD_MINUTES
    return time(*divmod(min(minute, 23 * 60 + 59), 60))


def current_budget(store: Store, paths: Paths, now: datetime | None = None, planned: bool = False) -> BudgetStatus:
    now = now or datetime.now()
    return budget_status(store, list(all_trips(store, paths).values()), budget_settings(store), now,
                         store.get_setting("provider_usage"), paid_searches=bool(paths.person), start=partial(start_time, paths),
                         planned=planned)


def scheduled_limit(store: Store, paths: Paths, trip: TripConfig, at: datetime) -> int:
    """The most paid calls this trip's automatic run at `at` may use, by run_job's own rules. For display only."""
    if (trip.monitor.verify_top <= 0 and not paths.person and not flexible.needs_paid(trip)) or not serpapi_key(paths):
        return 0
    return min(trip.monitor.max_calls_per_run, current_budget(store, paths, at, planned=True).per_run_allowance)


def search_share(limit: int, kind: str, top: int) -> int:
    """How much of a friend's run may go to searching. Each search is paid, so a run that also confirms prices keeps
    enough for one check, unless that leaves too little to search a round trip."""
    return limit - KEEP_FOR_CHECK if kind == "track" and top > 0 and limit >= KEEP_FOR_CHECK + 2 else limit


def search_cost(store: Store, paths: Paths, trip: TripConfig) -> dict | None:
    """What a friend's search started now would use, by run_job's own rules, for each kind and for an automatic run. None
    for the owner, whose searches are free but for `extra_cost`."""
    if not paths.person:
        return None
    b, m, cal = current_budget(store, paths), trip.monitor, work_calendar(store)

    # Dates still to be chosen by price estimate: about the same number of trips, whichever they turn out to be.
    asked, first = _guessed(trip, cal), estimates_needed(store, trip, cal, date.today())

    def cost(kind: str, left: int) -> dict:
        limit = min(m.max_calls_per_run, left)
        plan = plan_paid(asked, search_share(max(limit - first, 0), kind, m.verify_top), cal=cal)
        return {"limit": limit, **plan.model_dump(exclude={"keys"}), "uses": plan.uses + first, "needs": plan.needs + first}
    return {"search": cost("search", b.manual_available), "track": cost("track", b.manual_available),
            "scheduled": cost("track", b.per_run_allowance)}


def _guessed(trip: TripConfig, cal: WorkCalendar) -> TripConfig:
    f, today = trip.dates.flex, date.today()
    if not (f and f.estimate) or flexible.upcoming(trip, today):
        return trip
    found = flexible.best(trip, [(*c, 0.0) for c in possible(trip.dates, today, cal)], flexible.automatic(trip.dates, True), cal)
    return _with_choices(trip, found)


def run_cost(store: Store, paths: Paths, trip: TripConfig) -> dict | None:
    """What a search started now takes, for its button: `search_cost` for a friend, only the paid extras for the owner, or None
    when it is free."""
    if paths.person:
        return search_cost(store, paths, trip)
    extra = extra_cost(store, paths, trip)
    return {"owner": extra} if any(extra.values()) else None


def extra_cost(store: Store, paths: Paths, trip: TripConfig) -> dict:
    """What the owner's search of this trip pays for: choosing its dates by price estimate, and round trips over 31 nights."""
    if paths.person or not flexible.needs_paid(trip):
        return {"estimates": 0, "long": 0}
    cal, today = work_calendar(store), date.today()
    if trip.tour:
        long = sum(h.back is not None and flexible.is_long((h.day, h.back)) for h in searches(trip, today))
    else:
        long = sum(map(flexible.is_long, expand_date_pairs(_guessed(trip, cal).dates, today=today, cal=cal)))
    return {"estimates": estimates_needed(store, trip, cal, today), "long": 2 * long}


# ---- price estimates (flexible.py) --------------------------------------------------------------

class EstimatesFailed(Exception):
    pass


def _asked_for(trip: TripConfig) -> str:
    """What estimates depend on. Not which trips were chosen from them, nor the day they were asked for."""
    import json
    d, f = trip.dates, trip.dates.flex
    flex = f.model_dump(mode="json", exclude={"estimate", "all"})
    dates = d.model_dump(mode="json", by_alias=True, include={"start", "end", "patterns", "exclude_dates", "extend_through_holidays"})
    rules = trip.prefs.model_dump(mode="json", include={"max_stops", "exclude_carriers", "only_carriers"})
    legs = [leg.model_dump(mode="json") for leg in (trip.outbound, trip.return_)]
    return json.dumps([trip.route, flex, dates, rules, *legs], sort_keys=True)


def estimates_needed(store: Store, trip: TripConfig, cal: WorkCalendar, today: date) -> int:
    """Paid calls a run needs before it can search, because no trip was chosen yet and no estimates are fresh enough to choose by."""
    f = trip.dates.flex
    if trip.tour or not (f and f.estimate) or flexible.upcoming(trip, today) \
            or _fresh_estimates(store, trip, datetime.combine(today, datetime.now().time())):
        return 0
    return len(flexible.calendar_asks(trip.dates, today, cal))


def saved_estimates(store: Store, trip: TripConfig) -> dict | None:
    return store.estimates(trip.name, _asked_for(trip)) if trip.dates.flex and trip.dates.flex.estimate and not trip.tour else None


def _fresh_estimates(store: Store, trip: TripConfig, now: datetime | None = None) -> dict | None:
    """Estimates new enough to choose by, with a day still ahead: when only days that have passed got one, nothing could be chosen."""
    got, now = store.estimates(trip.name, _asked_for(trip)), now or datetime.now()
    if not got or now - datetime.fromisoformat(got["at"]) >= flexible.FRESH_FOR:
        return None
    return got if any(p[0] >= now.date().isoformat() for p in got["prices"]) else None


def get_estimates(trip: TripConfig, client: SerpApiClient, cal: WorkCalendar, today: date, paid: bool = True) -> dict | None:
    """What Google's calendar says each trip costs. An answer that failed leaves its trips without an estimate, which isn't "no
    flights". `paid` off: only answers already paid for, or None."""
    allowed, prices, bad, when = set(possible(trip.dates, today, cal)), [], [], []
    for ask in flexible.calendar_asks(trip.dates, today, cal):
        params = flexible.calendar_params(trip, ask)
        try:
            data = client.flights(**params) if paid else client.cached(**params)
            found = flexible.read_calendar(data or {})
        except SerpApiError as e:
            found, bad = [], [*bad, str(e)]
        except (KeyError, TypeError, ValueError):
            found, bad = [], [*bad, "the answer couldn't be read"]
        else:
            if found:
                when.append(asked_at(data) or datetime.now())
            else:
                bad.append("no prices returned")
        prices += [[d.isoformat(), r and r.isoformat(), p] for d, r, p in found if (d, r) in allowed]
    if not prices:
        if paid:
            raise EstimatesFailed("; ".join(dict.fromkeys(bad)) or "no prices returned")
        return None
    only = [flexible.calendar_place(x)[1] for x in (trip.origin, trip.destination)]
    return {"at": min(when).isoformat(timespec="seconds"), "prices": prices, "failed": len(bad),
            "origin": only[0], "destination": only[1]}  # the one airport covered, when the trip has more


def save_estimates(store: Store, trip: TripConfig, got: dict) -> None:
    store.save_estimates(trip.name, got["at"], _asked_for(trip), {k: v for k, v in got.items() if k != "at"})


def keep_estimates(store: Store, trip: TripConfig) -> None:
    """After saving a trip: the estimates the form showed, from the answers already paid for."""
    if trip.dates.flex and trip.dates.flex.estimate and not store.estimates(trip.name, _asked_for(trip)):
        client = SerpApiClient("cache only", max_calls=0, cache=store.serp_cache(CACHE_TTL))
        if got := get_estimates(trip, client, work_calendar(store), date.today(), paid=False):
            save_estimates(store, trip, got)


def other_estimates(store: Store, trip: TripConfig, today: date, most: int = 5) -> dict | None:
    """The best estimates among trips that aren't searched, for the Trip page: one for each leaving day. A night more or less from
    a day that is already searched is hardly another trip, except on a weekend."""
    if not (got := saved_estimates(store, trip)):
        return None
    mine = {(d.isoformat(), r and r.isoformat()) for d, r in flexible.upcoming(trip, today)}
    days = {d for d, _ in mine} if trip.dates.flex.nights else set()
    best, cal = {}, work_calendar(store)
    choice = {(d, r): (date.fromisoformat(d), r and date.fromisoformat(r)) for d, r, _ in got["prices"]}
    for p in sorted(got["prices"], key=lambda p: (flexible.value(trip, choice[p[0], p[1]], p[2], cal), p[0])):
        if (p[0], p[1]) not in mine and p[0] not in days and p[0] >= today.isoformat():
            best.setdefault(p[0], p)
    rest = list(best.values())
    return {**{k: got.get(k) for k in ("at", "origin", "destination", "failed")},
            "prices": [{"depart": d, "ret": r, "price": p, "days_off": flexible.days_off(trip, choice[d, r], cal) if r else None}
                       for d, r, p in rest[:most]]}


def _with_choices(trip: TripConfig, found: list) -> TripConfig:
    if trip.dates.flex.one_way:
        return trip.model_copy(update={"outbound_dates": [d for d, _ in found]})
    return trip.model_copy(update={"dates": trip.dates.model_copy(update={"pairs": found})})


def choose_dates(store: Store, paths: Paths, trip: TripConfig, client: SerpApiClient | None, now: datetime) -> TripConfig:
    """The trip with the best of its dates chosen by estimate, and saved like that. Raises EstimatesFailed."""
    cal = work_calendar(store)
    got = _fresh_estimates(store, trip, now)
    if not got:
        got = get_estimates(trip, client, cal, now.date())
        save_estimates(store, trip, got)
    prices = [(date.fromisoformat(d), r and date.fromisoformat(r), p) for d, r, p in got["prices"] if d >= now.date().isoformat()]
    chosen = _with_choices(trip, flexible.best(trip, prices, flexible.automatic(trip.dates, bool(paths.person)), cal))
    if all_trips(store, paths).get(trip.name) == trip:  # not edited in the meantime
        store.save_trip(chosen)
    return chosen


def reconcile_provider_usage(store: Store, paths: Paths) -> dict | None:
    """Ask SerpApi for its own count and limit (free) and remember them; the budget is based on them."""
    key = serpapi_key(paths)
    if not key:
        return None
    counted = store.serp_checkpoint()  # before asking: a search that starts meanwhile may not be in SerpApi's count
    return remember_usage(store, SerpApiClient(key).account(), counted)


def remember_usage(store: Store, a: dict, counted: int) -> dict:
    """`counted`: the last of our own calls that this answer includes (Store.serp_checkpoint)."""
    info = {k: a.get(k) for k in ("plan_name", "searches_per_month", "plan_searches_left", "this_month_usage")}
    store.put_setting("provider_usage", {"month": datetime.now().strftime("%Y-%m"), "used": a.get("this_month_usage"),
                                         "left": a.get("plan_searches_left"), "limit": a.get("searches_per_month"),
                                         "ledger_id": counted, "checked_at": datetime.now().isoformat(timespec="seconds")})
    return info


def refresh_usage(store: Store, paths: Paths, max_age: timedelta = timedelta(minutes=2)) -> None:
    """Ask SerpApi again if its count is old. If it can't be asked, the last count and our own calls since stand, and it
    isn't asked again for `max_age`, so a page never waits on it repeatedly."""
    last = store.get_setting("provider_usage") or {}
    asked = max(last.get("checked_at") or "", last.get("tried_at") or "")
    if asked and datetime.now() - datetime.fromisoformat(asked) < max_age:
        return
    try:
        reconcile_provider_usage(store, paths)
    except SerpApiError:
        store.put_setting("provider_usage", last | {"tried_at": datetime.now().isoformat(timespec="seconds")})


def _owner_secret(paths: Paths, name: str) -> str:
    """A key from the server's settings. These are the owner's: a friend never posts or searches with them, and uses the
    OpenAI key only within their allowance (`ask_assistant`)."""
    if paths.person:
        return ""
    return os.environ.get(name) or (dotenv_values(paths.env).get(name) if paths.env.exists() else "") or ""


def serpapi_key(paths: Paths) -> str:
    return keys.load(open_store(paths)) if paths.person else _owner_secret(paths, "SERPAPI_API_KEY")


def needs_key(paths: Paths) -> bool:
    """A friend without a working saved key can't add trips or search. The owner's key is a server setting."""
    return bool(paths.person) and not serpapi_key(paths)


_ACCESS = threading.Lock()  # a friend's key is never saved while they are being removed


def save_serpapi_key(paths: Paths, key: str) -> dict:
    """Try a friend's key with SerpApi's free account call, then save it and take their monthly limit from their plan.
    Raises SerpApiError, saving nothing, if SerpApi didn't confirm it, and PermissionError if they were removed meanwhile."""
    counted = open_store(paths).serp_checkpoint()
    account = SerpApiClient(key).account()
    with _ACCESS:
        if not accounts.is_active(paths):
            raise PermissionError
        store = open_store(paths)
        keys.save(store, key)
        remember_usage(store, account, counted)
    return {k: account.get(k) for k in ("plan_name", "searches_per_month", "plan_searches_left")}


def remove_friend(paths: Paths) -> bool:
    """End a friend's access, delete their saved key and turn their emails off. Their trips are kept."""
    with _ACCESS:
        if not accounts.remove(paths, paths.person):
            return False
        keys.forget(open_store(paths))
        open_store(paths).put_setting("email_alerts", {})  # off, and asked again if they are invited back
        return True


def openai_key(paths: Paths) -> str:
    """The owner's key, for friends too. Use it only through `ask_assistant`, which keeps each friend to their limit."""
    return _owner_secret(replace(paths, person=""), "OPENAI_API_KEY")


class AllowanceUsed(Exception):
    """This friend's assistant limit for the month is used up, or the owner turned the assistant off for them."""


def assistant_status(paths: Paths) -> dict:
    """Whether the assistant can be used, and how much of a friend's month is left. The owner has no limit here."""
    from flightlens import allowance, assistant
    ready = bool(openai_key(paths))
    if not paths.person:
        return {"available": ready, "left_percent": None}
    a = allowance.status(paths)
    left = a["limit"] - a["used"]
    percent = min(100, max(1, round(100 * left / a["limit"]))) if left >= assistant.LEAST_HELD else 0
    return {"available": ready and a["limit"] > 0, "left_percent": percent}


def ask_assistant(paths: Paths, client, req) -> dict:
    """One message to the trip assistant. A friend's is paid from their own monthly allowance, set aside before it is sent."""
    from flightlens import allowance, assistant
    store, bill = open_store(paths), assistant.Bill()
    names, cal = set(all_trips(store, paths)), work_calendar(store)
    messages, held = assistant.prepare(req, names, cal), None
    if paths.person and not (held := allowance.reserve(paths, assistant.worst_cost(messages))):
        raise AllowanceUsed
    try:
        answer = assistant.respond(client, req, names, cal, messages, bill)
    finally:
        if held:
            allowance.settle(paths, held, bill.spent)
    return answer | {"left_percent": assistant_status(paths)["left_percent"]}


def serp_client(store: Store, paths: Paths, max_calls: int, purpose: str) -> SerpApiClient:
    return SerpApiClient(serpapi_key(paths), max_calls=max_calls, cache=store.serp_cache(CACHE_TTL),
                         on_call=store.serp_ledger(purpose))


def trip_dates(trip: TripConfig, cal: WorkCalendar) -> set[tuple[date, date]]:
    """The trip's round-trip dates, past ones included. A saved search can be older than an edit to them."""
    return set(expand_date_pairs(trip.dates, today=date.min, cal=cal))


def evaluations_for_run(store: Store, trip: TripConfig, paths: Paths) -> tuple[int, list[Evaluation]] | None:
    latest = store.latest_run(trip.name, among=store.runs_for(trip))
    if not latest:
        return None
    run_id, _, offers = latest
    r, cal = rules(paths), work_calendar(store)
    asked = trip_dates(trip, cal)
    return run_id, [evaluate_offer(o, [trip.outbound, trip.return_], trip.prefs, r, cal) for o in offers
                    if (o.itineraries[0].depart.date(), o.itineraries[-1].depart.date()) in asked]


def one_way_evaluations(store: Store, trip: TripConfig, paths: Paths, run_id: int) -> list[list[Evaluation]]:
    """Current configured outbound and inbound offers from the saved search."""
    import json

    directions = []
    carry_on_rules = rules(paths)
    for table, dates, leg in (("outbound_results", trip.outbound_dates, trip.outbound),
                              ("inbound_results", trip.inbound_dates, trip.return_)):
        groups = []
        for row in store.db.execute(f"SELECT depart, offers FROM {table} WHERE run_id = ? ORDER BY depart", (run_id,)):
            if date.fromisoformat(row["depart"]) in dates:
                groups.append([evaluate_offer(CashOffer.model_validate(o), [leg], trip.prefs, carry_on_rules)
                               for o in json.loads(row["offers"])])
        directions.append(groups)
    return [direction[index] for index in range(max(map(len, directions), default=0))
            for direction in directions if index < len(direction)]


def tour_prices(store: Store, trip: TripConfig, paths: Paths, checked: bool = True, recent: int | None = None,
                dearer: bool = False, sure: bool = False, valid: timedelta = CHECK_WINDOW) -> TourPrices:
    """A trip with several stops, priced from its stored searches. `checked`: with the airlines' prices still current, which
    is for as long as `valid`."""
    from flightlens.flights import oneway_checks
    since = (datetime.now() - valid).isoformat(timespec="seconds")
    return TourPrices(store, trip, rules(paths), oneway_checks(store, trip.name, since) if checked else None, recent, dearer, sure)


def tour_evaluations(store: Store, trip: TripConfig, paths: Paths, plan: Chosen | None = None) -> list[list[Evaluation]]:
    """The flights of `plan`, or of the one the page puts first: what to confirm with the airlines. Prices they already gave count, so a
    plan they made dearer gives way to the next one. When no plan fits, one whose flights may have a dearer fare with a carry-on,
    leaving out those the airlines already said have none. Flights without a current price from the airline come first, then the
    oldest checks, so a small limit covers the rest of the plan next time."""
    from flightlens.flights import oneway_checks
    best = plan or tour_prices(store, trip, paths, recent=1).best() \
        or tour_prices(store, trip, paths, recent=1, dearer=True).best()
    if not best or best.plan.leave < date.today():
        return []
    checks = oneway_checks(store, trip.name, (datetime.now() - CHECK_WINDOW).isoformat(timespec="seconds"))

    def turn(f) -> tuple[int, str]:
        c = checks.get(f.offer.key)
        return (0, "") if not c else (2 if c["price"] is not None else 1, c["checked_at"])
    return [[f.evaluation] for f in sorted(best.tickets, key=turn)]


@dataclass(frozen=True)
class PickedPlan:
    """A plan chosen on the trip's page, by its id and its flights."""
    plan: str
    tickets: tuple[str, ...]


@dataclass(frozen=True)
class PickedFlights:
    """The flights on the page of a round trip or a one-way trip, and how to buy them."""
    flights: str    # CashOffer.key
    ticketing: str


def one_way_offers(store: Store, run_id: int, day: date,
                   tables: Sequence[str] = ("outbound_results", "inbound_results")) -> list[CashOffer]:
    """The flights a search listed for one day of a trip's one-way dates."""
    import json
    return [CashOffer.model_validate(o) for table in tables for r in store.db.execute(
        f"SELECT offers FROM {table} WHERE run_id = ? AND depart = ?", (run_id, day.isoformat())) for o in json.loads(r["offers"])]  # noqa: S608


def latest_flights(store: Store, trip: TripConfig, paths: Paths, cal: WorkCalendar, out: date, back: date) -> Flights | None:
    """The flights of one choice of dates. None: the trip's latest search didn't cover them, so an earlier price isn't current."""
    from flightlens.flights import Flights
    f = Flights(store, trip, rules(paths), cal, out, back)
    return f if f.now and f.now.id == max(store.runs_for(trip)) else None


def picked_flights(store: Store, trip: TripConfig, paths: Paths, want: PickedFlights, today: date) -> Evaluation | None:
    """Those flights at their price in the latest search. None: it doesn't list them, or the trip doesn't ask for them any more."""
    try:
        days = [date.fromisoformat(k.split("@")[1][:10]) for k in want.flights.split(" || ")]
    except (IndexError, ValueError):
        return None
    run, cal = max(store.runs_for(trip), default=None), work_calendar(store)
    if trip.tour or run is None or days[0] < today or len(days) != (1 if trip.one_way else 2):
        return None
    if trip.one_way:
        offers = one_way_offers(store, run, days[0], ("outbound_results",)) if days[0] in trip.outbound_dates else []
    else:
        f = latest_flights(store, trip, paths, cal, *days) if tuple(days) in trip_dates(trip, cal) else None
        offers = f.tickets(*want.flights.split(" || ")) if f else []
    found = [o for o in offers if o.key == want.flights and o.ticketing == want.ticketing and o.flyable and on_route(o, trip)]
    return evaluate_offer(min(found, key=lambda o: o.price), [trip.outbound, trip.return_][:len(days)], trip.prefs, rules(paths),
                          None if trip.one_way else cal) if found else None


def watched_pairs(store: Store, trip: TripConfig, paths: Paths, listed: Sequence[CashOffer], today: date) -> list[Evaluation]:
    """Watched round trips that `listed` leaves out. A search keeps only the best pairs of flights, but the page prices any departure
    with any return, so any of them can be watched. Flights that have left are left out."""
    from flightlens.watch import matches_watch
    out, cal = [], work_calendar(store)
    asked = trip_dates(trip, cal) if trip.watch and not trip.tour else ()
    for w in trip.watch:
        if w.out_date < today or (w.out_date, w.ret_date) not in asked or any(matches_watch(o, w) for o in listed):
            continue
        if not (f := latest_flights(store, trip, paths, cal, w.out_date, w.ret_date)):
            continue
        going, coming = ([k for k, o in side.items() if [s.code for s in o.itineraries[0].segments] == codes]
                         for side, codes in zip(f.singles, (w.out_flights, w.ret_flights), strict=True))
        out += [f.evaluate(o, cal) for a in going for b in coming for o in f.tickets(a, b) if o.flyable]
    return out


def picked_plan(store: Store, trip: TripConfig, paths: Paths, want: PickedPlan, today: date) -> Chosen | None:
    from flightlens.tour_watch import picked
    return picked(tour_prices(store, trip, paths, recent=1), want.plan, list(want.tickets), today) if trip.tour else None


def watched_plan(store: Store, trip: TripConfig, paths: Paths, today: date, prices: TourPrices | None = None) -> Watched | None:
    """The plan this trip watches, at its latest prices."""
    from flightlens.tour_watch import follow
    saved = store.watched_plan(trip.name) if trip.tour else None
    return follow(prices or tour_prices(store, trip, paths, recent=1), saved[1], saved[0], today) if saved else None


def watched_evaluations(store: Store, trip: TripConfig, paths: Paths, today: date) -> list[Evaluation]:
    """The flights of the watched plan to confirm, those without a current price first. None while one of them has no search
    price: its total couldn't be confirmed, so nothing is spent on the rest."""
    w = watched_plan(store, trip, paths, today)
    if not w or w.price is None or w.left:
        return []
    return [e for [e] in tour_evaluations(store, trip, paths, w.chosen)]


def watch_plan(store: Store, trip: TripConfig, paths: Paths, plan: Chosen, now: datetime) -> None:
    """Start watching. A total the airlines have just confirmed is the first to compare with."""
    store.watch_plan(trip.name, now, [f.offer for f in plan.tickets])
    if total := watched_total(store, trip, paths, now):
        store.save_tour_total(trip.name, now, total)


def verify_candidates(store: Store, paths: Paths, trip: TripConfig, evals: list[Evaluation], run_id: int | None,
                      top: int, max_calls: int, purpose: str, client: SerpApiClient | None = None,
                      progress: Callable[[str], None] | None = None,
                      gate: Callable[[Evaluation], tuple[bool, str]] | None = None,
                      oneway_groups: list[list[Evaluation]] | None = None,
                      oneway_gate: Callable[[Evaluation], tuple[bool, str]] | None = None,
                      watched: Sequence[Evaluation] = (), picked: Evaluation | None = None,
                      ) -> tuple[list[Verification], SerpApiClient, list[tuple[Evaluation, str]]]:
    """Seller-check watched options first, then the best-value ones. With `gate` (scheduled runs), options whose
    last check is still valid are skipped and returned in the third element with the reason. `watched`: the flights of a
    plan that is watched or was picked, in the order to ask. Chosen by hand, they count even if they break a rule.
    `picked`: the flights on the page of another trip. Only they are checked."""
    client = client or serp_client(store, paths, max_calls, purpose)
    dearer = breaks = False
    if picked:
        ways = len(picked.offer.itineraries)  # a round trip's price says nothing about one way
        alike = [[e for e in group if len(e.offer.itineraries) == ways] for group in [evals, *(oneway_groups or [])]]
        usual = select_categories(alike, limit=max(top, 1), max_calls=10 ** 6)  # what a run would ask about
        dearer = picked.offer.price > min((e.offer.price for e in usual), default=picked.offer.price)
        breaks = not picked.passes and not (picked.carry_on_blocked and len(picked.reasons) == 1)
        evals, oneway_groups, top = [], [[picked]] if len(picked.offer.itineraries) == 1 else [], 1
        watched = ()
    cache: dict = {}
    out: list[Verification] = []
    skipped: list[tuple[Evaluation, str]] = []
    oneway_keys = {(e.offer.key, e.offer.ticketing) for group in [*(oneway_groups or []), watched] for e in group}
    if oneway_groups is not None and gate:
        def eligible(group, check):
            remaining = []
            for e in group:
                ok, why = check(e)
                if ok:
                    remaining.append(e)
                else:
                    skipped.append((e, why))
            return remaining

        evals = eligible(evals, gate)
        oneway_groups = [eligible(group, oneway_gate or gate) for group in oneway_groups]
        watched = eligible(watched, oneway_gate or gate)
    singles = [] if trip.tour else [e for group in oneway_groups or [] for e in group]  # a watched flight can be a one-way
    priority = [*([picked] if picked else []), *watched, *_first_per_watch(trip, [*evals, *singles])]
    candidates = (select_categories([evals, *oneway_groups], limit=top, max_calls=max_calls, priority=priority)
                  if oneway_groups is not None else select_candidates(evals, limit=top, max_calls=max_calls, priority=priority))
    if gate and oneway_groups is None:
        keep = []
        for e in candidates:
            ok, why = gate(e)
            (keep.append(e) if ok else skipped.append((e, why)))
        candidates = keep
    for n, e in enumerate(candidates, 1):
        if progress:
            progress(f"verifying {n}/{len(candidates)}: ${e.offer.price:,.0f} {', '.join(e.offer.carriers)}")
        v = verify_offer(e.offer, client, trip.prefs.carry_on_required, cache=cache)
        v.picked, v.breaks = dearer, breaks
        store.save_verification(trip.name, run_id, v, oneway=(e.offer.key, e.offer.ticketing) in oneway_keys)
        out.append(v)
    return out, client, skipped


def make_gate(store: Store, trip: TripConfig, now: datetime, *, oneway: bool = False) -> Callable[[Evaluation], tuple[bool, str]]:
    from flightlens.recheck import needs_check
    last = store.last_checks(trip.name, oneway=oneway)
    return lambda e: needs_check(e.offer.price, last.get((e.offer.key, e.offer.ticketing)), now, trip.monitor)


# ---- alerts -----------------------------------------------------------------------------------

def on_route(offer: CashOffer, trip: TripConfig) -> bool:
    """These flights use only the trip's current airports."""
    out, back = offer.itineraries[0], offer.itineraries[1:]
    return (out.origin in trip.origins and out.destination in trip.destinations
            and all(it.origin in trip.destinations and it.destination in trip.origins for it in back))


def check_rows(store: Store, trip: str, now: TripConfig | None = None, one_way: bool = False) -> list[dict]:
    """Every seller check for a trip with its offer, oldest first (also used by the API). `now`: the trip as it is, to
    leave out checks on flights from airports it no longer uses, and on round trips nobody can fly."""
    import json as _json

    from flightlens.watch import flights_text
    out = []
    table = "oneway_verifications" if one_way else "verifications"
    for r in store.db.execute(f"SELECT * FROM {table} WHERE trip = ? ORDER BY id", (trip,)):  # noqa: S608 — fixed table names
        d = _json.loads(r["detail"])
        o = CashOffer.model_validate(d["offer"])
        if now and not (on_route(o, now) and o.flyable):
            continue
        out.append({"row": r, "offer": o, "verified_price": r["verified_price"], "sellers": r["sellers"], "fares": r["fares"],
                    "checked_at": r["checked_at"], "priced_at": priced_at(r["checked_at"], d), "status": r["status"],
                    "flights": flights_text(o), "picked": d.get("picked", False), "breaks": d.get("breaks", False),
                    "depart": o.itineraries[0].depart.date().isoformat(), "ret": o.itineraries[-1].depart.date().isoformat()})
    return out


def priced_at(checked_at: str, detail: dict) -> str:
    """When the prices in a saved check were asked for, which is what the dashboard shows as their age."""
    return min([checked_at, *(t["priced_at"][:19] for t in detail["tickets"] if t.get("priced_at"))])


def best_known(store: Store, trip: TripConfig, now: datetime, rows: list[dict] | None = None) -> dict | None:
    """The trip's price to beat, for its page and its alerts alike. Airline prices count only for dates it still searches:
    a flight that has left can't be beaten. A dear flight confirmed by hand counts only below another price: alone it would make the
    usual price look like a deal. One that breaks a rule never counts, or no flight that fits could beat it."""
    from flightlens.watch import price_to_beat
    rows = check_rows(store, trip.name, trip, trip.one_way) if rows is None else rows
    quotes = store.quotes(trip.name)
    if trip.one_way:  # one way never compares with a round trip, such as a price recorded when the trip was one
        ahead = {(d.isoformat(), d.isoformat()) for d in trip.outbound_dates if d >= now.date()}
        quotes = [q for q in quotes if q["ret"] == q["depart"]]
    else:
        ahead = {(a.isoformat(), b.isoformat()) for a, b in expand_date_pairs(trip.dates, today=now.date(), cal=work_calendar(store))}
        # A one-way price is kept as leaving and returning on one day. No round trip can beat it, so its deals would go silent.
        quotes = [q for q in quotes if q["ret"] != q["depart"] or (q["depart"], q["ret"]) in ahead]
    rows = [r for r in rows if (r["depart"], r["ret"]) in ahead and not r.get("breaks")]
    weekly = trip.monitor.enabled and trip.monitor.weekday is not None

    def lowest(quotes: list[dict], picked: bool) -> dict | None:
        return price_to_beat(quotes, [r for r in rows if r.get("picked", False) == picked], now, weekly=weekly,
                             reused_days=trip.monitor.recheck_after_days)
    beat, by_hand = lowest(quotes, False), lowest([], True)
    return by_hand if beat and by_hand and by_hand["price"] < beat["price"] else beat


def alert_baseline(store: Store, trip: TripConfig, now: datetime) -> tuple[float | None, dict[str, float]]:
    """(price to beat, last airline-direct price per `option_key`) as they stood *before* a run."""
    from flightlens.watch import option_key
    rows = check_rows(store, trip.name, trip, trip.one_way)
    beat = best_known(store, trip, now, rows)
    previous = {option_key(r["depart"], r["ret"], r["flights"]): r["verified_price"] for r in rows if r["verified_price"] is not None}
    return (beat["price"] if beat else None), previous


def confirmed_total(store: Store, trip: TripConfig, paths: Paths, now: datetime) -> dict | None:
    """The lowest total of a trip with several stops with every ticket confirmed by the airlines, for its alerts. A check
    counts for as long as scheduled runs reuse it: they ask again only about the flights whose price moved. `needs` is what
    the trip asks for, because the totals of two different trips don't compare."""
    import json as _json
    valid = _valid(trip)
    best = tour_prices(store, trip, paths, recent=1, sure=True, valid=valid).best(day=now.date())
    if not best or not best.tickets or best.plan.leave < now.date():
        return None
    if best.short and (page := tour_prices(store, trip, paths, recent=1, valid=valid).best(day=now.date())) and not page.short:
        return None  # only until the flights that don't cut a stay short are confirmed
    rules_now = trip.prefs.model_dump(mode="json", exclude={"pto_day_cost", "extra_day_value"})
    return _total(trip, best) | {"needs": _json.dumps([sorted(trip.origins), trip.tour.model_dump(mode="json"), rules_now, best.short],
                                                      sort_keys=True)}


def _valid(trip: TripConfig) -> timedelta:
    """How long an airline's price counts toward a total: as long as scheduled runs reuse it."""
    return max(CHECK_WINDOW, timedelta(days=min(trip.monitor.recheck_after_days, 365)))


def _total(trip: TripConfig, best: Chosen) -> dict:
    """A plan whose every ticket is confirmed, in the words of an alert."""
    from flightlens.airports import place
    from flightlens.alerts import Choice
    from flightlens.links import booking_links
    from flightlens.watch import flights_text
    leave, back = best.plan.leave, best.plan.back
    stays = ", ".join(f"{(at := place(trip.tour.places[i].place))['city'] or at['code']} {n}"
                      for i, n in zip(best.plan.order, best.stays, strict=True))
    oldest = datetime.fromisoformat(min(f.check["checked_at"] for f in best.tickets))
    lines = [f"{leave:%b} {leave.day} to {back:%b} {back.day}. Nights: {stays}"]
    if best.short:
        lines.append("A stay is shorter than you asked for, because of when the flights land")
    for f in best.tickets:
        [link] = booking_links(f.offer)
        lines.append(f"{money(f.price)}  [{link['label']}]({link['url']})" + (f"  {f.check['fares']}" if f.check["fares"] else ""))
    lines.append(f"Separate tickets. Oldest airline price: {oldest:%b} {oldest.day}, {oldest:%H:%M}")
    choice = Choice(price=best.price, dates=f"{day_text(leave)} to {day_text(back)}",
                    notes=[f"Nights: {stays}", *(lines[1:2] if best.short else []), lines[-1]],
                    flights=[_tour_card(f) for f in best.flights if f])
    return {"key": " / ".join(flights_text(f.offer) for f in best.tickets), "price": best.price, "tickets": len(best.tickets),
            "depart": leave.isoformat(), "ret": back.isoformat(), "lines": lines, "choice": choice, "order": best.plan.order,
            "plan_key": _watch_key(best)}


WATCHED = "watched "  # before the flights, in `tour_totals.needs`: these totals are compared only with each other


def _watch_key(plan: Chosen) -> str:
    """The flights of a watched plan and their days: the same flight numbers fly every day, so another plan can have them too."""
    return " / ".join(f"{' '.join(s.code for s in it.segments)} {it.depart:%Y-%m-%d}" for f in plan.tickets for it in f.offer.itineraries)


def watched_total(store: Store, trip: TripConfig, paths: Paths, now: datetime) -> dict | None:
    """What the watched plan costs once the airlines confirmed every ticket in it. `was`: what that is compared with, which is the
    last price an alert gave, or else the highest since the plan is watched, so that small drops add up."""
    if not store.watched_plan(trip.name):
        return None
    w = watched_plan(store, trip, paths, now.date(), tour_prices(store, trip, paths, recent=1, valid=_valid(trip)))
    if not w or not w.confirmed or w.left:
        return None
    key = _watch_key(w.chosen)
    told = store.db.execute("SELECT price FROM alerts WHERE key = ? AND sent_at >= ?", (f"drop:{trip.name}:{key}", w.since)).fetchone()
    was = told["price"] if told else max(watched_before(store, trip, w.chosen, w.since), default=None)
    return _total(trip, w.chosen) | {"needs": WATCHED + key, "watch": key, "plan": "the plan you watch", "was": was,
                                     "was_when": "in the last alert" if told else "at its highest since you started watching it"}


def watched_before(store: Store, trip: TripConfig, plan: Chosen, since: str) -> list[float]:
    """The totals the airlines confirmed for a watched plan, oldest first."""
    return [r["price"] for r in store.tour_totals(trip.name) if r["needs"] == WATCHED + _watch_key(plan) and r["at"] >= since]


def not_asked(store: Store, trip: TripConfig, cheapest: list[list[Evaluation]], now: datetime) -> bool:
    """The airlines weren't asked about all of the plan that was cheapest when a run began, because another was confirmed first: one
    that was picked, or is watched. The lowest confirmed total isn't the trip's lowest then, and remembered as such it would make the
    usual price look like a drop."""
    from flightlens.flights import oneway_checks
    known = oneway_checks(store, trip.name, (now - _valid(trip)).isoformat(timespec="seconds"))
    return any(e.offer.key not in known for [e] in cheapest)


def tour_beat(store: Store, trip: TripConfig, total: dict, now: datetime) -> float | None:
    """The price to beat of a trip with several stops: the lowest total confirmed lately, or else on the last day that had one."""
    from flightlens.watch import price_to_beat
    rows = [{"verified_price": r["price"], "sellers": None, "checked_at": r["at"], "depart": r["depart"], "ret": r["ret"],
             "flights": r["flights"]} for r in store.tour_totals(trip.name)
            if r["needs"] == total["needs"] and r["depart"] >= now.date().isoformat()]
    beat = price_to_beat([], rows, now, weekly=trip.monitor.enabled and trip.monitor.weekday is not None, or_last=True)
    return beat and beat["price"]


def remember_total(store: Store, trip: TripConfig, paths: Paths, total: dict, beat: float | None, failures: list[str],
                   now: datetime, sends: bool) -> None:
    """Keep a run's confirmed total for the next one to compare with. Left out: one whose message wasn't sent, so it is tried
    again (`sends`: messages are set up and on), and a higher one from a run that couldn't check everything. The usual price
    would look like a drop after that."""
    from flightlens.alerts import AlertEngine
    from flightlens.watch import option_key
    lower = beat is not None and total["price"] < beat
    if lower and sends:
        key = f"deal:{trip.name}:{option_key(total['depart'], total['ret'], total['key'])}"
        if AlertEngine(store, None, min_drop=trip.monitor.alert_min_drop)._fresh(key, total["price"]):
            return
    n = tour_prices(store, trip, paths, checked=False, recent=1).counts()
    if lower or not failures and not n["failed"] + n["limited"] + n["missing"]:
        store.save_tour_total(trip.name, now, total)


def date_old_alerts(store: Store, trip: str) -> None:
    """Alerts were once remembered by flight numbers alone. Give each the dates of the check it was sent for, so it
    neither repeats nor silences the same flights on other dates."""
    from flightlens.watch import option_key
    day = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] *"
    old = store.db.execute("SELECT key, kind, price, sent_at FROM alerts WHERE trip = :trip AND kind IN ('deal', 'drop') "
                           "AND substr(key, length(kind || ':' || :trip || ':') + 1) NOT GLOB :day", {"trip": trip, "day": day}).fetchall()
    rows = check_rows(store, trip) if old else []
    for a in old:
        flights, sent = a["key"].removeprefix(f"{a['kind']}:{trip}:"), datetime.fromisoformat(a["sent_at"])
        same = [r for r in rows if r["flights"] == flights and r["verified_price"] == a["price"]]
        if same:
            r = min(same, key=lambda r: abs(datetime.fromisoformat(r["checked_at"]) - sent))
            with store.db:
                store.db.execute("UPDATE OR IGNORE alerts SET key = ? WHERE key = ?",
                                 (f"{a['kind']}:{trip}:{option_key(r['depart'], r['ret'], flights)}", a["key"]))


def discord_url(paths: Paths) -> str:
    return _owner_secret(paths, "DISCORD_WEBHOOK_URL")


def _email_sender(paths: Paths) -> tuple[str, str]:
    """The owner's Resend key and the address alerts come from. Friends only get emails sent with them (`email_notifier`)."""
    owner = replace(paths, person="")
    return _owner_secret(owner, "RESEND_API_KEY"), _owner_secret(owner, "FLIGHTLENS_EMAIL_FROM")


def email_alerts_status(paths: Paths) -> dict:
    """Whether someone can get alerts by email, whether they turned them on, and where they go. A friend's only go to the
    address they were invited with. The owner's go where they said, never on their own to the address they sign in with."""
    from flightlens import email_alerts
    saved = open_store(paths).get_setting(email_alerts.SETTING, {})
    to = saved.get("to")
    if paths.person:
        to = next((p["email"] for p in accounts.people(paths) if p["id"] == paths.person), None)
    return {"available": bool(to or not paths.person) and all(_email_sender(paths)), "on": bool(saved.get("on") and to), "to": to,
            "answered": "on" in saved}


def set_email_alerts(paths: Paths, on: bool, to: str | None = None) -> None:
    """`to`: the owner's only."""
    from flightlens import email_alerts
    store = open_store(paths)
    store.put_setting(email_alerts.SETTING, store.get_setting(email_alerts.SETTING, {}) | {"on": on} | ({"to": to} if to else {}))


_TESTING = threading.Lock()


def may_test_email(paths: Paths, today: date) -> bool:
    """Counts someone's test emails. Everyone shares one daily limit at Resend."""
    from flightlens import email_alerts
    with _TESTING:
        store = open_store(paths)
        saved, day = store.get_setting(email_alerts.SETTING, {}), today.isoformat()
        sent = saved.get("tests", {}).get(day, 0)
        if sent >= email_alerts.TESTS_A_DAY:
            return False
        store.put_setting(email_alerts.SETTING, saved | {"tests": {day: sent + 1}})
        return True


def email_notifier(paths: Paths):
    from flightlens.email_alerts import EmailNotifier
    status = email_alerts_status(paths)
    if not (status["available"] and status["on"]):
        return NullNotifier()
    return EmailNotifier(*_email_sender(paths), status["to"], os.environ.get("FLIGHTLENS_PUBLIC_URL") or "")


def notifier_for(paths: Paths):
    """Where problems go: the owner's Discord. A friend has only their own email, if they turned that on."""
    from flightlens.alerts import DiscordNotifier
    if paths.person:
        return email_notifier(paths)
    url = discord_url(paths)
    return DiscordNotifier(url) if url else NullNotifier()


def alerts_for(paths: Paths):
    """Where a trip's alerts go. The owner's flight prices go to their email once it is on, and Discord keeps the problems."""
    from flightlens.alerts import ByKind
    problems = notifier_for(paths)
    if paths.person or isinstance(mail := email_notifier(paths), NullNotifier):
        return problems
    return ByKind(mail, mail if isinstance(problems, NullNotifier) else problems)


def tell_email_failed(paths: Paths, why: str, now: datetime) -> None:
    """The owner hears on Discord, once a day, that their own flight emails aren't arriving."""
    from flightlens.alerts import Alert
    store, key = open_store(paths), f"email:{now.date().isoformat()}"
    alert = Alert(kind="failure", title="⚠️ A flight alert email wasn't sent",
                  lines=[f"{why}. It is tried again at the trip's next search."])
    if store.alert_state(key) is None and notifier_for(paths).send(alert):
        store.record_alert(key, "email_failure", None, None, alert.title, now)


def airline_name(code: str) -> str:
    from fli.models import Airline
    known = Airline.__members__.get(code) or Airline.__members__.get(f"_{code}")
    return known.value if known else code


def day_text(d: date) -> str:
    return f"{d:%a, %b} {d.day}"


def flight_card(it: Itinerary, **ticket):
    """One flight for an alert's email. Times are local to each airport."""
    from flightlens.airports import place
    from flightlens.alerts import Flight
    a, b = (place(x)["city"] or x for x in (it.origin, it.destination))
    later = (it.arrive.date() - it.depart.date()).days
    lands = f"{it.arrive:%-I:%M %p}" + (f" {'the next day' if later == 1 else day_text(it.arrive)}" if later else "")
    names = " + ".join(f"{airline_name(s.carrier)} {s.flight_number}" for s in it.segments)
    via = ", ".join(s.destination for s in it.segments[:-1])
    stops = f"{it.stops} stop{'s' if it.stops > 1 else ''} ({via})" if via else "nonstop"
    return Flight(label=f"{a} to {b}", when=f"{day_text(it.depart)}, {it.depart:%-I:%M %p} to {lands}", about=f"{names}, {stops}", **ticket)


def _tour_card(f):
    """A flight of a trip with several stops. The two flights of a round trip share a ticket, shown on the first of them."""
    from flightlens.links import booking_links
    if f.side:
        return flight_card(f.it, fares="Same round-trip ticket as the first flight")
    both = "Round-trip ticket, both flights" if len(f.offer.itineraries) > 1 else ""
    return flight_card(f.it, price=f.price, fares=". ".join(x for x in (f.check["fares"], both) if x), url=booking_links(f.offer)[0]["url"])


def _choice(v: Verification):
    from flightlens.alerts import Choice
    from flightlens.links import booking_links
    its, links = v.offer.itineraries, booking_links(v.offer)
    leave, back = its[0].depart.date(), its[-1].depart.date()
    split = len(links) == len(its) and len(its) > 1
    return Choice(price=v.price, dates=day_text(leave) + (f" to {day_text(back)}" if len(its) > 1 else ""),
                  nights=(back - leave).days if len(its) > 1 else None, fares=v.fares,
                  flights=[flight_card(it, url=links[i]["url"] if split else None) for i, it in enumerate(its)],
                  notes=["Two separate tickets"] if split else [], url=None if split else links[0]["url"])


HISTORY_DAYS = 30


def price_history(store: Store, trip: TripConfig, total: dict | None, now: datetime) -> dict:
    """Earlier prices for an alert's email: one a day, the last found that day. Only one kind of price at a time: search
    prices and airline prices don't compare."""
    from flightlens.alerts import Past
    from flightlens.summary import run_prices
    if total:
        mine = total["needs"].startswith(WATCHED)
        kind = "What the airlines asked for this plan, by day" if mine else "Lowest total the airlines confirmed, by day"
        rows = [(r["at"], r["price"]) for r in store.tour_totals(trip.name) if r["needs"] == total["needs"]]
        rows.append((now.isoformat(), total["price"]))
    else:
        runs = run_prices(store.db, trip.name, trip.monitor.recheck_after_days, store.runs_for(trip), trip.one_way)
        kind, rows = "Lowest price the airlines confirmed, by day", [(r["at"], r["confirmed"]) for r in runs]
        if len({at[:10] for at, price in rows if price is not None}) < 2:
            kind = "Lowest price in each day's search, before the airline confirms it"
            rows = [(r["at"], r["price"]) for r in runs]
    days = {at[:10]: price for at, price in rows if price is not None}
    return {"history_of": kind, "history": [Past(on=date.fromisoformat(day), price=price)
                                            for day, price in sorted(days.items())[-HISTORY_DAYS:]]}


def alert_about(store: Store, trip: TripConfig, total: dict | None, now: datetime) -> dict:
    from flightlens.airports import place

    def city(x: str) -> str:
        return (at := place(x))["city"] or at["code"]
    route = f"{city(trip.origin)} to {city(trip.destination)}"
    if total:
        stops = list(dict.fromkeys(city(trip.tour.places[i].place) for i in total["order"]))
        route = " and ".join(x for x in (", ".join(stops[:-1]), stops[-1]) if x)
    return {"route": route, **price_history(store, trip, total, now)}


def run_alerts(store: Store, trip: TripConfig, vs: list[Verification], beat: float | None, previous: dict[str, float],
               failures: list[str], notifier, now: datetime, total: dict | None = None, watched: dict | None = None) -> list:
    """`total`: what a trip with several stops costs in all (confirmed_total), instead of `vs`. `watched`: the same for the plan
    it watches (watched_total), which is only ever a drop unless it is the cheapest too."""
    from flightlens.alerts import AlertEngine
    from flightlens.links import booking_links
    from flightlens.watch import flights_text, matches_watch
    confirmed = [v for v in vs if v.status == VerifyStatus.VERIFIED]
    checks = [{"key": flights_text(v.offer), "price": v.price, "fares": v.fares,
               "depart": v.offer.itineraries[0].depart.date().isoformat(), "ret": v.offer.itineraries[-1].depart.date().isoformat(),
               "watched": any(matches_watch(v.offer, w) for w in trip.watch), "links": booking_links(v.offer),
               "drop_only": v.breaks}
              for v in confirmed]
    if total and watched and total["plan_key"] == watched["watch"]:
        total, watched = watched | total, None
    if trip.tour:
        checks = [c for c in (total, watched and watched | {"drop_only": True}) if c]
    about = None
    if checks:
        try:
            if not trip.tour:
                for c, v in zip(checks, confirmed, strict=True):
                    c["choice"] = _choice(v)
            about = alert_about(store, trip, total or watched, now)
            if watched:
                checks[-1]["about"] = alert_about(store, trip, watched, now)
        except Exception as e:  # noqa: BLE001 — the price matters more than its layout
            log.warning("an alert goes out without its price history: %s", type(e).__name__)
    engine = AlertEngine(store, notifier, public_url=os.environ.get("FLIGHTLENS_PUBLIC_URL"), min_drop=trip.monitor.alert_min_drop)
    return engine.process(trip.name, checks=checks, beat=beat, target=trip.target_price, failures=failures,
                          now=now, previous=previous, about=about)


def _first_per_watch(trip: TripConfig, evals: list[Evaluation]) -> list[Evaluation]:
    """For each watched option, the cheapest matching offer in this search (if the flights showed up). One that flies home
    before landing may have been watched when it was still offered: it is never checked."""
    from flightlens.watch import matches_watch
    out = []
    for w in trip.watch:
        hit = min((e for e in evals if e.offer.flyable and matches_watch(e.offer, w)), key=lambda e: e.offer.price, default=None)
        if hit:
            out.append(hit)
    return out


# ---- jobs -------------------------------------------------------------------------------------

_TRIP_LOCKS: dict[tuple[Path, str], threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(paths: Paths, trip: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _TRIP_LOCKS.setdefault((paths.db, trip), threading.Lock())


def default_provider():
    from flightlens.home import HomeFirst
    from flightlens.providers.fli_provider import FliProvider
    return HomeFirst(FliProvider())  # the deployed server only ever searches on the home computer (home.py)


def without_trip(trip: TripConfig, text: str) -> str:
    """An error without the trip's name, airports, dates or prices, for the owner to see about a friend's run."""
    private = "|".join(re.escape(x) for x in sorted({trip.name, *trip.airports}, key=len, reverse=True))
    text = re.sub(rf"(?<![A-Za-z0-9])(?:{private})(?![A-Za-z0-9])", "…", text)
    return re.sub(r"\d{4}-\d{2}-\d{2}|\$[\d,.]+", "…", text)[:300]


def crash_site(e: Exception) -> str:
    """What crashed and where. Not the message, which could quote someone's flights."""
    ours = [f for f in traceback.extract_tb(e.__traceback__) if Path(__file__).parent in Path(f.filename).parents]
    return f"FlightLens crashed: {type(e).__name__}" + (f" at {Path(ours[-1].filename).name}:{ours[-1].lineno}" if ours else "")


def person_status(paths: Paths) -> dict:
    """How a friend's searches are doing: the worst of each trip's latest run, and nothing about the trips."""
    try:
        store = open_store(paths)
        budget, has_key = current_budget(store, paths), not needs_key(paths)
        rows = store.db.execute("SELECT started_at, status, problem FROM job_runs WHERE id IN (SELECT MAX(id) FROM job_runs WHERE "
                                "status IN ('ok', 'partial', 'failed') AND trip IN (SELECT name FROM trips) GROUP BY trip)").fetchall()
    except Exception as e:  # noqa: BLE001 — one friend's bad data must not hide the others
        return {"last_run": None, "status": "failed", "errors": [f"their data couldn't be read ({type(e).__name__})"],
                "paid_used": None, "paid_cap": None, "has_key": False}
    # Dates left out to stay within their own limit aren't a failure, so such a run has no problem recorded.
    found = {"ok" if r["status"] == "partial" and not r["problem"] else r["status"] for r in rows}
    return {"last_run": max((r["started_at"] for r in rows), default=None),
            "status": next((x for x in ("failed", "partial", "ok") if x in found), None),
            "errors": sorted({r["problem"] for r in rows if r["problem"]}), "paid_used": budget.used, "paid_cap": budget.cap,
            "has_key": has_key}


EMAIL_PROBLEM = "alert email not sent: "
_TELLING = threading.Lock()  # two runs that fail together send one message


def tell_owner(paths: Paths, job_id: int, now: datetime) -> None:
    """A friend's failed run goes to the owner's Discord, once a day per friend. The run is already saved, so a problem
    here is only logged."""
    from flightlens.alerts import Alert
    try:
        problem = open_store(paths).job_run(job_id)["problem"]
        email = next((p["email"] for p in accounts.people(paths) if p["id"] == paths.person), None)
        owner = replace(paths, person="")
        with _TELLING:
            store, key = open_store(owner), f"friend:{paths.person}:{now.date().isoformat()}"
            if not problem or not email or store.alert_state(key) is not None:
                return
            url = os.environ.get("FLIGHTLENS_PUBLIC_URL")
            what = "an alert email wasn't sent" if problem.startswith(EMAIL_PROBLEM) else "a search failed"
            alert = Alert(kind="failure", title=f"⚠️ {email}: {what}", lines=problem.splitlines()[:5],
                          url=f"{url.rstrip('/')}/admin" if url else None)
            if notifier_for(owner).send(alert):
                store.record_alert(key, "friend_failure", None, None, alert.title, now)
    except Exception as e:  # noqa: BLE001
        log.warning("could not tell the owner about a friend's failed run: %s", type(e).__name__)


def run_job(paths: Paths, kind: str, trip_name: str, trigger: str, *, now: Callable[[], datetime] = datetime.now, **options) -> int:
    """Run a job (see `_run_job`). If it was a friend's and it failed, the owner is told."""
    job_id = _run_job(paths, kind, trip_name, trigger, now=now, **options)
    if paths.person:
        tell_owner(paths, job_id, now())
    return job_id


def _run_job(paths: Paths, kind: str, trip_name: str, trigger: str, *, job_id: int | None = None,
            verify_top: int | None = None, max_calls: int | None = None, provider=None,
            client: SerpApiClient | None = None, now: Callable[[], datetime] = datetime.now, notifier=None,
            plan: PickedPlan | PickedFlights | None = None) -> int:
    """kind: 'search' (free for the owner), 'verify' (SerpApi on the last search) or 'track' (search, then verify).
    A friend's searches all go to SerpApi with their own key, so they are planned to fit the run's limit.
    Only 'track' may use the paid SerpApi backup for failed searches; it shares the run's limit with the seller check.

    `plan`: with 'verify', the plan of a trip with several stops to confirm, instead of the cheapest, or the flights of another trip.
    trigger: 'schedule' spends at most the per-run allowance; 'manual' may also use the reserve.
    Returns the job_runs id. Never raises: failures are recorded on the job.
    """
    store = open_store(paths)
    job_id = job_id or store.start_job(kind, trip_name, trigger)
    if not accounts.is_active(paths):  # removed after this run was scheduled or queued
        store.finish_job(job_id, "skipped", "this person no longer has access")
        return job_id
    own_key = bool(paths.person) and provider is None  # never the owner's free search
    if own_key and client is None and needs_key(paths):
        why = "nothing was searched: no working SerpApi key is saved"
        store.finish_job(job_id, "failed", why, problem=why)
        return job_id
    lock = _lock_for(paths, trip_name)
    if not lock.acquire(blocking=False):
        store.finish_job(job_id, "skipped", "another job for this trip is running")
        return job_id
    calls, run_id = 0, None
    problems: list[str] = []
    try:
        trip = all_trips(store, paths).get(trip_name)
        if trip is None:
            store.finish_job(job_id, "failed", f"unknown trip {trip_name!r}")
            return job_id
        parts, status = [], "ok"
        evals: list[Evaluation] = []
        failures: list[str] = []
        vs: list[Verification] = []
        cheapest: list[list[Evaluation]] = []  # several stops: the flights of the cheapest plan
        date_old_alerts(store, trip.name)
        beat, previous = alert_baseline(store, trip, now())
        top = trip.monitor.verify_top if verify_top is None else verify_top

        def allowance() -> int:
            b = current_budget(store, paths, now())
            return min(max_calls or trip.monitor.max_calls_per_run,
                       b.per_run_allowance if trigger == "schedule" else b.manual_available)

        paid = kind in ("verify", "track") and top > 0 and (client or serpapi_key(paths))
        if own_key:
            try:
                reconcile_provider_usage(store, paths)
            except KeyRejected:
                why = "nothing was searched: SerpApi no longer accepts the saved key"
                store.finish_job(job_id, "failed", why, problem=why)
                return job_id
            except SerpApiError:
                pass  # the last count and our own calls since stand
        elif paid and client is None:
            refresh_usage(store, paths)
        # Estimates to choose dates by, and round trips the free search can't price in full.
        spends = kind in ("search", "track") and not own_key and flexible.needs_paid(trip, now().date()) \
            and bool(client or serpapi_key(paths))
        if spends and not paid and client is None:
            refresh_usage(store, paths)
        limit = allowance() if paid or own_key or spends else 0
        if (paid or own_key or spends) and client is None:
            client = serp_client(store, paths, limit, f"{trigger}:{trip.name}")
        if kind in ("search", "track"):
            cal, backup, paying, full = work_calendar(store), None, None, None
            flex = None if trip.tour else trip.dates.flex
            if flex and flex.estimate and not flexible.upcoming(trip, now().date()) and possible(trip.dates, now().date(), cal):
                need = estimates_needed(store, trip, cal, now().date())
                if need > (limit if client else 0):
                    why = f"not enough paid searches: choosing the best dates takes {need}, and this run may use {limit if client else 0}"
                    if trigger == "schedule" and trip.monitor.alerts:  # nobody is watching, and nothing was searched
                        run_alerts(store, trip, [], None, {}, [why], notifier or alerts_for(paths), now())
                    store.finish_job(job_id, "skipped", why)
                    return job_id
                try:
                    trip = choose_dates(store, paths, trip, client, now())
                except EstimatesFailed as e:
                    why = f"price estimates to choose dates by couldn't be checked: {e}"
                    if trip.monitor.alerts:
                        run_alerts(store, trip, [], None, {}, [why], notifier or alerts_for(paths), now())
                    store.finish_job(job_id, "failed", why, client.calls, None, without_trip(trip, why))
                    return job_id
                beat, previous = alert_baseline(store, trip, now())
                parts.append("chose the best dates by price estimate")
            estimated = client.calls if client else 0
            if own_key:
                share = search_share(limit - estimated, kind, top)
                w = watched_plan(store, trip, paths, now().date())
                paying = plan_paid(trip, share, cal=cal, first=w.hops if w and not w.left else frozenset())
                if paying.dates and not paying.covered:
                    store.finish_job(job_id, "skipped", f"not enough paid searches: this run may use {share}", client.calls)
                    return job_id
                source = SerpApiProvider(client, share)
            else:
                source = provider or default_provider()
                if spends and limit > 0:
                    full = SerpApiProvider(client, limit)
                if paid and limit > 0:
                    backup = SerpApiProvider(client, min(BACKUP_MAX_SEARCHES, limit))
            res = run_trip_search(trip, source, rules(paths), cal=cal, retry_after=None if own_key else RETRY_AFTER_S,
                                  backup=backup, plan=paying, full=full)
            calls = client.calls if client else 0
            run_id = store.save_run(res)
            evals = [e for p in res.pairs for e in p.passing + p.rejected]
            parts.append(_search_summary(res))
            if home := getattr(source, "from_home", 0):
                parts.append(f"{home} search(es) ran on the home computer")
            if paying and paying.covered < paying.dates:
                what = "plans" if trip.tour else "date choices"
                parts.append(f"searched {paying.covered} of {paying.dates} {what} to stay within the limit of {share} paid searches")
            elif paying and not paying.round_trips and (res.pairs or trip.tour):
                parts.append(f"round-trip fares left out to stay within the limit of {share} paid searches")
            if backup and (filled := sum(o.provider == SerpApiProvider.name for o in res.outcomes
                                         if not (o.kind == "round_trip" and _long_query(o.query)))):
                parts.append(f"free search failed, so SerpApi backup filled in {filled} search(es)"
                             + ("" if spends else f" for {calls} paid call(s)"))
            if partly := sum(o.error == PARTLY for o in res.outcomes):
                parts.append(f"{partly} round trip(s) over 31 nights only partly priced")
            problems += [o.error for o in res.outcomes if o.status == "source_error" and o.error and o.error != NOT_SEARCHED]
            failures += [e for p in res.pairs for e in p.errors]
            if trip.tour and (unknown := [o for o in res.outcomes if o.status == "source_error"]):
                failures += [f"{o.query['origin']} to {o.query['dest']} {o.query['date']}: {o.error}" for o in unknown]
                status = "partial"
            failures += [f"outbound {d}: {o.error}" for d, o in res.outbound_only if o.status == "source_error"]
            failures += [f"inbound {d}: {o.error}" for d, o in res.inbound_only if o.status == "source_error"]
            if any(o.status == "source_error" for _, o in res.outbound_only + res.inbound_only):
                status = "partial"
            if any(p.status in (PairStatus.SOURCE_ERROR, PairStatus.PARTIAL) for p in res.pairs):
                status = "partial"
        if kind == "verify" and trip.tour:
            run_id = max(store.runs_for(trip), default=None)
            if run_id is None:
                store.finish_job(job_id, "failed", "no saved search to verify; run a search first")
                return job_id
        elif kind == "verify":
            got = evaluations_for_run(store, trip, paths)
            if not got:
                store.finish_job(job_id, "failed", "no saved search to verify; run a search first")
                return job_id
            run_id, evals = got
        if kind in ("verify", "track"):
            b = current_budget(store, paths, now())
            allowed = min(limit - calls, allowance())  # the backup's calls came out of the same limit
            if top <= 0:
                pass
            elif not paid:
                parts.append("seller check skipped: SERPAPI_API_KEY not set")
                status = "partial"
            elif allowed < MIN_VERIFY_CALLS:
                parts.append(f"seller check skipped: budget allows {allowed} call(s) "
                             f"({b.used}/{b.cap} used this month, {b.reserve} reserved"
                             + (f"; the {'search' if spends else 'backup'} used {calls} of this run's {limit})" if calls else ")"))
            else:
                gate = make_gate(store, trip, now()) if trigger == "schedule" else None
                oneway_gate = make_gate(store, trip, now(), oneway=True) if trigger == "schedule" else None
                watched: list[Evaluation] = []
                flown = picked_flights(store, trip, paths, plan, now().date()) if isinstance(plan, PickedFlights) else None
                if plan and not flown and (isinstance(plan, PickedFlights) or not trip.tour):
                    store.finish_job(job_id, "failed", PLAN_GONE)
                    return job_id
                if trip.tour:  # the total is confirmed only once every flight in it is
                    want = picked_plan(store, trip, paths, plan, now().date()) if plan else None
                    if plan and not want:
                        store.finish_job(job_id, "failed", PLAN_GONE)
                        return job_id
                    cheapest = tour_evaluations(store, trip, paths)
                    groups = tour_evaluations(store, trip, paths, want) if want else list(cheapest)
                    if kind == "track":
                        watched = watched_evaluations(store, trip, paths, now().date())
                    if not gate:  # nothing is skipped, so those with a current price come last, or a small limit never gets past them
                        from flightlens.flights import oneway_checks
                        since = (now() - CHECK_WINDOW).isoformat(timespec="seconds")
                        current = {k for k, c in oneway_checks(store, trip.name, since).items() if c["price"] is not None}
                        watched = [*(e for e in watched if e.offer.key not in current), *(e for [e] in groups),
                                   *(e for e in watched if e.offer.key in current)]
                    top = max(len(groups), 1)
                else:
                    groups = one_way_evaluations(store, trip, paths, run_id)
                    if not flown:
                        evals = [*evals, *watched_pairs(store, trip, paths, [e.offer for e in evals], now().date())]
                vs, c, skipped = verify_candidates(store, paths, trip, evals, run_id, top, allowed, f"{trigger}:{trip.name}",
                                                   client, gate=gate, oneway_groups=groups, oneway_gate=oneway_gate,
                                                   watched=watched, picked=flown)
                calls = c.calls
                parts.append(_verify_summary(vs, c) if vs or skipped else "nothing to confirm with the airline" if not flown
                             else f"seller check skipped: these flights take {calls_needed(flown.offer)} paid calls, "
                             f"and this run may use {allowed}")
                if skipped:
                    parts.append(f"{len(skipped)} option(s) unchanged, last seller check reused")
                problems += [f"seller check: {v.error}" for v in vs if v.status == VerifyStatus.SOURCE_ERROR and v.error]
                failures += [f"seller check: {v.error}" for v in vs if v.status == VerifyStatus.SOURCE_ERROR and v.error]
                try:
                    reconcile_provider_usage(store, paths)
                except Exception:  # noqa: BLE001 — reconciliation is best-effort
                    pass
                if any(v.status == VerifyStatus.SOURCE_ERROR for v in vs):
                    status = "partial"
        if trigger == "schedule" and client and not trip.tour and trip.dates.flex and trip.dates.flex.estimate \
                and not _fresh_estimates(store, trip, now()):  # last, so it never takes from the search or the airline checks
            cal = work_calendar(store)
            if client.calls + len(flexible.calendar_asks(trip.dates, now().date(), cal)) <= limit:
                try:
                    save_estimates(store, trip, get_estimates(trip, client, cal, now().date()))
                except EstimatesFailed as e:
                    parts.append(f"price estimates for other dates couldn't be updated: {e}")
                calls = client.calls
        total = confirmed_total(store, trip, paths, now()) if trip.tour and kind in ("verify", "track") else None
        watching = watched_total(store, trip, paths, now()) if trip.tour and kind in ("verify", "track") else None
        if trip.tour:
            unasked = bool(total) and not_asked(store, trip, cheapest, now())
            beat = tour_beat(store, trip, total, now()) if total and not unasked else None
        n = None
        if trip.monitor.alerts:
            n = notifier or alerts_for(paths)
            deals = [] if trip.tour else [v for v in vs if len(v.offer.itineraries) == (1 if trip.one_way else 2)]
            sent = run_alerts(store, trip, deals, beat, previous, failures, n, now(), total, watching)
            if sent:
                parts.append("alert sent: " + "; ".join(a.title for a in sent))
            if why := getattr(n, "failed", None):
                problems.append(EMAIL_PROBLEM + why)
                if not paths.person:
                    tell_email_failed(paths, why, now())
        if watching:
            store.save_tour_total(trip.name, now(), watching)
        if total and not unasked:
            remember_total(store, trip, paths, total, beat, failures, now(), trip.monitor.alerts and not isinstance(n, NullNotifier))
        store.finish_job(job_id, status, "; ".join(parts) or "nothing to do", calls, run_id,
                         "\n".join(dict.fromkeys(without_trip(trip, p) for p in problems)) or None)
    except Exception as e:  # recorded on the job; the scheduler keeps going
        store.finish_job(job_id, "failed", f"{type(e).__name__}: {e}", calls, run_id, crash_site(e))
    finally:
        lock.release()
    return job_id


PLAN_GONE = "these flights are not in the latest search any more"


def _long_query(q: dict) -> bool:
    out, back = q.get("out") or q.get("date"), q.get("ret")
    return bool(out and back) and flexible.is_long((date.fromisoformat(out), date.fromisoformat(back)))


def _search_summary(res: TripSearchResult) -> str:
    if res.trip.tour:
        bad = sum(o.status == "source_error" for o in res.outcomes)
        return f"{len(res.outcomes)} flight searches" + (f"; prices for {bad} of them couldn't be checked" if bad else "")
    best = min((p for p in res.pairs if p.best), key=lambda p: p.best.rank_cost, default=None)
    errors = sum(1 for p in res.pairs if p.status == PairStatus.SOURCE_ERROR)
    s = f"{len(res.pairs)} date pairs searched"
    if res.outbound_only or res.inbound_only:
        s += f", {len(res.outbound_only)} outbound and {len(res.inbound_only)} inbound one-way dates"
    if best:
        b = best.best
        pto = f", {b.value.pto_days} PTO day(s)" if b.value else ""
        s += f"; best value ${b.offer.price:,.0f} ({best.dates[0]:%b %d}–{best.dates[1]:%b %d}{pto}, seller unverified)"
    elif res.pairs and errors == len(res.pairs):
        return s + "; no dates got an answer, so prices couldn't be checked"
    elif res.pairs:
        s += "; no round-trip options meet the rules"
    return s + (f"; prices for {errors} of them couldn't be checked" if errors else "")


def _verify_summary(vs: list[Verification], c: SerpApiClient) -> str:
    ok = [v for v in vs if v.status == VerifyStatus.VERIFIED]
    s = f"{len(vs)} seller-checked, {len(ok)} airline-direct"
    round_trips = [v for v in ok if len(v.offer.itineraries) == 2]
    if round_trips:
        b = min(round_trips, key=lambda v: v.price)
        s += f"; best round trip ${b.price:,.0f} ({b.fares})"
    one_way_count = sum(len(v.offer.itineraries) == 1 for v in vs)
    if one_way_count:
        s += f"; {one_way_count} one-way checked separately"
    return s + f"; {c.calls} SerpApi call(s), {c.cache_hits} cached"
