"""Which rule hides the flights that were found, and the smallest change to it that would show some."""
from datetime import time

from conftest import itin, offer, seg

from flightlens.carry_on import CarryOnRules
from flightlens.config import LegPrefs, TimeWindow, TripPrefs
from flightlens.filters import evaluate_offer
from flightlens.ruled_out import ruled_out


def out(land="2038-01-09T06:00", code="WS100", leave="2038-01-08T18:00"):
    return itin(seg(code, "BOS", "DEN", leave, land))


def back(leave="2038-01-10T17:00", code="WS200", land="2038-01-10T23:00"):
    return itin(seg(code, "DEN", "BOS", leave, land))


def explain(offers, legs=None, rules=None, **prefs):
    legs, p, rules = legs or [LegPrefs(), LegPrefs()], TripPrefs(**{"carry_on_required": False, **prefs}), rules or CarryOnRules()
    return ruled_out([evaluate_offer(o, legs, p, rules) for o in offers], legs, p, rules)


def test_a_minimum_stay_that_hides_everything_is_named_with_one_that_fits():
    r = explain([offer(out(), back(), price=500), offer(out(), back("2038-01-10T20:00", "WS201"), price=600)], min_hours_at_destination=48)
    assert r["total"] == 2
    assert r["rules"] == [{"field": "prefs.min_hours_at_destination", "n": 2}]
    assert r["fix"]["field"] == "prefs.min_hours_at_destination"
    assert (r["fix"]["value"], r["fix"]["fits"]) == (24, 2)  # 35 hours there, so a round 24 lets it in
    assert (r["fix"]["offer"].price, r["fix"]["stay_hours"]) == (500, 35)


def test_a_stay_shorter_than_half_a_day_gets_whole_hours_and_almost_none_removes_the_limit():
    short = explain([offer(out(), back("2038-01-09T13:30"), price=500)], min_hours_at_destination=48)
    assert short["fix"]["value"] == 7
    none = explain([offer(out(), back("2038-01-09T06:40"), price=500)], min_hours_at_destination=48)
    assert none["fix"]["value"] is None and none["fix"]["fits"] == 1


def test_the_rule_whose_change_lets_in_the_most_is_offered():
    legs = [LegPrefs(depart_between=TimeWindow(end=time(12))), LegPrefs()]
    early = out("2038-01-08T14:00", "DL1", "2038-01-08T08:00")
    r = explain([offer(out(), back(), price=300), offer(out(code="WS101"), back(), price=310),
                 offer(early, back("2038-01-09T10:00"), price=200)], legs, min_hours_at_destination=24)
    assert r["fix"]["field"] == "outbound.depart_between" and r["fix"]["value"] is None and r["fix"]["fits"] == 2
    assert r["fix"]["offer"].price == 300
    assert {x["field"]: x["n"] for x in r["rules"]} == {"outbound.depart_between": 2, "prefs.min_hours_at_destination": 1}


def test_no_single_change_is_offered_when_every_flight_breaks_two_rules():
    legs = [LegPrefs(depart_between=TimeWindow(end=time(12))), LegPrefs()]
    r = explain([offer(out(), back(), price=300)], legs, min_hours_at_destination=48)
    assert r["fix"] is None and len(r["rules"]) == 2


def test_stops_length_and_airlines_change_only_as_far_as_needed():
    one_stop = itin(seg("WS1", "BOS", "ORD", "2038-01-08T08:00", "2038-01-08T10:00"),
                    seg("WS2", "ORD", "DEN", "2038-01-08T11:00", "2038-01-08T15:15"))
    trip = [offer(one_stop, back(), price=300)]
    assert explain(trip, max_stops=0)["fix"]["value"] == 1
    assert explain(trip, max_duration_hours=6)["fix"]["value"] == 8  # 7 h 15 min, rounded up
    assert explain(trip, exclude_carriers=["WS", "F9"])["fix"]["value"] == ["F9"]
    assert explain(trip, only_carriers=["DL"])["fix"] | {"offer": 0} == {
        "field": "prefs.only_carriers", "value": ["DL", "WS"], "fits": 1, "offer": 0, "needs_fare": False, "stay_hours": 49.8}


def test_airport_rules_are_switched_not_blanked():
    other_home = itin(seg("WS200", "DEN", "PVD", "2038-01-10T17:00", "2038-01-10T23:00"))
    r = explain([offer(out(), other_home, price=300)], same_home_airport=True)
    assert (r["fix"]["field"], r["fix"]["value"]) == ("prefs.same_home_airport", False)


def test_flights_that_would_then_need_a_pricier_fare_for_a_carry_on_still_count():
    no_bag = CarryOnRules(carriers={"WS": "excluded"})
    r = explain([offer(out(), back(), price=300)], rules=no_bag, carry_on_required=True, min_hours_at_destination=48)
    assert r["fix"]["value"] == 24 and r["fix"]["fits"] == 1 and r["fix"]["needs_fare"]
    assert {x["field"] for x in r["rules"]} == {"prefs.min_hours_at_destination", "prefs.carry_on_required"}


def test_nothing_is_explained_when_no_flight_was_found():
    assert explain([]) is None
