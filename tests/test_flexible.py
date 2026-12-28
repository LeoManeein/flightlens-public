"""Flexible dates: which trips a form asks for, when they are few enough to search in full, and picking them by price estimate."""
import json
from datetime import date, timedelta

import pytest

from flightlens import flexible
from flightlens.config import DateSpec, TripConfig, TripPrefs
from flightlens.dates import expand_date_pairs, possible
from flightlens.workdays import WorkCalendar

TODAY = date(2038, 1, 4)  # a Monday
CAL = WorkCalendar(country="US")


def spec(**flex) -> DateSpec:
    more = {k: flex.pop(k) for k in ("start", "end", "patterns", "pairs", "exclude_dates", "extend_through_holidays") if k in flex}
    return DateSpec.model_validate({"flex": flex, **more})


def trip(dates: DateSpec, **more) -> TripConfig:
    return TripConfig(name="t", origin="BOS", destination="DEN", dates=dates, **more)


def test_a_trip_without_flexible_dates_saves_as_before():
    """An older version, after a rollback, refuses fields it doesn't know."""
    assert "flex" not in trip(DateSpec()).to_json()["dates"]


def test_wednesday_to_wednesday_in_chosen_months():
    found = possible(spec(nights=[7, 7], months=["2038-02", "2038-05"], leave_on=["wed"]), TODAY, CAL)
    assert found[0] == (date(2038, 2, 3), date(2038, 2, 10)) and found[-1] == (date(2038, 5, 26), date(2038, 6, 2))
    assert {d.month for d, _ in found} == {2, 5} and all(d.weekday() == r.weekday() == 2 for d, r in found)


def test_a_range_of_nights_with_a_day_to_come_home():
    found = possible(spec(nights=[13, 16], start="2038-08-01", end="2038-08-31", home_on=["sun"]), TODAY, CAL)
    assert found and all(r.weekday() == 6 and 13 <= (r - d).days <= 16 for d, r in found)


def test_one_way_days_have_no_return():
    found = possible(spec(one_way=True, months=["2038-03"], leave_on=["fri", "sat"], exclude_dates=["2038-03-05"]), TODAY, CAL)
    assert found[0] == (date(2038, 3, 6), None) and all(d.weekday() in (4, 5) for d, _ in found)


def test_weekends_can_be_left_out():
    fri_sun = [{"depart": "fri", "return": "sun"}, {"depart": "thu", "return": "sun"}]
    dates = spec(months=["2038-02"], patterns=fri_sun, skip_weeks=["2038-02-01", "2038-02-08", "2038-02-15"], extend_through_holidays=False)
    assert expand_date_pairs(dates, TODAY, CAL) == [(date(2038, 2, 25), date(2038, 2, 28)), (date(2038, 2, 26), date(2038, 2, 28))]


def test_past_days_are_never_offered():
    assert possible(spec(one_way=True, months=["2038-01"]), TODAY, CAL)[0] == (TODAY, None)


@pytest.mark.parametrize(("flex", "friend", "few"), [
    ({"nights": [14, 14], "months": ["2038-08"], "leave_on": ["sat"]}, False, True),   # 4 trips
    ({"nights": [14, 14], "months": ["2038-08"]}, False, False),                        # 31 trips on 45 days is over 60 searches
    ({"nights": [60, 60], "start": "2038-06-01", "end": "2038-06-03"}, False, True),    # 3 trips over 31 nights
    ({"nights": [60, 60], "start": "2038-06-01", "end": "2038-06-04"}, False, False),
    ({"nights": [7, 7], "start": "2038-06-01", "end": "2038-06-03"}, True, True),
    ({"nights": [7, 7], "start": "2038-06-01", "end": "2038-06-04"}, True, False),
    ({"one_way": True, "months": ["2038-06"]}, False, True),
    ({"one_way": True, "months": ["2038-06", "2038-07"]}, False, False),                # 61 days
    ({"one_way": True, "start": "2038-06-01", "end": "2038-06-12"}, True, True),
    ({"one_way": True, "start": "2038-06-01", "end": "2038-06-13"}, True, False),
    ({"one_way": True, "start": "2038-06-01", "end": "2038-06-13", "all": True}, True, True),
])
def test_when_every_trip_is_searched(flex, friend, few):
    t = flexible.settle(trip(spec(**flex)), friend, CAL, TODAY)
    assert t.dates.flex.estimate is not few
    if few:
        found = possible(t.dates, TODAY, CAL)
        assert [(d, None) for d in t.outbound_dates] == found if t.dates.flex.one_way else t.dates.pairs == found


def test_only_the_chosen_trips_are_searched_when_there_are_many():
    picked = [[date(2038, 8, 3), date(2038, 8, 17)], [date(2038, 9, 3), date(2038, 9, 17)]]
    t = flexible.settle(trip(spec(nights=[14, 14], months=["2038-08"], pairs=picked)), False, CAL, TODAY)
    assert expand_date_pairs(t.dates, TODAY, CAL) == [(date(2038, 8, 3), date(2038, 8, 17))]  # September isn't asked for


def test_too_many_choices_are_refused():
    days = [date(2038, 8, 1) + timedelta(days=i) for i in range(4)]
    with pytest.raises(ValueError, match="up to 3"):
        flexible.settle(trip(spec(nights=[14, 14], months=["2038-08"], pairs=[[d, d + timedelta(days=14)] for d in days])),
                        True, CAL, TODAY)


def test_a_one_way_trip_drops_what_only_a_round_trip_has():
    t = flexible.settle(trip(spec(one_way=True, start="2038-06-01", end="2038-06-02", pairs=[["2038-06-01", "2038-06-05"]],
                                  patterns=[{"depart": "fri", "return": "sun"}])), False, CAL, TODAY)
    assert t.one_way and t.outbound_dates == [date(2038, 6, 1), date(2038, 6, 2)] and not t.dates.pairs and not t.dates.patterns


def test_a_set_length_of_stay_keeps_what_a_day_off_is_worth():
    t = flexible.settle(trip(spec(nights=[7, 7], start="2038-06-01", end="2038-06-02")), False, CAL, TODAY)
    assert (t.prefs.pto_day_cost, t.prefs.extra_day_value) == (150, 100)


# Presidents' Day is Monday, February 15, 2038.
@pytest.mark.parametrize("leave, home, more, want", [
    ("2038-02-13", "2038-02-20", {}, (4, 4)),                                              # Saturday to Saturday
    ("2038-02-10", "2038-02-17", {}, (4, 5)),                                              # the holiday in the middle
    ("2038-02-12", "2038-02-16", {}, (1, 2)),                                              # Friday to Tuesday
    ("2038-02-12", "2038-02-16", {"outbound": {"depart_between": ["18:00", None]}}, (1, 1)),  # only after work
    ("2038-02-12", "2038-02-16", {"outbound": {"depart_between": [None, "12:00"]}}, (2, 2)),  # never after work
])
def test_days_off_of_a_trip_without_flight_times(leave, home, more, want):
    assert flexible.days_off(trip(spec(nights=[4, 9]), **more), (date.fromisoformat(leave), date.fromisoformat(home)), CAL) == want


def test_the_best_value_weighs_days_off_and_time_there():
    t = trip(spec(nights=[4, 9]))
    wed, sat = (date(2038, 2, 10), date(2038, 2, 17)), (date(2038, 2, 13), date(2038, 2, 20))
    late = t.model_copy(update={"outbound": t.outbound.model_copy(update={"depart_between": None})})
    assert flexible.best(late, [(*wed, 400), (*sat, 390)], 1, CAL) == [sat]
    noon = trip(spec(nights=[4, 9]), outbound={"depart_between": [None, "12:00"]})
    assert flexible.best(noon, [(*wed, 400), (*sat, 540)], 1, CAL) == [sat]   # a day off less is worth $150
    assert flexible.best(noon, [(*wed, 400), (*sat, 560)], 1, CAL) == [wed]
    long = (date(2038, 2, 13), date(2038, 2, 21))
    assert flexible.best(t, [(*sat, 400), (*long, 490)], 1, CAL) == [long]    # a night more is worth $100
    cheap = trip(spec(nights=[4, 9]), prefs={"pto_day_cost": 0, "extra_day_value": 0})
    assert flexible.best(cheap, [(*sat, 400), (*long, 410)], 1, CAL) == [sat]


def test_trips_around_a_holiday_are_away_on_it_or_fly_home_that_day():
    dates = spec(nights=[4, 9], around="2038-02-15")
    got = possible(dates, TODAY, CAL)
    assert len(got) == 39 and all(d < date(2038, 2, 15) <= r and 4 <= (r - d).days <= 9 for d, r in got)
    p = flexible.plan(dates, False, CAL, TODAY)
    assert p["direct"] and p["paid"] == 0  # few enough to search in full, for nothing
    t = flexible.settle(trip(spec(nights=[4, 9], around="2038-02-15", start="2038-01-10", end="2038-01-12")), False, CAL, TODAY)
    assert len(t.dates.pairs) == 39 and t.dates.start is None


def test_a_holiday_needs_a_length_of_stay():
    weekends = spec(around="2038-02-15", months=["2038-02"], patterns=[{"depart": "fri", "return": "sun"}])
    t = flexible.settle(trip(weekends), False, CAL, TODAY)
    assert t.dates.flex.around is None and t.dates.flex.months == ["2038-02"]


def test_the_form_is_offered_the_holidays_that_save_a_day_off():
    p = flexible.plan(spec(nights=[7, 7]), False, CAL, TODAY)
    assert p["problem"] and {"date": "2038-02-15", "name": "Presidents' Day"} in p["holidays"]
    assert all(date.fromisoformat(h["date"]).weekday() < 5 for h in p["holidays"]) and p["after_work"] == "18:00"


def test_estimates_ask_for_at_most_five_lengths_and_200_days_at_a_time():
    asks = flexible.calendar_asks(spec(nights=[30, 45], months=["2038-02", "2038-03", "2038-12"]), TODAY, CAL)
    assert [a.nights for a in asks[::2]] == [30, 34, 38, 41, 45]
    assert (asks[0].start, asks[0].end) == (date(2038, 2, 1), date(2038, 3, 31))
    assert (asks[1].start, asks[1].end) == (date(2038, 12, 1), date(2038, 12, 31))


def test_the_cheapest_are_chosen_one_for_each_leaving_day():
    a, b, c = (date(2038, 8, n) for n in (1, 2, 3))
    prices = [(a, a + timedelta(days=7), 300), (a, a + timedelta(days=8), 310),
              (b, b + timedelta(days=7), 500), (c, c + timedelta(days=7), 200)]
    t = trip(spec(nights=[7, 8]), prefs={"pto_day_cost": 0, "extra_day_value": 0})
    assert flexible.best(t, prices, 2, CAL) == [(a, a + timedelta(days=7)), (c, c + timedelta(days=7))]


def test_calendar_questions_carry_the_rules_google_takes():
    t = trip(spec(nights=[14, 14], months=["2038-08"]), prefs={"max_stops": 0, "only_carriers": ["DL"]},
             outbound={"depart_between": ["09:00", "12:00"]}, **{"return": {"arrive_between": [None, "18:30"]}})
    p = flexible.calendar_params(t, flexible.calendar_asks(t.dates, TODAY, CAL)[0])
    assert p == {"engine": "google_flights_calendar", "departure_id": "BOS", "arrival_id": "DEN", "type": "1", "stops": "1",
                 "date_range_start": "2038-08-01", "date_range_end": "2038-08-31", "round_trip_days": "14", "include_airlines": "DL",
                 "outbound_times": "9,11", "return_times": "0,23,0,18"}


def test_several_airports_use_the_city_or_the_first():
    """The calendar answers nothing for a list of airports (docs/providers.md)."""
    assert flexible.calendar_place("JFK,LGA,EWR") == ("/m/02_286", None)
    assert flexible.calendar_place("BOS,PVD") == ("BOS", "BOS") and flexible.calendar_place("BOS") == ("BOS", None)


def test_the_form_hears_what_its_dates_mean():
    many = flexible.plan(spec(nights=[14, 14], months=["2038-08"]), False, CAL, TODAY)
    assert many["count"] == 31 and not many["direct"] and many["cap"] == 20 and many["estimate_paid"] == 1 and many["trips"] is None
    few = flexible.plan(spec(nights=[60, 60], start="2038-06-01", end="2038-06-02"), False, CAL, TODAY)
    assert few["direct"] and few["paid"] == 4 and len(few["trips"]) == 2
    ends = flexible.plan(spec(months=["2038-02"],
                              patterns=[{"depart": "fri", "return": "sun"}], skip_weeks=["2038-02-01"]), False, CAL, TODAY)
    assert [w["on"] for w in ends["weeks"]] == [False, True, True, True] and ends["weeks"][1]["holiday"]
    assert flexible.plan(spec(nights=[7, 7]), False, CAL, TODAY)["problem"] == "Choose at least one month."
    assert json.dumps(few) and json.dumps(ends)


def test_a_length_of_stay_drops_the_fewest_hours_there():
    t = TripConfig(name="t", origin="BOS", destination="DEN", dates=spec(nights=[7, 7], months=["2038-08"]),
                   prefs=TripPrefs(min_hours_at_destination=48))
    assert flexible.settle(t, False, CAL, TODAY).prefs.min_hours_at_destination is None


def test_around_a_friday_holiday_trips_can_leave_that_day():
    """Independence Day 2037 is observed on Friday, July 3: leaving then has the whole weekend ahead, and flying home that day wastes it."""
    today, holiday = date(2037, 5, 1), date(2037, 7, 3)
    dates = spec(nights=[4, 9], around="2037-07-03")
    got = possible(dates, today, CAL)
    assert len(got) == 39 and all(d <= holiday < r for d, r in got) and (holiday, date(2037, 7, 11)) in got
    p = flexible.plan(dates, False, CAL, today)
    assert p["direct"] and p["leaves_on_holiday"]
    assert not flexible.plan(spec(nights=[4, 9], around="2038-02-15"), False, CAL, TODAY)["leaves_on_holiday"]
    asks = flexible.calendar_asks(spec(nights=[4, 9], around="2037-07-03"), today, CAL)
    assert {a.end for a in asks} == {holiday}


@pytest.mark.parametrize("dates", [spec(nights=[4, 9], around="2038-02-15", one_way=True),
                                   spec(around="2038-02-15", patterns=[{"depart": "fri", "return": "sun"}])])
def test_the_form_never_promises_dates_that_saving_drops(dates):
    """A holiday belongs to a length of stay. Left over from one, it must not look like the trip has dates."""
    assert flexible.plan(dates, False, CAL, TODAY)["problem"] == "Choose at least one month."
    t = flexible.settle(trip(dates), False, CAL, TODAY)
    assert t.outbound_dates == [] and t.dates.pairs == []


def test_searching_every_weekend_does_not_carry_over_to_a_length_of_stay():
    """A friend pays for every search, and only the weekends form asks whether to search them all."""
    dates = spec(nights=[7, 7], start="2038-03-01", end="2038-03-10", all=True)
    p = flexible.plan(dates, True, CAL, TODAY)
    assert not p["direct"] and p["paid"] == 0 and p["estimate_paid"] == 1
    assert flexible.settle(trip(dates), True, CAL, TODAY).dates.flex.estimate


@pytest.mark.parametrize("airports, main", [("DWC,DXB", "DXB"), ("SIG,SJU", "SJU"), ("BLB,PAC,PTY", "PTY"),
                                            ("LGA,EWR", "LGA"), ("PVD,DWC,DXB", "PVD")])
def test_estimates_are_for_the_main_airport_of_a_city(airports, main):
    assert flexible.calendar_place(airports) == (main, main)
