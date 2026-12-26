"""Picking a departing and a return flight, and what the pair cost in each search. Routes, flights and prices are invented."""
from datetime import datetime, timedelta

import pytest
from conftest import itin, offer, seg
from test_api import env  # noqa: F401

from flightlens import services
from flightlens.models import CarryOn, SearchOutcome
from flightlens.verify.verifier import FareQuote, TicketCheck, Verification, VerifyStatus, _choose, _quotes

TRIP = "weekend-trip"
OUT, BACK = "2038-01-08", "2038-01-10"
URL = f"/api/trips/{TRIP}/flights?depart={OUT}&ret={BACK}"


class Priced:
    """One-ways at the given times and prices, both ways."""
    name = "fake"
    hours = 4  # local time from leaving to landing

    def __init__(self, out, back, fail=False):
        self.out, self.back, self.fail = out, back, fail

    def search_one_way(self, origin, dest, day, *, max_stops):
        if self.fail:
            return SearchOutcome.failure(self.name, "one_way", {"origin": origin, "dest": dest}, "HTTP 429")
        going = origin == "BOS"
        rows = []
        for hour, price in (self.out if going else self.back).items():
            code = "F9" if hour == 7 else "DL"  # Frontier's lowest fare has no carry-on
            leaves = datetime.fromisoformat(f"{day}T{hour:02}:00")
            lands = leaves + timedelta(hours=self.hours)
            flight = seg(f"{code}{hour * 10 + going}", origin, dest, leaves.isoformat(), lands.isoformat())
            rows.append(offer(itin(flight), price=price))
        return SearchOutcome.success(self.name, "one_way", {"origin": origin, "dest": dest}, rows)

    def search_round_trip(self, origin, dest, out_day, ret_day, **_):
        return SearchOutcome.success(self.name, "round_trip", {}, [])


@pytest.fixture
def app(env, monkeypatch):  # noqa: F811
    paths, c = env
    t = c.get(f"/api/trips/{TRIP}").json()
    t |= {"origin": "BOS", "destination": "DEN", "dates": {"pairs": [[OUT, BACK]]}, "outbound": {}, "return": {}, "outbound_dates": [],
          "inbound_dates": []}
    t["prefs"] |= {"carry_on_required": False, "min_hours_at_destination": None, "max_duration_hours": None, "exclude_carriers": [],
                   "pto_day_cost": 0, "extra_day_value": 0}
    assert c.put(f"/api/trips/{TRIP}", json=t).status_code == 200

    def search(out, back, fail=False):
        monkeypatch.setattr(services, "default_provider", lambda: Priced(out, back, fail))
        monkeypatch.setattr("flightlens.search.RETRY_AFTER_S", 0)
        monkeypatch.setattr("flightlens.services.RETRY_AFTER_S", 0, raising=False)
        c.post(f"/api/trips/{TRIP}/jobs", json={"kind": "search"})
    return paths, c, search


def key(hour, day, going):
    return f"DL{hour * 10 + going}@{day}T{hour:02}:00"


def pick(c, out, back=None, more=""):
    params = {"out": key(out, OUT, True)} | ({"back": key(back, BACK, False)} if back else {})
    return c.get(URL + more, params={"depart": OUT, "ret": BACK, **params}).json()


def test_three_flights_each_way_are_six_rows_not_nine(app):
    _, c, search = app
    search({8: 100, 12: 120, 16: 150}, {9: 80, 13: 90, 18: 70})
    f = c.get(URL).json()
    assert [(r["flight"]["depart"][11:16], r["price"]) for r in f["out"]] == [("08:00", 170), ("12:00", 190), ("16:00", 220)]
    assert [(r["flight"]["depart"][11:16], r["price"]) for r in f["back"]] == [("09:00", 180), ("13:00", 190), ("18:00", 170)]
    assert f["picked"]["out"] == key(8, OUT, True) and f["picked"]["back"] == key(18, BACK, False)
    f = pick(c, 16, 13)  # the return prices follow the departure
    assert [r["price"] for r in f["back"]] == [230, 240, 220]
    assert [o["price"] for o in f["picked"]["offers"]] == [240] and len(f["picked"]["offers"][0]["links"]) == 2


def test_history_of_a_pair_says_which_flight_went_up(app):
    _, c, search = app
    search({8: 100, 16: 90}, {18: 70})
    search({8: 100, 16: 190}, {18: 60})
    f = pick(c, 16, 18)
    assert [(h["price"], h["out"], h["back"]) for h in f["picked"]["history"]] == [(160, 90, 70), (250, 190, 60)]
    # Yesterday's best is offered with its price then.
    assert [(e["out"], e["price"]) for e in f["earlier"]] == [(key(16, OUT, True), 160)]


def test_a_flight_that_got_dearer_keeps_its_history_past_the_saved_combinations(app):
    paths, c, search = app
    search({h: 100 + h for h in range(1, 19)}, {9: 70, 18: 70})
    s = services.open_store(paths)
    assert not s.db.execute("SELECT 1 FROM offers WHERE offer LIKE '%\"flight_number\":\"181\"%'").fetchone()
    assert pick(c, 18, 9)["picked"]["history"][0]["price"] == 188


def test_a_flight_gone_from_the_latest_search_has_only_its_old_price(app):
    _, c, search = app
    search({8: 100, 16: 90}, {18: 70})
    search({8: 100}, {18: 70})
    f = pick(c, 16, 18)
    gone = next(r for r in f["out"] if r["key"] == key(16, OUT, True))
    assert gone["price"] is None and gone["was"]["price"] == 160
    assert f["picked"]["offers"] == [] and [h["price"] for h in f["picked"]["history"]] == [160, None]
    assert not f["picked"]["history"][1]["unknown"]  # the search worked and didn't list it


def test_a_flight_outside_the_saved_combinations_stays_pickable_when_it_goes(app):
    """`offers` keeps only the best combinations. A flight that was listed but never among them has its one-way prices."""
    _, c, search = app
    search({h: 100 + h for h in range(1, 19)}, {9: 70, 18: 75})
    search({8: 100}, {9: 70, 18: 75})
    f = pick(c, 18, 9)
    gone = next(r for r in f["out"] if r["key"] == key(18, OUT, True))
    assert gone["price"] is None and gone["was"]["price"] == 188  # with the cheapest return then
    assert f["picked"]["out"] == key(18, OUT, True) and [h["price"] for h in f["picked"]["history"]] == [188, None]


def test_an_old_price_never_uses_a_return_the_rules_exclude(app):
    _, c, search = app
    search({8: 100, 16: 90}, {7: 10, 18: 70})  # the 7:00 is Frontier
    search({8: 100}, {7: 10, 18: 70})
    t = c.get(f"/api/trips/{TRIP}").json()
    t["prefs"]["exclude_carriers"] = ["F9"]
    c.put(f"/api/trips/{TRIP}", json=t)
    gone = next(r for r in pick(c, 16)["out"] if r["key"] == key(16, OUT, True))
    assert gone["was"]["price"] == 160


def test_a_changed_schedule_replaces_the_saved_one(app, monkeypatch):
    """Same flight number and departure, new arrival: the key is the same, what is flown isn't."""
    _, c, search = app
    search({8: 100}, {18: 70})
    monkeypatch.setattr(Priced, "hours", 6)
    search({8: 100}, {18: 70})
    f = pick(c, 8, 18)
    assert f["out"][0]["flight"]["arrive"][11:16] == "14:00" and f["picked"]["flights"][0]["arrive"][11:16] == "14:00"


def test_a_return_that_leaves_before_landing_is_not_a_trip(app, monkeypatch):
    """A long flight can land after the first returns have left."""
    _, c, search = app
    monkeypatch.setattr(Priced, "hours", 45)
    search({8: 100}, {1: 20, 18: 70})  # lands on the 10th at 05:00
    r = c.get(URL)
    assert r.status_code == 200
    assert [(x["key"], x["price"]) for x in r.json()["back"]] == [(key(18, BACK, False), 170)]
    assert pick(c, 8, 1)["picked"]["back"] == key(18, BACK, False)


def test_a_failed_search_is_unknown_in_the_history(app):
    _, c, search = app
    search({8: 100}, {18: 70})
    search({}, {}, fail=True)
    last = pick(c, 8, 18)["picked"]["history"][-1]
    assert last["price"] is None and last["unknown"]


def test_flights_that_break_a_rule_say_so_and_are_never_picked_first(app):
    _, c, search = app
    search({8: 50, 12: 120}, {18: 70})
    t = c.get(f"/api/trips/{TRIP}").json()
    t["outbound"] = {"depart_between": ["10:00", None]}
    c.put(f"/api/trips/{TRIP}", json=t)
    f = c.get(URL).json()
    early, noon = f["out"]
    assert early["group"] == "breaks" and "departs 08:00" in early["reasons"][0]
    assert noon["group"] == "fits" and f["picked"]["out"] == noon["key"]


def test_only_the_flight_without_a_carry_on_is_marked(app):
    _, c, search = app
    search({7: 50, 12: 120}, {18: 70})
    t = c.get(f"/api/trips/{TRIP}").json()
    t["prefs"]["carry_on_required"] = True
    c.put(f"/api/trips/{TRIP}", json=t)
    f = c.get(URL, params={"depart": OUT, "ret": BACK, "out": f"F971@{OUT}T07:00"}).json()
    assert [(r["group"], r["needs_fare"]) for r in f["out"]] == [("fare", True), ("fits", False)]
    assert [(r["group"], r["needs_fare"]) for r in f["back"]] == [("fare", False)]  # the departure is what needs it


def test_searches_saved_before_one_way_prices_were_kept_still_work(app):
    paths, c, search = app
    search({8: 100, 16: 150}, {18: 70})
    s = services.open_store(paths)
    with s.db:
        s.db.execute("DELETE FROM leg_prices")
    f = pick(c, 16)
    assert not f["all_priced"] and f["picked"]["history"][0] | {"id": 0, "started_at": ""} == {
        "id": 0, "started_at": "", "price": 220, "airline": None, "unknown": False, "out": None, "back": None}


def test_never_searched_dates_have_no_flights(app):
    _, c, _ = app
    f = c.get(URL).json()
    assert (f["run"], f["out"], f["back"], f["picked"]) == (None, [], [], None)


def test_the_airline_price_and_its_link_come_with_the_pair_it_was_checked_for(app):
    paths, c, search = app
    search({8: 100, 16: 150}, {18: 70})
    s = services.open_store(paths)
    run_id, _, offers = s.latest_run(TRIP)
    o = next(x for x in offers if x.price == 170)
    q = FareQuote(seller="Delta", airline_direct=True, price=175, carry_on=CarryOn.INCLUDED, book="TOKEN")
    for chosen in (q.model_copy(update={"price": 160}), q):  # the newest one counts, in the history too
        s.save_verification(TRIP, run_id, Verification(offer=o, status=VerifyStatus.VERIFIED, checked_at=datetime.now(), tickets=[
            TicketCheck(flights=["DL81", "DL180"], found=True, quotes=[], chosen=chosen)]))
    p = pick(c, 8, 18)["picked"]
    assert p["offers"][0]["check"]["price"] == 175 and not p["offers"][0]["check"]["outdated"]
    assert p["offers"][0]["check"]["book"] == [{"seller": "Delta", "token": "TOKEN", "ticket": 0}] and p["history"][0]["airline"] == 175
    assert pick(c, 16, 18)["picked"]["offers"][0]["check"] is None
    assert "TOKEN" not in c.get(f"/api/trips/{TRIP}/results").text


def test_only_googles_redirect_for_an_airline_fare_becomes_a_link():
    def option(url="https://www.google.com/travel/clk/f", data="u=abc", airline=True):
        return {"together": {"book_with": "Alaska", "airline": airline, "price": 100, "baggage_prices": ["1 free carry-on"],
                             "booking_request": {"url": url, "post_data": data}}}

    def link(**kw):
        return _choose(_quotes({"booking_options": [option(**kw)]}), True)
    assert link().book == "abc"
    assert link(url="https://example.com/clk").book is None and link(data="u=abc&x=1").book is None
    assert _quotes({"booking_options": [option(airline=False)]})[0].book is None


@pytest.fixture
def two_cities(app, monkeypatch):
    """Land in Auckland, fly home from Honolulu, 23 hours behind it. Local times alone put these the wrong way round."""
    _, c, _ = app
    t = c.get(f"/api/trips/{TRIP}").json()
    t |= {"destination": "AKL,HNL"}
    t["prefs"]["other_city_home"] = True
    c.put(f"/api/trips/{TRIP}", json=t)

    def search(leaves, lands):
        """The flight home from Honolulu on the 10th, 9 hours long, with home (Boston) 5 hours ahead."""
        def one_way(self, origin, dest, day, *, max_stops):
            going = origin == "BOS"
            # 20 hours long, and Auckland is 18 hours ahead of Boston: leaves the 8th at 16:00, lands the 10th at 06:00.
            it = (itin(seg("NZ1", "BOS", "AKL", f"{OUT}T16:00", "2038-01-10T06:00"), duration_min=20 * 60) if going
                  else itin(seg("HA2", "HNL", "BOS", leaves, lands), duration_min=9 * 60))
            return SearchOutcome.success(self.name, "one_way", {"origin": origin, "dest": dest}, [offer(it, price=300)])
        monkeypatch.setattr(Priced, "search_one_way", one_way)
        app[2]({}, {})
        return c.get(URL).json()
    return search


def test_a_return_from_another_time_zone_is_compared_in_real_time(two_cities):
    """Lands at noon on the 9th on Boston's clock. Leaving Honolulu at 01:00 on the 10th is 06:00 there, 18 hours later."""
    f = two_cities(f"{BACK}T01:00", f"{BACK}T15:00")
    assert [r["price"] for r in f["back"]] == [600]
    assert f["picked"]["stay_hours"] == 18


def test_the_time_there_comes_with_the_picked_flights(app):
    _, c, search = app
    search({8: 100}, {9: 80, 18: 70})
    assert pick(c, 8, 18)["picked"]["stay_hours"] == 54 and pick(c, 8, 9)["picked"]["stay_hours"] == 45
