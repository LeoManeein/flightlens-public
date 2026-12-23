from datetime import date

from flightlens.config import DatePattern, DateSpec
from flightlens.dates import expand_date_pairs


def spec(**kw):
    base = dict(start=date(2038, 1, 1), end=date(2038, 1, 31),
                patterns=[DatePattern(depart="fri", return_="sun"), DatePattern(depart="fri", return_="mon")])
    base.update(kw)
    return DateSpec(**base)


def test_january_2038_fridays_expand_to_ten_weekend_pairs():
    pairs = expand_date_pairs(spec(), today=date(2026, 12, 4))
    assert len(pairs) == 10
    assert pairs[0] == (date(2038, 1, 1), date(2038, 1, 3))
    assert pairs[1] == (date(2038, 1, 1), date(2038, 1, 4))
    assert pairs[-1] == (date(2038, 1, 29), date(2038, 2, 1))  # return may spill past window end


def test_excluded_and_past_dates_are_skipped():
    pairs = expand_date_pairs(spec(exclude_dates=[date(2038, 1, 1)]), today=date(2038, 1, 9))
    departs = {d for d, _ in pairs}
    assert date(2038, 1, 1) not in departs and date(2038, 1, 8) not in departs
    assert min(departs) == date(2038, 1, 15)


def test_explicit_pairs_are_included_and_deduplicated():
    pairs = expand_date_pairs(spec(patterns=[], pairs=[(date(2038, 2, 6), date(2038, 2, 15))] * 2),
                              today=date(2026, 12, 4))
    assert pairs == [(date(2038, 2, 6), date(2038, 2, 15))]


def test_a_return_before_its_departure_is_never_searched():
    pairs = [(date(2038, 3, 10), date(2038, 3, 5)), (date(2038, 4, 1), date(2038, 4, 5))]
    assert expand_date_pairs(DateSpec(pairs=pairs), today=date(2026, 12, 4)) == [pairs[1]]
