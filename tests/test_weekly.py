"""Automatic searches once a week: when they run, what a missed one does, and their share of the month's paid searches."""
from datetime import datetime, timedelta

import pytest

from flightlens import services
from flightlens.budget import BudgetSettings, budget_status, scheduled_runs_left
from flightlens.config import DateSpec, MonitorConfig, TripConfig
from flightlens.scheduler import Scheduler, missed_runs
from flightlens.storage import Store

TUESDAY = datetime(2026, 12, 8, 7, 0)


def trip(name="t", weekday="tue", times=("07:00",), **monitor):
    return TripConfig(name=name, origin="BOS", destination="DEN", dates={"pairs": [["2038-01-08", "2038-01-10"]]},
                      monitor=MonitorConfig(enabled=True, weekday=weekday, times=list(times), **monitor))


def test_a_trip_runs_daily_unless_a_day_is_chosen():
    assert MonitorConfig().weekday is None and MonitorConfig(weekday="Tuesday").weekday == "tue"
    with pytest.raises(ValueError):
        MonitorConfig(weekday="someday")


def test_it_is_scheduled_on_that_day_only(tmp_path):
    paths = services.Paths(tmp_path)
    services.open_store(paths).save_trip(trip(times=("07:00", "19:00")))
    sched = Scheduler(paths)
    sched.reload()
    sched.sched.start(paused=True)
    try:
        runs = [datetime.fromisoformat(j["next_run"]) for j in sched.upcoming(paths)]
        assert [(r.weekday(), r.hour) for r in runs] == [(1, 7), (1, 19)]
        job = sched.sched.get_job("t@07:00")
        after = job.trigger.get_next_fire_time(job.next_run_time, job.next_run_time + timedelta(seconds=1))
        assert after.date() - job.next_run_time.date() == timedelta(days=7)
    finally:
        sched.shutdown()


def test_a_missed_weekly_run_is_caught_up_for_a_day_because_the_next_is_a_week_away():
    def missed(now, last=None):
        return missed_runs([trip()], {"t": last} if last else {}, now, 6) == ["t"]
    assert missed(TUESDAY + timedelta(hours=1))
    assert missed(TUESDAY + timedelta(hours=20))          # Wednesday, 3 AM
    assert not missed(TUESDAY + timedelta(hours=25))
    assert not missed(TUESDAY - timedelta(hours=1))
    assert not missed(TUESDAY + timedelta(days=2))
    assert not missed(TUESDAY + timedelta(hours=20), last=TUESDAY + timedelta(seconds=5))
    assert missed(TUESDAY + timedelta(hours=1), last=TUESDAY - timedelta(days=7))


def test_only_the_weekly_runs_left_this_month_share_the_budget(tmp_path):
    assert scheduled_runs_left([trip()], TUESDAY - timedelta(minutes=1)) == 4   # Dec 8, 15, 22, 29
    assert scheduled_runs_left([trip()], TUESDAY) == 3
    assert scheduled_runs_left([trip(), trip("d", None)], TUESDAY) == 3 + 23
    s = budget_status(Store(tmp_path / "t.db"), [trip()], BudgetSettings(), TUESDAY)
    assert s.per_run_allowance == (250 - 40) // 4  # the one starting now, and three more


def test_the_last_run_of_the_month_still_gets_a_share(tmp_path):
    store, last = Store(tmp_path / "t.db"), datetime(2026, 12, 29, 7, 0, 1)
    assert budget_status(store, [trip()], BudgetSettings(), last).per_run_allowance == 210
    assert budget_status(store, [trip(verify_top=0)], BudgetSettings(), last).per_run_allowance == 0  # nothing to spend it on
    assert budget_status(store, [], BudgetSettings(), last).per_run_allowance == 0


def test_runs_that_start_together_share_what_is_left_and_never_touch_the_reserve(tmp_path):
    store, last = Store(tmp_path / "t.db"), datetime(2026, 12, 29, 7, 0, 1)
    for _ in range(196):
        store.record_serp_call("test", {}, TUESDAY)

    def share(now=last):
        return budget_status(store, [trip("a"), trip("b")], BudgetSettings(), now).per_run_allowance
    assert share() == (250 - 196 - 40) // 2
    job = store.start_job("track", "a", "schedule")
    store.db.execute("UPDATE job_runs SET started_at = ?", (last.isoformat(),))
    assert share() == 7                                   # still running, so its part stays its own
    store.finish_job(job, "ok", "")
    assert share(last + timedelta(minutes=5)) == 14       # done: the other may use what it left


def test_a_run_leaves_a_share_for_the_months_last_one(tmp_path):
    store, now = Store(tmp_path / "t.db"), datetime(2026, 12, 22, 7, 0, 1)
    for _ in range(200):
        store.record_serp_call("test", {}, now)
    assert budget_status(store, [trip()], BudgetSettings(), now).per_run_allowance == 5


def test_a_time_before_the_trip_was_saved_is_not_missed(tmp_path):
    saved = {"t": TUESDAY + timedelta(hours=8)}
    assert missed_runs([trip()], {}, TUESDAY + timedelta(hours=12), 6, saved=saved) == []
    assert missed_runs([trip()], {}, TUESDAY + timedelta(hours=12), 6, saved={"t": TUESDAY - timedelta(days=1)}) == ["t"]
    store = Store(tmp_path / "t.db")
    store.save_trip(trip())
    assert datetime.now() - store.trips_saved()["t"] < timedelta(minutes=1)


def test_a_run_cut_off_by_a_restart_is_repeated_once(tmp_path):
    store = Store(tmp_path / "t.db")

    def run(at, status="ok"):
        job = store.start_job("track", "t", "schedule")
        store.db.execute("UPDATE job_runs SET started_at = ? WHERE id = ?", (at.isoformat(), job))
        if status:
            store.finish_job(job, status, "")
        else:
            store.mark_interrupted_jobs()

    def missed(now):
        return missed_runs([trip()], store.last_scheduled(), now, 6) == ["t"]
    run(TUESDAY - timedelta(days=7))
    run(TUESDAY + timedelta(seconds=1), None)
    assert missed(TUESDAY + timedelta(minutes=1))
    run(TUESDAY + timedelta(minutes=2), None)             # cut off again: stop, or a run that crashes the server would loop
    assert not missed(TUESDAY + timedelta(minutes=3))


def check(price, checked_at, depart="2038-01-08", ret="2038-01-10"):
    return {"verified_price": price, "sellers": "Delta", "checked_at": checked_at.isoformat(), "depart": depart, "ret": ret,
            "flights": "DL1 / DL2"}


def test_a_week_without_a_check_leaves_the_price_before_it(monkeypatch, tmp_path):
    rows = [check(250, TUESDAY - timedelta(days=21)), check(300, TUESDAY - timedelta(days=14)),
            check(320, TUESDAY - timedelta(days=14)), check(None, TUESDAY - timedelta(days=7))]
    monkeypatch.setattr(services, "check_rows", lambda *a: rows)
    assert services.alert_baseline(Store(tmp_path / "t.db"), trip(), TUESDAY)[0] == 300


def test_dates_gone_by_or_no_longer_searched_are_not_the_price_to_beat(monkeypatch, tmp_path):
    t = trip().model_copy(update={"dates": DateSpec(pairs=[("2026-12-04", "2026-12-06"), ("2038-01-08", "2038-01-10")])})
    last = TUESDAY - timedelta(days=7)
    rows = [check(150, last, "2026-12-04", "2026-12-06"), check(100, last, "2038-02-05", "2038-02-07"), check(300, last)]
    monkeypatch.setattr(services, "check_rows", lambda *a: rows)
    assert services.alert_baseline(Store(tmp_path / "t.db"), t, TUESDAY)[0] == 300


def test_the_trip_page_shows_the_price_alerts_compare_with(monkeypatch, tmp_path):
    from flightlens.web.api import beat_json
    store = Store(tmp_path / "t.db")
    monkeypatch.setattr(services, "check_rows", lambda *a: [check(300, datetime.now() - timedelta(days=6))])
    assert beat_json(store, trip())["price"] == services.alert_baseline(store, trip(), datetime.now())[0] == 300


def test_a_weekly_trip_is_compared_with_last_weeks_airline_price(monkeypatch, tmp_path):
    monkeypatch.setattr(services, "check_rows", lambda *a: [check(300, TUESDAY - timedelta(days=7))])
    store = Store(tmp_path / "t.db")
    assert services.alert_baseline(store, trip(), TUESDAY)[0] == 300
    assert services.alert_baseline(store, trip(weekday=None), TUESDAY)[0] is None  # a daily trip keeps its 48 hours


def test_a_restart_catches_up_the_cut_off_run_but_not_a_trip_saved_since(tmp_path, monkeypatch):
    now = datetime.now()
    slot = now - timedelta(hours=1)
    monkeypatch.setattr(services, "start_time", lambda paths, name, hhmm: slot.time())
    paths = services.Paths(tmp_path)
    store = services.open_store(paths)
    for name in ("cut-off", "new"):
        store.save_trip(trip(name, ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][slot.weekday()]))
    store.db.execute("UPDATE trips SET updated_at = ? WHERE name = 'cut-off'", ((now - timedelta(days=3)).isoformat(),))
    store.start_job("track", "cut-off", "schedule")
    store.mark_interrupted_jobs()
    sched = Scheduler(paths)
    sched.sched.start(paused=True)
    try:
        sched._catch_up()
        assert [j.id for j in sched.sched.get_jobs()] == ["cut-off@catch-up"]
    finally:
        sched.shutdown()


def test_a_reused_airline_price_still_counts_the_week_after(monkeypatch, tmp_path):
    """Checked on the first Tuesday, reused on the second, when only another flight was checked."""
    store, now = Store(tmp_path / "t.db"), TUESDAY + timedelta(days=14, seconds=1)
    rows = [check(300, TUESDAY), check(400, TUESDAY + timedelta(days=7))]
    monkeypatch.setattr(services, "check_rows", lambda *a: rows)
    assert services.alert_baseline(store, trip(recheck_after_days=10), now)[0] == 300
    assert services.alert_baseline(store, trip(recheck_after_days=3), now)[0] == 400  # never reused, so out of date
    assert services.alert_baseline(store, trip(recheck_after_days=10**7), now)[0] == 300


def test_the_limit_shown_for_a_later_run_leaves_out_runs_done_by_then(tmp_path, monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "test-only")
    paths, now = services.Paths(tmp_path), datetime(2026, 12, 30, 12, 0)
    store = services.open_store(paths)
    trips = [trip("a", None), trip("b", None, ("09:00",)), trip("c", None, ("09:00",))]
    for t in trips:
        store.save_trip(t)
    store.db.execute("UPDATE trips SET updated_at = ?", ((now - timedelta(days=9)).isoformat(),))
    for _ in range(196):
        store.record_serp_call("test", {}, now)

    def shown(t, at):
        return services.scheduled_limit(store, paths, t, at)
    assert shown(trips[1], datetime(2026, 12, 31, 9, 0)) == 14 // 2   # b and c start together; a is done by then
    assert shown(trips[0], datetime(2026, 12, 31, 7, 0)) == 14 // 3   # b and c still to come
    assert shown(trips[0], datetime(2026, 12, 31, 9, 30, 15)) == 14 // 3  # caught up after a restart: all three are due


def test_saving_a_trip_does_not_cancel_the_repeat_of_its_cut_off_run(tmp_path):
    store = Store(tmp_path / "t.db")
    store.save_trip(trip())
    job = store.start_job("track", "t", "schedule")
    store.db.execute("UPDATE job_runs SET started_at = ? WHERE id = ?", ((TUESDAY + timedelta(seconds=1)).isoformat(), job))
    store.db.execute("UPDATE trips SET updated_at = ?", ((TUESDAY + timedelta(minutes=8)).isoformat(),))

    def missed(t):
        return missed_runs([t], store.last_scheduled(), TUESDAY + timedelta(minutes=10), 6, saved=store.trips_saved(),
                           started=store.last_started()) == ["t"]
    assert missed(trip())                                 # still running, so its share of the paid searches stays its own
    store.mark_interrupted_jobs()
    assert missed(trip())
    assert not missed(trip(times=("07:05",)))             # moved to a time before the save: nothing had started for it
