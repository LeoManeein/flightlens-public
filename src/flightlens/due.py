"""Which automatic runs are due and not done yet. The scheduler catches them up after a restart (scheduler.py), and runs that
start together share the paid searches left (budget.py)."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, time, timedelta

from flightlens.config import WEEKDAYS

GRACE_SECONDS = 6 * 3600
WEEKLY_GRACE_SECONDS = 24 * 3600  # longer, because the next run is a week away


def missed_runs(trips, last_scheduled: dict[str, datetime], now: datetime, grace_hours: float,
                start: Callable[[str, str], time] = lambda trip, hhmm: time.fromisoformat(hhmm),
                saved: dict[str, datetime] | None = None, started: dict[str, datetime] | None = None) -> list[str]:
    """Trips whose most recent slot today has passed (within the grace) without a scheduled run since. A weekly trip's slot
    may also be yesterday's. `saved`: when each trip was last saved; a time before that may not have been its time yet,
    unless a run had `started` for it."""
    out = []
    for t in trips:
        if not t.monitor.enabled:
            continue
        weekly = t.monitor.weekday is not None
        days = [now.date()]
        if weekly:
            days = [d for d in (now.date(), now.date() - timedelta(days=1)) if WEEKDAYS[d.weekday()] == t.monitor.weekday]
        slots = [datetime.combine(d, start(t.name, h)) for d in days for h in t.monitor.times]
        due = [s for s in slots if s <= now]
        if not due:
            continue
        slot = max(due)
        if now - slot > (timedelta(seconds=WEEKLY_GRACE_SECONDS) if weekly else timedelta(hours=grace_hours)):
            continue
        begun = (started or {}).get(t.name)
        if saved and t.name in saved and slot < saved[t.name] and (begun is None or begun < slot):
            continue
        last = last_scheduled.get(t.name)
        if last is None or last < slot:
            out.append(t.name)
    return out


def starting_at(trips, at: datetime, start: Callable[[str, str], time]) -> list[str]:
    """Trips with an automatic run at this very time."""
    return [t.name for t in trips if t.monitor.enabled and t.monitor.weekday in (None, WEEKDAYS[at.weekday()])
            and any(datetime.combine(at.date(), start(t.name, h)) == at for h in t.monitor.times)]
