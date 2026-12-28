from datetime import time

from conftest import itin, offer, seg

from flightlens.carry_on import CarryOnRules
from flightlens.config import LegPrefs, TimeWindow, TripPrefs
from flightlens.filters import evaluate_itinerary, evaluate_offer
from flightlens.models import CarryOn

RULES = CarryOnRules(carriers={"DL": CarryOn.INCLUDED, "AS": CarryOn.INCLUDED, "WS": CarryOn.EXCLUDED})
OUT = LegPrefs(depart_between=TimeWindow(start=time(5), end=time(9)),
               arrive_between=TimeWindow(end=time(15)), arrive_same_day=True)
RET = LegPrefs(arrive_between=TimeWindow(start=time(17), end=time(23, 59)), arrive_same_day=True)


def prefs(**kw):
    return TripPrefs(**{"max_stops": 1, "max_duration_hours": 10, "carry_on_required": True, **kw})


def test_morning_outbound_passes_with_inclusive_window_edges(morning_out):
    assert evaluate_itinerary(morning_out, OUT, prefs()) == []


def test_afternoon_departure_fails_with_reason():
    it = itin(seg("DL1", "BOS", "DEN", "2038-01-08T15:00", "2038-01-08T17:30"))
    reasons = evaluate_itinerary(it, OUT, prefs())
    assert any("departs 15:00" in r for r in reasons)


def test_next_day_arrival_fails_same_day_rule():
    it = itin(seg("AS10", "BOS", "SLC", "2038-01-08T06:00", "2038-01-08T09:00"),
              seg("AS20", "SLC", "DEN", "2038-01-09T09:59", "2038-01-09T11:00"))
    assert any("next day" in r for r in evaluate_itinerary(it, OUT, prefs(max_duration_hours=None)))


def test_return_arriving_before_window_fails(daytime_return):
    assert evaluate_itinerary(daytime_return, RET, prefs()) == []
    early = itin(seg("AS1", "DEN", "BOS", "2038-01-10T06:00", "2038-01-10T16:49"))
    assert any("arrives 16:49" in r for r in evaluate_itinerary(early, RET, prefs()))


def test_stops_and_duration_limits():
    two_stop = itin(seg("DL1", "BOS", "MSP", "2038-01-08T06:00", "2038-01-08T07:00"),
                    seg("DL2", "MSP", "SLC", "2038-01-08T08:00", "2038-01-08T09:00"),
                    seg("DL3", "SLC", "DEN", "2038-01-08T10:00", "2038-01-08T11:00"))
    reasons = evaluate_itinerary(two_stop, LegPrefs(), prefs(max_duration_hours=4))
    assert any("2 stops" in r for r in reasons) and any("5.0h" in r for r in reasons)


def test_carry_on_excluded_carrier_rejected_when_required(morning_out, daytime_return):
    result = evaluate_offer(offer(morning_out, daytime_return, price=600), [OUT, RET], prefs(), RULES)
    assert not result.passes
    assert any("carry-on" in r for r in result.reasons)
    assert result.carry_on == CarryOn.EXCLUDED


def test_unknown_carry_on_passes_but_is_flagged(daytime_return):
    out = itin(seg("B6900", "BOS", "DEN", "2038-01-08T06:00", "2038-01-08T12:00"))
    result = evaluate_offer(offer(out, daytime_return, price=500), [OUT, RET], prefs(), RULES)
    assert result.passes and result.carry_on == CarryOn.UNKNOWN


def test_excluded_carrier(daytime_return):
    result = evaluate_offer(offer(daytime_return, price=200), [RET], prefs(exclude_carriers=["AS"]), RULES)
    assert any("excluded carrier AS" in r for r in result.reasons)


def test_only_chosen_airlines_counts_who_sells_each_flight(daytime_return):
    only_as = prefs(only_carriers=["AS"], carry_on_required=False)
    assert evaluate_offer(offer(daytime_return, price=200), [RET], only_as, RULES).passes
    partner = itin(seg("AS1", "DEN", "SLC", "2038-01-10T12:00", "2038-01-10T14:00"),
                   seg("AS2", "SLC", "BOS", "2038-01-10T15:00", "2038-01-10T20:00"))
    partner.segments[1].operating_carrier = "OO"  # sold as Alaska, flown by a partner
    assert evaluate_offer(offer(partner, price=200), [RET], only_as, RULES).passes
    mixed = itin(partner.segments[0], seg("DL2", "SLC", "BOS", "2038-01-10T15:00", "2038-01-10T20:00"))
    assert evaluate_offer(offer(mixed, price=200), [RET], only_as, RULES).reasons == ["DL isn't one of your airlines (AS)"]


def test_a_trip_without_chosen_airlines_is_saved_as_before():
    """A version from before the rule refuses fields it doesn't know, so after a rollback it must not meet one."""
    assert "only_carriers" not in TripPrefs().model_dump(mode="json")
    assert TripPrefs(only_carriers=["DL"]).model_dump(mode="json")["only_carriers"] == ["DL"]


def test_carry_on_not_required_ignores_rules(morning_out):
    result = evaluate_offer(offer(morning_out, price=300), [OUT], prefs(carry_on_required=False), RULES)
    assert result.passes


def test_minimum_time_at_destination(morning_out):
    early_back = itin(seg("AC300", "DEN", "BOS", "2038-01-10T10:15", "2038-01-10T21:17"))   # 43.25 h after landing
    late_back = itin(seg("AC300", "DEN", "BOS", "2038-01-11T10:15", "2038-01-11T21:17"))
    p = prefs(min_hours_at_destination=48, carry_on_required=False, max_duration_hours=None)
    r = evaluate_offer(offer(morning_out, early_back, price=600), [LegPrefs(), LegPrefs()], p, RULES)
    assert any("43h in DEN (min 48h)" in x for x in r.reasons)
    assert evaluate_offer(offer(morning_out, late_back, price=600), [LegPrefs(), LegPrefs()], p, RULES).passes
