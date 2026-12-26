"""A flight home that leaves before the flight there has landed makes no trip: it is never offered, ranked or alerted on."""
from datetime import date, datetime, timedelta

import pytest
from conftest import itin, offer, seg
from test_alerts import Capture
from test_api import env  # noqa: F401  (fixture)
from test_search_explains import Listed

from flightlens import services
from flightlens.carry_on import CarryOnRules
from flightlens.combine import combine_one_ways
from flightlens.config import LegPrefs, TripConfig, TripPrefs, WatchedOption
from flightlens.filters import Evaluation, evaluate_offer
from flightlens.models import CarryOn, Ticketing, lands_in_time
from flightlens.ruled_out import ruled_out
from flightlens.search import PairResult, PairStatus, TripSearchResult, run_trip_search
from flightlens.verify.verifier import FareQuote, TicketCheck, Verification, VerifyStatus
from flightlens.workdays import WorkCalendar

NOW = datetime(2037, 12, 1, 7)
LEGS, RULES = [LegPrefs(), LegPrefs()], CarryOnRules()


def out(code="WS100", land="2038-01-16T09:00", price=100, leave="2038-01-15T22:00", origin="BOS"):
    return offer(itin(seg(code, origin, "DEN", leave, land)), price=price)


def back(code="WS200", leave="2038-01-16T06:00", price=100):
    return offer(itin(seg(code, "DEN", "BOS", leave, "2038-01-16T23:30")), price=price)


def both(o, r, price=200):
    return offer(*o.itineraries, *r.itineraries, price=price, ticketing=Ticketing.SEPARATE_TICKETS)


def trip(origin="BOS", name="t", watch=(), **prefs):
    return TripConfig(name=name, origin=origin, destination="DEN", dates={"pairs": [["2038-01-15", "2038-01-16"]]},
                      prefs=TripPrefs(**{"carry_on_required": False, **prefs}), watch=list(watch))


class ByRoute(Listed):
    def search_one_way(self, origin, dest, day, **kw):
        return super().search_one_way("BOS" if dest == "DEN" else "DEN", dest, day, **kw)


def search(outs, rets, t=None):
    return run_trip_search(t or trip(), ByRoute(outs, rets), RULES, include_round_trip=False, today=date(2038, 1, 1)).pairs[0]


def makes_sense(e):
    a, b = e.offer.itineraries
    return b.depart > a.arrive


def test_the_search_never_offers_a_return_that_leaves_before_landing():
    pair = search([out()], [back()])
    assert pair.best is None and pair.status == PairStatus.NO_MATCH  # flights were found, so not "no flights"
    assert [e.reasons for e in pair.rejected] == [["flies home from DEN before landing there"]]


def test_a_normal_pair_wins_over_cheaper_impossible_ones():
    # More impossible pairs than the lists of best pairs have places for.
    pair = search([out(f"WS1{i:02}", price=50 + i) for i in range(8)],
                  [back(f"WS2{i:02}", price=50 + i) for i in range(8)] + [back("WS299", "2038-01-16T18:00", 400)])
    assert pair.status == PairStatus.OK and pair.best.offer.price == 450
    assert all(makes_sense(e) for e in pair.passing + pair.rejected)


def test_landing_as_the_return_leaves_is_too_late_and_a_minute_earlier_is_not():
    assert not evaluate_offer(both(out(land="2038-01-16T06:00"), back()), LEGS, trip().prefs, RULES).passes
    assert evaluate_offer(both(out(land="2038-01-16T05:59"), back()), LEGS, trip().prefs, RULES).passes
    assert combine_one_ways([out(land="2038-01-16T06:00")], [back()]) == []
    assert len(combine_one_ways([out(land="2038-01-16T05:59")], [back()])) == 1


@pytest.mark.parametrize("prefs", [{}, {"min_hours_at_destination": 10}])
def test_it_is_rejected_for_one_plain_reason_and_has_no_value(prefs):
    e = evaluate_offer(both(out(), back()), LEGS, trip(**prefs).prefs, RULES, WorkCalendar())
    assert e.reasons == ["flies home from DEN before landing there"]
    assert e.value is None  # a stay below zero must not be scored


def test_an_airport_with_only_impossible_pairs_still_shows_that_flights_were_found():
    pair = search([out(), out("DL100", "2038-01-15T12:00", 300, "2038-01-15T07:00", origin="PVD")], [back()], trip("BOS,PVD"))
    assert [e.offer.itineraries[0].origin for e in pair.passing] == ["PVD"]
    assert [e.offer.itineraries[0].origin for e in pair.rejected] == ["BOS"]


def explain(*offers, **prefs):
    p = trip(**prefs).prefs
    return ruled_out([evaluate_offer(o, LEGS, p, RULES) for o in offers], LEGS, p, RULES)


def test_no_rule_is_blamed_when_only_impossible_pairs_were_found():
    assert explain(both(out(), back()), min_hours_at_destination=10, max_stops=0) == {"total": 1, "rules": [], "fix": None}


def test_impossible_pairs_do_not_hide_the_rule_that_can_be_changed():
    why = explain(both(out(), back()), both(out(land="2038-01-16T00:30"), back(), 300), min_hours_at_destination=10)
    assert why["total"] == 1 and why["rules"] == [{"field": "prefs.min_hours_at_destination", "n": 1}]
    assert why["fix"]["offer"].price == 300 and why["fix"]["value"] == 5


# ---- saved before this was checked ---------------------------------------------------------------

BAD, GOOD = both(out(), back(), 200), both(out("DL100", "2038-01-15T12:00", leave="2038-01-15T07:00"), back("DL200"), 500)
WATCH = WatchedOption(label="w", out_date=date(2038, 1, 15), out_flights=["WS100"], ret_date=date(2038, 1, 16), ret_flights=["WS200"])


def save(store, t, *offers):
    """A search as it was saved then, when these passed."""
    store.save_trip(t)
    evals = [Evaluation(offer=o, reasons=[], carry_on=CarryOn.INCLUDED) for o in offers]
    return store.save_run(TripSearchResult(trip=t, started_at=NOW, finished_at=NOW, outcomes=[], pairs=[
        PairResult(dates=(date(2038, 1, 15), date(2038, 1, 16)), status=PairStatus.OK, passing=evals)]))


def checked(o, price, at=NOW):
    q = FareQuote(seller="Delta", airline_direct=True, price=price, fare_name="Main", carry_on=CarryOn.INCLUDED)
    return Verification(offer=o, status=VerifyStatus.VERIFIED, checked_at=at,
                        tickets=[TicketCheck(flights=[], found=True, quotes=[q], chosen=q)])


def test_the_results_page_rejects_saved_ones(env):  # noqa: F811
    paths, c = env
    store = services.open_store(paths)
    run_id = save(store, trip(name="old"), BAD, GOOD)
    store.save_verification("old", run_id, checked(BAD, 190))
    res = c.get("/api/trips/old/results").json()
    p = res["pairs"][0]
    assert [o["price"] for o in p["options"]] == [500] and p["pick"]["price"] == 500 and not p["pick"]["confirmed"]
    assert p["rejected"][0]["reasons"] == ["flies home from DEN before landing there"] and p["rejected"][0]["stay_hours"] is None
    assert p["verified"] is None and p["older_check"] is None and res["verifications"] == [] and res["price_to_beat"] is None


def test_the_results_page_explains_saved_ones_when_nothing_else_was_found(env):  # noqa: F811
    paths, c = env
    save(services.open_store(paths), trip(name="old"), BAD)
    p = c.get("/api/trips/old/results").json()["pairs"][0]
    assert p["status"] == "no_match" and p["pick"] is None and p["ruled_out"] == {"total": 1, "rules": [], "fix": None}


@pytest.mark.parametrize("watch", [(), (WATCH,)])
def test_a_saved_one_is_never_checked_or_alerted_on_even_if_watched(env, monkeypatch, watch):  # noqa: F811
    paths, n = env[0], Capture()
    store = services.open_store(paths)
    save(store, trip(watch=watch), BAD, GOOD)
    store.add_quote("t", date(2038, 1, 15), date(2038, 1, 16), 450, "Portal")
    asked = []
    monkeypatch.setattr(services, "verify_offer", lambda o, *a, **kw: asked.append(o.key) or checked(o, o.price - 100))
    monkeypatch.setattr(services, "reconcile_provider_usage", lambda *a: None)
    client = type("NoCalls", (), {"calls": 0, "cache_hits": 0})()
    services.run_job(paths, "verify", "t", "manual", client=client, notifier=n, now=lambda: NOW, verify_top=5, max_calls=20)
    assert asked == [GOOD.key]
    assert [a.kind for a in n.sent] == ["deal"] and "$400" in n.sent[0].title


def test_a_saved_check_of_one_is_not_the_price_to_beat(tmp_path):
    store, t = services.open_store(services.Paths(tmp_path)), trip()
    run_id = save(store, t, BAD, GOOD)
    store.save_verification("t", run_id, checked(BAD, 190))
    assert services.alert_baseline(store, t, NOW + timedelta(hours=1)) == (None, {})
    store.save_verification("t", run_id, checked(GOOD, 480))
    assert services.alert_baseline(store, t, NOW + timedelta(hours=1))[0] == 480


# ---- flying home from a city in another time zone --------------------------------------------------

def leg(code, a, b, leave, land, hours):
    """Times are local to each airport, so the hours in the air can't be read off them."""
    return itin(seg(code, a, b, leave, land), duration_min=round(hours * 60))


# BOS is 18 hours behind AKL and 5 ahead of HNL in January; AKL is 23 ahead of HNL.
TO_AKL = leg("WS1", "BOS", "AKL", "2038-01-14T16:00", "2038-01-16T06:00", 20)
FROM_HNL = leg("WS2", "HNL", "BOS", "2038-01-15T20:00", "2038-01-16T11:00", 10)   # 13 hours after landing in AKL
TO_HNL = leg("WS3", "BOS", "HNL", "2038-01-15T08:00", "2038-01-15T14:00", 11)
FROM_AKL = leg("WS4", "AKL", "BOS", "2038-01-15T20:00", "2038-01-15T20:00", 18)   # 17 hours before landing in HNL


def open_jaw(o, r, price=200):
    return offer(o, r, price=price, ticketing=Ticketing.SEPARATE_TICKETS)


def far(**prefs):
    return trip(other_city_home=True, **prefs).prefs


def test_a_return_that_only_looks_too_early_on_local_clocks_is_kept():
    assert lands_in_time(TO_AKL, FROM_HNL)
    e = evaluate_offer(open_jaw(TO_AKL, FROM_HNL), LEGS, far(), RULES, WorkCalendar())
    assert e.passes and e.value.stay_hours == 13 and e.value.days_there == 1
    assert e.value.effective_cost < 200 + e.value.pto_days * 150  # time there is worth something, never a charge
    assert len(combine_one_ways([offer(TO_AKL, price=100)], [offer(FROM_HNL, price=100)], min_hours=13)) == 1


def test_a_return_that_only_looks_late_enough_on_local_clocks_is_rejected():
    assert FROM_AKL.depart > TO_HNL.arrive and not lands_in_time(TO_HNL, FROM_AKL)
    e = evaluate_offer(open_jaw(TO_HNL, FROM_AKL), LEGS, far(), RULES, WorkCalendar())
    assert e.reasons == ["flies home from AKL before landing in HNL"] and e.value is None
    assert combine_one_ways([offer(TO_HNL, price=100)], [offer(FROM_AKL, price=100)]) == []


def test_the_shortest_stay_counts_real_hours():
    o = open_jaw(TO_AKL, FROM_HNL)
    assert evaluate_offer(o, LEGS, far(min_hours_at_destination=13), RULES).passes
    p = far(min_hours_at_destination=20)
    e = evaluate_offer(o, LEGS, p, RULES)
    assert e.reasons == ["only 13h in AKL (min 20h)"]
    fix = ruled_out([e], LEGS, p, RULES)["fix"]
    assert (fix["value"], fix["fits"], fix["stay_hours"]) == (12, 1, 13)


@pytest.mark.parametrize("back_", [
    leg("WS2", "HNL", "LHR", "2038-01-15T20:00", "2038-01-17T00:00", 18),     # home is another city, on another clock
    FROM_HNL.model_copy(update={"duration_min": 0}),                          # no duration
    FROM_HNL.model_copy(update={"duration_min": 601}),                        # no two clocks are a minute apart
    FROM_HNL.model_copy(update={"duration_min": 60 * 60}),                    # nor two days
])
def test_a_trip_is_not_rejected_when_the_order_cannot_be_known(back_):
    assert lands_in_time(TO_AKL, back_)
    e = evaluate_offer(open_jaw(TO_AKL, back_), LEGS, far(), RULES, WorkCalendar())
    assert e.passes and e.value.stay_hours == 0 and e.value.days_there == 1  # an unknown stay adds no value and no cost


def test_airports_of_one_city_share_a_clock_so_durations_do_not_matter():
    to_jfk = leg("WS1", "BOS", "JFK", "2038-01-15T22:00", "2038-01-16T09:00", 7)
    assert not lands_in_time(to_jfk, leg("WS2", "JFK", "BOS", "2038-01-16T06:00", "2038-01-16T07:00", 9))
    assert not lands_in_time(to_jfk, leg("WS2", "EWR", "BOS", "2038-01-16T06:00", "2038-01-16T07:00", 9))
    assert lands_in_time(to_jfk, leg("WS2", "EWR", "BOS", "2038-01-16T09:01", "2038-01-16T10:00", 9))
