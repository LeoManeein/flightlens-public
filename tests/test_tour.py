"""Trips with several stops: which flights are searched, and which plan is cheapest. Routes, flights and prices are invented."""
from datetime import date, datetime, timedelta

import pytest
from conftest import itin, offer, seg
from pydantic import ValidationError
from test_api import env  # noqa: F401

from flightlens import services, tour
from flightlens.config import TripConfig
from flightlens.models import SearchOutcome
from flightlens.search import NOT_SEARCHED, plan_paid

NAME = "west-loop"
URL = f"/api/trips/{NAME}/tour"


def body(*places, origin="BOS", leave="2038-02-06", back="2038-02-18", flex_days=0, any_order=False, home_by="fly", **more) -> dict:
    return {"origin": origin, "destination": "DEN", "dates": {}, "prefs": {"carry_on_required": False},
            "tour": {"leave": leave, "back": back, "flex_days": flex_days, "any_order": any_order, "home_by": home_by, "places": [
                {"place": p, "nights": n, **(rest[0] if rest else {})} for p, n, *rest in places],
                **{k: more.pop(k) for k in ("leave_until", "back_until", "there") if k in more}}, **more}


FIXED = (("DEN", 4), ("SEA", 5), ("MIA", 3))  # exactly the 12 nights there are
LOOP = (("DEN", 4), ("SEA", 3), ("DEN", 3))   # 2 to spare, and home from where it started
FAR = (("LHR", 3), ("EDI", 4))                # 11 nights, because the flight there lands the next day


def make(*places, **more) -> TripConfig:
    return TripConfig(name=NAME, **body(*places, **more))


class Fares:
    """One nonstop at noon and one at 6 PM, $100 and $140. `cheap` sets the price of the noon flight on (from, to, day), `dear`
    leaves out the evening one on a route, `slow` flights from an airport take two days, `both` is what a round trip costs."""
    name = "fake"

    def __init__(self, cheap=None, fail=(), hours=2, noon=12, both=None, slow=None, dear=None):
        self.cheap, self.fail, self.hours, self.noon, self.asked = cheap or {}, set(fail), hours, noon, []
        self.both, self.slow, self.dear = both, slow, dear

    def search_one_way(self, origin, dest, day, *, max_stops):
        self.asked.append((origin, dest, day.isoformat()))
        query = {"origin": origin, "dest": dest, "date": day.isoformat()}
        if (origin, dest, day.isoformat()) in self.fail or "all" in self.fail:
            return SearchOutcome.failure(self.name, "one_way", query, "HTTP 429")
        rows = []
        for hour, price in ((self.noon, self.cheap.get((origin, dest, day.isoformat()), 100)), (18, 140)):
            leaves = datetime.fromisoformat(f"{day}T{hour:02}:00")
            lands = leaves + timedelta(hours=40 if origin == self.slow else self.hours)
            flight = seg(f"DL{hour}{origin[0]}{dest[0]}", origin, dest, leaves.isoformat(), lands.isoformat())
            if hour == self.noon or (origin, dest) != self.dear:
                rows.append(offer(itin(flight), price=price))
        return SearchOutcome.success(self.name, "one_way", query, rows)

    def search_round_trip(self, origin, dest, out, back, *, max_stops, out_leg=None, ret_leg=None, prefs=None):
        self.asked.append((origin, dest, out.isoformat(), back.isoformat()))
        self.legs = out_leg, ret_leg
        if "all" in self.fail or "round" in self.fail:
            return SearchOutcome.failure(self.name, "round_trip", {}, "HTTP 429")
        there, home = ((datetime.fromisoformat(f"{day}T09:00"), a, b) for day, a, b in ((out, origin, dest), (back, dest, origin)))
        legs = [itin(seg(f"UA{n}", a, b, t.isoformat(), (t + timedelta(hours=self.hours)).isoformat()))
                for n, (t, a, b) in enumerate((there, home), 1)]
        return SearchOutcome.success(self.name, "round_trip", {}, [offer(*legs, price=self.both)] if self.both else [])


@pytest.fixture
def app(env, monkeypatch):  # noqa: F811
    paths, c = env

    def search(fares, trip=None, kind="search"):
        if trip:
            assert (r := c.put(f"/api/trips/{NAME}", json=trip)).status_code == 200, r.text
        monkeypatch.setattr(services, "default_provider", lambda: fares)
        monkeypatch.setattr(services, "RETRY_AFTER_S", 0)
        return c.post(f"/api/trips/{NAME}/jobs", json={"kind": kind}).json()
    return c, search


# ---- which flights to search ------------------------------------------------------------------------

def test_the_flights_from_and_to_home_are_searched_with_those_between_the_stops():
    assert [(h.frm, h.to, h.day.isoformat()) for h in tour.searches(make(*FIXED))] == [
        ("BOS", "DEN", "2038-02-06"), ("DEN", "SEA", "2038-02-10"), ("SEA", "MIA", "2038-02-15"), ("MIA", "BOS", "2038-02-18")]


def test_spare_nights_add_days_between_the_stops_and_one_city_adds_the_round_trip():
    t = make(*LOOP)
    found = tour.searches(t)
    assert len(found) == 9 and len(tour.plans(t)) == 6  # home and back, the round trip, 3 days for each of two flights
    assert [h for h in found if h.back] == [(date(2038, 2, 6), "BOS", "DEN", date(2038, 2, 18))]


def test_an_overnight_flight_leaves_a_night_less():
    t = make(("LHR", 3), ("EDI", 4), back="2038-02-14")
    assert [h.day.isoformat() for h in tour.searches(t) if (h.frm, h.to) == ("LHR", "EDI")] == ["2038-02-10"]
    with pytest.raises(ValidationError, match="8 nights, but these dates leave room for 7"):
        make(("LHR", 4), ("EDI", 4), back="2038-02-14")


def test_a_long_trip_is_also_priced_home_through_the_first_city():
    t = make(*FAR)
    assert {p.order for p in tour.plans(t)} == {(0, 1), (0, 1, 0)}
    found = tour.searches(t)
    assert {h.day.day for h in found if (h.frm, h.to) == ("EDI", "LHR")} == {17, 18}
    assert [h.back for h in found if h.back] == [date(2038, 2, 18)]


def test_going_home_through_the_first_city_is_not_tried_on_a_short_trip():
    assert all(not p.through for p in tour.plans(make(*FIXED)))


def test_starting_in_the_first_city_searches_only_the_flights_around_it():
    """For someone who already has the flights to it: Boston, Denver and Seattle in the cheapest order, and back."""
    t = make(("DEN", 5), ("SEA", 5), any_order=True)
    assert {f"{h.frm}-{h.to}" for h in tour.searches(t)} == {"BOS-DEN", "DEN-SEA", "SEA-BOS", "BOS-SEA", "SEA-DEN", "DEN-BOS"}


def test_any_order_keeps_a_city_that_starts_and_ends_the_trip():
    t = make(("DEN", 2), ("SEA", 3), ("MIA", 3), ("DEN", 2), any_order=True)
    assert {p.order for p in tour.plans(t)} == {(0, 1, 2, 3), (0, 2, 1, 3)}


def test_days_that_can_move_are_all_searched():
    t = make(*FIXED, flex_days=1)
    assert {h.day.day for h in tour.searches(t) if h.frm == "BOS"} == {5, 6, 7}
    assert {h.day.day for h in tour.searches(t) if h.to == "BOS"} == {17, 18, 19}


def test_getting_there_yourself_is_not_searched_and_overnight_uses_a_night():
    t = make(("DEN", 4), ("SEA", 4), ("MIA", 3, {"by": "own", "overnight": True}), home_by="own")
    assert [(h.frm, h.to) for h in tour.searches(t)] == [("BOS", "DEN"), ("DEN", "SEA")] and len(tour.plans(t)) == 1


def test_several_airports_are_one_search():
    t = make(("DEN,COS", 4), ("SEA", 8), origin="LGA,JFK")
    assert tour.searches(t)[0][1:3] == ("JFK,LGA", "COS,DEN")


@pytest.mark.parametrize("places, more, why", [
    ((("DEN", 7), ("SEA", 6)), {}, "asked for 13 nights, but these dates leave room for 12"),
    ((("DEN", 12),), {}, "at least 2"),
    ((("DEN", 6), ("DEN", 6)), {}, "in a row"),
    ((("BOS", 6), ("DEN", 6)), {}, "in the city you leave from"),
    (LOOP, {"back": "2038-02-01"}, "before you leave"),
    ((("DEN", 0), ("SEA", 0), ("MIA", 0), ("ORD", 0)), {"any_order": True}, "searches"),
    ((("DEN", 0), ("SEA", 0), ("DEN", 0)), {"back": "2038-12-18"}, "searches"),
    (LOOP, {"back": "2039-03-18"}, "at most a year"),
    (LOOP, {"leave": "0203-01-08"}, "at most a year"),
    (LOOP, {"leave": "0001-01-01", "back": "0001-01-13", "flex_days": 2}, "check the year"),
])
def test_a_plan_that_cannot_work_is_refused_with_the_reason(places, more, why):
    with pytest.raises(ValidationError, match=why):
        make(*places, **more)


def test_old_dates_and_the_first_stop_follow_the_list():
    """Only one of the two ways to say where and when may be in force."""
    b = body(*LOOP) | {"destination": "ORD", "dates": {"pairs": [["2038-01-01", "2038-01-05"]]}, "outbound_dates": ["2038-01-01"]}
    t = TripConfig(name=NAME, **b)
    assert (t.destination, t.dates.pairs, t.outbound_dates) == ("DEN", [], [])


def test_the_number_of_plans_is_known_without_listing_them():
    for t in (make(*LOOP), make(*FAR), make(*FIXED, flex_days=2), make(("DEN", 2), ("SEA", 3), ("MIA", 3), any_order=True),
              make(("DEN", 2), ("SEA", 2, on(9, 11)), ("MIA", 2), leave_until="2038-02-08", back_until="2038-02-20"),
              make(("LHR", 3), ("EDI", 4, on(11, 12)))):
        assert tour._count(t) == len(tour.plans(t))


# ---- a day of its own for each flight --------------------------------------------------------------------

def on(day, until=None, **more) -> dict:
    """The day the flight to this stop leaves, or the first and last it may."""
    return {"day": f"2038-02-{day:02}", **({"day_until": f"2038-02-{until:02}"} if until else {}), **more}


def days_of(t, frm, to) -> set[int]:
    return {h.day.day for h in tour.searches(t) if (h.frm, h.to) == (frm, to) and not h.back}


def test_flights_with_exact_days_are_searched_on_those_days_only():
    """The days settle the nights, so the nights asked for no longer count."""
    t = make(("DEN", 9), ("SEA", 9, on(11)), ("MIA", 9, on(14)))
    assert [(h.frm, h.to, h.day.day) for h in tour.searches(t)] == [
        ("BOS", "DEN", 6), ("DEN", "SEA", 11), ("SEA", "MIA", 14), ("MIA", "BOS", 18)]
    assert [p.nights for p in tour.plans(t)] == [(5, 3, 4)]


def test_each_flight_can_have_a_range_an_exact_day_or_any_day():
    t = make(("DEN", 2), ("SEA", 2, on(9, 11)), ("MIA", 2), leave_until="2038-02-07")
    assert days_of(t, "BOS", "DEN") == {6, 7} and days_of(t, "DEN", "SEA") == {9, 10, 11}
    assert days_of(t, "SEA", "MIA") == set(range(11, 17)) and days_of(t, "MIA", "BOS") == {18}


def test_days_of_a_range_that_leave_too_few_nights_are_not_searched():
    t = make(("DEN", 4), ("SEA", 4, on(8, 12)), ("MIA", 3))
    assert days_of(t, "DEN", "SEA") == {10, 11}
    stays, left_out = tour.outlook(t)
    assert left_out == [date(2038, 2, d) for d in (8, 9, 12)] and stays == [(4, 5), (4, 5), (3, 4)]


def test_an_exact_day_on_one_side_keeps_the_nights_asked_for():
    t = make(("DEN", 4), ("SEA", 3, on(11)), ("MIA", 3))
    assert days_of(t, "SEA", "MIA") == {14, 15} and {p.nights[0] for p in tour.plans(t)} == {5}


def test_going_home_through_the_first_city_keeps_the_days_chosen():
    t = make(("LHR", 3), ("EDI", 4, on(12)))
    assert days_of(t, "LHR", "EDI") == {12} and {p.nights for p in tour.plans(t) if p.through} == {(5, 6, 0)}


def test_a_flight_with_its_own_day_keeps_the_stops_in_order():
    assert not make(("DEN", 4), ("SEA", 4, on(11)), any_order=True).tour.any_order


@pytest.mark.parametrize("places", [
    (("DEN", 4, on(7)), ("SEA", 4)),                # the first flight leaves on `leave`
    (("DEN", 4), ("SEA", 4, on(11, by="own"))),     # not a flight to search
])
def test_a_day_that_means_nothing_is_dropped(places):
    assert all("day" not in p for p in make(*places).to_json()["tour"]["places"])


def test_days_that_are_not_set_are_left_out_of_a_saved_trip():
    """So a version from before them can still read it after a rollback."""
    saved = make(*LOOP).to_json()["tour"]
    assert not {"leave_until", "back_until"} & saved.keys() and set(saved["places"][1]) == {"place", "nights", "by", "overnight"}
    t = make(("DEN", 2), ("SEA", 3, on(11, 12)), leave_until="2038-02-07", back_until="2038-02-19")
    assert TripConfig(**t.to_json()) == t


@pytest.mark.parametrize("places, more, why", [
    ((("DEN", 3), ("SEA", 3, on(5))), {}, "reach Denver on Sat, Feb 6, after your flight to Seattle leaves"),
    ((("DEN", 3), ("SEA", 3, on(20))), {}, "reach Seattle on Sat, Feb 20, after your flight home leaves"),
    ((("DEN", 3), ("SEA", 3, on(7, 8))), {}, "leave 2 nights in Denver, and you asked for at least 3"),
    ((("DEN", 3), ("SEA", 3, on(16, 17))), {}, "leave 2 nights in Seattle, and you asked for at least 3"),
    ((("DEN", 3), ("SEA", 3, on(12, 10))), {}, "ends before it starts"),
    (LOOP, {"leave_until": "2038-02-05"}, "ends before it starts"),
    (LOOP, {"back": "2038-04-18", "back_until": "2038-06-18"}, "at most 31 days"),
    (LOOP, {"back_until": "2039-02-18"}, "at most a year"),
    ((("DEN", 3), ("SEA", 3, {"day": "0203-02-11"})), {}, "check the year"),
    ((("DEN", 0), ("SEA", 0), ("DEN", 0)), {"leave_until": "2038-02-16", "back_until": "2038-02-25"}, "searches"),
])
def test_days_that_cannot_work_are_refused_with_the_reason(places, more, why):
    with pytest.raises(ValidationError, match=why):
        make(*places, **more)


def test_days_either_side_count_toward_the_most_days_a_flight_can_have():
    places = ("DEN", 2), ("SEA", 2)
    assert make(*places, leave="2038-02-01", leave_until="2038-02-27", flex_days=2, back="2038-02-10", any_order=False)
    with pytest.raises(ValidationError, match="at most 31 days"):
        make(*places, leave="2038-02-01", leave_until="2038-02-28", flex_days=2, back="2038-02-10")


def test_the_nights_shown_count_going_home_through_the_first_city():
    t = make(("LHR", 3), ("EDI", 4, on(11, 12)))
    spent = [{p.nights[n] for p in tour.plans(t)} for n in (0, 1)]
    assert any(p.through and p.nights[2] for p in tour.plans(t))
    assert tour.outlook(t)[0] == [(min(n), max(n)) for n in spent]


def test_dates_far_too_short_in_any_order_are_refused_without_trying_every_pair_of_days(monkeypatch):
    """Six stops have 720 orders, and two ranges 961 pairs of days. Together that took seconds after every edit."""
    tried = []
    windows = tour._Way.windows
    monkeypatch.setattr(tour._Way, "windows", lambda *a: tried.append(1) or windows(*a))
    with pytest.raises(ValidationError, match="asked for 72 nights, but these dates leave room for"):
        make(*((c, 12) for c in ("DEN", "SEA", "PHX", "ORD", "MIA", "AUS")), any_order=True, leave="2038-02-01",
             leave_until="2038-03-03", back="2038-03-04", back_until="2038-04-03")
    assert not tried


def test_only_the_days_chosen_are_flown_and_the_cheapest_of_them_wins(app):
    c, search = app
    fares = Fares({("DEN", "SEA", "2038-02-10"): 20, ("DEN", "SEA", "2038-02-13"): 40, ("DEN", "SEA", "2038-02-12"): 90})
    search(fares, body(("DEN", 2), ("SEA", 2, on(11, 13))))
    r = c.get(URL).json()
    assert r["n_plans"] == 3 and r["chosen"]["price"] == 240 and [s["nights"] for s in r["chosen"]["stays"]] == [7, 5]
    assert not any(frm == "DEN" and day == "2038-02-10" for frm, _, day, *_ in fares.asked)


def test_a_stay_set_by_exact_days_is_never_called_short(app):
    c, search = app
    search(Fares(), body(("DEN", 9), ("SEA", 2, on(8))))
    r = c.get(URL).json()
    assert r["chosen"]["price"] == 300 and r["n_short"] == 0 and [s["asked"] for s in r["chosen"]["stays"]] == [0, 0]


def test_times_for_the_first_flight_do_not_reach_a_flight_between_stops_on_one_of_its_days():
    """A trip through home halfway: on February 9 both the first flight and the one from Boston to Miami could leave."""
    t = make(("DEN", 1), ("BOS", 1, on(8)), ("MIA", 2, on(9)), leave_until="2038-02-07", back="2038-02-14",
             there={"depart_between": {"start": "17:00", "end": None}})
    prices = tour.TourPrices.__new__(tour.TourPrices)
    prices.trip = t.model_copy(update={"tour": t.tour.model_copy(update={"leave_until": date(2038, 2, 9)})})
    there, on_the_way = (itin(seg("DL1", "BOS", to, "2038-02-09T12:00", "2038-02-09T14:00")) for to in ("DEN", "MIA"))
    assert prices._times(there) == t.tour.there and prices._times(on_the_way) == t.tour.between


# ---- the cheapest plan -----------------------------------------------------------------------------

def test_the_cheapest_days_win(app):
    c, search = app
    fares = Fares({("DEN", "SEA", "2038-02-11"): 40, ("SEA", "DEN", "2038-02-14"): 50, ("SEA", "DEN", "2038-02-13"): 45})
    job = search(fares, body(*LOOP))
    assert job["status"] == "ok" and len(fares.asked) == 9
    r = c.get(URL).json()
    assert r["chosen"]["price"] == 290 and [s["nights"] for s in r["chosen"]["stays"]] == [5, 3, 4]
    assert r["n_plans"] == 6 and r["highest"] == 400 and [p["price"] for p in r["plans"]] == sorted(p["price"] for p in r["plans"])


def test_a_cheaper_round_trip_replaces_the_first_and_last_flight(app):
    c, search = app
    search(Fares(both=150), body(*LOOP))
    r = c.get(URL).json()["chosen"]
    out, *_, home = r["flights"]
    assert r["price"] == 350 and out["picked"] == home["picked"] and " || " in out["picked"] and (out["side"], home["side"]) == (0, 1)
    alone = next(o for o in home["options"] if len(o["itineraries"]) == 1 and o["price"] == 100)
    r = c.get(URL, params={"pick": [alone["key"]]}).json()["chosen"]  # one of its flights picked alone: two one-ways again
    assert r["price"] == 400 and r["flights"][0]["picked"] != out["picked"]


def test_a_dear_round_trip_is_offered_but_not_used(app):
    c, search = app
    search(Fares(both=300), body(*LOOP))
    r = c.get(URL).json()["chosen"]
    assert r["price"] == 400
    both = next(o for o in r["flights"][0]["options"] if len(o["itineraries"]) == 2)
    r = c.get(URL, params={"pick": [both["key"]]}).json()["chosen"]
    assert r["price"] == 500 and r["flights"][-1]["picked"] == both["key"]


def test_home_through_the_first_city_says_what_it_saves(app):
    c, search = app
    straight = {("EDI", "BOS", "2038-02-18"): 600}
    search(Fares(straight, hours=8, both=150, dear=("EDI", "BOS")), body(*FAR))
    r = c.get(URL).json()["chosen"]
    # Round trip 150, to Edinburgh and back 200. Straight home: 100 + 100 + 600.
    assert r["price"] == 350 and r["saves_through"] == 450 and [s["through"] for s in r["stays"]] == [False, False, True]


def test_a_plan_that_cuts_a_stay_short_never_beats_one_that_does_not(app):
    """The first flight lands two days later, so leaving Denver on the earliest day would lose a night there."""
    c, search = app
    search(Fares({("DEN", "SEA", "2038-02-10"): 10}, slow="BOS"), body(*LOOP))
    r = c.get(URL).json()
    assert r["chosen"]["price"] == 400 and all(s["nights"] >= s["asked"] for p in r["plans"] for s in p["stops"])


def test_plans_left_out_for_cutting_a_stay_short_are_counted(app):
    """They have prices, so "2 of 6 plans" alone would read as if the others had none."""
    c, search = app
    search(Fares(slow="BOS"), body(*LOOP))
    r = c.get(URL).json()
    assert r["n_short"] > 0 and r["n_priced"] + r["n_short"] == r["n_plans"]
    search(Fares())
    assert c.get(URL).json()["n_short"] == 0


def test_a_trip_leaving_from_many_airports_is_priced_once(app, monkeypatch):
    from flightlens.web import api
    c, search = app
    search(Fares(), body(*LOOP) | {"origin": "JFK,LGA,EWR"})
    made, real = [], api.tour_overview
    monkeypatch.setattr(api, "tour_overview", lambda prices: made.append(1) or real(prices))
    assert [a["code"] for a in c.get(f"/api/trips/{NAME}/results").json()["leave_from"]] == ["JFK", "LGA", "EWR"]
    assert len(made) == 1


def test_the_best_plan_in_each_order_is_offered(app):
    c, search = app
    search(Fares({("DEN", "SEA", f"2038-02-{d:02}"): 40 for d in range(9, 18)}), body(("DEN", 5), ("SEA", 5), any_order=True))
    plans = c.get(URL).json()["plans"]
    assert {tuple(s["place"]["code"] for s in p["stops"]) for p in plans} == {("DEN", "SEA"), ("SEA", "DEN")} and len(plans) == 4


def test_choosing_a_plan_and_a_flight_changes_the_total(app):
    c, search = app
    search(Fares(), body(*LOOP))
    other = c.get(URL).json()["plans"][-1]
    r = c.get(URL, params={"plan": other["id"]}).json()
    assert r["chosen"]["id"] == other["id"]
    evening = next(o for o in r["chosen"]["flights"][1]["options"] if o["price"] == 140)
    r = c.get(URL, params={"plan": other["id"], "pick": [evening["key"]]}).json()
    assert r["chosen"]["price"] == 440 and r["chosen"]["flights"][1]["picked"] == evening["key"]


SAME_DAY = (("DEN", 5), ("SEA", 0), ("MIA", 7))


def test_a_same_day_connection_leaves_time_between_the_two_tickets(app):
    """Lands at 3 PM, so the 1 PM flight on is impossible: the 6 PM one is used though it costs more."""
    c, search = app
    search(Fares(noon=13), body(*SAME_DAY))
    r = c.get(URL).json()["chosen"]
    assert [f["price"] for f in r["flights"]] == [100, 100, 140, 100] and r["price"] == 440


def test_a_flight_that_lands_the_next_day_does_not_cut_a_stay_short_when_another_can(app):
    c, search = app
    search(Fares(hours=7), body(*FIXED))  # 6 PM lands at 1 AM
    r = c.get(URL).json()["chosen"]
    assert r["price"] == 400 and [s["nights"] for s in r["stays"]] == [4, 5, 3]
    key = next(o["key"] for o in r["flights"][1]["options"] if o["price"] == 140)
    late = c.get(URL, params={"pick": [key]}).json()["chosen"]
    assert [s["nights"] for s in late["stays"]] == [4, 4, 3]


def test_picked_flights_that_do_not_connect_say_so(app):
    c, search = app
    search(Fares(noon=13), body(*SAME_DAY))
    key = next(o["key"] for o in c.get(URL).json()["chosen"]["flights"][2]["options"] if o["price"] == 100)
    r = c.get(URL, params={"pick": [key]}).json()["chosen"]
    assert r["conflict"] and [f["picked"] for f in r["flights"]][2] == key


# ---- a failed search is unknown --------------------------------------------------------------------

def test_a_failed_search_leaves_its_plans_without_a_price(app):
    c, search = app
    job = search(Fares(fail=[("SEA", "MIA", "2038-02-15")]), body(*FIXED))
    assert job["status"] == "partial"
    r = c.get(URL).json()
    assert r["searches"] == {"total": 4, "failed": 1, "limited": 0, "missing": 0} and r["chosen"]["price"] is None
    assert [f["state"] for f in r["chosen"]["flights"]] == ["ok", "ok", "failed", "ok"]


def test_no_flight_that_fits_is_not_a_failure(app):
    c, search = app
    trip = body(*FIXED)
    trip["prefs"]["exclude_carriers"] = ["DL"]
    search(Fares(), trip)
    r = c.get(URL).json()["chosen"]
    assert r["price"] is None and {f["state"] for f in r["flights"]} == {"none"}
    assert r["flights"][0]["options"][0]["reasons"] == ["excluded carrier DL"]
    assert overview(c)["none_listed"] is False and run_of(c)["none_listed"] is False


def test_a_flight_nobody_lists_is_not_blamed_on_the_rules(app):
    c, search = app
    fares = Fares()
    listed = fares.search_one_way
    fares.search_one_way = lambda origin, dest, day, **kw: listed(origin, dest, day, **kw) if origin != "SEA" else \
        SearchOutcome.success("fake", "one_way", {"origin": origin, "dest": dest, "date": day.isoformat()}, [])
    search(fares, body(*FIXED))
    assert [f["state"] for f in c.get(URL).json()["chosen"]["flights"]] == ["ok", "ok", "empty", "ok"]
    assert overview(c)["none_listed"] is True and run_of(c)["none_listed"] is True


def overview(c):
    return next(t for t in c.get("/api/trips").json() if t["trip"]["name"] == NAME)


def run_of(c):
    return c.get("/api/jobs", params={"trip": NAME}).json()["runs"][0]


def test_editing_the_nights_keeps_what_is_known_and_says_what_is_not(app):
    c, search = app
    search(Fares(), body(*FIXED))
    c.put(f"/api/trips/{NAME}", json=body(("DEN", 4), ("SEA", 4), ("MIA", 4)))
    r = c.get(URL).json()
    assert [f["state"] for f in r["chosen"]["flights"]] == ["ok", "ok", "new", "ok"] and r["searches"]["missing"] == 1


# ---- the rest of the app ----------------------------------------------------------------------------

def test_the_overview_shows_the_cheapest_total(app):
    c, search = app
    search(Fares(), body(("DEN", 4), ("SEA", 3), ("MIA", 3)))
    t = next(t for t in c.get("/api/trips").json() if t["trip"]["name"] == NAME)
    assert t["best"]["price"] == 400 and (t["best"]["depart"], t["best"]["ret"]) == ("2038-02-06", "2038-02-18")
    assert t["tour"] == ["Denver", "Seattle", "Miami"] and t["dates_left"] and [r["price"] for r in t["recent"]] == [400]


def prices_of(c, n: int, **query) -> list[tuple]:
    f = c.get(URL, params=query).json()["chosen"]["flights"][n]
    return [(h["price"], h["airline"], h["unknown"]) for h in f["history"]]


def test_each_flight_shows_what_it_cost_in_every_search(app):
    c, search = app
    hop = ("DEN", "SEA", "2038-02-10")
    search(Fares(cheap={hop: 130}), body(*FIXED))
    search(Fares(fail=[hop]))
    search(Fares(cheap={hop: 90}))
    assert prices_of(c, 1) == [(130, None, False), (None, None, True), (90, None, False)]
    evening = c.get(URL).json()["chosen"]["flights"][1]["options"][1]["key"]
    assert prices_of(c, 1, pick=evening) == [(140, None, False), (None, None, True), (140, None, False)]


def test_a_flight_has_no_history_from_searches_that_did_not_cover_its_day(app):
    c, search = app
    search(Fares(), body(*FIXED))
    search(Fares(), body(("DEN", 3), ("SEA", 6), ("MIA", 3)))
    assert [len(prices_of(c, n)) for n in range(4)] == [2, 1, 2, 2]


def test_a_round_trip_has_one_history_for_both_of_its_flights(app):
    c, search = app
    for both in (170, 150):
        search(Fares(both=both), body(*LOOP))
    flights = c.get(URL).json()["chosen"]["flights"]
    assert flights[0]["picked"] == flights[-1]["picked"] and " || " in flights[0]["picked"]
    assert prices_of(c, 0) == prices_of(c, len(flights) - 1) == [(170, None, False), (150, None, False)]


class LastAirport(Fares):
    """Answers a search of several airports with flights at the last one listed."""
    def search_one_way(self, origin, dest, day, *, max_stops):
        out = super().search_one_way(origin.split(",")[-1], dest.split(",")[-1], day, max_stops=max_stops)
        return out.model_copy(update={"query": {"origin": origin, "dest": dest, "date": day.isoformat()}})


def test_a_flight_keeps_its_history_when_a_stop_gets_another_airport(app):
    c, search = app
    hop = ("DEN", "SEA", "2038-02-10")
    search(Fares(cheap={hop: 130}), body(*FIXED))
    search(Fares(fail=[hop]))
    search(LastAirport(), body(("COS,DEN", 4), ("SEA", 5), ("MIA", 3)))
    assert prices_of(c, 1) == [(130, None, False), (None, None, True), (100, None, False)]


def test_a_flight_from_an_added_airport_has_no_history_before_it(app):
    c, search = app
    search(Fares(), body(("COS", 4), ("SEA", 5), ("MIA", 3)))
    search(LastAirport(), body(("COS,DEN", 4), ("SEA", 5), ("MIA", 3)))
    assert prices_of(c, 1) == [(100, None, False)]


def on_globe(c) -> list[tuple[str, bool]]:
    t = next(t for t in c.get("/api/trips").json() if t["trip"]["name"] == NAME)
    assert all(p["lat"] is not None and p["lon"] is not None for p in t["path"])
    return [(p["code"], p["own"]) for p in t["path"]]


def test_the_globe_gets_every_stop_in_the_order_of_the_cheapest_plan(app):
    c, search = app
    trip = body(("DEN", 3), ("SEA", 3), ("MIA", 3), any_order=True)
    c.put(f"/api/trips/{NAME}", json=trip)
    assert [p for p, _ in on_globe(c)] == ["BOS", "DEN", "SEA", "MIA", "BOS"]  # not searched yet: as entered
    days = [f"2038-02-{d:02}" for d in range(6, 19)]
    search(Fares(cheap={(a, b, d): 10 for a, b in (("BOS", "SEA"), ("SEA", "MIA"), ("MIA", "DEN")) for d in days}), trip)
    assert on_globe(c) == [(p, False) for p in ("BOS", "SEA", "MIA", "DEN", "BOS")]


def test_the_globe_knows_which_parts_are_not_flown(app):
    c, _ = app
    c.put(f"/api/trips/{NAME}", json=body(("DEN", 4), ("SEA", 3, {"by": "own"}), ("MIA", 3), home_by="own"))
    assert on_globe(c) == [("BOS", False), ("DEN", False), ("SEA", True), ("MIA", False), ("BOS", True)]


def test_an_unsearched_trip_is_new_not_failed(app):
    c, _ = app
    c.put(f"/api/trips/{NAME}", json=body(*LOOP))
    t = next(t for t in c.get("/api/trips").json() if t["trip"]["name"] == NAME)
    assert t["best"] is None and t["dates"] == {"total": 0, "failed": 0} and t["dates_left"]
    r = c.get(URL).json()
    assert r["run"] is None and r["searches"]["missing"] == 9


def test_history_follows_the_total(app):
    c, search = app
    trip = body(*FIXED)
    search(Fares({("DEN", "SEA", "2038-02-10"): 60}), trip)
    search(Fares(fail=["all"]))
    search(Fares())
    runs = c.get(f"/api/trips/{NAME}/history").json()["runs"]
    assert [(r["best_price"], r["failed"]) for r in runs] == [(360, False), (None, True), (400, False)]


def test_the_activity_page_tells_what_the_run_found(app):
    c, search = app
    search(Fares(), body(*LOOP))
    run = c.get("/api/jobs", params={"trip": NAME}).json()["runs"][0]
    assert (run["dates_total"], run["dates_failed"], run["price"]) == (9, 0, 400)
    assert run["cities"] == ["Denver", "Seattle"]  # its name there: the first city alone would be another trip


def test_searches_before_the_stops_were_added_stay_out(app):
    c, search = app
    one = body(*LOOP) | {"tour": None, "destination": "SEA", "origin": "DEN", "dates": {"pairs": [["2038-02-10", "2038-02-14"]]}}
    fares = Fares()
    fares.search_round_trip = lambda *a, **k: SearchOutcome.success("fake", "round_trip", {}, [])
    search(fares, one)
    c.put(f"/api/trips/{NAME}", json=body(("DEN", 4), ("SEA", 8)))
    assert c.get(URL).json()["run"] is None
    search(Fares())
    c.put(f"/api/trips/{NAME}", json=one)
    assert c.get(f"/api/trips/{NAME}/results").json()["pairs"]  # and the other way round


def test_a_friends_limit_covers_whole_plans_first():
    t = make(*LOOP)
    plan = plan_paid(t, 4, today=date(2038, 1, 1))
    assert plan.needs == 10 and plan.uses == 4 and plan.covered == 1 and plan.dates == 6  # a round trip takes 2
    assert plan_paid(t, 3, today=date(2038, 1, 1)).covered == 0
    almost, whole = (plan_paid(t, n, today=date(2038, 1, 1)) for n in (9, 10))
    assert (almost.uses, almost.covered, almost.round_trips) == (8, 6, False) and (whole.uses, whole.round_trips) == (10, True)


def test_flights_left_out_by_the_limit_are_not_failures(app):
    c, _ = app
    from flightlens.search import run_trip_search
    c.put(f"/api/trips/{NAME}", json=body(*LOOP))
    t = make(*LOOP)
    res = run_trip_search(t, Fares(), services.CarryOnRules(), today=date(2038, 1, 1), plan=plan_paid(t, 4, today=date(2038, 1, 1)))
    assert sum(o.error == NOT_SEARCHED for o in res.outcomes) == 5


def test_the_form_is_told_what_a_plan_would_search(app):
    c, _ = app
    form = {k: v for k, v in body(*LOOP).items() if k in ("origin", "tour")}
    assert c.post("/api/tour-plan", json=form).json() == {"searches": 9, "paid": 10, "plans": 6, "nights": 12, "spare": 2, "problem": None,
                                                           "stays": [[4, 6], [3, 5], [3, 5]], "left_out": []}
    form["tour"]["places"][0]["nights"] = 9
    r = c.post("/api/tour-plan", json=form).json()
    assert r["spare"] == -3 and "asked for 15 nights" in r["problem"] and r["stays"] is None
    form["tour"]["places"] = [{"place": "DEN", "nights": 4}, {"place": "SEA", "nights": 2, "day": "2038-02-09", "day_until": "2038-02-10"}]
    r = c.post("/api/tour-plan", json=form).json()
    assert r["stays"] == [[4, 4], [8, 8]] and r["left_out"] == ["2038-02-09"] and r["problem"] is None


def test_a_half_typed_year_is_answered_at_once(app):
    """The browser sends 0002, 0020 and 0203 while 2038 is typed. Counting every day since then kept the server busy."""
    import time
    c, _ = app
    form = {k: v for k, v in body(*LOOP, leave="0020-01-08", flex_days=2).items() if k in ("origin", "tour")}
    before = time.perf_counter()
    assert "at most a year" in c.post("/api/tour-plan", json=form).json()["problem"]
    assert time.perf_counter() - before < 1


def test_counting_stops_once_there_are_too_many_searches():
    t = TripConfig.model_construct(origin="BOS", tour=make(("DEN", 0), ("SEA", 0)).tour.model_copy(update={"back": date(2038, 12, 18)}))
    assert len(tour.searches(t, most=60)) == 61 and len(tour.searches(t)) > 300


def one(c) -> dict:
    return next(t for t in c.get("/api/trips").json() if t["trip"]["name"] == NAME)


def test_past_searches_say_what_they_did_after_the_trip_is_edited(app):
    c, search = app
    search(Fares(), body(*FIXED))
    search(Fares(fail=["all"]))
    single = {**body(*FIXED), "tour": None, "dates": {"pairs": [["2038-02-06", "2038-02-18"]]}}
    for edited in (body(*FIXED, leave="2038-05-06", back="2038-05-18"), single):
        assert c.put(f"/api/trips/{NAME}", json=edited).status_code == 200
        failed, ok = c.get("/api/jobs", params={"trip": NAME}).json()["runs"]
        assert all(r["dates_total"] == 4 and r["price"] is None and r["tour"] for r in (failed, ok))
        assert (failed["dates_failed"], ok["dates_failed"]) == (4, 0)
        assert ok["edited"]  # what it found can't be worked out any more, which isn't "nothing fits"
    c.delete(f"/api/trips/{NAME}")
    assert [r["dates_total"] for r in c.get("/api/jobs", params={"trip": NAME}).json()["runs"]] == [4, 4]


def test_a_search_that_found_nothing_that_fits_is_not_called_edited(app):
    c, search = app
    search(Fares(), body(*FIXED) | {"prefs": {"carry_on_required": False, "max_duration_hours": 1}})
    r = c.get("/api/jobs", params={"trip": NAME}).json()["runs"][0]
    assert r["price"] is None and not r["edited"]


def test_a_trip_that_has_left_has_no_best_price_and_is_not_confirmed(app, seller, monkeypatch):
    from flightlens import summary

    class Later(date):
        @classmethod
        def today(cls):
            return cls(2038, 3, 1)
    c, search = app
    search(Fares(), body(*FIXED) | {"target_price": 500})
    assert one(c)["best"]["price"] == 400
    for m in (tour, summary, services):
        monkeypatch.setattr(m, "date", Later)
    t = one(c)
    assert t["best"] is None and not t["dates_left"] and t["dates"]["total"] == 0
    search(Fares(), kind="verify")
    assert seller[0] == []


def test_the_owner_never_sees_any_stop_of_a_friends_trip():
    text = services.without_trip(make(("DEN", 4), ("SEA,PAE", 5), ("MIA", 3)), "no route from BOS or DEN to PAE,SEA or MIA")
    assert not any(code in text for code in ("BOS", "DEN", "SEA", "PAE", "MIA"))


def test_a_failed_round_trip_is_unknown_and_says_so(app):
    c, search = app
    job = search(Fares(fail=["round"]), body(*LOOP))
    r = c.get(URL).json()
    assert job["status"] == "partial" and r["searches"]["failed"] == 1 and r["chosen"]["price"] == 400


# ---- confirming with the airlines, and alerts -------------------------------------------------------

@pytest.fixture
def seller(app, monkeypatch):
    """Airlines ask $20 more than the search said, except on the flights in `down`."""
    from types import SimpleNamespace

    from test_api import _checked
    asked, down, fake = [], set(), SimpleNamespace(calls=0, cache_hits=0)

    def verify(o, client, *_, **__):
        asked.append(o)
        client.calls += 2
        if o.itineraries[0].origin in down:
            return _checked(o, o.price, "Main").model_copy(update={"status": "source_error", "error": "HTTP 500"})
        return _checked(o, o.price + 20, "Main").model_copy(update={"checked_at": datetime.now()})
    monkeypatch.setattr(services, "serpapi_key", lambda paths: "test-key")
    monkeypatch.setattr(services, "serp_client", lambda *args: fake)
    monkeypatch.setattr(services, "verify_offer", verify)
    monkeypatch.setattr(services, "reconcile_provider_usage", lambda *args: None)
    return asked, down


def test_confirming_asks_about_every_flight_of_the_cheapest_plan(app, seller):
    c, search = app
    trip = body(*FIXED) | {"monitor": {"verify_top": 1}}
    search(Fares(), trip, kind="track")
    asked, _ = seller
    assert [(o.itineraries[0].origin, o.itineraries[0].destination) for o in asked] == [
        ("BOS", "DEN"), ("DEN", "SEA"), ("SEA", "MIA"), ("MIA", "BOS")]
    r = c.get(URL).json()["chosen"]
    assert r["price"] == 480 and all(f["options"][0]["check"]["price"] == 120 for f in r["flights"])
    t = next(t for t in c.get("/api/trips").json() if t["trip"]["name"] == NAME)
    assert t["best"]["price"] == 480 and t["best"]["confirmed"]
    assert prices_of(c, 0) == [(100, 120, False)]


def test_a_confirmed_flight_is_not_swapped_for_a_cheaper_unconfirmed_one(app, seller):
    """The airline asks $160 for the $140 one, and the other costs $150 in the search: what was paid for stays on screen."""
    c, search = app
    trip = body(*FIXED)
    noon = {("DEN", "SEA", "2038-02-10"): 150}
    search(Fares(noon), trip, kind="track")
    leg = c.get(URL).json()["chosen"]["flights"][1]
    assert leg["price"] == 160 and leg["picked"].startswith("DL18") and min(o["price"] for o in leg["options"]) == 150


def test_a_round_trip_is_confirmed_once(app, seller):
    c, search = app
    search(Fares(both=150), body(("DEN", 5), ("SEA", 4), ("DEN", 3)), kind="track")
    assert sorted(len(o.itineraries) for o in seller[0]) == [1, 1, 2]
    r = c.get(URL).json()["chosen"]
    assert r["price"] == 410 and r["flights"][0]["price"] == 170  # each of the three tickets costs $20 more
    assert next(t for t in c.get("/api/trips").json() if t["trip"]["name"] == NAME)["best"]["confirmed"]


def test_the_history_shows_the_newest_airline_price_of_a_search(app, seller, monkeypatch):
    c, search = app
    search(Fares(), body(*FIXED), kind="track")
    from test_api import _checked
    monkeypatch.setattr(services, "verify_offer", lambda o, *_, **__: _checked(o, o.price + 40, "Main").model_copy(
        update={"checked_at": datetime.now()}))
    search(Fares(), kind="verify")
    assert c.get(URL).json()["chosen"]["flights"][0]["price"] == 140 and prices_of(c, 0) == [(100, 140, False)]


class NoBag(Fares):
    """The flights from Denver are on an airline whose lowest fare has no carry-on."""
    def search_one_way(self, origin, dest, day, *, max_stops):
        out = super().search_one_way(origin, dest, day, max_stops=max_stops)
        return SearchOutcome.model_validate_json(out.model_dump_json().replace('"DL', '"F9')) if origin == "DEN" else out


def test_a_flight_that_needs_a_dearer_fare_for_the_carry_on_is_confirmed_too(app, seller):
    """No total by search price, because the lowest fare breaks the rule. The airline has one that doesn't."""
    c, search = app
    search(NoBag(), body(*FIXED) | {"prefs": {"carry_on_required": True}})
    assert c.get(URL).json()["chosen"]["price"] is None
    search(NoBag(), kind="verify")
    assert [o.itineraries[0].origin for o in seller[0]] == ["BOS", "DEN", "SEA", "MIA"]
    assert c.get(URL).json()["chosen"]["price"] == 480


def test_the_next_flight_is_asked_about_when_the_airline_has_no_fare_with_a_carry_on(app, seller, monkeypatch):
    c, search = app
    ask, asked = services.verify_offer, []

    def verify(o, *args, **more):
        asked.append(o.itineraries[0].segments[0].code)
        if o.itineraries[0].segments[0].code.startswith("F912"):
            return ask(o, *args, **more).model_copy(update={"status": "no_qualifying_fare", "tickets": []})
        return ask(o, *args, **more)
    monkeypatch.setattr(services, "verify_offer", verify)
    search(NoBag(), body(*FIXED) | {"prefs": {"carry_on_required": True}})
    search(NoBag(), kind="verify")
    search(NoBag(), kind="verify")
    assert [f for f in asked if f.startswith("F9")] == ["F912DS", "F918DS"]
    assert c.get(URL).json()["chosen"]["price"] == 520


def test_a_fare_confirmed_without_a_carry_on_does_not_count_once_one_is_needed(app, seller, monkeypatch):
    c, search = app
    ask = services.verify_offer

    def verify(o, *args, **more):
        v = ask(o, *args, **more)
        bare = v.tickets[0].chosen.model_copy(update={"carry_on": "excluded"})
        return v.model_copy(update={"tickets": [v.tickets[0].model_copy(update={"quotes": [bare], "chosen": bare})]})
    monkeypatch.setattr(services, "verify_offer", verify)
    search(NoBag(), body(*FIXED), kind="track")
    assert c.get(URL).json()["chosen"]["price"] == 480 and prices_of(c, 0) == [(100, 120, False)]
    c.put(f"/api/trips/{NAME}", json=body(*FIXED) | {"prefs": {"carry_on_required": True}})
    assert prices_of(c, 0) == [(100, None, False)]
    r = c.get(URL).json()["chosen"]
    assert r["price"] is None and r["flights"][1]["price"] != 120
    assert r["flights"][0]["price"] == 100 and not r["flights"][0]["options"][0]["check"]  # what that airline asks with one is unknown


def test_a_small_limit_confirms_the_rest_next_time(app, seller):
    c, search = app
    search(Fares(), body(*FIXED) | {"monitor": {"verify_top": 1, "max_calls_per_run": 4}})
    for _ in range(2):
        search(Fares(), kind="verify")
    assert [o.itineraries[0].origin for o in seller[0]] == ["BOS", "DEN", "SEA", "MIA"]
    assert one(c)["best"]["confirmed"]


def test_activity_counts_confirmed_flights_instead_of_pricing_the_first_city(app, seller):
    c, search = app
    seller[1].add("SEA")
    search(Fares({("SEA", "MIA", "2038-02-15"): 50}), body(*FIXED))
    search(Fares(), kind="verify")
    r = c.get("/api/jobs", params={"trip": NAME}).json()["runs"][0]
    assert r["tour"] and (r["checked"], r["checks_failed"], r["tickets_confirmed"]) == (4, 1, 3)
    assert r["one_way_confirmed"] is None and r["confirmed_price"] is None


def test_confirming_again_asks_about_the_plan_now_on_top(app, seller):
    """The airlines ask more for the cheapest plan, so another one takes its place on the page."""
    c, search = app
    search(Fares({("DEN", "SEA", "2038-02-10"): 95}), body(("DEN", 4), ("SEA", 7)) | {"monitor": {"verify_top": 1}})
    search(Fares(), kind="verify")
    top = c.get(URL).json()["chosen"]
    assert top["flights"][1]["day"] == "2038-02-11" and not one(c)["best"]["confirmed"]
    search(Fares(), kind="verify")
    assert "2038-02-11" in [o.itineraries[0].depart.date().isoformat() for o in seller[0][3:]]
    assert one(c)["best"]["confirmed"]


def test_the_page_knows_whether_there_is_anything_to_confirm(app, seller):
    c, search = app
    search(Fares(fail=[("DEN", "SEA", "2038-02-10")]), body(*FIXED))
    assert not c.get(URL).json()["confirmable"]
    search(NoBag(), body(*FIXED) | {"prefs": {"carry_on_required": True}})  # no total, but a dearer fare may fit
    r = c.get(URL).json()
    assert r["chosen"]["price"] is None and r["confirmable"]


def test_an_earlier_search_keeps_the_price_it_found_once_a_day_has_passed(app, monkeypatch):
    class Later(date):
        @classmethod
        def today(cls):
            return cls(2038, 2, 6)
    c, search = app
    search(Fares({("BOS", "DEN", "2038-02-05"): 40}), body(*FIXED, flex_days=1))
    monkeypatch.setattr(tour, "date", Later)
    assert c.get(f"/api/trips/{NAME}/history").json()["runs"][0]["best_price"] == 340
    assert c.get("/api/jobs", params={"trip": NAME}).json()["runs"][0]["price"] == 340
    assert c.get(URL).json()["chosen"]["price"] == 400  # that day can't be flown any more


def test_the_activity_page_works_out_each_search_once(app, monkeypatch):
    c, search = app
    search(Fares(), body(*FIXED))
    for _ in range(3):
        search(Fares())
    priced, best = [], tour.TourPrices.best
    monkeypatch.setattr(tour.TourPrices, "best", lambda self, run=None, **more: priced.append(run.id) or best(self, run, **more))
    assert [r["price"] for r in c.get("/api/jobs").json()["runs"]] == [400] * 4
    assert len(priced) == len(set(priced)) == 4


def test_one_listed_search_does_not_read_the_whole_history(app, monkeypatch):
    from flightlens.web import api
    c, search = app
    monkeypatch.setattr(api, "RECENT_RUNS", 1)
    search(Fares(), body(*FIXED))
    for _ in range(3):
        search(Fares())
    seen, load = [], tour.TourPrices._load
    monkeypatch.setattr(tour.TourPrices, "_load", lambda self, *a: seen.append(got := load(self, *a)) or got)
    r = c.get("/api/jobs?limit=1").json()["runs"][0]
    assert (r["price"], r["previous_price"]) == (400, 400) and [len(x) for x in seen] == [2]


class TwoHomes(Fares):
    """The cheap flights leave from LaGuardia and land at Kennedy. The evening ones use the other airport."""
    def search_one_way(self, origin, dest, day, *, max_stops):
        got = super().search_one_way(origin, dest, day, max_stops=max_stops)
        rows = []
        for o in got.offers:
            s, noon = o.itineraries[0].segments[0], o.itineraries[0].depart.hour == 12
            a, b = ("LGA" if noon else "JFK") if "," in origin else origin, ("JFK" if noon else "LGA") if "," in dest else dest
            rows.append(offer(itin(s.model_copy(update={"origin": a, "destination": b})), price=o.price))
        return got.model_copy(update={"offers": rows})


def test_flying_home_to_the_airport_the_trip_left_from(app):
    c, search = app
    trip = body(*FIXED, origin="JFK,LGA")

    def ends():
        v = c.get(URL).json()["chosen"]
        out, home = (next(o for o in f["options"] if o["key"] == f["picked"])["itineraries"][0]
                     for f in (v["flights"][0], v["flights"][-1]))
        return v["price"], out["origin"], home["destination"]
    search(TwoHomes(), trip)
    assert ends() == (400, "LGA", "JFK")
    c.put(f"/api/trips/{NAME}", json=trip | {"prefs": {"carry_on_required": False, "same_home_airport": True}})
    price, out, home = ends()
    assert price == 440 and out == home and one(c)["best"]["price"] == 440
    flights = c.get(URL).json()["chosen"]["flights"]
    picks = [flights[0]["options"][0]["key"], flights[-1]["options"][0]["key"]]  # chosen by hand, so kept
    assert c.get(URL, params={"pick": picks}).json()["chosen"]["price"] == 400


def test_no_flight_home_to_the_right_airport_is_no_total(app):
    class OneWay(TwoHomes):
        def search_one_way(self, *a, **k):
            got = super().search_one_way(*a, **k)
            return got.model_copy(update={"offers": got.offers[:1]})
    c, search = app
    search(OneWay(), body(*FIXED, origin="JFK,LGA") | {"prefs": {"carry_on_required": False, "same_home_airport": True}})
    v = c.get(URL).json()["chosen"]
    assert v["price"] is None and not v["conflict"] and v["flights"][-1]["picked"] is None and v["flights"][-1]["state"] == "ok"


@pytest.mark.parametrize("command", ["search", "verify"])
def test_the_command_line_leaves_these_trips_to_the_dashboard(command, tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from flightlens import cli
    monkeypatch.setenv("FLIGHTLENS_HOME", str(tmp_path))
    services.open_store(services.Paths(tmp_path)).save_trip(make(*FIXED))
    r = CliRunner().invoke(cli.app, [command, NAME])
    assert r.exit_code == 2 and "several stops" in r.output


def test_a_total_with_one_unconfirmed_flight_is_not_confirmed(app, seller):
    c, search = app
    seller[1].add("SEA")
    search(Fares(), body(*FIXED), kind="search")
    assert search(Fares(), kind="verify")["status"] == "partial"
    t = next(t for t in c.get("/api/trips").json() if t["trip"]["name"] == NAME)
    assert t["best"]["price"] == 460 and not t["best"]["confirmed"]


def test_a_trip_without_stops_is_saved_as_before():
    """After a rollback, the version before this one must still be able to read it."""
    t = make(*LOOP)
    assert "tour" in t.to_json()
    assert "tour" not in TripConfig(name="x", origin="BOS", destination="DEN", dates={}).to_json()


# ---- when flights leave and land ---------------------------------------------------------------------

EVENING, NIGHT = {"depart_between": {"start": "17:00", "end": None}}, {"arrive_between": {"start": None, "end": "15:00"}}


def timed(*places, **times) -> dict:
    b = body(*places)
    return b | {"tour": b["tour"] | times}


def picked(c) -> list[str]:
    """The hour each flight of the best plan leaves."""
    flights = c.get(URL).json()["chosen"]["flights"]
    return [next(o for o in f["options"] if o["key"] == f["picked"])["itineraries"][0]["depart"][11:13] for f in flights]


@pytest.mark.parametrize("part, hours, price", [("there", ["18", "12", "12", "12"], 440), ("between", ["12", "18", "18", "12"], 480),
                                                ("home", ["12", "12", "12", "18"], 440)])
def test_each_time_limit_covers_only_its_own_flights_and_needs_no_new_search(app, part, hours, price):
    c, search = app
    search(Fares(), body(*FIXED))
    assert picked(c) == ["12"] * 4 and one(c)["best"]["price"] == 400
    c.put(f"/api/trips/{NAME}", json=timed(*FIXED, **{part: EVENING}))
    assert picked(c) == hours and one(c)["best"]["price"] == price


def test_no_flight_at_the_right_time_is_not_a_failure_and_says_why(app):
    c, search = app
    search(Fares(), timed(*FIXED, home={"depart_between": {"start": "20:00", "end": None}}))
    v = c.get(URL).json()
    assert v["chosen"]["price"] is None and v["chosen"]["flights"][-1]["state"] == "none" and v["searches"]["failed"] == 0
    assert "departs 12:00, outside 20:00" in v["chosen"]["flights"][-1]["options"][0]["reasons"][0]


def test_a_round_trip_keeps_to_the_times_and_is_searched_with_them(app):
    c, search = app
    fares = Fares(both=50)  # leaves at 9 both ways
    search(fares, timed(*LOOP, home=NIGHT))
    assert one(c)["best"]["price"] == 250 and fares.legs[1].arrive_between.end.hour == 15
    c.put(f"/api/trips/{NAME}", json=timed(*LOOP, there=EVENING))
    assert one(c)["best"]["price"] == 440


def test_a_flight_can_be_asked_to_land_the_day_it_leaves(app):
    c, search = app
    search(Fares(hours=8), timed(*FIXED, there=EVENING))
    assert one(c)["best"]["price"] == 440
    c.put(f"/api/trips/{NAME}", json=timed(*FIXED, there=EVENING | {"arrive_same_day": True}))
    assert one(c)["best"] is None


def test_times_are_saved_only_when_set_so_older_versions_and_totals_stay_the_same():
    assert not {"there", "between", "home"} & make(*FIXED).to_json()["tour"].keys()
    kept = TripConfig(name=NAME, **timed(*FIXED, home=NIGHT)).to_json()["tour"]
    assert kept["home"]["arrive_between"] == {"start": None, "end": "15:00:00"} and "there" not in kept


def test_times_left_from_when_the_trip_was_one_stay_do_not_count(app):
    c, search = app
    search(Fares(), body(*FIXED) | {"outbound": EVENING, "return": EVENING})
    assert one(c)["best"]["price"] == 400


def test_loosened_times_say_that_the_round_trip_has_not_been_searched(app):
    """The round trip is searched with the limits, so one outside them was never seen: its price is unknown."""
    c, search = app
    search(Fares(both=50), timed(*LOOP, there=EVENING, home=NIGHT))
    missing = lambda: c.get(URL).json()["searches"]["missing"]  # noqa: E731
    assert missing() == 0
    for looser in ({"there": EVENING}, {"home": NIGHT}, {"there": {"depart_between": {"start": "16:00", "end": None}}, "home": NIGHT}):
        c.put(f"/api/trips/{NAME}", json=timed(*LOOP, **looser))
        assert missing() == 1
    c.put(f"/api/trips/{NAME}", json=timed(*LOOP, there={"depart_between": {"start": "18:00", "end": None}}, home=NIGHT))
    assert missing() == 0  # stricter: what was found is only judged again
    search(Fares(both=50), timed(*LOOP))
    assert missing() == 0


def test_passing_through_home_halfway_uses_the_limit_between_stops(app):
    c, search = app
    search(Fares(), timed(("DEN", 4), ("BOS", 5), ("SEA", 3), there=EVENING, home=EVENING))
    assert picked(c) == ["18", "12", "12", "18"]
    c.put(f"/api/trips/{NAME}", json=timed(("DEN", 4), ("BOS", 5), ("SEA", 3), between=EVENING))
    assert picked(c) == ["12", "18", "18", "12"]


def test_a_time_limit_without_a_time_is_no_limit():
    nothing = {"depart_between": {"start": None, "end": None}}
    assert "there" not in TripConfig(name=NAME, **timed(*FIXED, there=nothing)).to_json()["tour"]
