"""The user's work calendar: weekends + public holidays (the `holidays` package) + personal overrides.
Used to count PTO days and to extend trips through long weekends."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from functools import lru_cache

import holidays
from pydantic import BaseModel, Field, field_validator


@lru_cache(maxsize=64)
def _public(country: str, subdiv: str | None, year: int) -> dict[date, str]:
    found = holidays.country_holidays(country, subdiv=subdiv, years=year)
    return {d: name.replace("Washington's Birthday", "Presidents' Day").replace("Juneteenth National Independence Day", "Juneteenth")
            for d, name in found.items()}  # as people call them


class WorkCalendar(BaseModel):
    country: str = "US"
    subdiv: str | None = None                                    # e.g. "GA" for state holidays
    extra_days_off: list[date] = Field(default_factory=list)     # company holidays, days already booked off
    worked_holidays: list[date] = Field(default_factory=list)    # public holidays you still work
    # Travel outside work hours uses no PTO that day. None = a travel day always counts.
    free_from: time | None = time(18)                            # earliest departure that needs no time off
    back_by: time | None = time(8)                               # latest landing that still makes a normal workday

    @field_validator("free_from", "back_by")
    @classmethod
    def _local_time(cls, v: time | None) -> time | None:
        if v is not None and v.tzinfo:
            raise ValueError("use a local time without a time zone")
        return v

    def holiday_name(self, d: date) -> str | None:
        if d in self.extra_days_off:
            return "Day off"
        if d in self.worked_holidays:
            return None
        return self.public_holiday(d)

    def public_holiday(self, d: date) -> str | None:
        """The public holiday on this date, including one you work."""
        return _public(self.country, self.subdiv, d.year).get(d)

    def is_day_off(self, d: date) -> bool:
        return d.weekday() >= 5 or self.holiday_name(d) is not None

    def pto_days(self, start: date, end: date) -> int:
        """Workdays from departure day to return day, inclusive (both travel days count as away)."""
        return sum(1 for i in range((end - start).days + 1) if not self.is_day_off(start + timedelta(days=i)))

    def trip_pto_days(self, leave: datetime, land: datetime) -> int:
        """PTO for a round trip that leaves home at `leave` and lands back home at `land` (home-local times)."""
        first, last = leave.date(), land.date()
        if self.free_from is not None and leave.time() >= self.free_from:
            first += timedelta(days=1)
        if self.back_by is not None and land.time() <= self.back_by:
            last -= timedelta(days=1)
        return self.pto_days(first, last)

    def extend_return(self, ret: date) -> date:
        """If the return day is a day off, move it to the last day of that run of days off."""
        if not self.is_day_off(ret):
            return ret
        while self.is_day_off(ret + timedelta(days=1)):
            ret += timedelta(days=1)
        return ret
