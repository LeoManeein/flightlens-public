from datetime import date, time

from conftest import itin, offer, seg

from flightlens.carry_on import CarryOnRules
from flightlens.config import DatePattern, DateSpec, LegPrefs, TimeWindow, TripConfig, TripPrefs
from flightlens.models import SearchOutcome
from flightlens.search import PairStatus, run_trip_search


class FakeProvider:
    name = "fake"

    def __init__(self, fail_dates=()):
        self.fail_dates = set(fail_dates)
        self.calls = []

    def search_one_way(self, origin, dest, day, *, max_stops):
        self.calls.append(("ow", origin, day))
        if day in self.fail_dates:
            return SearchOutcome.failure(self.name, "one_way", {"day": str(day)}, "HTTP 429")
        dep = f"{day}T07:00" if origin == "BOS" else f"{day}T09:00"
        arr = f"{day}T12:00" if origin == "BOS" else f"{day}T18:00"
        o = offer(itin(seg("DL100", origin, dest, dep, arr)), price=150 if origin == "BOS" else 160)
        return SearchOutcome.success(self.name, "one_way", {"day": str(day)}, [o])

    def search_round_trip(self, origin, dest, out_day, ret_day, *, max_stops, **_):
        self.calls.append(("rt", origin, out_day, ret_day))
        o = offer(itin(seg("DL100", origin, dest, f"{out_day}T07:00", f"{out_day}T12:00")),
                  itin(seg("DL200", dest, origin, f"{ret_day}T09:00", f"{ret_day}T18:00")), price=290)
        return SearchOutcome.success(self.name, "round_trip", {}, [o])


def trip():
    return TripConfig(
        name="test", origin="BOS", destination="DEN",
        dates=DateSpec(start=date(2038, 1, 8), end=date(2038, 1, 15),
                       patterns=[DatePattern(depart="fri", return_="sun")]),
        outbound=LegPrefs(depart_between=TimeWindow(start=time(5), end=time(9))),
        return_=LegPrefs(arrive_between=TimeWindow(start=time(17), end=time(23, 59))),
        prefs=TripPrefs(carry_on_required=False), target_price=300,
    )


def test_best_option_per_pair_prefers_cheaper_round_trip_over_two_one_ways():
    res = run_trip_search(trip(), FakeProvider(), CarryOnRules(), today=date(2026, 12, 4))
    # Jan 17 is followed by MLK Day, so the long-weekend return (Jan 18) is searched too
    assert [p.dates for p in res.pairs] == [(date(2038, 1, 8), date(2038, 1, 10)), (date(2038, 1, 15), date(2038, 1, 17)),
                                            (date(2038, 1, 15), date(2038, 1, 18))]
    best = res.pairs[0].best
    assert best.offer.price == 290 and res.pairs[0].status == PairStatus.OK


def test_provider_error_is_reported_and_never_shown_as_no_flights():
    res = run_trip_search(trip(), FakeProvider(fail_dates={date(2038, 1, 10)}), CarryOnRules(),
                          include_round_trip=False, today=date(2026, 12, 4))
    p = res.pairs[0]
    assert p.status == PairStatus.SOURCE_ERROR
    assert p.best is None
    assert any("HTTP 429" in e for e in p.errors)
    assert res.pairs[1].status == PairStatus.OK


def test_one_way_searches_are_shared_across_pairs():
    t = trip()
    t.dates.patterns.append(DatePattern(depart="fri", return_="mon"))
    prov = FakeProvider()
    run_trip_search(t, prov, CarryOnRules(), include_round_trip=False, today=date(2026, 12, 4))
    ow_calls = [c for c in prov.calls if c[0] == "ow"]
    assert len(ow_calls) == len(set(ow_calls)) == 2 + 4  # 2 Fridays out, 4 return days


class FlakyProvider(FakeProvider):
    """Fails the first `fail_times` calls for the given return day, then succeeds."""

    def __init__(self, flaky_day, fail_times=1):
        super().__init__()
        self.flaky_day, self.left = flaky_day, fail_times

    def search_one_way(self, origin, dest, day, *, max_stops):
        if day == self.flaky_day and self.left:
            self.left -= 1
            self.calls.append(("ow", origin, day))
            return SearchOutcome.failure(self.name, "one_way", {"day": str(day)}, "SearchParseError: throttled")
        return super().search_one_way(origin, dest, day, max_stops=max_stops)


def test_failed_searches_are_retried_once_after_a_pause():
    prov, slept = FlakyProvider(date(2038, 1, 10)), []
    res = run_trip_search(trip(), prov, CarryOnRules(), include_round_trip=False, today=date(2026, 12, 4),
                          retry_after=60, sleep=slept.append)
    assert slept == [60]
    assert prov.calls.count(("ow", "DEN", date(2038, 1, 10))) == 2
    assert res.pairs[0].status == PairStatus.OK and not res.pairs[0].errors
    assert all(o.status != "source_error" for o in res.outcomes)


def test_a_search_that_fails_again_stays_a_source_error():
    prov, slept = FlakyProvider(date(2038, 1, 10), fail_times=5), []
    res = run_trip_search(trip(), prov, CarryOnRules(), include_round_trip=False, today=date(2026, 12, 4),
                          retry_after=60, sleep=slept.append)
    assert slept == [60]  # one retry pass only
    assert prov.calls.count(("ow", "DEN", date(2038, 1, 10))) == 2
    assert res.pairs[0].status == PairStatus.SOURCE_ERROR


def test_no_pause_when_nothing_failed_or_retry_is_off():
    slept = []
    run_trip_search(trip(), FakeProvider(), CarryOnRules(), today=date(2026, 12, 4), retry_after=60, sleep=slept.append)
    prov = FlakyProvider(date(2038, 1, 10))
    run_trip_search(trip(), prov, CarryOnRules(), include_round_trip=False, today=date(2026, 12, 4), sleep=slept.append)
    assert slept == []
    assert prov.calls.count(("ow", "DEN", date(2038, 1, 10))) == 1


def test_extra_outbound_dates_are_searched_once_without_adding_round_trips():
    t = trip()
    t.outbound_dates = [date(2038, 1, 15), date(2038, 1, 16)]
    prov = FakeProvider()
    res = run_trip_search(t, prov, CarryOnRules(), today=date(2026, 12, 4))
    assert [str(d) for d, _ in res.outbound_only] == ["2038-01-15", "2038-01-16"]
    assert prov.calls.count(("ow", "BOS", date(2038, 1, 15))) == 1
    assert prov.calls.count(("ow", "BOS", date(2038, 1, 16))) == 1
    assert all(p.dates[0] != date(2038, 1, 16) for p in res.pairs)


def test_inbound_only_date_reuses_return_search_and_keeps_source_error():
    t = trip()
    t.inbound_dates = [date(2038, 1, 10), date(2038, 1, 19)]
    prov = FakeProvider(fail_dates={date(2038, 1, 19)})
    res = run_trip_search(t, prov, CarryOnRules(), include_round_trip=False, today=date(2026, 12, 4))
    assert [d for d, _ in res.inbound_only] == t.inbound_dates
    assert prov.calls.count(('ow', 'DEN', date(2038, 1, 10))) == 1
    assert res.inbound_only[1][1].status == 'source_error'


class EveningProvider(FakeProvider):
    """More cheap daytime flights than the search keeps, plus one dearer after-work departure."""

    def search_one_way(self, origin, dest, day, *, max_stops):
        if origin != "BOS":
            offers = [offer(itin(seg("DL900", origin, dest, f"{day}T17:00", f"{day}T22:00")), price=100)]
        else:
            offers = [offer(itin(seg(f"DL{i}", origin, dest, f"{day}T09:{i:02}", f"{day}T12:00")), price=101 + i) for i in range(16)]
            offers.append(offer(itin(seg("DL800", origin, dest, f"{day}T18:30", f"{day}T21:30")), price=140))
        return SearchOutcome.success(self.name, "one_way", {}, offers)


def test_a_dearer_flight_that_saves_a_pto_day_is_not_cut_before_ranking():
    t = trip()
    t.outbound = LegPrefs()
    pair = run_trip_search(t, EveningProvider(), CarryOnRules(), include_round_trip=False, today=date(2026, 12, 4)).pairs[0]
    assert (pair.best.offer.price, pair.best.value.pto_days) == (240, 0)
    assert min(e.offer.price for e in pair.passing) == 201  # the cheapest are still kept
