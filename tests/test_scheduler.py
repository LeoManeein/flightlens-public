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
