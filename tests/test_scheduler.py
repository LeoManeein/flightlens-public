from datetime import datetime

from flightlens.config import MonitorConfig, TripConfig
from flightlens.scheduler import missed_runs


def trip(name="t", times=("07:00",), enabled=True):
    return TripConfig(name=name, origin="BOS", destination="DEN", dates={"pairs": [["2038-01-08", "2038-01-10"]]},
                      monitor=MonitorConfig(enabled=enabled, times=list(times)))


def test_missed_morning_run_is_caught_up_within_grace():
    now = datetime(2026, 12, 5, 10, 42)
    assert missed_runs([trip()], {}, now, grace_hours=6) == ["t"]


def test_no_catch_up_when_it_already_ran_or_grace_passed_or_not_due():
    assert missed_runs([trip()], {"t": datetime(2026, 12, 5, 7, 0, 5)}, datetime(2026, 12, 5, 10, 42), 6) == []
    assert missed_runs([trip()], {}, datetime(2026, 12, 5, 13, 30), 6) == []
    assert missed_runs([trip()], {}, datetime(2026, 12, 5, 6, 30), 6) == []
    assert missed_runs([trip(enabled=False)], {}, datetime(2026, 12, 5, 10, 42), 6) == []


def test_yesterdays_run_does_not_count_for_today():
    assert missed_runs([trip()], {"t": datetime(2026, 12, 4, 7, 0)}, datetime(2026, 12, 5, 8, 0), 6) == ["t"]


def test_a_run_time_listed_twice_is_scheduled_once(tmp_path):
    from fastapi.testclient import TestClient

    from flightlens.scheduler import Scheduler
    from flightlens.services import Paths
    from flightlens.web.api import create_app

    sched = Scheduler(Paths(tmp_path))
    sched.reload()
    sched.sched.start(paused=True)
    try:
        c = TestClient(create_app(Paths(tmp_path), scheduler=sched))
        trip = c.get("/api/settings/defaults").json()["new_trip"] | {"origin": "BOS", "destination": "DEN"}
        trip["monitor"] |= {"enabled": True, "times": ["07:00", "19:00", "07:00", "07:00:00"]}
        saved = c.put("/api/trips/x", json=trip, headers={"If-None-Match": "*"})
        assert saved.status_code == 200 and saved.json()["monitor"]["times"] == ["07:00", "19:00"]
        assert sorted(j["id"] for j in sched.upcoming()) == ["x@07:00", "x@19:00"]
    finally:
        sched.shutdown()
