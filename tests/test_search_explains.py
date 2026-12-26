"""When nothing fits, the search saves the flights that show why, not only the cheapest ones."""
from datetime import date, datetime

from conftest import itin, offer, seg

from flightlens.carry_on import CarryOnRules
from flightlens.config import TripConfig
from flightlens.models import SearchOutcome, SearchStatus
from flightlens.ruled_out import ruled_out
from flightlens.search import run_trip_search


def out(code, leave="08:00", land="12:00", price=100):
    return offer(itin(seg(code, "BOS", "DEN", f"2038-01-08T{leave}", f"2038-01-08T{land}")), price=price)


def back(code, leave="19:00", land="23:00", price=100):
    return offer(itin(seg(code, "DEN", "BOS", f"2038-01-10T{leave}", f"2038-01-10T{land}")), price=price)


class Listed:
    name = "listed"

    def __init__(self, outs, rets):
        self.outs, self.rets = outs, rets

    def search_one_way(self, origin, dest, day, **_):
        return SearchOutcome(provider=self.name, kind="one_way", query={}, status=SearchStatus.OK, observed_at=datetime.now(),
                             offers=self.outs if origin == "BOS" else self.rets)


def explain(outs, rets, outbound=None, home=None, rules=None, **prefs):
    rules = rules or CarryOnRules()
    t = TripConfig.model_validate({"name": "t", "origin": "BOS", "destination": "DEN", "dates": {"pairs": [["2038-01-08", "2038-01-10"]]},
                                   "outbound": outbound or {}, "return": home or {}, "prefs": {"carry_on_required": False, **prefs}})
    pair = run_trip_search(t, Listed(outs, rets), rules, include_round_trip=False, today=date(2038, 1, 1)).pairs[0]
    return pair, ruled_out(pair.rejected, [t.outbound, t.return_], t.prefs, rules)


MORNINGS = [out(f"WS1{i:02}", price=100 + i) for i in range(6)]
LATE = [back(f"WS2{i:02}", price=100 + i) for i in range(12)]


def test_one_change_is_found_when_the_flight_that_fits_the_other_rules_costs_more():
    pair, why = explain(MORNINGS, [*LATE, back("WS299", "12:00", "16:00", 160)],
                        {"depart_between": ["18:00", None]}, {"arrive_between": [None, "18:00"]})
    assert not pair.passing
    assert why["fix"]["field"] == "outbound.depart_between" and why["fix"]["offer"].price == 260


def test_a_rule_is_not_said_to_hide_everything_when_a_dearer_flight_meets_it():
    # The one early return meets its own rule but breaks two others, so no single change is offered.
    pair, why = explain(MORNINGS, [*LATE, back("WS299", "12:00", "16:00", 160)],
                        {"depart_between": ["18:00", None]}, {"arrive_between": [None, "18:00"]}, min_hours_at_destination=60)
    hidden = {r["field"]: r["n"] for r in why["rules"]}
    assert why["fix"] is None and hidden["return.arrive_between"] < why["total"]


def test_a_dearer_flight_with_a_long_enough_stay_is_not_missed():
    # 20 x 20 cheaper combinations are all too short, and the ranking alone would pick them.
    outs = [out(f"WS1{i:02}", "16:00", "20:00", 100 + i) for i in range(20)] + [out("WS199", "06:00", "09:00", 900)]
    pair, _ = explain(outs, [back(f"WS2{i:02}", price=100 + i) for i in range(20)], min_hours_at_destination=55)
    assert [e.offer.price for e in pair.passing][0] == 1000


def test_a_flight_that_would_then_need_a_pricier_fare_for_a_carry_on_is_kept_too():
    too_soon = [back(f"WS3{i:02}", "05:00", "09:00", 50 + i) for i in range(4)]  # cheaper, but the stay is too short
    _, why = explain(MORNINGS, [*LATE, *too_soon, back("WS299", "12:00", "16:00", 160)], {"depart_between": ["18:00", None]},
                     {"arrive_between": [None, "18:00"]}, CarryOnRules(carriers={"WS": "excluded"}),
                     carry_on_required=True, min_hours_at_destination=45)
    assert why["fix"]["field"] == "outbound.depart_between" and why["fix"]["needs_fare"]
