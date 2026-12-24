"""Operations shared by the CLI, the scheduler and the web API.

A "job" (search, verify, or track = search then verify) is recorded in `job_runs` with its status,
a one-line summary and how many SerpApi calls it spent, so every run can be monitored.
"""
from __future__ import annotations

import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from dotenv import dotenv_values

from flightlens.budget import BudgetSettings, BudgetStatus, budget_status
from flightlens.carry_on import CarryOnRules
from flightlens.config import TripConfig
from flightlens.dates import expand_date_pairs
from flightlens.filters import Evaluation, evaluate_offer
from flightlens.providers.serpapi_provider import SerpApiProvider
from flightlens.search import RETRY_AFTER_S, PairStatus, TripSearchResult, run_trip_search
from flightlens.storage import Store
from flightlens.verify.serpapi import SerpApiClient
from flightlens.verify.verifier import Verification, VerifyStatus, select_candidates, select_categories, verify_offer
from flightlens.workdays import WorkCalendar

CACHE_TTL = timedelta(hours=3)
BACKUP_MAX_SEARCHES = 10  # paid SerpApi searches one run may spend filling in for a failed free search
MIN_VERIFY_CALLS = 2  # one one-way ticket


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def db(self) -> Path:
        return self.root / "data" / "flightlens.db"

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
    return store.trips(seed=paths.trips_yaml)


def rules(paths: Paths) -> CarryOnRules:
    return CarryOnRules.load(paths.carry_on_yaml)


def work_calendar(store: Store) -> WorkCalendar:
    return WorkCalendar.model_validate(store.get_setting("calendar", {}))


def budget_settings(store: Store) -> BudgetSettings:
    return BudgetSettings.model_validate(store.get_setting("budget", {}))


def current_budget(store: Store, paths: Paths, now: datetime | None = None) -> BudgetStatus:
    now = now or datetime.now()
    p = store.get_setting("provider_usage") or {}
    provider_used = p.get("used") if p.get("month") == now.strftime("%Y-%m") else None
    return budget_status(store, list(all_trips(store, paths).values()), budget_settings(store), now, provider_used)


def scheduled_limit(store: Store, paths: Paths, trip: TripConfig, at: datetime) -> int:
    """The most paid calls this trip's automatic run at `at` may use, by run_job's own rules. For display only."""
    if trip.monitor.verify_top <= 0 or not serpapi_key(paths):
        return 0
    return min(trip.monitor.max_calls_per_run, current_budget(store, paths, at).per_run_allowance)


def reconcile_provider_usage(store: Store, paths: Paths) -> dict | None:
    """Ask SerpApi for its own count (free) and remember it; the budget uses the larger of the two."""
    key = serpapi_key(paths)
    if not key:
        return None
    a = SerpApiClient(key).account()
    info = {k: a.get(k) for k in ("plan_name", "searches_per_month", "plan_searches_left", "this_month_usage")}
    store.put_setting("provider_usage", {"month": datetime.now().strftime("%Y-%m"), "used": a.get("this_month_usage"),
                                         "left": a.get("plan_searches_left"), "checked_at": datetime.now().isoformat(timespec="seconds")})
    return info


def serpapi_key(paths: Paths) -> str:
    return os.environ.get("SERPAPI_API_KEY") or (dotenv_values(paths.env).get("SERPAPI_API_KEY") if paths.env.exists() else "") or ""


def openai_key(paths: Paths) -> str:
    return os.environ.get("OPENAI_API_KEY") or (dotenv_values(paths.env).get("OPENAI_API_KEY") if paths.env.exists() else "") or ""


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

    from flightlens.models import CashOffer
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


def verify_candidates(store: Store, paths: Paths, trip: TripConfig, evals: list[Evaluation], run_id: int | None,
                      top: int, max_calls: int, purpose: str, client: SerpApiClient | None = None,
                      progress: Callable[[str], None] | None = None,
                      gate: Callable[[Evaluation], tuple[bool, str]] | None = None,
                      oneway_groups: list[list[Evaluation]] | None = None,
                      oneway_gate: Callable[[Evaluation], tuple[bool, str]] | None = None,
                      ) -> tuple[list[Verification], SerpApiClient, list[tuple[Evaluation, str]]]:
    """Seller-check watched options first, then the best-value ones. With `gate` (scheduled runs), options whose
    last check is still valid are skipped and returned in the third element with the reason."""
    client = client or serp_client(store, paths, max_calls, purpose)
    cache: dict = {}
    out: list[Verification] = []
    skipped: list[tuple[Evaluation, str]] = []
    oneway_keys = {(e.offer.key, e.offer.ticketing) for group in (oneway_groups or []) for e in group}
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
    priority = _first_per_watch(trip, evals)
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
        store.save_verification(trip.name, run_id, v, oneway=(e.offer.key, e.offer.ticketing) in oneway_keys)
        out.append(v)
    return out, client, skipped


def make_gate(store: Store, trip: TripConfig, now: datetime, *, oneway: bool = False) -> Callable[[Evaluation], tuple[bool, str]]:
    from flightlens.recheck import needs_check
    last = store.last_checks(trip.name, oneway=oneway)
    return lambda e: needs_check(e.offer.price, last.get((e.offer.key, e.offer.ticketing)), now, trip.monitor)


# ---- alerts -----------------------------------------------------------------------------------

def check_rows(store: Store, trip: str, route: tuple[str, str] | None = None) -> list[dict]:
    """Every seller check for a trip with its offer, oldest first (also used by the API). `route` leaves out checks from
    before the trip was pointed at another airport."""
    import json as _json

    from flightlens.models import CashOffer
    from flightlens.watch import flights_text
    out = []
    for r in store.db.execute("SELECT * FROM verifications WHERE trip = ? ORDER BY id", (trip,)):
        d = _json.loads(r["detail"])
        o = CashOffer.model_validate(d["offer"])
        if route and (o.itineraries[0].origin, o.itineraries[0].destination) != route:
            continue
        out.append({"row": r, "offer": o, "verified_price": r["verified_price"], "sellers": r["sellers"], "fares": r["fares"],
                    "checked_at": r["checked_at"], "priced_at": priced_at(r["checked_at"], d), "status": r["status"],
                    "flights": flights_text(o),
                    "depart": o.itineraries[0].depart.date().isoformat(), "ret": o.itineraries[-1].depart.date().isoformat()})
    return out


def priced_at(checked_at: str, detail: dict) -> str:
    """When the prices in a saved check were asked for, which is what the dashboard shows as their age."""
    return min([checked_at, *(t["priced_at"][:19] for t in detail["tickets"] if t.get("priced_at"))])


def alert_baseline(store: Store, trip: TripConfig, now: datetime) -> tuple[float | None, dict[str, float]]:
    """(price to beat, last airline-direct price per `option_key`) as they stood *before* a run."""
    from flightlens.watch import option_key, price_to_beat
    rows = check_rows(store, trip.name, (trip.origin, trip.destination))
    beat = price_to_beat(store.quotes(trip.name), rows, now)
    previous = {option_key(r["depart"], r["ret"], r["flights"]): r["verified_price"] for r in rows if r["verified_price"] is not None}
    return (beat["price"] if beat else None), previous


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
    local = dotenv_values(paths.env).get("DISCORD_WEBHOOK_URL") if paths.env.exists() else ""
    return os.environ.get("DISCORD_WEBHOOK_URL") or local or ""


def notifier_for(paths: Paths):
    from flightlens.alerts import DiscordNotifier, NullNotifier
    url = discord_url(paths)
    return DiscordNotifier(url) if url else NullNotifier()


def run_alerts(store: Store, trip: TripConfig, vs: list[Verification], beat: float | None, previous: dict[str, float],
               failures: list[str], notifier, now: datetime) -> list:
    from flightlens.alerts import AlertEngine
    from flightlens.links import booking_links
    from flightlens.watch import flights_text, matches_watch
    checks = [{"key": flights_text(v.offer), "price": v.price, "fares": v.fares,
               "depart": v.offer.itineraries[0].depart.date().isoformat(), "ret": v.offer.itineraries[-1].depart.date().isoformat(),
               "watched": any(matches_watch(v.offer, w) for w in trip.watch), "links": booking_links(v.offer)}
              for v in vs if v.status == VerifyStatus.VERIFIED]
    engine = AlertEngine(store, notifier, public_url=os.environ.get("FLIGHTLENS_PUBLIC_URL"), min_drop=trip.monitor.alert_min_drop)
    return engine.process(trip.name, checks=checks, beat=beat, target=trip.target_price, failures=failures,
                          now=now, previous=previous)


def _first_per_watch(trip: TripConfig, evals: list[Evaluation]) -> list[Evaluation]:
    """For each watched option, the cheapest matching offer in this search (if the flights showed up)."""
    from flightlens.watch import matches_watch
    out = []
    for w in trip.watch:
        hit = min((e for e in evals if matches_watch(e.offer, w)), key=lambda e: e.offer.price, default=None)
        if hit:
            out.append(hit)
    return out


# ---- jobs -------------------------------------------------------------------------------------

_TRIP_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(trip: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _TRIP_LOCKS.setdefault(trip, threading.Lock())


def default_provider():
    from flightlens.home import HomeFirst
    from flightlens.providers.fli_provider import FliProvider
    return HomeFirst(FliProvider())  # on the home computer while it is connected (home.py)


def run_job(paths: Paths, kind: str, trip_name: str, trigger: str, *, job_id: int | None = None,
            verify_top: int | None = None, max_calls: int | None = None, provider=None,
            client: SerpApiClient | None = None, now: Callable[[], datetime] = datetime.now, notifier=None) -> int:
    """kind: 'search' (free), 'verify' (SerpApi on the last search) or 'track' (search, then verify).
    Only 'track' may use the paid SerpApi backup for failed searches; it shares the run's limit with the seller check.

    trigger: 'schedule' spends at most the per-run allowance; 'manual' may also use the reserve.
    Returns the job_runs id. Never raises: failures are recorded on the job.
    """
    store = open_store(paths)
    job_id = job_id or store.start_job(kind, trip_name, trigger)
    lock = _lock_for(trip_name)
    if not lock.acquire(blocking=False):
        store.finish_job(job_id, "skipped", "another job for this trip is running")
        return job_id
    calls, run_id = 0, None
    try:
        trip = all_trips(store, paths).get(trip_name)
        if trip is None:
            store.finish_job(job_id, "failed", f"unknown trip {trip_name!r}")
            return job_id
        parts, status = [], "ok"
        evals: list[Evaluation] = []
        failures: list[str] = []
        vs: list[Verification] = []
        date_old_alerts(store, trip.name)
        beat, previous = alert_baseline(store, trip, now())
        top = trip.monitor.verify_top if verify_top is None else verify_top

        def allowance() -> int:
            b = current_budget(store, paths, now())
            return min(max_calls or trip.monitor.max_calls_per_run,
                       b.per_run_allowance if trigger == "schedule" else b.manual_available)

        paid = kind in ("verify", "track") and top > 0 and (client or serpapi_key(paths))
        limit = allowance() if paid else 0
        if paid and client is None:
            client = serp_client(store, paths, limit, f"{trigger}:{trip.name}")
        if kind in ("search", "track"):
            backup = SerpApiProvider(client, min(BACKUP_MAX_SEARCHES, limit), trip.prefs.exclude_carriers) if paid and limit > 0 else None
            source = provider or default_provider()
            res = run_trip_search(trip, source, rules(paths), cal=work_calendar(store),
                                  retry_after=RETRY_AFTER_S, backup=backup)
            calls = client.calls if client else 0
            run_id = store.save_run(res)
            evals = [e for p in res.pairs for e in p.passing + p.rejected]
            parts.append(_search_summary(res))
            if home := getattr(source, "from_home", 0):
                parts.append(f"{home} search(es) ran on the home computer")
            if filled := sum(o.provider == SerpApiProvider.name for o in res.outcomes):
                parts.append(f"free search failed, so SerpApi backup filled in {filled} search(es) for {calls} paid call(s)")
            failures += [e for p in res.pairs for e in p.errors]
            failures += [f"outbound {d}: {o.error}" for d, o in res.outbound_only if o.status == "source_error"]
            failures += [f"inbound {d}: {o.error}" for d, o in res.inbound_only if o.status == "source_error"]
            if any(o.status == "source_error" for _, o in res.outbound_only + res.inbound_only):
                status = "partial"
            if any(p.status in (PairStatus.SOURCE_ERROR, PairStatus.PARTIAL) for p in res.pairs):
                status = "partial"
        if kind == "verify":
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
                             + (f"; the backup used {calls} of this run's {limit})" if calls else ")"))
            else:
                gate = make_gate(store, trip, now()) if trigger == "schedule" else None
                oneway_gate = make_gate(store, trip, now(), oneway=True) if trigger == "schedule" else None
                groups = one_way_evaluations(store, trip, paths, run_id)
                vs, c, skipped = verify_candidates(store, paths, trip, evals, run_id, top, allowed, f"{trigger}:{trip.name}",
                                                   client, gate=gate, oneway_groups=groups, oneway_gate=oneway_gate)
                calls = c.calls
                parts.append(_verify_summary(vs, c) if vs or skipped else "nothing to confirm with the airline")
                if skipped:
                    parts.append(f"{len(skipped)} option(s) unchanged, last seller check reused")
                failures += [f"seller check: {v.error}" for v in vs if v.status == VerifyStatus.SOURCE_ERROR and v.error]
                try:
                    reconcile_provider_usage(store, paths)
                except Exception:  # noqa: BLE001 — reconciliation is best-effort
                    pass
                if any(v.status == VerifyStatus.SOURCE_ERROR for v in vs):
                    status = "partial"
        if trip.monitor.alerts:
            n = notifier or notifier_for(paths)
            sent = run_alerts(store, trip, [v for v in vs if len(v.offer.itineraries) == 2], beat, previous, failures, n, now())
            if sent:
                parts.append("alert sent: " + "; ".join(a.title for a in sent))
        store.finish_job(job_id, status, "; ".join(parts) or "nothing to do", calls, run_id)
    except Exception as e:  # recorded on the job; the scheduler keeps going
        store.finish_job(job_id, "failed", f"{type(e).__name__}: {e}", calls, run_id)
    finally:
        lock.release()
    return job_id


def _search_summary(res: TripSearchResult) -> str:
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
