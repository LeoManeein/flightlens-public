"""Trip configuration (config/trips.yaml) — every preference is user-editable there."""
from __future__ import annotations

from datetime import date, time
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


class _Model(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")


class TimeWindow(_Model):
    """Inclusive local-time window; either end may be open."""

    start: time | None = None
    end: time | None = None

    def contains(self, t: time) -> bool:
        return (self.start is None or t >= self.start) and (self.end is None or t <= self.end)

    def describe(self) -> str:
        s = self.start.strftime("%H:%M") if self.start else "any"
        e = self.end.strftime("%H:%M") if self.end else "any"
        return f"{s}–{e}"


def _window(v):
    """Accept ["05:00", "09:00"], [null, "15:00"], or a mapping."""
    if isinstance(v, (list, tuple)):
        if len(v) != 2:
            raise ValueError("time window must be [start, end]")
        return {"start": v[0], "end": v[1]}
    return v


class LegPrefs(_Model):
    depart_between: TimeWindow | None = None
    arrive_between: TimeWindow | None = None
    arrive_same_day: bool = False

    _v = field_validator("depart_between", "arrive_between", mode="before")(lambda cls, v: _window(v))


class DatePattern(_Model):
    depart: str
    return_: str = Field(alias="return")

    @field_validator("depart", "return_")
    @classmethod
    def _weekday(cls, v: str) -> str:
        v = v.lower()[:3]
        if v not in WEEKDAYS:
            raise ValueError(f"unknown weekday {v!r}")
        return v


class DateSpec(_Model):
    start: date | None = None
    end: date | None = None
    patterns: list[DatePattern] = Field(default_factory=list)
    pairs: list[tuple[date, date]] = Field(default_factory=list)
    exclude_dates: list[date] = Field(default_factory=list)
    extend_through_holidays: bool = True   # also return on the last day off when a weekend touches a holiday


class TripPrefs(_Model):
    max_stops: int = 1
    max_duration_hours: float | None = None
    carry_on_required: bool = True
    exclude_carriers: list[str] = Field(default_factory=list)
    min_hours_at_destination: float | None = None   # landing → departing the destination
    # Ranking trade-offs (effective cost = price + PTO days × pto_day_cost − days there × extra_day_value)
    pto_day_cost: float = 150
    extra_day_value: float = 100


class ReferenceObservation(_Model):
    """A previously seen price kept for context — never shown as a current fare."""

    price: float
    description: str
    observed: str | None = None


class MonitorConfig(_Model):
    """Scheduled tracking for a trip (local time of the machine running `flightlens serve`)."""

    enabled: bool = False
    times: list[str] = Field(default_factory=lambda: ["07:00"])  # "HH:MM"
    verify_top: int = 3              # seller-check this many cheapest options after each search
    max_calls_per_run: int = 12      # SerpApi cap per run (the monthly allowance may lower it)
    # Scheduled runs re-check an option's seller only if something changed:
    recheck_after_days: float = 3    # ...its last check is older than this,
    recheck_price_move: float = 10   # ...or its search price moved at least this many $ (or it's new / last check failed)
    alerts: bool = True              # send alerts (Discord) for deals, drops and failures
    alert_min_drop: float = 15       # re-alert the same option only after it drops at least this many $ more

    @field_validator("times")
    @classmethod
    def _times(cls, v: list[str]) -> list[str]:
        """Valid and listed once: the scheduler refuses two jobs for the same trip and time."""
        unique: dict[time, str] = {}
        for t in v:
            unique.setdefault(time.fromisoformat(t), t)
        return list(unique.values())


class WatchedOption(_Model):
    """Exact flights to re-check (airline-direct) on every run, e.g. the current winner."""

    label: str = "watched"
    out_date: date
    out_flights: list[str]       # marketing flight codes, e.g. ["WS100", "WS200"]
    ret_date: date | None = None
    ret_flights: list[str] = Field(default_factory=list)


class TripConfig(_Model):
    name: str
    origin: str
    destination: str
    dates: DateSpec
    outbound_dates: list[date] = Field(default_factory=list)
    inbound_dates: list[date] = Field(default_factory=list)
    outbound: LegPrefs = Field(default_factory=LegPrefs)
    return_: LegPrefs = Field(default_factory=LegPrefs, alias="return")
    prefs: TripPrefs = Field(default_factory=TripPrefs)
    target_price: float | None = None
    reference_observations: list[ReferenceObservation] = Field(default_factory=list)
    monitor: MonitorConfig = Field(default_factory=MonitorConfig)
    watch: list[WatchedOption] = Field(default_factory=list)

    def to_json(self) -> dict:
        return self.model_dump(mode="json", by_alias=True)


def load_trips(path: Path) -> dict[str, TripConfig]:
    raw = yaml.safe_load(path.read_text()) or {}
    return {name: TripConfig(name=name, **body) for name, body in (raw.get("trips") or {}).items()}
