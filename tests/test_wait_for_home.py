"""Automatic runs on the server wait for the home computer, then go ahead without it before the day's catch-up window ends."""
import threading
from datetime import datetime, timedelta

import pytest

from flightlens import home, scheduler, services
from flightlens.config import MonitorConfig, TripConfig
from flightlens.due import GRACE_SECONDS, missed_runs

SEVEN = datetime(2026, 12, 8, 7, 0)


def trip(name="t", times=("07:00",), enabled=True, **monitor):
    return TripConfig(name=name, origin="BOS", destination="DEN", dates={"pairs": [["2038-01-08", "2038-01-10"]]},
                      monitor=MonitorConfig(enabled=enabled, times=list(times), **monitor))


class Clock:
    def __init__(self):
        self.now, self.mono = SEVEN, 1000.0

    def __call__(self):
        return self.now

    def on(self, **kw):
        step = timedelta(**kw)
        self.now, self.mono = self.now + step, self.mono + step.total_seconds()


class Rig:
    """The scheduler on the server, with its clock, its runs and the helper's contact in the test's hands."""

    def __init__(self, tmp_path, monkeypatch):
        self.clock, self.runs, self.paths = Clock(), [], services.Paths(tmp_path)
        self.queue = home.HomeQueue(clock=lambda: self.clock.mono)
        monkeypatch.setattr(home, "QUEUE", self.queue)
        monkeypatch.setenv("FLIGHTLENS_REQUIRE_ACCESS", "1")
        monkeypatch.setattr(services, "run_job", lambda *a: self.runs.append((a[2], self.clock.now)))
        self.store = services.open_store(self.paths)
        self.sched = scheduler.Scheduler(self.paths, clock=self.clock)
        self.sched.sched.start(paused=True)

    def save(self, *trips):
        for t in trips:
            self.store.save_trip(t)
        self.sched.reload()

    def due(self, name="t", paths=None):
        self.sched._start(paths or self.paths, "track", name, "schedule")

    def waiting(self):
        return [j for j in self.sched.sched.get_jobs() if j.id.endswith("@waiting")]

    def tick(self):
        for j in self.waiting():
            j.func(*j.args)

    def connected(self, seconds):
        """The helper asks for work every 5 seconds for this long."""
        for _ in range(0, seconds, 5):
            self.queue.next()
            self.clock.on(seconds=5)
            self.tick()


@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    r.save(trip())
    yield r
    r.sched.shutdown()


def test_a_run_waits_for_the_home_computer_and_starts_once_it_stays_connected(rig):
    rig.due()
    assert rig.runs == [] and len(rig.waiting()) == 1
    rig.clock.on(hours=3)
    rig.tick()
    assert rig.runs == []
    rig.connected(60)
    assert rig.runs == []                       # it may only have woken for a moment
    rig.connected(60)
    assert [r[0] for r in rig.runs] == ["t"] and rig.waiting() == []
    rig.connected(120)
    assert len(rig.runs) == 1


def test_short_wake_ups_never_start_a_run(rig):
    rig.due()
    for _ in range(20):
        rig.connected(60)
        rig.clock.on(minutes=5)
        rig.tick()
    assert rig.runs == []


def test_a_run_starts_at_once_when_the_home_computer_is_already_there(rig):
    rig.connected(120)
    rig.due()
    assert len(rig.runs) == 1 and rig.waiting() == []


def test_without_the_home_computer_it_runs_while_it_still_counts_as_due(rig):
    """The budget splits what is left between runs that are due, so waiting longer would let them reach the reserve."""
    rig.due()
    rig.clock.on(hours=5, minutes=54)
    rig.tick()
    assert rig.runs == []
    rig.clock.on(minutes=2)
    assert missed_runs([trip()], {}, rig.clock.now, GRACE_SECONDS / 3600) == ["t"]
    rig.tick()
    assert rig.runs == [("t", SEVEN + timedelta(hours=5, minutes=56))]


def test_a_late_run_never_waits_into_the_next_day(rig):
    rig.save(trip(times=("21:00",)))
    rig.clock.on(hours=14)
    rig.due()
    rig.clock.on(hours=2, minutes=55)
    rig.tick()
    assert len(rig.runs) == 1 and rig.runs[0][1].date() == SEVEN.date()


def test_after_a_restart_the_wait_keeps_its_first_deadline_but_gives_the_helper_time_to_connect(rig):
    rig.clock.on(hours=5)
    rig.due()
    assert rig.waiting()[0].args[-1] == SEVEN + timedelta(hours=5, minutes=55)
    rig.waiting()[0].remove()
    rig.clock.on(minutes=54)
    rig.due()
    rig.connected(120)
    assert len(rig.runs) == 1                   # not at 12:55, when the helper had been back for a minute


def test_a_waiting_run_outlives_a_trip_being_saved_but_not_being_switched_off(rig):
    rig.save(trip("other"))
    rig.due()
    rig.due("other")
    rig.save(trip())
    assert len(rig.waiting()) == 2
    rig.save(trip(enabled=False))
    assert [j.args[2] for j in rig.waiting()] == ["other"]


def test_a_trips_next_run_replaces_the_one_still_waiting(rig):
    rig.save(trip(times=("07:00", "11:00")))
    rig.due()
    rig.clock.on(hours=4)
    rig.due()
    [job] = rig.waiting()
    assert job.args[-1] == SEVEN + timedelta(hours=9, minutes=55)
    job.remove()
    rig.due()
    rig.connected(120)
    rig.due()
    assert len(rig.runs) == 2 and rig.waiting() == []


def test_friends_runs_and_local_runs_never_wait(rig, monkeypatch):
    friend = services.Paths(rig.paths.root, "f1")
    rig.due(paths=friend)
    assert len(rig.runs) == 1 and rig.waiting() == []
    monkeypatch.delenv("FLIGHTLENS_REQUIRE_ACCESS")
    rig.due()
    assert len(rig.runs) == 2 and rig.waiting() == []


def test_the_activity_page_is_told_what_waits_and_until_when(rig):
    rig.due()
    waiting = [u for u in rig.sched.upcoming(rig.paths) if u["waiting_until"]]
    assert [(u["trip"], u["next_run"], u["waiting_until"]) for u in waiting] == [("t", None, "2026-12-08T12:55:00")]
    assert [u["waiting_until"] for u in rig.sched.upcoming(rig.paths) if u["next_run"]] == [None]


def test_the_real_scheduler_starts_a_waiting_run(rig, monkeypatch):
    ran = threading.Event()
    monkeypatch.setattr(services, "run_job", lambda *a: ran.set())
    monkeypatch.setattr(scheduler, "LOOK_EVERY_S", 0.05)
    rig.due()
    for _ in range(24):
        rig.queue.next()
        rig.clock.on(seconds=5)
    rig.queue.next()
    rig.sched.sched.resume()
    assert ran.wait(5)
