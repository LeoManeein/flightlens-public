"""Friends' searches: SerpApi with their own key, planned to fit a limit, never the owner's search. No live calls."""
from datetime import date, datetime, time, timedelta
from functools import partial

import httpx
import pytest
from test_backup import google
from test_search import FakeProvider, trip

from flightlens import accounts, keys, services
from flightlens.carry_on import CarryOnRules
from flightlens.config import MonitorConfig
from flightlens.scheduler import Scheduler, missed_runs
from flightlens.search import NOT_SEARCHED, PairStatus, plan_paid, run_trip_search
from flightlens.services import SPREAD_MINUTES, Paths, start_time

TODAY = date(2026, 12, 4)
KEY = "k" * 64


# trip() has 3 date choices: 2 Fridays out, 3 days back. All one-ways cost 5, all round trips 6 more.
@pytest.mark.parametrize(("limit", "uses", "covered", "round_trips"), [
    (11, 11, 3, True), (10, 5, 3, False), (5, 5, 3, False), (4, 4, 2, False), (3, 2, 1, False), (1, 0, 0, False), (0, 0, 0, False)])
def test_a_plan_covers_whole_date_choices_and_adds_round_trips_only_if_all_fit(limit, uses, covered, round_trips):
    p = plan_paid(trip(), limit, today=TODAY)
    assert (p.uses, p.covered, p.round_trips) == (uses, covered, round_trips) and p.dates == 3 and p.needs == 11


def test_one_way_dates_count_too():
    t = trip().model_copy(update={"outbound_dates": [date(2038, 1, 8), date(2038, 2, 5)]})
    p = plan_paid(t, 6, today=TODAY)
    assert p.uses == 6 and p.dates == p.covered == 5  # Jan 8 is already paid for by a round trip


def test_dates_left_out_are_unknown_and_never_asked_for():
    prov = FakeProvider()
    res = run_trip_search(trip(), prov, CarryOnRules(), today=TODAY, plan=plan_paid(trip(), 2, today=TODAY))
    assert len(prov.calls) == 2
    assert [p.status for p in res.pairs] == [PairStatus.OK, PairStatus.SOURCE_ERROR, PairStatus.SOURCE_ERROR]
    assert all(NOT_SEARCHED in e for p in res.pairs[1:] for e in p.errors)


# ---- a friend's runs ----------------------------------------------------------------------------
@pytest.fixture
def friend(tmp_path, monkeypatch):
    monkeypatch.setenv("FLIGHTLENS_KEY_ENCRYPTION_SECRET", "s" * 64)
    monkeypatch.setenv("SERPAPI_API_KEY", "owner" * 10)
    monkeypatch.setattr(services, "default_provider", lambda: pytest.fail("the owner's free search was used"))
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "carry_on.yaml").write_text("carriers: {}\n")
    root = Paths(tmp_path)
    accounts.invite(root, "ana@example.com")
    paths = accounts.find(root, "ana@example.com")
    store = services.open_store(paths)
    keys.save(store, KEY)

    class Friend:
        asked, used, flights = [], 0, staticmethod(google)
        account_status = 200

        def answer(self, request):
            assert request.url.params["api_key"] == KEY
            if request.url.path == "/account.json":
                return httpx.Response(self.account_status, json={"searches_per_month": 250, "this_month_usage": self.used,
                                                                 "plan_searches_left": 250 - self.used})
            self.asked.append(request)
            return self.flights(request)

        def run(self, kind="search", trigger="manual", now=datetime.now, **monitor):
            store.save_trip(trip().model_copy(update={"monitor": MonitorConfig(**monitor)}))
            return store.job_run(services.run_job(paths, kind, "test", trigger, now=now))

    f = Friend()
    f.asked, f.paths, f.store = [], paths, store
    monkeypatch.setattr("flightlens.verify.serpapi.new_http", lambda: httpx.Client(transport=httpx.MockTransport(f.answer)))
    return f


def test_a_search_uses_their_key_within_the_trips_limit(friend):
    j = friend.run(max_calls_per_run=12)
    assert j["status"] == "ok" and j["serp_calls"] == len(friend.asked) == 11 and j["run_id"]


def test_a_small_limit_leaves_dates_unknown_without_calling_it_a_failure_to_the_owner(friend):
    j = friend.run(max_calls_per_run=3)
    assert len(friend.asked) == 2 and j["status"] == "partial" and j["problem"] is None
    assert "1 of 3" in j["detail"] and "limit" in j["detail"]
    assert services.person_status(friend.paths)["status"] == "ok"


def test_a_partly_searched_trip_pointed_elsewhere_leaves_its_old_prices_behind(friend):
    assert friend.run(max_calls_per_run=3)["run_id"] in friend.store.runs_for(trip())
    assert friend.store.runs_for(trip().model_copy(update={"destination": "SEA"})) == []


def test_search_and_confirm_share_one_limit_and_leave_room_for_a_check(friend):
    j = friend.run("track", max_calls_per_run=12)
    assert j["serp_calls"] == len(friend.asked) <= 12
    assert "seller-checked" in j["detail"] and "backup" not in j["detail"] and "free search" not in j["detail"]


def test_with_checks_off_searches_still_run(friend):
    assert friend.run("track", verify_top=0)["serp_calls"] == 11


def test_the_months_limit_stops_a_run_before_it_starts(friend):
    friend.used = 249
    j = friend.run()
    assert j["status"] == "skipped" and "paid searches" in j["detail"] and friend.asked == [] and j["run_id"] is None


def test_an_automatic_run_keeps_the_reserve_and_shares_out_the_month(friend):
    friend.used = 210  # 40 left, all kept for searches they start
    assert friend.run("track", "schedule", enabled=True)["status"] == "skipped" and friend.asked == []


def test_an_automatic_run_on_the_last_day_of_the_month_still_searches(friend):
    month_end = datetime.now().replace(day=28, hour=7, minute=20)
    import calendar
    month_end = month_end.replace(day=calendar.monthrange(month_end.year, month_end.month)[1])
    j = friend.run("track", "schedule", now=lambda: month_end, enabled=True, verify_top=0)
    assert j["serp_calls"] == 11


def test_a_key_serpapi_no_longer_accepts_fails_clearly_and_reaches_the_owner(friend):
    friend.account_status = 401
    j = friend.run()
    assert j["status"] == "failed" and "SerpApi" in j["problem"] and friend.asked == []


def test_a_failing_serpapi_is_unknown_and_reported(friend):
    friend.flights = lambda r: httpx.Response(500, json={"error": "down"})
    j = friend.run()
    assert j["status"] == "partial" and "HTTP 500" in j["problem"]
    assert services.person_status(friend.paths)["status"] == "partial"


def test_the_cost_shown_is_what_the_run_spends(friend):
    friend.run(max_calls_per_run=7)
    friend.asked.clear()
    friend.store.db.execute("DELETE FROM serp_cache")
    friend.store.db.commit()
    t = trip().model_copy(update={"monitor": MonitorConfig(max_calls_per_run=7)})
    cost = services.search_cost(friend.store, friend.paths, t)
    assert cost["search"] == {"limit": 7, "uses": 5, "needs": 11, "dates": 3, "covered": 3, "round_trips": False}
    assert friend.run(max_calls_per_run=7)["serp_calls"] == cost["search"]["uses"]


def test_the_owners_searches_have_no_cost(tmp_path):
    paths = Paths(tmp_path)
    assert services.search_cost(services.open_store(paths), paths, trip()) is None


# ---- spreading out daily runs -------------------------------------------------------------------
def test_friends_daily_runs_start_at_different_fixed_minutes_and_the_owners_on_time(tmp_path):
    people = [Paths(tmp_path, person=f"p{i}") for i in range(40)]
    starts = [start_time(p, "beach", "07:00") for p in people]
    assert starts == [start_time(p, "beach", "07:00") for p in people]
    assert len(set(starts)) > 10 and all(time(7) <= s < time(7, SPREAD_MINUTES) for s in starts)
    assert start_time(Paths(tmp_path), "beach", "07:00") == time(7)
    assert all(start_time(p, "beach", "23:55") >= time(23, 55) for p in people)  # never past midnight


@pytest.mark.parametrize(("window", "opens", "closes"), [
    ("overnight", time(3), time(6, 30)), ("early morning", time(6, 30), time(8, 30)),
    ("midday", time(11), time(13)), ("evening", time(18), time(20))])
def test_a_window_gives_each_trip_its_own_fixed_minute_inside_it(tmp_path, window, opens, closes):
    people = [Paths(tmp_path)] + [Paths(tmp_path, person=f"p{i}") for i in range(49)]
    starts = [start_time(p, "beach", window) for p in people]
    assert starts == [start_time(p, "beach", window) for p in people]
    assert all(opens <= s < closes for s in starts) and len(set(starts)) > 30
    assert start_time(people[1], "beach", window) != start_time(people[1], "city", window)


def test_an_overnight_trip_is_scheduled_caught_up_and_budgeted_at_its_own_minute(friend):
    t = trip().model_copy(update={"monitor": MonitorConfig(enabled=True, times=["overnight"])})
    friend.store.save_trip(t)
    at = start_time(friend.paths, "test", "overnight")
    sched = Scheduler(Paths(friend.paths.root))
    sched.reload()
    sched.sched.start(paused=True)
    try:
        [job] = sched.upcoming(friend.paths)
        assert datetime.fromisoformat(job["next_run"]).time() == at
    finally:
        sched.shutdown()

    start = partial(start_time, friend.paths)
    due = datetime.combine(date(2026, 12, 31), at)
    before, after = due - timedelta(minutes=1), due + timedelta(minutes=1)
    assert missed_runs([t], {}, before, 6, start) == [] and missed_runs([t], {}, after, 6, start) == ["test"]
    assert [services.current_budget(friend.store, friend.paths, n).runs_left for n in (before, after)] == [1, 0]


def test_a_run_still_waiting_for_its_minute_is_not_missed():
    t = trip().model_copy(update={"monitor": MonitorConfig(enabled=True)})
    later = lambda name, hhmm: time(7, 20)  # noqa: E731
    assert missed_runs([t], {}, datetime(2026, 12, 5, 7, 10), 6, later) == []
    assert missed_runs([t], {}, datetime(2026, 12, 5, 7, 30), 6, later) == ["test"]


def test_a_trip_still_waiting_for_its_minute_keeps_its_share_of_the_limit(friend, monkeypatch):
    """Two trips at 07:00 on the month's last day, started at 07:15 and 07:25: the first may use only half."""
    for name in ("beach", "city"):
        friend.store.save_trip(trip().model_copy(update={"name": name, "monitor": MonitorConfig(enabled=True, times=["07:00"])}))
    friend.store.put_setting("budget", {"own_limit": 60, "reserve": 20})
    monkeypatch.setattr(services, "start_time", lambda paths, name, hhmm: time(7, 15 if name == "beach" else 25))

    def share(minute):
        return services.current_budget(friend.store, friend.paths, datetime(2026, 12, 31, 7, minute, 1)).per_run_allowance
    assert (share(15), share(25)) == (20, 40)
