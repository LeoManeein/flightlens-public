from __future__ import annotations

from datetime import date, timedelta

from flightlens.config import WEEKDAYS, DateSpec
from flightlens.workdays import WorkCalendar


def expand_date_pairs(spec: DateSpec, today: date | None = None, cal: WorkCalendar | None = None) -> list[tuple[date, date]]:
    """Expand weekday patterns over [start, end] plus explicit pairs; skip past/excluded departures
    and reversed pairs.
    With a calendar and `extend_through_holidays`, a return on a day off also gets a pair returning
    on the last day of that long weekend (e.g. Sun → MLK Monday)."""
    today = today or date.today()
    pairs: list[tuple[date, date]] = []
    if spec.start and spec.end:
        d = spec.start
        while d <= spec.end:
            for p in spec.patterns:
                if WEEKDAYS[d.weekday()] == p.depart:
                    gap = (WEEKDAYS.index(p.return_) - d.weekday()) % 7 or 7
                    pairs.append((d, d + timedelta(days=gap)))
            d += timedelta(days=1)
    pairs += [tuple(p) for p in spec.pairs]
    if cal and spec.extend_through_holidays:
        pairs += [(d, cal.extend_return(r)) for d, r in pairs if cal.extend_return(r) != r]
    excluded = set(spec.exclude_dates)
    seen, out = set(), []
    for dep, ret in pairs:
        if dep < today or ret < dep or dep in excluded or ret in excluded or (dep, ret) in seen:
            continue
        seen.add((dep, ret))
        out.append((dep, ret))
    return sorted(out)
