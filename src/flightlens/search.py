"""Run a configured trip: one-way discovery + round-trip searches, combine, evaluate, rank."""
from __future__ import annotations

import time
from collections.abc import Callable
from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from flightlens.airports import same_city
from flightlens.asked import asked
from flightlens.carry_on import CarryOnRules
from flightlens.combine import combine_one_ways
from flightlens.config import TripConfig, TripPrefs
from flightlens.dates import expand_date_pairs
from flightlens.filters import Evaluation, airlines_allowed, evaluate_itinerary, evaluate_offer
from flightlens.flexible import is_long
from flightlens.models import CarryOn, CashOffer, SearchOutcome, SearchStatus, Ticketing
from flightlens.providers.base import CashProvider
from flightlens.ruled_out import variants
from flightlens.scoring import value_of
from flightlens.tour import Hop, paid_choices, searches
from flightlens.workdays import WorkCalendar

# How long to wait before re-running failed searches. Google's throttling of a burst usually clears within a minute.
RETRY_AFTER_S = 60.0


# Saved with a round trip over 31 nights that only the free search priced (docs/providers.md): it lists few of the departures.
PARTLY = "the free search lists only some round trips this long; checking them all takes 2 paid searches"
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
    one_way_price: float | None = None  # the lowest that fits the rules, for a trip that only goes there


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


def _whole(choices: list[set], limit: int) -> set:
    keys: set = set()
    for c in choices:
        if len(keys | c) <= limit:
            keys |= c
    return keys


def plan_paid(trip: TripConfig, limit: int, *, today: date | None = None, cal: WorkCalendar | None = None,
              first: set = frozenset()) -> PaidPlan:
    """The searches that fit `limit`: whole date choices (or plans, for a trip with several stops) first, earliest
    first, so nothing is spent on half of one. Round trips are added only if they fit for every date, since
    prices with and without them don't compare. `first`: the flights of a watched plan (tour.paid_choices)."""
    if trip.tour:
        choices, extra = paid_choices(trip, today or date.today(), first)
        keys, everything = _whole(choices, limit), set().union(extra, *choices)
        needs = sum(h.paid for h in everything)
        covered = sum(c <= keys for c in choices)
        if whole := covered == len(choices) and needs <= limit:
            keys = everything
        return PaidPlan(keys=keys, uses=sum(h.paid for h in keys), needs=needs, dates=len(choices), covered=covered,
                        round_trips=whole or not extra)
    pairs, outs, rets = _dates_to_search(trip, today, cal or WorkCalendar())
    choices = [{("out", p[0]), ("ret", p[1])} for p in pairs] + [{("out", d)} for d in outs] + [{("ret", d)} for d in rets]
    keys = _whole(choices, limit)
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
    return all(airlines_allowed(it, prefs) for it in offer.itineraries) and not (
        prefs.carry_on_required and rules.for_offer(offer) == CarryOn.EXCLUDED)


def _pairings(trip: TripConfig) -> list[dict]:
    """Which flights may go together, with each rule about two of them on and off, where the trip has a use for it. All are
    saved and the trip's rules reject what they don't allow, so changing a rule needs no new search."""
    homes = (False, True) if len(trip.origins) > 1 else (False,)
    towns = (False, True) if any(not same_city(trip.destinations[0], d) for d in trip.destinations) else (False,)
    hours = (None, trip.prefs.min_hours_at_destination) if trip.prefs.min_hours_at_destination else (None,)
    return [{"same_home": h, "same_city": c, "min_hours": m} for h in homes for c in towns for m in hours]


def _per_airport(outs: list[CashOffer], rets: list[CashOffer], trip: TripConfig, cost) -> list[CashOffer]:
    """The best few for each airport of a trip with several, so a cheap one doesn't use up every place in the list."""
    if len(trip.origins) < 2 and len(trip.destinations) < 2:
        return []
    homes, aways = (side if len(side) > 1 else [] for side in (trip.origins, trip.destinations))
    mine = [[o for o in outs if o.itineraries[0].origin == home] for home in homes]
    mine += [[o for o in outs if o.itineraries[0].destination == away] for away in aways]
    return [c for some in mine for rule in _pairings(trip) for c in combine_one_ways(some, rets, limit=5, cost=cost, **rule)]


def _cheapest(outs: list[CashOffer], rets: list[CashOffer], limit: int) -> list[CashOffer]:
    """The cheapest pairs, whatever the rules. If every flight home leaves before landing, one such pair: it is rejected with
    that reason, so the page doesn't say no flights were listed."""
    return combine_one_ways(outs, rets, limit=limit) or combine_one_ways(outs, rets, limit=1, flyable=False)


def _explaining(outs: list[CashOffer], rets: list[CashOffer], trip: TripConfig, rules: CarryOnRules) -> list[CashOffer]:
    """The cheapest few that meet all the rules, all but one, or one alone (`ruled_out.variants`). Also without the carry-on
    rule, which a pricier fare can still meet."""
    legs, any_fare = [trip.outbound, trip.return_], trip.prefs.model_copy(update={"carry_on_required": False})
    found = []
    for (going, coming), prefs in variants(legs, trip.prefs) + (variants(legs, any_fare) if trip.prefs.carry_on_required else []):
        o, r = ([x for x in side if not evaluate_itinerary(x.itineraries[0], leg, prefs) and _can_pass(x, prefs, rules)]
                for side, leg in ((outs, going), (rets, coming)))
        found += combine_one_ways(o, r, limit=3, same_home=prefs.same_home_airport, same_city=not prefs.other_city_home,
                                  min_hours=prefs.min_hours_at_destination)
    return found


def _fill_from_backup(backup: CashProvider, jobs, done: dict[tuple, SearchOutcome], pairs, tick) -> None:
    """Re-run what is still failing on the backup, both one-ways of a trip together so a small limit completes whole
    trips, then one-way-only dates, then round trips (which cost more). Failures name both sources."""
    order = {k: i for i, k in enumerate(k for p in pairs for k in (("out", p[0]), ("ret", p[1])))}
    failed = [j for j in jobs if done[j[0]].status == SearchStatus.SOURCE_ERROR]

    def turn(j) -> tuple[bool, int]:
        return j[0][0] == "rt" or bool(getattr(j[0], "back", None)), order.get(j[0], len(order))
    for key, label, call in sorted(failed, key=turn):
        tick(f"backup {label}")
        got = call(backup)
        if got.status == SearchStatus.SOURCE_ERROR:
            got = done[key].model_copy(update={"error": f"{done[key].error} SerpApi backup: {got.error}"})
        done[key] = got


def _in_full(call, full: CashProvider | None):
    """A round trip over 31 nights: from `full` (paid), or else from the free search, marked as PARTLY priced. A friend's search
    and the backup are paid already."""
    def ask(src: CashProvider) -> SearchOutcome:
        if src.name == "serpapi":
            return call(src)
        if full and (got := call(full)).status != SearchStatus.SOURCE_ERROR:
            return got
        free = call(src)
        return free if free.status == SearchStatus.SOURCE_ERROR else free.model_copy(update={"error": PARTLY})
    return ask


def _run_all(jobs, provider: CashProvider, backup: CashProvider | None, pairs, retry_after: float | None, sleep, tick) -> dict:
    """Every search as {key: outcome}. Google throttles bursts; a failure often clears after a pause. One retry pass, then the
    backup, then it stays unknown."""
    done: dict = {}
    for key, label, call in jobs:
        tick(label)
        done[key] = call(provider)
    failed = [j for j in jobs if done[j[0]].status == SearchStatus.SOURCE_ERROR]
    if failed and retry_after:
        tick(f"{len(failed)} searches failed; retrying in {retry_after:.0f}s")
        sleep(retry_after)
        for key, label, call in failed:
            tick(f"retry {label}")
            done[key] = call(provider)
    if backup:
        _fill_from_backup(backup, jobs, done, pairs, tick)
    return done


def _with_rules(o: SearchOutcome, trip: TripConfig, query: dict | None = None) -> SearchOutcome:
    """The answer with the rules it was searched with (asked.py). A one-way search knows only the stops, and only if its source
    was given them."""
    stops = {} if o.query.get("max_stops") is None else {"max_stops": o.query["max_stops"]}
    rules = {"rules": asked(trip).model_dump(mode="json")} if o.kind == "round_trip" and o.status != SearchStatus.SOURCE_ERROR else {}
    return o.model_copy(update={"query": {**(o.query if query is None else query), **stops, **rules}})


def _run_tour_search(trip: TripConfig, provider: CashProvider, today: date, plan: PaidPlan | None, run,
                     full: CashProvider | None = None) -> TripSearchResult:
    """A trip with several stops: one search for each flight and day it could need, and the round trips from home. The plans
    are compared later, from the stored prices (tour.py)."""
    started, need, stops, t = datetime.now(), searches(trip, today), trip.prefs.max_stops, trip.tour

    def ask(src: CashProvider, h: Hop) -> SearchOutcome:
        return src.search_round_trip(h.frm, h.to, h.day, h.back, max_stops=stops, out_leg=t.there, ret_leg=t.home,
                                     prefs=trip.prefs) if h.back \
            else src.search_one_way(h.frm, h.to, h.day, max_stops=stops)
    def call(h: Hop):
        plain = lambda src: ask(src, h)  # noqa: E731
        return _in_full(plain, full) if h.back and is_long((h.day, h.back)) else plain
    jobs = [(h, f"{'round trip' if h.back else 'one-way'} {h.frm}→{h.to} {h.day}", call(h))
            for h in need if plan is None or h in plan.keys]
    done = run(jobs)
    # Named here, not by the provider, so a stored search can always be matched to its flight.
    named = {h: {"origin": h.frm, "dest": h.to, "date": h.day.isoformat(), "tour": True,
                 **({"ret": h.back.isoformat()} if h.back else {})} for h in need}
    outcomes = [_with_rules(done[h], trip, named[h]) if h in done
                else SearchOutcome.failure(provider.name, "round_trip" if h.back else "one_way", named[h], NOT_SEARCHED) for h in need]
    return TripSearchResult(trip=trip, started_at=started, finished_at=datetime.now(), outcomes=outcomes, pairs=[])


def run_trip_search(trip: TripConfig, provider: CashProvider, rules: CarryOnRules, *,
                    include_round_trip: bool = True, top_n: int = 5, today: date | None = None,
                    progress=None, cal: WorkCalendar | None = None, retry_after: float | None = None,
                    sleep: Callable[[float], None] = time.sleep, backup: CashProvider | None = None,
                    plan: PaidPlan | None = None, full: CashProvider | None = None) -> TripSearchResult:
    """Search every date pair. With `retry_after`, searches that failed are re-run once after that many seconds.
    Any that still fail go to `backup` (paid, so it has its own limit). With a `plan`, only its searches run, and the
    other dates are unknown. `full`: a paid source for the round trips the free one can't price in full."""
    started = datetime.now()
    cal = cal or WorkCalendar()
    if trip.tour:
        return _run_tour_search(trip, provider, today or date.today(), plan,
                                lambda jobs: _run_all(jobs, provider, backup, [], retry_after, sleep, progress or (lambda msg: None)), full)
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
            def both(src, p=p):
                return src.search_round_trip(home, away, p[0], p[1], max_stops=prefs.max_stops, out_leg=trip.outbound,
                                             ret_leg=trip.return_, top_n=top_n, prefs=prefs)
            jobs.append((("rt", p), f"round trip {p[0]} – {p[1]}", _in_full(both, full) if is_long(p) else both))
    done: dict[tuple, SearchOutcome] = {}
    if plan:
        for key, _, _ in jobs:
            if key[0] != "rt" and key not in plan.keys:
                origin, dest = (home, away) if key[0] == "out" else (away, home)
                query = {"origin": origin, "dest": dest, "date": key[1].isoformat()}  # Store.run_routes reads the route
                done[key] = SearchOutcome.failure(provider.name, "one_way", query, NOT_SEARCHED)
        jobs = [j for j in jobs if j[0] in plan.keys]
    done |= _run_all(jobs, provider, backup, pairs, retry_after, sleep, tick)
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
        worth: dict[tuple[int, int], float] = {}  # what two flights' days cost and gain: the same however they are compared

        def cost(its, price, worth=worth):
            pair = id(its[0]), id(its[1])
            if pair not in worth:
                worth[pair] = value_of(its, 0, cal, prefs).effective_cost
            return price + worth[pair]
        same = len(fit_o) == len(good_o) and len(fit_r) == len(good_r)
        for a, b in ((good_o, good_r),) if same else ((good_o, good_r), (fit_o, fit_r)):
            candidates = candidates + [c for rule in _pairings(trip) for c in combine_one_ways(a, b, limit=15, cost=cost, **rule)]
            candidates += _per_airport(a, b, trip, cost)
        candidates += _cheapest(o_ok, r_ok, limit=10)
        if len(trip.origins) > 1:  # so an airport whose flights all break a rule shows them, not "no flights"
            for airport in trip.origins:
                candidates += _cheapest([o for o in o_ok if o.itineraries[0].origin == airport], r_ok, limit=3)
        evals = _dedupe([evaluate_offer(c, legs, prefs, rules, cal) for c in candidates])
        if not any(e.passes for e in evals):
            candidates += _explaining(o_ok, r_ok, trip, rules)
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

    going = [evaluate_offer(o, legs[:1], prefs, rules) for d in extra_dates for o in outs[d].offers] if trip.one_way else []
    outcomes = [_with_rules(o, trip) for o in (*outs.values(), *rets.values(), *rts.values())]
    return TripSearchResult(trip=trip, started_at=started, finished_at=datetime.now(), outcomes=outcomes, pairs=results,
                            outbound_only=[(d, outs[d]) for d in extra_dates],
                            inbound_only=[(d, rets[d]) for d in inbound_dates],
                            one_way_price=min((e.offer.price for e in going if e.passes), default=None))
