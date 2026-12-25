"""Scheduled tracking: each person's trips with monitoring on run `track` at its configured local times. The nightly
backup (offsite.py) runs here too.

Runs in the `flightlens serve` process. Two things make it survive a sleeping laptop:
- a one-minute heartbeat: APScheduler waits on a monotonic clock, which stops during macOS sleep,
  so without a short tick a 07:00 run missed while asleep was never noticed on wake (2026-12-05);
- a startup catch-up: a slot missed while the server wasn't running runs once, within the grace.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime, time, timedelta
from functools import partial

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from flightlens import accounts, offsite, services
from flightlens.config import TripConfig
from flightlens.storage import Store

log = logging.getLogger(__name__)
GRACE_SECONDS = 6 * 3600
BACKUP = "/backup"  # no trip's job id starts with a slash


def missed_runs(trips, last_scheduled: dict[str, datetime], now: datetime, grace_hours: float,
                start: Callable[[str, str], time] = lambda trip, hhmm: time.fromisoformat(hhmm)) -> list[str]:
    """Trips whose most recent slot today has passed (within the grace) without a scheduled run since."""
    out = []
    for t in trips:
        if not t.monitor.enabled:
            continue
        slots = [datetime.combine(now.date(), start(t.name, h)) for h in t.monitor.times]
        due = [s for s in slots if s <= now]
        if not due:
            continue
        slot = max(due)
        if now - slot > timedelta(hours=grace_hours):
            continue
        last = last_scheduled.get(t.name)
        if last is None or last < slot:
            out.append(t.name)
    return out


def _job_id(paths: services.Paths, trip: str) -> str:
    """Two people may have trips with the same name."""
    return f"{paths.person}/{trip}" if paths.person else trip


def _noop() -> None:
    """Heartbeat: forces the scheduler loop to re-check the wall clock at least once a minute."""


class Scheduler:
    def __init__(self, paths: services.Paths):
        self.paths = paths
        self._reloading = threading.Lock()  # people can save trips at the same time
        self.sched = BackgroundScheduler(job_defaults={"coalesce": True, "max_instances": 1,
                                                       "misfire_grace_time": GRACE_SECONDS})

    def start(self) -> None:
        self.reload()
        self.sched.start()
        self._catch_up()

    def _everyones_trips(self) -> list[tuple[services.Paths, Store, list[TripConfig]]]:
        """Anyone whose data can't be read is left out, so the others' searches still run. The Admin page shows which friend."""
        found = []
        for paths in accounts.everyone(self.paths):
            try:
                store = services.open_store(paths)
                found.append((paths, store, list(services.all_trips(store, paths).values())))
            except Exception as e:  # noqa: BLE001
                log.error("no searches scheduled for %s: their data can't be read (%s)", paths.person or "the owner", type(e).__name__)
        return found

    def _catch_up(self) -> None:
        if offsite.is_on() and offsite.is_due(self.paths, datetime.now()):
            self.sched.add_job(offsite.back_up, "date", run_date=datetime.now() + timedelta(seconds=10),
                               args=[self.paths], id=f"{BACKUP}@catch-up")
        missed = []
        for paths, store, trips in self._everyones_trips():
            last: dict[str, datetime] = {}
            for r in store.db.execute("SELECT trip, MAX(started_at) FROM job_runs WHERE trigger = 'schedule' GROUP BY trip"):
                last[r[0]] = datetime.fromisoformat(r[1])
            missed += [(paths, name) for name in missed_runs(trips, last, datetime.now(), GRACE_SECONDS / 3600,
                                                                    partial(services.start_time, paths))]
        for i, (paths, name) in enumerate(missed):
            self.sched.add_job(services.run_job, "date", run_date=datetime.now() + timedelta(seconds=15 + 30 * i),
                               args=[paths, "track", name, "schedule"], id=f"{_job_id(paths, name)}@catch-up")

    def reload(self) -> None:
        """(Re)build jobs from the trips table — call after a trip's monitor settings or the list of people change."""
        with self._reloading:
            for job in self.sched.get_jobs():
                if not job.id.endswith("@catch-up"):
                    job.remove()
            self.sched.add_job(_noop, "interval", minutes=1, id="heartbeat")
            if offsite.is_on():
                self.sched.add_job(offsite.back_up, CronTrigger(hour=offsite.AT[0], minute=offsite.AT[1]), args=[self.paths], id=BACKUP)
            for paths, _, trips in self._everyones_trips():
                for trip in trips:
                    if not trip.monitor.enabled:
                        continue
                    for hhmm in trip.monitor.times:
                        t = services.start_time(paths, trip.name, hhmm)
                        self.sched.add_job(services.run_job, CronTrigger(hour=t.hour, minute=t.minute),
                                           args=[paths, "track", trip.name, "schedule"], id=f"{_job_id(paths, trip.name)}@{hhmm}")

    def upcoming(self, paths: services.Paths) -> list[dict]:
        """One person's coming runs."""
        jobs = [j for j in self.sched.get_jobs() if j.id != "heartbeat" and not j.id.startswith(BACKUP) and j.args[0] == paths]
        return sorted(({"id": j.id, "trip": j.args[2], "next_run": j.next_run_time.isoformat() if j.next_run_time else None}
                       for j in jobs), key=lambda j: j["next_run"] or "")

    def shutdown(self) -> None:
        if self.sched.running:
            self.sched.shutdown(wait=False)
