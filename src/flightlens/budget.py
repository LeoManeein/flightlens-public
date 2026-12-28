"""Monthly SerpApi budget: our own ledger, a reserve for manual checks, and a per-run allowance
that spreads what's left across the scheduled runs remaining this month."""
from __future__ import annotations

import calendar
from collections.abc import Callable
from datetime import datetime, time, timedelta

from pydantic import BaseModel, Field, model_validator

from flightlens.config import WEEKDAYS, TripConfig
from flightlens.due import GRACE_SECONDS, missed_runs, starting_at
from flightlens.flexible import needs_paid

FREE_PLAN = 250  # SerpApi's free plan, assumed until SerpApi says what the plan allows


class BudgetSettings(BaseModel):
    own_limit: int | None = Field(default=None, ge=0)  # stop earlier than the plan does; None: the plan's limit
    reserve: int = 40        # kept back for manual checks; scheduled runs never touch it

    @model_validator(mode="before")
    @classmethod
    def _older(cls, data):
        """Settings once held `monthly_cap`, which was 250 unless someone changed it."""
        if isinstance(data, dict) and "monthly_cap" in data and "own_limit" not in data:
            data = {**data, "own_limit": None if data["monthly_cap"] == FREE_PLAN else data["monthly_cap"]}
        return data


class BudgetStatus(BaseModel):
    month: str
    cap: int
    plan_limit: int | None   # what SerpApi says the plan allows a month
    reserve: int
    used: int                # SerpApi's count plus our calls since it was asked; our own ledger if it wasn't asked this month
    ledger_used: int
    provider_used: int | None
    checked_at: str | None   # when SerpApi gave its count
    remaining: int
    runs_left: int
    per_run_allowance: int   # SerpApi calls each scheduled run may spend
    manual_available: int    # what a manual check may spend


def month_of(at: datetime) -> str:
    return at.strftime("%Y-%m")


def at_set_time(trip: str, hhmm: str) -> time:
    return time.fromisoformat(hhmm)


def _spends(t: TripConfig, every: bool) -> bool:
    """Its automatic runs may use paid calls. `every`: all runs do, as friends' searches are paid."""
    return t.monitor.enabled and (every or t.monitor.verify_top > 0 or needs_paid(t))


def scheduled_runs_left(trips: list[TripConfig], now: datetime, every: bool = False,
                        start: Callable[[str, str], time] = at_set_time) -> int:
    """Scheduled run slots from `now` to the end of the month, for trips with monitoring on that spend anything: with
    `every`, all of them, else those with seller checks. `start`: when a trip's run really starts (services.start_time)."""
    last_day = calendar.monthrange(now.year, now.month)[1]
    n = 0
    for t in trips:
        if not _spends(t, every):
            continue
        for hhmm in t.monitor.times:
            first = datetime.combine(now.date(), start(t.name, hhmm))
            if first <= now:
                first += timedelta(days=1)
            if first.month == now.month:
                days = range(first.day, last_day + 1)
                n += len(days) if t.monitor.weekday is None else sum(
                    WEEKDAYS[now.replace(day=d).weekday()] == t.monitor.weekday for d in days)
    return n


def budget_status(store, trips: list[TripConfig], settings: BudgetSettings, now: datetime,
                  provider: dict | None = None, paid_searches: bool = False,
                  start: Callable[[str, str], time] = at_set_time, planned: bool = False) -> BudgetStatus:
    """`provider` is SerpApi's own count (services.remember_usage). It is right about searches made elsewhere too, so it
    decides; our ledger only adds what we spent since. With `paid_searches` (friends) every automatic run spends, and the
    one starting at `now` gets a share too. The owner's runs that are due and not finished each get one: trips can start at the
    same time, and together they must not touch the reserve. `planned`: `now` is a coming run's start. The runs before it will be done by
    then, so only those that start with it count."""
    provider = provider or {}
    ledger, plan = store.serp_usage(month_of(now)), provider.get("limit")
    current = provider.get("month") == month_of(now) and provider.get("used") is not None
    since = 0
    if current and "ledger_id" in provider:
        since = store.serp_usage(month_of(now), after=provider["ledger_id"])
    elif current:  # saved before this was recorded, so it doesn't say which of our calls it includes: use the higher count
        since = max(0, ledger - provider["used"])
    used = provider["used"] + since if current else ledger
    cap = min((x for x in (settings.own_limit, plan) if x is not None), default=FREE_PLAN)
    remaining = max(0, cap - used)
    if current and provider.get("left") is not None:
        remaining = min(remaining, max(0, provider["left"] - since))
    runs_left = scheduled_runs_left(trips, now, every=paid_searches, start=start)
    spending = [t for t in trips if _spends(t, paid_searches)]
    if paid_searches:
        shares = runs_left + 1
    else:
        due = starting_at(spending, now, start) if planned else []
        if not due:  # a run caught up after a restart has no set time either
            due = missed_runs(spending, store.last_scheduled(), now, GRACE_SECONDS / 3600, start, store.trips_saved(),
                              store.last_started())
        shares = runs_left + max(1, len(due)) if spending else 0
    spendable = max(0, remaining - settings.reserve)
    allowance = spendable // shares if shares else 0
    return BudgetStatus(month=month_of(now), cap=cap, plan_limit=plan, reserve=settings.reserve, used=used, ledger_used=ledger,
                        provider_used=provider["used"] if current else None, checked_at=provider.get("checked_at") if current else None,
                        remaining=remaining, runs_left=runs_left, per_run_allowance=allowance, manual_available=remaining)
