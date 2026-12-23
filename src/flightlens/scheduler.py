"""Scheduled tracking: each trip with monitoring on runs `track` at its configured local times.

Runs in the `flightlens serve` process. Two things make it survive a sleeping laptop:
- a one-minute heartbeat: APScheduler waits on a monotonic clock, which stops during macOS sleep,
  so without a short tick a 07:00 run missed while asleep was never noticed on wake (2026-12-05);
- a startup catch-up: a slot missed while the server wasn't running runs once, within the grace.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from flightlens import services

GRACE_SECONDS = 6 * 3600


def missed_runs(trips, last_scheduled: dict[str, datetime], now: datetime, grace_hours: float) -> list[str]:
    """Trips whose most recent slot today has passed (within the grace) without a scheduled run since."""
    out = []
    for t in trips:
        if not t.monitor.enabled:
            continue
        slots = [datetime.combine(now.date(), time.fromisoformat(h)) for h in t.monitor.times]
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


def _noop() -> None:
    """Heartbeat: forces the scheduler loop to re-check the wall clock at least once a minute."""


class Scheduler:
    def __init__(self, paths: services.Paths):
        self.paths = paths
        self.sched = BackgroundScheduler(job_defaults={"coalesce": True, "max_instances": 1,
                                                       "misfire_grace_time": GRACE_SECONDS})

    def start(self) -> None:
        self.reload()
        self.sched.start()
        self._catch_up()

    def _catch_up(self) -> None:
        store = services.open_store(self.paths)
        last: dict[str, datetime] = {}
        for r in store.db.execute("SELECT trip, MAX(started_at) FROM job_runs WHERE trigger = 'schedule' GROUP BY trip"):
            last[r[0]] = datetime.fromisoformat(r[1])
        trips = services.all_trips(store, self.paths).values()
        for i, name in enumerate(missed_runs(trips, last, datetime.now(), GRACE_SECONDS / 3600)):
            self.sched.add_job(services.run_job, "date", run_date=datetime.now() + timedelta(seconds=15 + 30 * i),
                               args=[self.paths, "track", name, "schedule"], id=f"{name}@catch-up")

    def reload(self) -> None:
        """(Re)build jobs from the trips table — call after a trip's monitor settings change."""
        for job in self.sched.get_jobs():
            if not job.id.endswith("@catch-up"):
                job.remove()
        self.sched.add_job(_noop, "interval", minutes=1, id="heartbeat")
        store = services.open_store(self.paths)
        for trip in services.all_trips(store, self.paths).values():
            if not trip.monitor.enabled:
                continue
            for hhmm in trip.monitor.times:
                t = time.fromisoformat(hhmm)
                self.sched.add_job(services.run_job, CronTrigger(hour=t.hour, minute=t.minute),
                                   args=[self.paths, "track", trip.name, "schedule"], id=f"{trip.name}@{hhmm}")

    def upcoming(self) -> list[dict]:
        return sorted(({"id": j.id, "trip": j.args[2], "next_run": j.next_run_time.isoformat() if j.next_run_time else None}
                       for j in self.sched.get_jobs() if j.id != "heartbeat"), key=lambda j: j["next_run"] or "")

    def shutdown(self) -> None:
        if self.sched.running:
            self.sched.shutdown(wait=False)
