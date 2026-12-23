"""The user's work calendar: weekends + public holidays (the `holidays` package) + personal overrides.
Used to count PTO days and to extend trips through long weekends."""
from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache

import holidays
from pydantic import BaseModel, Field


@lru_cache(maxsize=64)
def _public(country: str, subdiv: str | None, year: int) -> dict[date, str]:
    return dict(holidays.country_holidays(country, subdiv=subdiv, years=year))


class WorkCalendar(BaseModel):
    country: str = "US"
    subdiv: str | None = None                                    # e.g. "GA" for state holidays
    extra_days_off: list[date] = Field(default_factory=list)     # company holidays, days already booked off
    worked_holidays: list[date] = Field(default_factory=list)    # public holidays you still work

    def holiday_name(self, d: date) -> str | None:
        if d in self.extra_days_off:
            return "Day off"
        if d in self.worked_holidays:
            return None
        return _public(self.country, self.subdiv, d.year).get(d)

    def is_day_off(self, d: date) -> bool:
        return d.weekday() >= 5 or self.holiday_name(d) is not None

    def pto_days(self, start: date, end: date) -> int:
        """Workdays from departure day to return day, inclusive (both travel days count as away)."""
        return sum(1 for i in range((end - start).days + 1) if not self.is_day_off(start + timedelta(days=i)))

    def extend_return(self, ret: date) -> date:
        """If the return day is a day off, move it to the last day of that run of days off."""
        if not self.is_day_off(ret):
            return ret
        while self.is_day_off(ret + timedelta(days=1)):
            ret += timedelta(days=1)
        return ret
