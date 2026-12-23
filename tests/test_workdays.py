from datetime import date

import pytest
from conftest import itin, offer, seg
from pydantic import ValidationError

from flightlens.config import DatePattern, DateSpec, TripPrefs
from flightlens.dates import expand_date_pairs
from flightlens.scoring import trip_value
from flightlens.workdays import WorkCalendar

US = WorkCalendar()
FRI, SUN, MON = date(2038, 1, 15), date(2038, 1, 17), date(2038, 1, 18)


def test_weekends_and_federal_holidays_are_days_off():
    assert US.is_day_off(date(2038, 1, 16)) and US.is_day_off(SUN) and US.is_day_off(MON)
    assert not US.is_day_off(FRI)
    assert US.holiday_name(MON) == "Martin Luther King Jr. Day"


def test_pto_days_count_workdays_from_departure_to_return_inclusive():
    assert US.pto_days(FRI, SUN) == 1
    assert US.pto_days(FRI, MON) == 1             # MLK Day is free
    assert US.pto_days(date(2038, 1, 8), date(2038, 1, 11)) == 2


def test_personal_days_off_and_worked_holidays_override_the_calendar():
    cal = WorkCalendar(extra_days_off=[FRI], worked_holidays=[MON])
    assert cal.pto_days(FRI, MON) == 1 and cal.holiday_name(FRI) == "Day off"
    assert not cal.is_day_off(MON)


def test_return_is_extended_through_a_following_holiday():
    spec = DateSpec(start=date(2038, 1, 1), end=date(2038, 1, 31), patterns=[DatePattern(depart="fri", return_="sun")],
                    extend_through_holidays=True)
    pairs = expand_date_pairs(spec, today=date(2026, 12, 4), cal=US)
    assert (FRI, SUN) in pairs and (FRI, MON) in pairs
    assert (date(2038, 1, 8), date(2038, 1, 11)) not in pairs  # Jan 11 is a workday
    no_ext = expand_date_pairs(spec.model_copy(update={"extend_through_holidays": False}), today=date(2026, 12, 4), cal=US)
    assert (FRI, MON) not in no_ext


def rt(ret_day: str, price: float):
    out = itin(seg("WS100", "BOS", "DEN", "2038-01-15T08:15", "2038-01-15T15:00"))
    back = itin(seg("AC300", "DEN", "BOS", f"{ret_day}T10:15", f"{ret_day}T21:17"))
    return offer(out, back, price=price)


def test_value_prefers_the_holiday_return_unless_sunday_is_much_cheaper():
    prefs = TripPrefs(pto_day_cost=150, extra_day_value=100)
    sun, mon = trip_value(rt("2038-01-17", 475), US, prefs), trip_value(rt("2038-01-18", 521), US, prefs)
    assert (sun.pto_days, mon.pto_days) == (1, 1)
    assert round(sun.stay_hours, 2) == 43.25 and round(mon.stay_hours, 2) == 67.25
    assert mon.effective_cost < sun.effective_cost              # $46 more buys a free extra day worth $100
    much_cheaper = trip_value(rt("2038-01-17", 385), US, prefs)
    assert much_cheaper.effective_cost < mon.effective_cost     # $136 cheaper beats one extra day
    assert mon.effective_cost == round(521 + 150 - 100 * 67.25 / 24, 2)


def test_days_there_counts_calendar_days_from_landing_to_leaving():
    prefs = TripPrefs()
    assert trip_value(rt("2038-01-18", 521), US, prefs).days_there == 4   # land Fri, leave Mon: Fri Sat Sun Mon
    assert trip_value(rt("2038-01-17", 475), US, prefs).days_there == 3


def trip(leave: str, land: str, price: float = 300):
    """Round trip leaving home at `leave` and landing back home at `land` (home-local)."""
    out = itin(seg("DL1", "BOS", "MIA", leave, f"{leave[:10]}T23:30"))
    return offer(out, itin(seg("DL2", "MIA", "BOS", f"{land[:10]}T00:30", land)), price=price)


@pytest.mark.parametrize("leave, land, pto", [
    ("2038-01-15T17:59", "2038-01-17T20:00", 1),   # Friday, before free_from
    ("2038-01-15T18:00", "2038-01-17T20:00", 0),   # Friday after work costs nothing
    ("2038-01-15T18:30", "2038-01-18T20:00", 0),   # back on MLK Day
    ("2038-01-14T19:00", "2038-01-17T20:00", 1),   # Thursday evening: Friday still counts
    ("2038-01-15T18:30", "2038-01-19T08:00", 0),   # lands Tuesday in time for work
    ("2038-01-15T18:30", "2038-01-19T08:01", 1),   # lands too late
    ("2038-01-15T09:00", "2038-01-20T07:00", 2),   # Fri + Tue; Wednesday landing is in time
])
def test_travel_outside_work_hours_does_not_use_pto(leave, land, pto):
    assert trip_value(trip(leave, land), US, TripPrefs()).pto_days == pto


def test_work_hours_can_be_changed_or_turned_off():
    t = trip("2038-01-15T18:30", "2038-01-19T07:00")
    assert trip_value(t, WorkCalendar(free_from="19:00"), TripPrefs()).pto_days == 1
    assert trip_value(t, WorkCalendar(back_by="06:00"), TripPrefs()).pto_days == 1
    assert trip_value(t, WorkCalendar(free_from=None, back_by=None), TripPrefs()).pto_days == 2
    with pytest.raises(ValidationError):
        WorkCalendar(free_from="18:00Z")   # flight times are airport-local, without a zone


def test_a_free_friday_evening_beats_a_saturday_departure():
    fri = offer(itin(seg("DL1", "BOS", "MIA", "2038-01-15T18:30", "2038-01-15T20:30")),
                itin(seg("DL2", "MIA", "BOS", "2038-01-18T18:00", "2038-01-18T20:30")), price=300)
    sat = offer(itin(seg("DL3", "BOS", "MIA", "2038-01-16T09:00", "2038-01-16T11:00")),
                itin(seg("DL2", "MIA", "BOS", "2038-01-18T18:00", "2038-01-18T20:30")), price=250)
    assert trip_value(fri, US, TripPrefs()).effective_cost < trip_value(sat, US, TripPrefs()).effective_cost


def test_one_way_fares_keep_counting_the_travel_day():
    """Alone, a one-way doesn't say whether it starts or ends the trip, so neither exception applies."""
    one_way = offer(itin(seg("DL1", "BOS", "MIA", "2038-01-15T18:30", "2038-01-15T20:30")), price=150)
    assert trip_value(one_way, US, TripPrefs()).pto_days == 1
