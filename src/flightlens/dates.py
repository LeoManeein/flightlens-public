from __future__ import annotations

from datetime import date, timedelta

from flightlens.config import WEEKDAYS, DateSpec
from flightlens.workdays import WorkCalendar

LONG_NIGHTS = 31  # beyond this the free search lists few departures for a round trip, so it costs paid ones (docs/providers.md)


def monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def leaves_on(around: date, cal: WorkCalendar | None) -> bool:
    """A holiday that starts a long weekend, such as a Friday, is a day to leave. One that ends it is a day to fly home."""
    return cal is not None and cal.is_day_off(around + timedelta(days=1))


def leaving_days(spec: DateSpec, cal: WorkCalendar | None = None) -> list[date]:
    """Every day of the chosen months, or from `start` to `end`, or that makes the most of `around`."""
    if spec.flex and spec.flex.around and spec.flex.nights:
        last = spec.flex.around if leaves_on(spec.flex.around, cal) else spec.flex.around - timedelta(days=1)
        return [last - timedelta(days=n) for n in range(spec.flex.nights[1] - 1, -1, -1)]
    if spec.flex and spec.flex.months:
        out = []
        for m in spec.flex.months:
            d = date.fromisoformat(f"{m}-01")
            while f"{d:%Y-%m}" == m:
                out.append(d)
                d += timedelta(days=1)
        return out
    if not (spec.start and spec.end):
        return []
    d, out = spec.start, []
    while d <= spec.end:
        out.append(d)
        d += timedelta(days=1)
    return out


def possible(spec: DateSpec, today: date | None = None, cal: WorkCalendar | None = None) -> list[tuple[date, date | None]]:
    """Every trip that flexible dates (`spec.flex`) ask for, chosen or not. One way has no day to come home."""
    f, today, skip = spec.flex, today or date.today(), set(spec.exclude_dates)
    days = [d for d in leaving_days(spec, cal) if d >= today and d not in skip and (not f.leave_on or WEEKDAYS[d.weekday()] in f.leave_on)]
    if f.one_way:
        return [(d, None) for d in days]
    if f.nights:
        home = f.around and f.around + timedelta(days=leaves_on(f.around, cal))  # the first day to fly home
        return [(d, r) for d in days for n in range(f.nights[0], f.nights[1] + 1)
                if (r := d + timedelta(days=n)) not in skip and (not f.home_on or WEEKDAYS[r.weekday()] in f.home_on)
                and (not home or r >= home)]
    every = spec.model_copy(update={"pairs": [], "flex": f.model_copy(update={"estimate": False})})
    return expand_date_pairs(every, today, cal)


def expand_date_pairs(spec: DateSpec, today: date | None = None, cal: WorkCalendar | None = None) -> list[tuple[date, date]]:
    """Expand weekday patterns over [start, end] plus explicit pairs; skip past/excluded departures
    and reversed pairs.
    With a calendar and `extend_through_holidays`, a return on a day off also gets a pair returning
    on the last day of that long weekend (e.g. Sun → MLK Monday).
    Flexible dates with a length of stay, or too many to search in full, have only the pairs chosen from them (flexible.py)."""
    today, f = today or date.today(), spec.flex
    pairs: list[tuple[date, date]] = []
    chosen = bool(f and (f.one_way or f.nights or f.estimate))
    if not chosen:
        for d in leaving_days(spec):
            if f and monday(d) in f.skip_weeks:
                continue
            for p in spec.patterns:
                if WEEKDAYS[d.weekday()] == p.depart:
                    gap = (WEEKDAYS.index(p.return_) - d.weekday()) % 7 or 7
                    pairs.append((d, d + timedelta(days=gap)))
    pairs += [tuple(p) for p in spec.pairs]
    if cal and spec.extend_through_holidays and not chosen:
        pairs += [(d, cal.extend_return(r)) for d, r in pairs if (r - d).days <= LONG_NIGHTS and cal.extend_return(r) != r]
    excluded = set(spec.exclude_dates)
    seen, out = set(), []
    for dep, ret in pairs:
        if dep < today or ret < dep or dep in excluded or ret in excluded or (dep, ret) in seen:
            continue
        seen.add((dep, ret))
        out.append((dep, ret))
    return sorted(out)
