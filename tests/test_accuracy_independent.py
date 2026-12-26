"""The rules and the search for the best trip, written a second time and in the plainest way, against the app's own on hundreds
of invented flights. A mistake in one of them shows up as a disagreement. The live half is scripts/check_accuracy.py."""
import random
from datetime import date, datetime, timedelta
from itertools import product

import pytest
from test_api import env  # noqa: F401
from test_tour import app, body  # noqa: F401

from flightlens.carry_on import CarryOnRules
from flightlens.config import TripConfig
from flightlens.filters import evaluate_offer
from flightlens.models import CarryOn, CashOffer, Itinerary, SearchOutcome, Segment
from flightlens.scoring import value_of
from flightlens.search import run_trip_search
from flightlens.workdays import WorkCalendar

OUT, BACK = date(2038, 1, 8), date(2038, 1, 11)
AIRLINES = ["DL", "UA", "B6", "NK"]
BAGS = CarryOnRules(carriers={"NK": CarryOn.EXCLUDED, "DL": CarryOn.INCLUDED})
CITY = {"JFK": "New York", "LGA": "New York", "BOS": "Boston", "DEN": "Denver", "COS": "Colorado Springs"}


def flight(rng, frm, to, day, n) -> CashOffer:
    """All on one clock, so hours are simple to count by hand."""
    at = datetime.combine(day, datetime.min.time()) + timedelta(minutes=5 * rng.randrange(60, 280))
    stops, begins, legs = [frm, *rng.sample(["ORD", "DFW", "MSP"], rng.choice([0, 0, 1, 1, 2])), to], at, []
    for i, (a, b) in enumerate(zip(stops, stops[1:], strict=False)):
        lands = at + timedelta(minutes=5 * rng.randrange(12, 60))
        legs.append(Segment(carrier=rng.choice(AIRLINES), operating_carrier=rng.choice([None, None, "UA", "NK"]), flight_number=f"{n}{i}",
                            origin=a, destination=b, depart=at, arrive=lands, duration_min=int((lands - at).total_seconds() // 60)))
        at = lands + timedelta(minutes=5 * rng.randrange(8, 40))
    total = int((legs[-1].arrive - begins).total_seconds() // 60)
    return CashOffer(itineraries=[Itinerary(segments=legs, duration_min=total)], price=rng.randrange(80, 600), ticketing="single_ticket",
                     provider="test", observed_at=datetime(2026, 12, 4), freshness="live_search")


def window(rng):
    a, b = sorted(f"{rng.randrange(24):02}:{rng.choice(['00', '15', '30']):0>2}" for _ in range(2))
    return rng.choice([None, None, {"start": a, "end": None}, {"start": None, "end": b}, {"start": a, "end": b}])


def rules(rng) -> dict:
    def leg():
        return {"depart_between": window(rng), "arrive_between": window(rng), "arrive_same_day": rng.random() < .3}
    return {"outbound": leg(), "return": leg(), "prefs": {
        "max_stops": rng.choice([0, 1, 1, 2]), "max_duration_hours": rng.choice([None, None, 6, 9]),
        "exclude_carriers": rng.sample(AIRLINES, rng.choice([0, 0, 1])), "carry_on_required": rng.random() < .4,
        "min_hours_at_destination": rng.choice([None, None, 60, 72]), "same_home_airport": rng.random() < .4,
        "other_city_home": rng.random() < .4, "extra_day_value": rng.choice([0, 100]), "pto_day_cost": rng.choice([0, 150])}}


def allowed(there: Itinerary, home: Itinerary, r: dict) -> bool:
    """Every rule, from its words on the form."""
    p = r["prefs"]
    for it, leg in ((there, r["outbound"]), (home, r["return"])):
        first, last = it.segments[0], it.segments[-1]
        for moment, limit in ((first.depart, leg["depart_between"]), (last.arrive, leg["arrive_between"])):
            clock = moment.strftime("%H:%M")
            if limit and (limit["start"] and clock < limit["start"] or limit["end"] and clock > limit["end"]):
                return False
        if leg["arrive_same_day"] and first.depart.day != last.arrive.day:
            return False
        if len(it.segments) > p["max_stops"] + 1 or p["max_duration_hours"] and it.duration_min > 60 * p["max_duration_hours"]:
            return False
        flown = {s.carrier for s in it.segments} | {s.operating_carrier for s in it.segments}
        if flown & set(p["exclude_carriers"]) or p["carry_on_required"] and "NK" in flown:
            return False
    landed, leaves = there.segments[-1], home.segments[0]
    if leaves.depart <= landed.arrive or p["same_home_airport"] and there.segments[0].origin != home.segments[-1].destination:
        return False
    if (leaves.depart - landed.arrive).total_seconds() / 3600 < (p["min_hours_at_destination"] or 0):
        return False
    return p["other_city_home"] or CITY[landed.destination] == CITY[leaves.origin]


class Flights:
    name = "test"

    def __init__(self, rng, each=14):
        def some(frm, to, day, first):
            return [flight(rng, rng.choice(frm), rng.choice(to), day, first + i) for i in range(each)]
        homes, aways = ["BOS", "JFK", "LGA"], ["DEN", "COS"]
        self.there, self.home = some(homes, aways, OUT, 100), some(aways, homes, BACK, 500)

    def search_one_way(self, origin, dest, day, *, max_stops):
        return SearchOutcome.success("test", "one_way", {}, self.there if day == OUT else self.home)


def trip(r: dict) -> TripConfig:
    return TripConfig.model_validate({"name": "t", "origin": "BOS,JFK,LGA", "destination": "DEN,COS",
                                      "dates": {"pairs": [[OUT.isoformat(), BACK.isoformat()]]}, **r})


@pytest.mark.parametrize("seed", range(40))
def test_every_rule_agrees_with_a_second_version(seed):
    rng = random.Random(seed)
    listed = Flights(rng)
    for _ in range(6):
        r = rules(rng)
        t = trip(r)
        for a, b in product(listed.there, listed.home):
            both = a.model_copy(update={"itineraries": a.itineraries + b.itineraries, "price": a.price + b.price})
            e = evaluate_offer(both, [t.outbound, t.return_], t.prefs, BAGS)
            assert e.passes == allowed(a.itineraries[0], b.itineraries[0], r), (r, both.key, e.reasons)


@pytest.mark.parametrize("seed", range(30))
def test_a_long_list_never_hides_the_cheapest_or_the_best_trip(seed):
    """Only the best few pairs are kept, so a rule about two flights together must not leave the kept ones all ruled out."""
    rng, cal = random.Random(1000 + seed), WorkCalendar()
    listed, found = Flights(rng, each=70), 0
    while found < 2:
        r = rules(rng)
        t = trip(r)
        fits = [(a, b) for a, b in product(listed.there, listed.home) if allowed(a.itineraries[0], b.itineraries[0], r)]
        found += bool(fits)
        [pair] = run_trip_search(t, listed, BAGS, include_round_trip=False, today=date(2038, 1, 1), cal=cal).pairs
        assert bool(pair.passing) == bool(fits), r
        if fits:
            assert min(e.offer.price for e in pair.passing) == min(a.price + b.price for a, b in fits), r
            best = min(value_of(a.itineraries + b.itineraries, a.price + b.price, cal, t.prefs).effective_cost for a, b in fits)
            assert pair.best.rank_cost == pytest.approx(best), r


@pytest.mark.parametrize("seed", range(12))
def test_the_cheapest_several_stop_trip_agrees_with_trying_everything(app, seed):  # noqa: F811
    """Every flight from home, between two stops in either order, and back, on every day, tried in every combination."""
    rng, (c, search) = random.Random(seed), app
    listed: dict[tuple[str, str, date], list[CashOffer]] = {}
    night, latest = rng.choice([3, 4]), rng.choice([None, "17:30"])

    class Many:
        name = "test"

        def search_one_way(self, origin, dest, day, *, max_stops):
            key = origin, dest, day
            listed.setdefault(key, [flight(rng, origin, dest, day, 100 * len(listed) + n) for n in range(6)])
            return SearchOutcome.success("test", "one_way", {"max_stops": max_stops}, listed[key])

        def search_round_trip(self, *a, **kw):
            return SearchOutcome.success("test", "round_trip", {}, [])
    trip = body(("DEN", night), ("SEA", 4), leave="2038-02-06", back="2038-02-15", any_order=True)
    trip["prefs"] |= {"max_stops": 1}
    trip["tour"] |= {"between": {"arrive_between": {"start": None, "end": latest}}} if latest else {}
    search(Many(), trip)

    def fits(o, middle):
        it = o.itineraries[0]
        return it.stops <= 1 and not (middle and latest and it.arrive.strftime("%H:%M") > latest)
    totals = []
    for (a, least_a), (b, least_b) in (((("DEN", night), ("SEA", 4))), ((("SEA", 4), ("DEN", night)))):
        first, last = listed.get(("BOS", a, date(2038, 2, 6)), []), listed.get((b, "BOS", date(2038, 2, 15)), [])
        middle = [o for (frm, to, _), some in listed.items() if (frm, to) == (a, b) for o in some]
        there, home = ([o for o in some if fits(o, False)] for some in (first, last))
        for trio in product(there, (o for o in middle if fits(o, True)), home):
            x, y, z = (o.itineraries[0] for o in trio)
            stays = (x.arrive, y.depart, least_a), (y.arrive, z.depart, least_b)
            if all((leaves.date() - lands.date()).days >= least for lands, leaves, least in stays):
                totals.append(sum(o.price for o in trio))
    assert totals
    chosen = c.get("/api/trips/west-loop/tour").json()["chosen"]
    assert chosen["price"] == min(totals)
