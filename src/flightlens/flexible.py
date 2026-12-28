"""Flexible dates ("two weeks in August"): which trips they allow, and which of those are searched.

When there are few, every one is. Otherwise Google's price calendar (SerpApi, one paid call for up to 200 leaving days at one length
of stay) says about what each costs, and only the chosen ones, or else the cheapest, are searched for real flights. An estimate is
never shown as a price: it has no flights, and leaves out rules Google's calendar can't apply, such as a carry-on."""
from __future__ import annotations

from datetime import date, timedelta
from typing import NamedTuple

from flightlens.airports import main_airport
from flightlens.config import DateSpec, LegPrefs, TripConfig, split_airports
from flightlens.dates import LONG_NIGHTS, leaves_on, leaving_days, monday, possible
from flightlens.workdays import WorkCalendar

MAX_SEARCHES = 60        # free searches in one run, as for trips with several stops (tour.py)
MAX_WINDOW = 184         # leaving days: six months
MAX_LENGTHS = 5          # lengths of stay estimated. More are sampled evenly
WEIGHED_NIGHTS = 21      # longer stays start out ranked by price alone
CALENDAR_DAYS = 200      # what one calendar call covers
FRESH_FOR = timedelta(days=6, hours=12)  # then automatic runs ask again. Under a week, as weekly runs don't start to the second

Choice = tuple[date, date | None]


def nights(c: Choice) -> int:
    return (c[1] - c[0]).days if c[1] else 0


def is_long(c: Choice) -> bool:
    return nights(c) > LONG_NIGHTS


def _days(found: list[Choice]) -> int:
    return len({d for d, _ in found}) + len({r for _, r in found if r})


def paid_searches(found: list[Choice], friend: bool) -> int:
    """What searching these takes. The owner pays only for round trips the free search can't price in full."""
    if friend:
        return _days(found) + 2 * sum(r is not None for _, r in found)
    return 2 * sum(map(is_long, found))


def few_enough(found: list[Choice], friend: bool, every: bool = False) -> bool:
    if friend:
        return len(found) <= (3 if found and found[0][1] else 12) or every and paid_searches(found, True) <= MAX_SEARCHES
    if any(map(is_long, found)):
        return len(found) <= 3
    return _days(found) + sum(r is not None for _, r in found) <= MAX_SEARCHES


def cap(spec: DateSpec, friend: bool) -> int:
    """The most trips someone can choose from their estimates."""
    f = spec.flex
    if friend:
        return 12 if f.one_way else 3
    return 3 if f.nights and f.nights[1] > LONG_NIGHTS else 20


NO_DAYS, NO_MONTH = "Choose at least one set of days.", "Choose at least one month."
NO_RANGE, BACKWARDS = "Choose the first and last day you could leave.", "The last day is before the first."
UNFINISHED = (NO_DAYS, NO_MONTH, NO_RANGE)


def as_used(spec: DateSpec) -> DateSpec:
    """Without what belongs to another kind of dates: a holiday goes with a length of stay (weekends show their own holidays), and
    searching everything is only ever chosen for weekends and one way. The form and saving both start here, so they agree."""
    f, drop = spec.flex, {}
    if f.around and (f.one_way or not f.nights):
        drop["around"] = None
    if f.all and f.nights and not f.one_way:
        drop["all"] = False
    return spec.model_copy(update={"flex": f.model_copy(update=drop)}) if drop else spec


def problem(spec: DateSpec) -> str | None:
    f = spec.flex
    if not (f.one_way or f.nights or spec.patterns):
        return NO_DAYS
    if f.months or f.around and f.nights:
        return None
    if not (spec.start and spec.end):
        return NO_RANGE if spec.start or spec.end else NO_MONTH
    if spec.end < spec.start:
        return BACKWARDS
    return "Choose at most 6 months of leaving days." if (spec.end - spec.start).days > MAX_WINDOW else None


def settle(trip: TripConfig, friend: bool, cal: WorkCalendar, today: date | None = None) -> TripConfig:
    """The trip with its flexible dates worked out, as it is saved: what is searched, and nothing left over from another kind of
    dates. Raises ValueError when it can't be."""
    spec = trip.dates
    if trip.tour or not (f := spec.flex):
        return trip
    spec = as_used(spec)
    f = spec.flex
    if (why := problem(spec)) in UNFINISHED:  # a trip can be saved before its dates are known
        none = {"outbound_dates": [], "inbound_dates": []} if f.one_way else {}
        return trip.model_copy(update={"dates": spec.model_copy(update={"pairs": []}), **none})
    if why:
        raise ValueError(why)
    found = possible(spec, today, cal)
    estimate = not few_enough(found, friend, f.all)
    picked = {(d, None) for d in trip.outbound_dates} if f.one_way else {tuple(p) for p in spec.pairs}
    chosen = [c for c in found if c in picked] if estimate else found
    if estimate and len(chosen) > (most := cap(spec, friend)):
        raise ValueError(f"choose up to {most} {'days' if f.one_way else 'trips'} to search")
    weekends = not f.one_way and not f.nights
    dates = {"flex": f.model_copy(update={"estimate": estimate}), "pairs": chosen if not f.one_way and (estimate or f.nights) else []}
    if not weekends:
        dates["patterns"] = []
    if f.around:
        dates["flex"] = dates["flex"].model_copy(update={"months": []})
    if f.months or f.around:
        dates |= {"start": None, "end": None}
    more = {"outbound_dates": [d for d, _ in chosen], "inbound_dates": []} if f.one_way else {}
    if f.nights:  # already says how long
        more["prefs"] = trip.prefs.model_copy(update={"min_hours_at_destination": None})
    return trip.model_copy(update={"dates": spec.model_copy(update=dates), **more})


def upcoming(trip: TripConfig, today: date) -> list[Choice]:
    """The trips chosen from the estimates that are still ahead."""
    return [(d, None) for d in trip.outbound_dates if d >= today] if trip.dates.flex.one_way \
        else [tuple(p) for p in trip.dates.pairs if p[0] >= today]


def needs_paid(trip: TripConfig, today: date | None = None) -> bool:
    """The owner's own searches of this trip cost something: estimates, or round trips the free search can't price in full."""
    if trip.tour:
        return trip.tour.home_by == "fly" and (trip.tour.back - trip.tour.leave).days + 2 * trip.tour.flex_days > LONG_NIGHTS
    return bool(trip.dates.flex and trip.dates.flex.estimate) or any(
        is_long(tuple(p)) and p[0] >= (today or date.today()) for p in trip.dates.pairs)


class CalendarAsk(NamedTuple):
    nights: int    # 0: one way
    start: date
    end: date


def lengths(found: list[Choice]) -> list[int]:
    return sorted({nights(c) for c in found})


def sampled(found: list[Choice]) -> list[int]:
    every = lengths(found)
    if len(every) <= MAX_LENGTHS:
        return every
    return [every[int(i * (len(every) - 1) / (MAX_LENGTHS - 1) + .5)] for i in range(MAX_LENGTHS)]


def calendar_asks(spec: DateSpec, today: date | None = None, cal: WorkCalendar | None = None) -> list[CalendarAsk]:
    """The paid calendar calls that cover these dates."""
    found = possible(spec, today, cal)
    spans: list[list[date]] = []
    months = {f"{d:%Y-%m}" for d, _ in found}
    for d in (d for d in leaving_days(spec, cal) if d >= (today or date.today()) and f"{d:%Y-%m}" in months):
        if spans and (d - spans[-1][0]).days < CALENDAR_DAYS:
            spans[-1][1] = d
        else:
            spans.append([d, d])
    return [CalendarAsk(n, a, b) for n in sampled(found) for a, b in spans]


CITIES = {frozenset({"JFK", "LGA", "EWR"}): "/m/02_286"}  # tested: a list of airports gets no prices, this gets the city's


def calendar_place(airports: str) -> tuple[str, str | None]:
    """What to ask the calendar for, and the one airport it covers when the trip has more."""
    codes = split_airports(airports)
    if city := CITIES.get(frozenset(codes)):
        return city, None
    main = main_airport(codes)
    return main, main if len(codes) > 1 else None


def _times(leg: LegPrefs) -> str | None:
    """Google's hours: "9,11" is 9 AM to noon. The estimate is a guide, so a limit inside an hour is widened to the whole hour."""
    def hours(w) -> tuple[int, int]:
        end = 23 if not w or not w.end else w.end.hour if w.end.minute else max(w.end.hour - 1, 0)
        return (w.start.hour if w and w.start else 0), end
    if not leg.depart_between and not leg.arrive_between:
        return None
    both = hours(leg.depart_between) + (hours(leg.arrive_between) if leg.arrive_between else ())
    return ",".join(map(str, both))


def calendar_params(trip: TripConfig, ask: CalendarAsk) -> dict[str, str]:
    p = trip.prefs
    params = {"engine": "google_flights_calendar", "departure_id": calendar_place(trip.origin)[0],
              "arrival_id": calendar_place(trip.destination)[0], "type": "1" if ask.nights else "2",
              "date_range_start": ask.start.isoformat(), "date_range_end": ask.end.isoformat()}
    if ask.nights:
        params["round_trip_days"] = str(ask.nights)
    if p.max_stops <= 2:
        params["stops"] = str(p.max_stops + 1)
    if p.only_carriers:
        params["include_airlines"] = ",".join(p.only_carriers)
    elif p.exclude_carriers:
        params["exclude_airlines"] = ",".join(p.exclude_carriers)
    if times := _times(trip.outbound):
        params["outbound_times"] = times
    if ask.nights and (times := _times(trip.return_)):
        params["return_times"] = times
    return params


def read_calendar(data: dict) -> list[tuple[date, date | None, float]]:
    out = []
    for r in data.get("prices") or []:
        if r.get("price") is not None:
            back = r.get("return_date")
            out.append((date.fromisoformat(r["outbound_date"]), date.fromisoformat(back) if back else None, float(r["price"])))
    return out


def days_off(trip: TripConfig, c: Choice, cal: WorkCalendar) -> tuple[int, int]:
    """The fewest and most days off work a round trip takes, before its flights are known. They differ when leaving after work would
    save a day. Once it is searched, its real times decide (WorkCalendar.trip_pto_days)."""
    most = cal.pto_days(*c)
    if cal.free_from is None or cal.is_day_off(c[0]):
        return most, most
    limit = trip.outbound.depart_between
    if limit and limit.end and limit.end < cal.free_from:
        return most, most
    return most - 1, most - 1 if limit and limit.start and limit.start >= cal.free_from else most


def value(trip: TripConfig, c: Choice, price: float, cal: WorkCalendar) -> float:
    """An estimate with its days off and nights there weighed, like scoring.value_of. Lowest is best. The form does the same sum
    (`valueOf` in price-calendar.tsx), so a changed weight shows at once."""
    if not c[1]:
        return price
    return price + days_off(trip, c, cal)[0] * trip.prefs.pto_day_cost - nights(c) * trip.prefs.extra_day_value


def best(trip: TripConfig, prices: list[tuple[date, date | None, float]], most: int, cal: WorkCalendar) -> list[Choice]:
    """The best trip of each of the best leaving days, in order of date."""
    of_day: dict[date, tuple[float, Choice]] = {}
    for d, r, price in prices:
        if d not in of_day or value(trip, (d, r), price, cal) < of_day[d][0]:
            of_day[d] = value(trip, (d, r), price, cal), (d, r)
    return sorted(c for _, c in sorted(of_day.values(), key=lambda b: (b[0], b[1][0]))[:most])


def for_form(trip: TripConfig, got: dict, cal: WorkCalendar, today: date) -> dict:
    """Estimates as the form shows them: every trip that was asked about, with None where there was no answer."""
    prices = {(date.fromisoformat(d), r and date.fromisoformat(r)): p for d, r, p in got["prices"]}
    found = possible(trip.dates, today, cal)
    asked = set(sampled(found))
    return {**{k: got.get(k) for k in ("at", "failed", "origin", "destination")},
            "prices": [{**_json(c), "price": prices.get(c), "days_off": days_off(trip, c, cal) if c[1] else None}
                       for c in found if nights(c) in asked]}


def automatic(spec: DateSpec, friend: bool) -> int:
    """How many trips are chosen for someone who doesn't choose."""
    return min(cap(spec, friend), 5)


def _json(c: Choice) -> dict:
    return {"depart": c[0].isoformat(), "ret": c[1] and c[1].isoformat()}


def plan(spec: DateSpec, friend: bool, cal: WorkCalendar, today: date | None = None) -> dict:
    """What flexible dates come to, for the form: the trips when all are searched, or how many there are and what estimates cost."""
    spec, today = as_used(spec), today or date.today()
    f = spec.flex
    out = {"problem": problem(spec), "trips": None, "count": 0, "direct": False, "cap": cap(spec, friend), "weeks": [], "lengths": [],
           "sampled": [], "chosen": [], "paid": 0, "estimate_paid": 0, "all_paid": None, "automatic": automatic(spec, friend),
           "after_work": cal.free_from and f"{cal.free_from:%H:%M}",
           "leaves_on_holiday": bool(f.around) and leaves_on(f.around, cal),
           "holidays": [{"date": d.isoformat(), "name": cal.holiday_name(d)} for i in range(1, 365)
                        if (d := today + timedelta(days=i)).weekday() < 5 and cal.holiday_name(d)]}
    if out["problem"]:
        return out
    weekends = not f.one_way and not f.nights
    if weekends:
        weeks: dict[date, list[date]] = {}
        everything = spec.model_copy(update={"flex": f.model_copy(update={"skip_weeks": []})})
        for d, r in possible(everything, today, cal):
            w = weeks.setdefault(monday(d), [d, r])
            w[0], w[1] = min(w[0], d), max(w[1], r)
        out["weeks"] = [{"week": m.isoformat(), "first": a.isoformat(), "last": b.isoformat(), "on": m not in f.skip_weeks,
                         "holiday": next((h for i in range(1, 8) if (h := cal.holiday_name(m + timedelta(days=i)))), None)}
                        for m, (a, b) in sorted(weeks.items())]
    found = possible(spec, today, cal)
    if not found:
        return out | {"problem": "Choose at least one weekend." if out["weeks"] else
                      "No day fits. Choose more days or months." if f.one_way else
                      "No trip fits these days and this length. Change the days, or allow more nights." if f.nights else
                      "No weekend is left in these dates."}
    direct = few_enough(found, friend, f.all)
    picked = {(d, None if f.one_way else r) for d, r in spec.pairs}  # the form sends the days of a one way as pairs too
    short = spec.model_copy(update={"extend_through_holidays": False})
    plain = set(possible(short, today, cal)) if weekends else set(found)
    every = paid_searches(found, friend)
    return out | {
        "count": len(found), "direct": direct, "chosen": [_json(c) for c in found if c in picked],
        "lengths": lengths(found), "sampled": sampled(found), "paid": every if direct else 0,
        "estimate_paid": 0 if direct else len(calendar_asks(spec, today, cal)),
        "all_paid": every if friend and not f.nights and every <= MAX_SEARCHES and (not direct or f.all) else None,
        "trips": [{**_json(c), "long_weekend": None if c in plain else cal.holiday_name(c[1]) or "Long weekend"} for c in found]
        if direct else None}
