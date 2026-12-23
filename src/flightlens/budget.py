"""Monthly SerpApi budget: our own ledger, a reserve for manual checks, and a per-run allowance
that spreads what's left across the scheduled runs remaining this month."""
from __future__ import annotations

import calendar
from datetime import datetime, time, timedelta

from pydantic import BaseModel

from flightlens.config import TripConfig


class BudgetSettings(BaseModel):
    monthly_cap: int = 250   # SerpApi free plan
    reserve: int = 40        # kept back for manual checks; scheduled runs never touch it


class BudgetStatus(BaseModel):
    month: str
    cap: int
    reserve: int
    used: int                # max(our ledger, SerpApi's own count when known)
    ledger_used: int
    provider_used: int | None
    remaining: int
    runs_left: int
    per_run_allowance: int   # SerpApi calls each scheduled run may spend
    manual_available: int    # what a manual check may spend


def month_of(at: datetime) -> str:
    return at.strftime("%Y-%m")


def scheduled_runs_left(trips: list[TripConfig], now: datetime) -> int:
    """Scheduled run slots from `now` to the end of the month, for trips with monitoring on."""
    last_day = calendar.monthrange(now.year, now.month)[1]
    n = 0
    for t in trips:
        if not t.monitor.enabled or t.monitor.verify_top <= 0:
            continue
        for hhmm in t.monitor.times:
            first = datetime.combine(now.date(), time.fromisoformat(hhmm))
            if first <= now:
                first += timedelta(days=1)
            if first.month == now.month:
                n += last_day - first.day + 1
    return n


def budget_status(store, trips: list[TripConfig], settings: BudgetSettings, now: datetime,
                  provider_used: int | None = None) -> BudgetStatus:
    ledger = store.serp_usage(month_of(now))
    used = max(ledger, provider_used or 0)
    remaining = max(0, settings.monthly_cap - used)
    runs_left = scheduled_runs_left(trips, now)
    spendable = max(0, remaining - settings.reserve)
    allowance = spendable // runs_left if runs_left else 0
    return BudgetStatus(month=month_of(now), cap=settings.monthly_cap, reserve=settings.reserve, used=used,
                        ledger_used=ledger, provider_used=provider_used, remaining=remaining, runs_left=runs_left,
                        per_run_allowance=allowance, manual_available=remaining)
