from datetime import time

from conftest import itin, offer, seg

from flightlens.carry_on import CarryOnRules
from flightlens.config import LegPrefs, TimeWindow, TripPrefs
from flightlens.filters import evaluate_offer
from flightlens.models import CarryOn
from flightlens.verify.verifier import calls_needed, select_candidates

RULES = CarryOnRules(carriers={"WS": CarryOn.EXCLUDED, "AS": CarryOn.INCLUDED})
LEG = LegPrefs(depart_between=TimeWindow(start=time(5), end=time(9)))
PREFS = TripPrefs(carry_on_required=True)


def ev(code, hour, price):
    it = itin(seg(code, "BOS", "DEN", f"2038-01-08T{hour:02d}:00", f"2038-01-08T{hour + 5:02d}:00"))
    return evaluate_offer(offer(it, price=price), [LEG], PREFS, RULES)


def test_candidates_include_carry_on_only_rejections_but_not_other_failures():
    evals = [ev("AS1", 7, 400), ev("WS1", 8, 300), ev("WS2", 15, 250), ev("AS1", 7, 400)]
    chosen = select_candidates(evals, limit=5, max_calls=100)
    assert [(c.offer.carriers, c.offer.price) for c in chosen] == [(["WS"], 300), (["AS"], 400)]


def test_candidates_respect_call_budget():
    evals = [ev("AS1", 7, 400), ev("AS2", 6, 410), ev("AS3", 5, 420)]
    assert calls_needed(evals[0].offer) == 2
    assert len(select_candidates(evals, limit=5, max_calls=5)) == 2


def test_category_selection_shares_budget_and_prioritizes_each_category():
    from flightlens.verify.verifier import select_categories
    groups = [[ev('DL1', 7, 300)], [ev('AS1', 7, 200)], [ev('UA1', 7, 220)]]
    chosen = select_categories(groups, limit=3, max_calls=6)
    assert [e.offer.carriers[0] for e in chosen] == ['DL', 'AS', 'UA']
    assert len(select_categories(groups, limit=3, max_calls=4)) == 2
