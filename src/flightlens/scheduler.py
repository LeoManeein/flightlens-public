"""Scheduled tracking: each person's trips with monitoring on run `track` at its configured local times. The nightly
backup (offsite.py) runs here too.

Runs in the `flightlens serve` process. Two things make it survive a sleeping laptop:
- a one-minute heartbeat: APScheduler waits on a monotonic clock, which stops during macOS sleep,
  so without a short tick a 07:00 run missed while asleep was never noticed on wake (2026-12-05);
- a startup catch-up: a slot missed while the server wasn't running runs once, within the grace.

On the deployed server the owner's free searches need the home computer (home.py), so a run that is due while it is away waits
for it. After WAIT_FOR_HOME the run starts anyway, with the SerpApi backup. A restart ends the wait; the catch-up resumes it.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, time, timedelta
from functools import partial

from apscheduler.jobstores.base import JobLookupError
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from flightlens import accounts, home, offsite, services
from flightlens.config import TripConfig
from flightlens.due import GRACE_SECONDS, WEEKLY_GRACE_SECONDS, last_slot, missed_runs
from flightlens.storage import Store

log = logging.getLogger(__name__)
BACKUP = "/backup"  # no trip's job id starts with a slash
WAITING = "@waiting"
WAIT_FOR_HOME = timedelta(seconds=GRACE_SECONDS, minutes=-5)  # still due when it starts, so runs share the paid searches (budget.py)
RECONNECT = timedelta(minutes=3)  # after a restart, when the helper has only just come back
LOOK_EVERY_S = 20


def _job_id(paths: services.Paths, trip: str) -> str:
    """Two people may have trips with the same name."""
    return f"{paths.person}/{trip}" if paths.person else trip


def _noop() -> None:
    """Heartbeat: forces the scheduler loop to re-check the wall clock at least once a minute."""


class Scheduler:
    def __init__(self, paths: services.Paths, clock: Callable[[], datetime] = datetime.now):
        self.paths, self._clock = paths, clock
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
            missed += [(paths, name) for name in missed_runs(trips, store.last_scheduled(), datetime.now(), GRACE_SECONDS / 3600,
                                                             partial(services.start_time, paths), store.trips_saved(),
                                                             store.last_started())]
        for i, (paths, name) in enumerate(missed):
            self.sched.add_job(self._start, "date", run_date=datetime.now() + timedelta(seconds=15 + 30 * i),
                               args=[paths, "track", name, "schedule"], id=f"{_job_id(paths, name)}@catch-up")

    def _start(self, paths: services.Paths, kind: str, trip: str, trigger: str) -> None:
        """Run a trip that is due, now or once the home computer is there."""
        if not paths.person and home.on_server() and not home.QUEUE.steady() and (until := self._wait_until(paths, trip)):
            self.sched.add_job(self._when_home, "interval", seconds=LOOK_EVERY_S, args=[paths, kind, trip, trigger, until],
                               id=_job_id(paths, trip) + WAITING, replace_existing=True)
            return
        self._stop_waiting(paths, trip)
        services.run_job(paths, kind, trip, trigger)

    def _wait_until(self, paths: services.Paths, name: str) -> datetime | None:
        try:
            trip = services.all_trips(services.open_store(paths), paths).get(name)
        except Exception as e:  # noqa: BLE001 — the run itself records what is wrong
            log.error("can't wait for the home computer: %s", type(e).__name__)
            return None
        now = self._clock()
        if trip is None or (slot := last_slot(trip, now, partial(services.start_time, paths))) is None:
            return None
        return max(min(slot + WAIT_FOR_HOME, datetime.combine(slot, time(23, 50))), now + RECONNECT)

    def _when_home(self, paths: services.Paths, kind: str, trip: str, trigger: str, until: datetime) -> None:
        if (home.QUEUE.steady() or self._clock() >= until) and self._stop_waiting(paths, trip):
            services.run_job(paths, kind, trip, trigger)

    def _stop_waiting(self, paths: services.Paths, trip: str) -> bool:
        try:
            self.sched.remove_job(_job_id(paths, trip) + WAITING)
            return True
        except JobLookupError:
            return False

    def reload(self) -> None:
        """(Re)build jobs from the trips table — call after a trip's monitor settings or the list of people change."""
        with self._reloading:
            everyone = self._everyones_trips()
            on = {_job_id(paths, t.name) + WAITING for paths, _, trips in everyone for t in trips if t.monitor.enabled}
            for job in self.sched.get_jobs():
                if not job.id.endswith("@catch-up") and job.id not in on:  # a waiting run stays while its trip is on
                    with suppress(JobLookupError):  # a waiting run may just have started
                        job.remove()
            self.sched.add_job(_noop, "interval", minutes=1, id="heartbeat")
            if offsite.is_on():
                self.sched.add_job(offsite.back_up, CronTrigger(hour=offsite.AT[0], minute=offsite.AT[1]), args=[self.paths], id=BACKUP)
            for paths, _, trips in everyone:
                for trip in trips:
                    if not trip.monitor.enabled:
                        continue
                    day = trip.monitor.weekday
                    for hhmm in trip.monitor.times:
                        t = services.start_time(paths, trip.name, hhmm)
                        self.sched.add_job(self._start, CronTrigger(day_of_week=day, hour=t.hour, minute=t.minute),
                                           misfire_grace_time=WEEKLY_GRACE_SECONDS if day else GRACE_SECONDS,
                                           args=[paths, "track", trip.name, "schedule"], id=f"{_job_id(paths, trip.name)}@{hhmm}")

    def upcoming(self, paths: services.Paths) -> list[dict]:
        """One person's coming runs, and those waiting for the home computer: they have no set time, only the latest one."""
        jobs = [j for j in self.sched.get_jobs() if j.id != "heartbeat" and not j.id.startswith(BACKUP) and j.args[0] == paths]
        return sorted(({"id": j.id, "trip": j.args[2],
                        "next_run": j.next_run_time.isoformat() if j.next_run_time and not j.id.endswith(WAITING) else None,
                        "waiting_until": j.args[4].isoformat(timespec="seconds") if j.id.endswith(WAITING) else None}
                       for j in jobs), key=lambda j: j["next_run"] or "")

    def shutdown(self) -> None:
        if self.sched.running:
            self.sched.shutdown(wait=False)
