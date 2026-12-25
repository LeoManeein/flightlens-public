"""Run a configured trip: one-way discovery + round-trip searches, combine, evaluate, rank."""
from __future__ import annotations

import time
from collections.abc import Callable
from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from flightlens.airports import same_city
from flightlens.carry_on import CarryOnRules
from flightlens.combine import combine_one_ways
from flightlens.config import TripConfig, TripPrefs
from flightlens.dates import expand_date_pairs
from flightlens.filters import Evaluation, evaluate_itinerary, evaluate_offer
from flightlens.models import CarryOn, CashOffer, SearchOutcome, SearchStatus, Ticketing
from flightlens.providers.base import CashProvider
from flightlens.scoring import value_of
from flightlens.workdays import WorkCalendar

# How long to wait before re-running failed searches. Google's throttling of a burst usually clears within a minute.
RETRY_AFTER_S = 60.0


NOT_SEARCHED = "not searched, to stay within this run's limit of paid searches"


class PairStatus(StrEnum):
    OK = "ok"                      # matches found, every search succeeded
    PARTIAL = "partial"            # matches found, but at least one search failed
    NO_MATCH = "no_match"          # flights found, none meet the hard constraints
    NO_RESULTS = "no_results"      # every search succeeded and returned nothing
    SOURCE_ERROR = "source_error"  # nothing usable AND a search failed — unknown, not "no flights"


class PairResult(BaseModel):
    dates: tuple[date, date]
    status: PairStatus
    passing: list[Evaluation] = Field(default_factory=list)
    rejected: list[Evaluation] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)

    @property
    def best(self) -> Evaluation | None:
        return self.passing[0] if self.passing else None

    def best_by(self, ticketing: Ticketing) -> Evaluation | None:
        return next((e for e in self.passing if e.offer.ticketing == ticketing), None)


class TripSearchResult(BaseModel):
    trip: TripConfig
    started_at: datetime
    finished_at: datetime
    outcomes: list[SearchOutcome]
    pairs: list[PairResult]
    outbound_only: list[tuple[date, SearchOutcome]] = Field(default_factory=list)
    inbound_only: list[tuple[date, SearchOutcome]] = Field(default_factory=list)


class PaidPlan(BaseModel):
    """What a run pays for when every search costs money: one a day each way, two for a round trip."""
    keys: set[tuple] = Field(default_factory=set)  # the searches to run, as in `_dates_to_search`
    uses: int = 0        # paid searches if each is answered the first time; an empty answer is asked again
    needs: int = 0       # what searching everything would take
    dates: int = 0       # date choices, one-way dates included
    covered: int = 0     # those with both directions searched
    round_trips: bool = False


def _dates_to_search(trip: TripConfig, today: date | None, cal: WorkCalendar) -> tuple[list[tuple[date, date]], list[date], list[date]]:
    """Round-trip date pairs, and the one-way dates out and back that are still ahead."""
    first = today or date.today()
    return (expand_date_pairs(trip.dates, today=today, cal=cal), sorted({d for d in trip.outbound_dates if d >= first}),
            sorted({d for d in trip.inbound_dates if d >= first}))


def plan_paid(trip: TripConfig, limit: int, *, today: date | None = None, cal: WorkCalendar | None = None) -> PaidPlan:
    """The searches that fit `limit`: whole date choices first, earliest first, so nothing is spent on half of one. Round
    trips are added only if they fit for every date, since prices with and without them don't compare."""
    pairs, outs, rets = _dates_to_search(trip, today, cal or WorkCalendar())
    choices = [{("out", p[0]), ("ret", p[1])} for p in pairs] + [{("out", d)} for d in outs] + [{("ret", d)} for d in rets]
    keys: set[tuple] = set()
    for c in choices:
        if len(keys | c) <= limit:
            keys |= c
    everything, covered = set().union(*choices), sum(c <= keys for c in choices)
    needs = len(everything) + 2 * len(pairs)
    whole = bool(pairs) and needs <= limit
    return PaidPlan(keys=keys | {("rt", p) for p in pairs} if whole else keys, uses=needs if whole else len(keys), needs=needs,
                    dates=len(choices), covered=covered, round_trips=whole)


def _rank_key(e: Evaluation):
    """Best value first (price traded off against PTO and time there), then cheaper, then shorter."""
    return (e.rank_cost, e.offer.price, sum(i.duration_min for i in e.offer.itineraries))


def _dedupe(evals: list[Evaluation]) -> list[Evaluation]:
    best: dict[tuple, Evaluation] = {}
    for e in evals:
        k = (e.offer.key, e.offer.ticketing)
        if k not in best or e.offer.price < best[k].offer.price:  # same flights + ticketing: keep the cheaper quote
            best[k] = e
    return sorted(best.values(), key=_rank_key)


def _can_pass(offer: CashOffer, prefs: TripPrefs, rules: CarryOnRules) -> bool:
    return not set(offer.carriers) & set(prefs.exclude_carriers) and not (
        prefs.carry_on_required and rules.for_offer(offer) == CarryOn.EXCLUDED)


def _pairings(trip: TripConfig) -> list[dict[str, bool]]:
    """Which airports may go together, with each rule on and off, where the trip's airports make a difference. All are
    saved and the trip's rules reject what they don't allow, so changing a rule needs no new search."""
    homes = (False, True) if len(trip.origins) > 1 else (False,)
    towns = (False, True) if any(not same_city(trip.destinations[0], d) for d in trip.destinations) else (False,)
    return [{"same_home": h, "same_city": c} for h in homes for c in towns]


def _per_airport(outs: list[CashOffer], rets: list[CashOffer], trip: TripConfig, cost) -> list[CashOffer]:
    """The best few for each airport of a trip with several, so a cheap one doesn't use up every place in the list."""
    if len(trip.origins) < 2 and len(trip.destinations) < 2:
        return []
    mine = [[o for o in outs if o.itineraries[0].origin == home] for home in trip.origins]
    mine += [[o for o in outs if o.itineraries[0].destination == away] for away in trip.destinations]
    return [c for some in mine for rule in _pairings(trip) for c in combine_one_ways(some, rets, limit=5, cost=cost, **rule)]


def _fill_from_backup(backup: CashProvider, jobs, done: dict[tuple, SearchOutcome], pairs, tick) -> None:
    """Re-run what is still failing on the backup, both one-ways of a trip together so a small limit completes whole
    trips, then one-way-only dates, then round trips (which cost more). Failures name both sources."""
    order = {k: i for i, k in enumerate(k for p in pairs for k in (("out", p[0]), ("ret", p[1])))}
    failed = [j for j in jobs if done[j[0]].status == SearchStatus.SOURCE_ERROR]
    for key, label, call in sorted(failed, key=lambda j: (j[0][0] == "rt", order.get(j[0], len(order)))):
        tick(f"backup {label}")
        got = call(backup)
        if got.status == SearchStatus.SOURCE_ERROR:
            got = done[key].model_copy(update={"error": f"{done[key].error} SerpApi backup: {got.error}"})
        done[key] = got


def run_trip_search(trip: TripConfig, provider: CashProvider, rules: CarryOnRules, *,
                    include_round_trip: bool = True, top_n: int = 5, today: date | None = None,
                    progress=None, cal: WorkCalendar | None = None, retry_after: float | None = None,
                    sleep: Callable[[float], None] = time.sleep, backup: CashProvider | None = None,
                    plan: PaidPlan | None = None) -> TripSearchResult:
    """Search every date pair. With `retry_after`, searches that failed are re-run once after that many seconds.
    Any that still fail go to `backup` (paid, so it has its own limit). With a `plan`, only its searches run, and the
    other dates are unknown."""
    started = datetime.now()
    cal = cal or WorkCalendar()
    pairs, extra_dates, inbound_dates = _dates_to_search(trip, today, cal)
    legs, prefs = [trip.outbound, trip.return_], trip.prefs
    home, away = trip.route  # each may be several airports, which one search covers
    tick = progress or (lambda msg: None)

    # Every search as (key, label, call), so a failed one can be re-run in the retry pass or by the backup.
    jobs: list[tuple[tuple, str, Callable[[CashProvider], SearchOutcome]]] = []
    for d in sorted({p[0] for p in pairs} | set(extra_dates)):
        jobs.append((("out", d), f"one-way {home}→{away} {d}",
                     lambda src, d=d: src.search_one_way(home, away, d, max_stops=prefs.max_stops)))
    for d in sorted({p[1] for p in pairs} | set(inbound_dates)):
        jobs.append((("ret", d), f"one-way {away}→{home} {d}",
                     lambda src, d=d: src.search_one_way(away, home, d, max_stops=prefs.max_stops)))
    if include_round_trip:
        for p in pairs:
            jobs.append((("rt", p), f"round trip {p[0]} – {p[1]}",
                         lambda src, p=p: src.search_round_trip(home, away, p[0], p[1],
                                                                max_stops=prefs.max_stops, out_leg=trip.outbound,
                                                                ret_leg=trip.return_, top_n=top_n)))
    done: dict[tuple, SearchOutcome] = {}
    if plan:
        for key, _, _ in jobs:
            if key[0] != "rt" and key not in plan.keys:
                origin, dest = (home, away) if key[0] == "out" else (away, home)
                query = {"origin": origin, "dest": dest, "date": key[1].isoformat()}  # Store.run_routes reads the route
                done[key] = SearchOutcome.failure(provider.name, "one_way", query, NOT_SEARCHED)
        jobs = [j for j in jobs if j[0] in plan.keys]
    for key, label, call in jobs:
        tick(label)
        done[key] = call(provider)
    # Google throttles bursts; a failure often clears after a pause. One retry pass, then it stays unknown.
    failed = [j for j in jobs if done[j[0]].status == SearchStatus.SOURCE_ERROR]
    if failed and retry_after:
        tick(f"{len(failed)} searches failed; retrying in {retry_after:.0f}s")
        sleep(retry_after)
        for key, label, call in failed:
            tick(f"retry {label}")
            done[key] = call(provider)
    if backup:
        _fill_from_backup(backup, jobs, done, pairs, tick)
    outs = {k[1]: o for k, o in done.items() if k[0] == "out"}
    rets = {k[1]: o for k, o in done.items() if k[0] == "ret"}
    rts = {k[1]: o for k, o in done.items() if k[0] == "rt"}

    results = []
    for p in pairs:
        relevant = [outs[p[0]], rets[p[1]]] + ([rts[p]] if p in rts else [])
        errors = [f"{o.kind} {o.query}: {o.error}" for o in relevant if o.status == SearchStatus.SOURCE_ERROR]
        o_ok, r_ok = outs[p[0]].offers, rets[p[1]].offers
        good_o = [o for o in o_ok if not evaluate_itinerary(o.itineraries[0], legs[0], prefs)]
        good_r = [r for r in r_ok if not evaluate_itinerary(r.itineraries[0], legs[1], prefs)]
        candidates = rts[p].offers if p in rts else []
        # Combined again without airlines that can't pass: many cheap ones would use up every place in the first list.
        fit_o, fit_r = ([o for o in legs_ if _can_pass(o, prefs, rules)] for legs_ in (good_o, good_r))
        def cost(its, price):
            return value_of(its, price, cal, prefs).effective_cost
        for a, b in ((good_o, good_r), (fit_o, fit_r)):
            candidates = candidates + [c for rule in _pairings(trip) for c in combine_one_ways(a, b, limit=15, cost=cost, **rule)]
            candidates += _per_airport(a, b, trip, cost)
        candidates += combine_one_ways(o_ok, r_ok, limit=10)
        if len(trip.origins) > 1:  # so an airport whose flights all break a rule shows them, not "no flights"
            for airport in trip.origins:
                candidates += combine_one_ways([o for o in o_ok if o.itineraries[0].origin == airport], r_ok, limit=3)
        evals = _dedupe([evaluate_offer(c, legs, prefs, rules, cal) for c in candidates])
        passing = [e for e in evals if e.passes]
        rejected = [e for e in evals if not e.passes]
        if passing:
            status = PairStatus.PARTIAL if errors else PairStatus.OK
        elif errors:
            status = PairStatus.SOURCE_ERROR
        else:
            status = PairStatus.NO_MATCH if candidates else PairStatus.NO_RESULTS
        results.append(PairResult(dates=p, status=status, passing=passing, rejected=rejected, errors=errors))

    outcomes = list(outs.values()) + list(rets.values()) + list(rts.values())
    return TripSearchResult(trip=trip, started_at=started, finished_at=datetime.now(), outcomes=outcomes, pairs=results,
                            outbound_only=[(d, outs[d]) for d in extra_dates],
                            inbound_only=[(d, rets[d]) for d in inbound_dates])
