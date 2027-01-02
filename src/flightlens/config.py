"""Trip configuration (config/trips.yaml) — every preference is user-editable there."""
from __future__ import annotations

import re
from datetime import date, time, timedelta
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer, model_validator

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
        v = {"start": v[0], "end": v[1]}
    if isinstance(v, dict) and not (v.get("start") or v.get("end")) and v.keys() <= {"start", "end"}:
        return None  # no limit
    return v


class LegPrefs(_Model):
    depart_between: TimeWindow | None = None
    arrive_between: TimeWindow | None = None
    arrive_same_day: bool = False

    _v = field_validator("depart_between", "arrive_between", mode="before")(lambda cls, v: _window(v))


def _weekday(v: str) -> str:
    v = v.lower()[:3]
    if v not in WEEKDAYS:
        raise ValueError(f"unknown weekday {v!r}")
    return v


class DatePattern(_Model):
    depart: str
    return_: str = Field(alias="return")

    @field_validator("depart", "return_")
    @classmethod
    def _day(cls, v: str) -> str:
        return _weekday(v)


class FlexDates(_Model):
    """What someone asked for in flexible dates. What is searched is worked out from it (flexible.py): `DateSpec.pairs` for a length
    of stay, `outbound_dates` for one way, and for weekends the patterns themselves."""

    one_way: bool = False
    nights: tuple[int, int] | None = None                    # stay at least and at most this long. None: weekends, or one way
    months: list[str] = Field(default_factory=list)          # "2038-08". Without any, from DateSpec.start to end
    around: date | None = None                               # with nights, in place of months: away on this day, or home that day
    leave_on: list[str] = Field(default_factory=list)        # weekdays. None: any
    home_on: list[str] = Field(default_factory=list)
    skip_weeks: list[date] = Field(default_factory=list)     # weekends left out, by the Monday of their week
    all: bool = False       # a friend's choice to pay for searching every one
    estimate: bool = False  # too many to search in full. Only those chosen by price estimate are, and until then none

    @field_validator("nights")
    @classmethod
    def _stay(cls, v: tuple[int, int] | None) -> tuple[int, int] | None:
        if v and not 1 <= v[0] <= v[1] <= 90:
            raise ValueError("a stay can be 1 to 90 nights")
        return v

    @field_validator("skip_weeks")
    @classmethod
    def _mondays(cls, v: list[date]) -> list[date]:
        return sorted({d - timedelta(days=d.weekday()) for d in v})

    @field_validator("months")
    @classmethod
    def _months(cls, v: list[str]) -> list[str]:
        if len(v) > 6:
            raise ValueError("choose at most 6 months")
        return sorted({f"{date.fromisoformat(f'{m}-01'):%Y-%m}" for m in v})

    @field_validator("leave_on", "home_on")
    @classmethod
    def _days(cls, v: list[str]) -> list[str]:
        return sorted({_weekday(d) for d in v}, key=WEEKDAYS.index)


class DateSpec(_Model):
    start: date | None = None
    end: date | None = None
    patterns: list[DatePattern] = Field(default_factory=list)
    pairs: list[tuple[date, date]] = Field(default_factory=list)
    exclude_dates: list[date] = Field(default_factory=list)
    extend_through_holidays: bool = True   # also return on the last day off when a weekend touches a holiday
    flex: FlexDates | None = None

    @model_serializer(mode="wrap")
    def _flex_only_when_set(self, handler):
        """Left out while unset, so a version from before it can still read the trip after a rollback."""
        return {k: v for k, v in handler(self).items() if k != "flex" or v is not None}


class TripPrefs(_Model):
    max_stops: int = 1
    max_duration_hours: float | None = None
    carry_on_required: bool = True
    exclude_carriers: list[str] = Field(default_factory=list)
    only_carriers: list[str] = Field(default_factory=list)  # every flight must be sold by one of these. Empty: any airline
    min_hours_at_destination: float | None = None   # landing → departing the destination
    same_home_airport: bool = False                 # fly home to the airport the trip left from
    other_city_home: bool = False                   # may land in one city and fly home from another
    # Ranking trade-offs (effective cost = price + PTO days × pto_day_cost − days there × extra_day_value)
    pto_day_cost: float = 150
    extra_day_value: float = 100

    @model_serializer(mode="wrap")
    def _airlines_only_when_set(self, handler):
        """Left out while empty, so a version from before it (after a rollback, or an older home helper) can still read this."""
        return {k: v for k, v in handler(self).items() if k != "only_carriers" or v}

    def other_airlines(self, sellers: list[str]) -> list[str]:
        """Those that aren't among the airlines the trip is limited to. A partner's plane counts as the airline that sells it."""
        return [c for c in sellers if c not in self.only_carriers] if self.only_carriers else []


class ReferenceObservation(_Model):
    """A previously seen price kept for context — never shown as a current fare."""

    price: float
    description: str
    observed: str | None = None


# Parts of the day an automatic search can run in. Each trip gets its own minute inside one (services.start_time), so searches
# don't all start at once. The names and times people see are in web/lib/search-times.ts; keep the two alike.
WINDOWS = {"overnight": (time(3), time(6, 30)), "early morning": (time(6, 30), time(8, 30)),
           "midday": (time(11), time(13)), "evening": (time(18), time(20))}


class MonitorConfig(_Model):
    """Scheduled tracking for a trip (local time of the machine running `flightlens serve`)."""

    enabled: bool = False
    weekday: str | None = None       # run only on this day of the week ("tue"); None: every day
    times: list[str] = Field(default_factory=lambda: ["07:00"])  # one of WINDOWS, or any number of "HH:MM"
    verify_top: int = 3              # seller-check this many cheapest options after each search
    max_calls_per_run: int = 12      # SerpApi cap per run (the monthly allowance may lower it)
    # Scheduled runs re-check an option's seller only if something changed:
    recheck_after_days: float = 3    # ...its last check is older than this,
    recheck_price_move: float = 10   # ...or its search price moved at least this many $ (or it's new / last check failed)
    alerts: bool = True              # send alerts (Discord) for deals, drops and failures
    alert_min_drop: float = 15       # re-alert the same option only after it drops at least this many $ more

    @field_validator("weekday")
    @classmethod
    def _day(cls, v: str | None) -> str | None:
        return _weekday(v) if v is not None else None

    @field_validator("times")
    @classmethod
    def _times(cls, v: list[str]) -> list[str]:
        """Valid and listed once: the scheduler refuses two jobs for the same trip and time."""
        if any(t in WINDOWS for t in v):
            if len(set(v)) > 1:
                raise ValueError("choose one part of the day, or exact times")
            return v[:1]
        unique: dict[time, str] = {}
        for t in v:
            unique.setdefault(time.fromisoformat(t), t)
        return list(unique.values())


TOUR_ROUTE = "tour"


def split_airports(text: str) -> list[str]:
    """"JFK,LGA,EWR" → its codes, each once, in the order given."""
    return list(dict.fromkeys(c for c in re.split(r"[\s,]+", text.upper()) if c))


class WatchedOption(_Model):
    """Exact flights to re-check (airline-direct) on every run, e.g. the current winner."""

    label: str = "watched"
    out_date: date
    out_flights: list[str]       # marketing flight codes, e.g. ["WS100", "WS200"]
    ret_date: date | None = None
    ret_flights: list[str] = Field(default_factory=list)


Days = tuple[date, date]  # the first and last day a flight may leave; the same day twice when it is exact


class TourPlace(_Model):
    """One stop of a trip with several."""

    place: str                          # one airport or several of the same city: "BKK,DMK"
    nights: int = Field(ge=0, le=60)    # at least
    by: Literal["fly", "own"] = "fly"   # how to get here from the stop before: search a flight, or not at all
    overnight: bool = False             # only with "own": arrives the next day
    day: date | None = None             # the day the flight here leaves. None: any day that fits. The first stop uses `leave`
    day_until: date | None = None       # the last day it may leave, when `day` is the first of a range

    @property
    def days(self) -> Days | None:
        return (self.day, self.day_until or self.day) if self.day else None

    @field_validator("place")
    @classmethod
    def _airports(cls, v: str) -> str:
        if not (codes := split_airports(v)):
            raise ValueError("choose a city or airport for every stop")
        return ",".join(codes)

    @model_validator(mode="after")
    def _days_of_a_flight(self) -> TourPlace:
        if self.by == "own" or not self.day:
            self.day = self.day_until = None
        return self

    @model_serializer(mode="wrap")
    def _days_only_when_set(self, handler):
        """As in TourConfig: what isn't used is left out, so a version from before it can still read the trip."""
        return {k: v for k, v in handler(self).items() if k not in ("day", "day_until") or v is not None}


class TourConfig(_Model):
    """Several stops in a row, from home and back. Spare nights go where the flights are cheapest. See tour.py."""

    leave: date
    back: date                # the day the flight home leaves
    flex_days: int = Field(default=0, ge=0, le=2)  # both can be this many days earlier or later
    leave_until: date | None = None  # the last day to leave, when `leave` is the first of a range
    back_until: date | None = None   # the same for the flight home
    places: list[TourPlace] = Field(min_length=2, max_length=6)
    any_order: bool = False
    home_by: Literal["fly", "own"] = "fly"  # own: no flight home is searched
    there: LegPrefs = Field(default_factory=LegPrefs)    # flights that leave home
    between: LegPrefs = Field(default_factory=LegPrefs)  # flights from stop to stop
    home: LegPrefs = Field(default_factory=LegPrefs)     # flights that come home

    @model_validator(mode="after")
    def _days_keep_the_order(self) -> TourConfig:
        self.places[0].day = self.places[0].day_until = None
        if any(p.day for p in self.places):  # a day belongs to one flight, and in another order that flight is gone
            self.any_order = False
        return self

    @property
    def leaves(self) -> Days:
        """The first and last day to leave home."""
        return self.leave - timedelta(days=self.flex_days), (self.leave_until or self.leave) + timedelta(days=self.flex_days)

    @property
    def backs(self) -> Days:
        """The first and last day to leave the last stop."""
        return self.back - timedelta(days=self.flex_days), (self.back_until or self.back) + timedelta(days=self.flex_days)

    @model_serializer(mode="wrap")
    def _only_what_is_set(self, handler):
        """Without limits the times are left out, and so are the ends of ranges: a version from before them can still read the
        trip after a rollback."""
        return {k: v for k, v in handler(self).items() if (k not in ("there", "between", "home") or getattr(self, k) != LegPrefs())
                and (k not in ("leave_until", "back_until") or v is not None)}


NAME_MAX = 80  # for new names (web/api.py, assistant.py). Not checked here, so trips saved with longer ones still load


class TripConfig(_Model):
    name: str
    origin: str       # one airport or several: "JFK,LGA,EWR". One search covers them all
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
    tour: TourConfig | None = None   # several stops. It replaces the dates above, which are then empty, and `destination` is the first

    @model_validator(mode="after")
    def _one_way_to_say_when(self) -> TripConfig:
        if self.tour:
            from flightlens.tour import problem
            if why := problem(self):
                raise ValueError(why)
            self.destination = self.tour.places[0].place
            self.dates, self.outbound_dates, self.inbound_dates, self.watch = DateSpec(), [], [], []
        return self

    @field_validator("origin", "destination")
    @classmethod
    def _airports(cls, v: str) -> str:
        return ",".join(split_airports(v))

    @property
    def origins(self) -> list[str]:
        return split_airports(self.origin)

    @property
    def destinations(self) -> list[str]:
        return split_airports(self.destination)

    @property
    def one_way(self) -> bool:
        """The trip only goes there. Its prices never compare with a round trip's."""
        return bool(self.outbound_dates or self.dates.flex and self.dates.flex.one_way) and not (
            self.tour or self.inbound_dates or self.dates.pairs or self.dates.patterns)

    @property
    def airports(self) -> list[str]:
        """Every airport the trip names, those of all its stops included."""
        stops = [c for p in self.tour.places for c in split_airports(p.place)] if self.tour else []
        return list(dict.fromkeys([*self.origins, *self.destinations, *stops]))

    @property
    def route(self) -> tuple[str, str]:
        """What is searched, and how saved searches are recognized. The order the airports were picked in doesn't matter.
        All searches of a trip with several stops count as one route; tour.py knows which flights each has."""
        return ("", TOUR_ROUTE) if self.tour else (",".join(sorted(self.origins)), ",".join(sorted(self.destinations)))

    def to_json(self) -> dict:
        # Without stops the field is left out, so a version from before it existed can still read the trip after a rollback.
        return self.model_dump(mode="json", by_alias=True, exclude=None if self.tour else {"tour"})


def load_trips(path: Path) -> dict[str, TripConfig]:
    raw = yaml.safe_load(path.read_text()) or {}
    return {name: TripConfig(name=name, **body) for name, body in (raw.get("trips") or {}).items()}
