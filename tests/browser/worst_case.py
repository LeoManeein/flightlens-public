# ruff: noqa: E501
"""Every page with kind data and with the worst realistic data, behind a toggle. For development only: nothing here ships.

  npm --prefix web run build && uv run python tests/browser/worst_case.py     then open the address it prints

Each state is a set of trips saved through the app's own search and storage code in a throwaway folder. No search or check goes
online: a run started from the page is recorded as failed. The toggle is added to the page by this server, so `web/` knows nothing
of it. What needs a server or another person (sign-in, friends, backups, the assistant) is answered from `ANSWERS`."""
import json
import os
import shutil
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parents[1])]

import uvicorn  # noqa: E402
from conftest import itin, offer, seg  # noqa: E402
from seed import ROOT, seed, trip  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import HTMLResponse, JSONResponse  # noqa: E402

from flightlens import services  # noqa: E402
from flightlens.config import TripConfig  # noqa: E402
from flightlens.models import CarryOn, SearchOutcome  # noqa: E402
from flightlens.search import run_trip_search  # noqa: E402
from flightlens.verify.verifier import FareQuote, TicketCheck, Verification, VerifyStatus  # noqa: E402
from flightlens.web.api import UI_DIR, create_app  # noqa: E402

LONG = "aleksandra_and_tomeks_10th_anniversary_with_both_families_2038"
TOUR = "grandparents_golden_anniversary_grand_tour_with_everyone_2038"
ONE_WAY = "one-way-" + LONG[:60]
EMAIL = "bartholomew.fitzgerald.northwind.industries.holdings@example.com"
TRIPS = [("Demo", "denver-weekend"), ("Worst case", LONG), ("Empty", "empty"), ("One", "one"), ("Huge", "huge"),
         ("Nothing fits", "nothing-fits"), ("Failed", "failed"), ("Never searched", "new"),
         ("One way", "denver-one-way"), ("One way, worst", ONE_WAY), ("Stops", "west-coast"), ("Stops, worst", TOUR), ("Stops, failed", "stops-failed"), ("Stops, new", "stops-new")]
FORMS = [("New", ""), ("Demo", "denver-weekend"), ("Worst case", LONG), ("Stops", "west-coast"), ("Stops, worst", TOUR)]
DATA = [("Demo", "demo"), ("Worst case", "worst"), ("Empty", "empty"), ("One", "one"), ("Huge", "huge"), ("Friend", "friend"), ("Friend, no key", "friend-new")]
HOMES = "JFK,LGA,EWR,HPN,ISP,SWF"
AGENCY = "Bartholomew & Fitzgerald International Travel Consolidators"
TIMEOUT = ("HTTPSConnectionPool(host='flights.example.com', port=443): Max retries exceeded with url: "
           "/search?q=9f8e7d6c5b4a4c3d8e2f1a0b9c8d7e6fz9f8e7d6c5b4a4c3d8e2f1a0b9c8d7e6 (Caused by ReadTimeoutError)")


def at(day: date, clock: str, plus: int = 0) -> str:
    return f"{day + timedelta(plus)}T{clock}"


def long_haul(day: date, home: str, out: bool, shift: int = 0):
    """Three stops, four carriers, landing two days later. The feeder is flown by an airline known only by a long name."""
    a, b = ("8:%02d" % shift).zfill(5), ("11:%02d" % shift).zfill(5)
    if out:
        legs = [seg("AA4821", home, "ORD", at(day, a), at(day, b)), seg("EY7", "ORD", "AUH", at(day, "15:05"), at(day, "13:15", 1)),
                seg("6E1408", "AUH", "BOM", at(day, "22:10", 1), at(day, "03:05", 2)), seg("AI2657", "BOM", "TRV", at(day, "06:20", 2), at(day, "08:35", 2))]
    else:
        legs = [seg("AI2658", "TRV", "BOM", at(day, a), at(day, b)), seg("6E1407", "BOM", "AUH", at(day, "15:05"), at(day, "16:45")),
                seg("EY8", "AUH", "ORD", at(day, "03:20", 1), at(day, "09:05", 1)), seg("AA4822", "ORD", home, at(day, "12:15", 1), at(day, "15:35", 1))]
    legs[0 if out else -1].operating_carrier = "Republic Airways as American Eagle"
    return itin(*legs, duration_min=2285 if out else 2525)


def answer(kind: str, origin: str, dest: str, day: date, offers=None, error=None) -> SearchOutcome:
    query = {"origin": origin, "dest": dest, "date": day.isoformat()}
    return SearchOutcome.failure("fli", kind, query, error) if error else SearchOutcome.success("fli", kind, query, offers)


class Source:
    """Answers one-way searches with `flights(day, out)`, a list of (itinerary, price), or fails on the days in `bad`."""

    name = "fli"

    def __init__(self, home: str, flights, bad=lambda day: False):
        self.home, self.flights, self.bad = home, flights, bad

    def search_one_way(self, origin, dest, day, *, max_stops):
        if self.bad(day):
            return answer("one_way", origin, dest, day, error=TIMEOUT)
        return answer("one_way", origin, dest, day, [offer(i, price=p) for i, p in self.flights(day, origin == self.home)])


def worst_flights(extra: float):
    def flights(day: date, out: bool):
        found = [(long_haul(day, h, out, n * 7), 5480.55 + n * 212.4 + extra + (day.day % 7) * 95) for n, h in enumerate(HOMES.split(","))]
        # Beside them one short name, one stop, and no logo.
        one = itin(seg("QR702", "JFK", "DOH", at(day, "00:05"), at(day, "19:00")), seg("QR506", "DOH", "TRV", at(day, "20:20"), at(day, "03:15", 1)),
                   duration_min=1000) if out else \
            itin(seg("QR507", "TRV", "DOH", at(day, "04:15"), at(day, "06:20")), seg("QR701", "DOH", "JFK", at(day, "08:10"), at(day, "15:05")), duration_min=1280)
        return [*found, (one, 6890.0 + extra)]
    return flights


def short_hop(day: date, out: bool):
    return [(itin(seg("B61", "BOS", "DEN", at(day, "09:00"), at(day, "11:30")) if out else seg("B62", "DEN", "BOS", at(day, "17:00"), at(day, "23:00"))), 1)]


def busy_day(day: date, out: bool):
    names, a, b = ["DL", "UA", "AA", "B6", "WN", "F9", "NK", "AS"], *(("BOS", "DEN") if out else ("DEN", "BOS"))
    return [(itin(seg(f"{names[n % 8]}{1000 + n}", a, b, at(day, f"{5 + n // 4:02d}:{n % 4 * 15:02d}"), at(day, f"{8 + n // 4:02d}:{n % 4 * 15 + 9:02d}"))),
             89 + (n * 37 + day.toordinal() * 13) % 410) for n in range(40)]


def config(name: str, origin: str, dest: str, dates: dict, **more) -> TripConfig:
    prefs = {"carry_on_required": False} | more.pop("prefs", {})
    return TripConfig.model_validate({"name": name, "origin": origin, "destination": dest, "prefs": prefs,
                                      "dates": {"extend_through_holidays": False} | dates} | more)


def quote(seller: str, direct: bool, price: float, fare: str, bag: CarryOn) -> FareQuote:
    return FareQuote(seller=seller, airline_direct=direct, price=price, fare_name=fare, carry_on=bag, book="token" if direct else None)


def checked(o, status: VerifyStatus, when: datetime, total: float) -> Verification:
    fares = [quote("Etihad Airways", True, total / 2, "Economy Comfort Flex with Chauffeur and Lounge", CarryOn.UNKNOWN),
             quote(AGENCY, False, total / 2 - 31.5, "Economy Basic Non-Refundable Non-Changeable", CarryOn.EXCLUDED),
             quote("Gotogate", False, total / 2 + 12, "", CarryOn.UNKNOWN)]
    found = status != VerifyStatus.SOURCE_ERROR
    tickets = [TicketCheck(flights=[s.code for s in i.segments], found=found, quotes=fares if found else [],
                           chosen=fares[0] if status == VerifyStatus.VERIFIED else None) for i in o.itineraries]
    return Verification(offer=o, status=status, tickets=tickets, checked_at=when, error=None if found else TIMEOUT)


def seed_worst(paths: services.Paths, huge: bool = True) -> None:
    store, now = services.open_store(paths), datetime.now()

    def search(trip: TripConfig, source: Source, hours_ago: float) -> tuple[int, object]:
        found = run_trip_search(trip, source, services.rules(paths), include_round_trip=False, today=date(2037, 12, 1),
                                cal=services.work_calendar(store))
        found.started_at = found.finished_at = when = now - timedelta(hours=hours_ago)
        for p in found.pairs:
            for e in p.passing + p.rejected:
                e.offer.observed_at = when
        for _, o in found.outbound_only + found.inbound_only:
            for x in o.offers:
                x.observed_at = when
        return store.save_run(found), found

    weeks = {"start": "2038-02-05", "end": "2038-03-26", "patterns": [{"depart": "fri", "return": r} for r in ("sat", "sun", "mon", "tue")]}
    trip = config(LONG, HOMES, "TRV", weeks, target_price=11999.99, outbound_dates=["2038-02-09"], inbound_dates=["2038-02-27"],
                  outbound={"depart_between": ["00:00", "14:30"], "arrive_between": ["00:15", "23:45"]}, **{"return": {"depart_between": ["04:00", "22:30"]}},
                  prefs={"max_stops": 3, "max_duration_hours": 47.5, "exclude_carriers": ["TK", "BA", "SQ", "VS"], "other_city_home": True},
                  reference_observations=[{"price": 10480, "description": "Black Friday sale fare from the airline newsletter, both ways with one checked bag",
                                           "observed": "November 2036"}],
                  monitor={"enabled": True, "weekday": "wed", "times": ["06:15", "12:45", "18:30", "23:55"], "max_calls_per_run": 120, "verify_top": 12})
    store.save_trip(trip)
    for days, extra in ((420, 3900), (300, -900), (90, 1200), (31, 400), (9, 250)):
        search(trip, Source(",".join(sorted(HOMES.split(","))), worst_flights(extra)), days * 24)
    bad = {date(2038, 2, 12), date(2038, 3, 13)}
    run, found = search(trip, Source(",".join(sorted(HOMES.split(","))), worst_flights(0), bad.__contains__), 30)
    offers = [e.offer for p in found.pairs for e in p.passing[:2]]
    for n, status in enumerate((VerifyStatus.VERIFIED, VerifyStatus.NO_QUALIFYING_FARE, VerifyStatus.NOT_FOUND, VerifyStatus.SOURCE_ERROR, VerifyStatus.VERIFIED)):
        store.save_verification(LONG, run, checked(offers[n * 2], status, now - timedelta(hours=29), offers[n * 2].price + 1337.45))
    watch = [{"label": "watched", "out_date": o.itineraries[0].depart.date().isoformat(), "out_flights": [s.code for s in o.itineraries[0].segments],
              "ret_date": o.itineraries[1].depart.date().isoformat(), "ret_flights": [s.code for s in o.itineraries[1].segments]} for o in offers[:6:2]]
    store.save_trip(TripConfig.model_validate(trip.model_dump(by_alias=True) | {"watch": watch}))
    for price, seller, note in ((10250.75, AGENCY, "Quoted by phone, reference 9f8e7d6c-5b4a-4c3d-8e2f-1a0b9c8d7e6f, valid until Friday if both families confirm"),
                                (1234567.89, "J", None),
                                (11020, "bartholomew.fitzgerald.northwind.industries.holdings@example.com",
                                 "https://example.com/quotes/kerala/9f8e7d6c5b4a4c3d8e2f1a0b9c8d7e6f?adults=2&children=3&cabin=economy_comfort_flex")):
        store.add_quote(LONG, date(2038, 2, 5), date(2038, 2, 9), price, seller, note, "AA4821 EY7 6E1408 AI2657 / AI2658 6E1407 EY8 AA4822")

    single = config(ONE_WAY, HOMES, "TRV", {}, target_price=11999.99, outbound_dates=["2038-02-09", "2038-02-10", "2038-02-12", "2038-12-31"], prefs={"max_stops": 3})
    store.save_trip(single)
    for days in (30, 0):
        run, found = search(single, Source(",".join(sorted(HOMES.split(","))), worst_flights(days * 9), bad.__contains__), days * 24 + 2)
    listed = [o for _, day in found.outbound_only for o in day.offers]
    for n, status in enumerate((VerifyStatus.VERIFIED, VerifyStatus.SOURCE_ERROR)):
        store.save_verification(ONE_WAY, run, checked(listed[n], status, now - timedelta(hours=1), listed[n].price + 1337.45), oneway=True)
    store.save_trip(TripConfig.model_validate(single.model_dump(by_alias=True) | {"watch": [
        {"label": "watched", "out_date": o.itineraries[0].depart.date().isoformat(), "out_flights": [x.code for x in o.itineraries[0].segments]} for o in listed[::7][:3]]}))

    fridays = {"start": "2038-01-08", "end": "2038-01-22", "patterns": [{"depart": "fri", "return": "sun"}]}
    for name, flights, bad_days, prefs in (("empty", lambda day, out: [], lambda d: False, {}),
                                          ("nothing-fits", busy_day, lambda d: False, {"min_hours_at_destination": 72, "exclude_carriers": ["DL", "UA", "AA", "B6"]}),
                                          ("failed", busy_day, lambda d: True, {})):
        t = config(name, "BOS", "DEN", fridays, prefs=prefs)
        store.save_trip(t)
        search(t, Source("BOS", flights, bad_days), 2)
    store.save_trip(config("new", "BOS", "DEN", fridays))
    one = config("one", "BOS", "DEN", {"pairs": [["2038-01-15", "2038-01-16"]]}, target_price=1, prefs={"max_duration_hours": 7, "min_hours_at_destination": 1})
    store.save_trip(one)
    run, found = search(one, Source("BOS", short_hop), 0)
    store.add_quote("one", date(2038, 1, 15), date(2038, 1, 16), 1, "J")
    if huge:
        seed_huge(store, search)
    store.db.close()


def seed_huge(store, search) -> None:
    huge = config("huge", "BOS", "DEN", {"start": "2038-01-01", "end": "2038-12-31", "patterns": [
        {"depart": d, "return": r} for d in ("thu", "fri", "sat") for r in ("sun", "mon")]}, target_price=250)
    store.save_trip(huge)
    for days in (7, 0):
        search(huge, Source("BOS", busy_day), days * 24 + 1)
    store.db.close()


class Anywhere:
    """Three stops and four airlines between any two places, or no answer on the days in `bad`."""

    name = "fli"

    def __init__(self, extra=0.0, bad=lambda origin, day: False):
        self.extra, self.bad = extra, bad

    def search_one_way(self, origin, dest, day, *, max_stops):
        if self.bad(origin, day):
            return answer("one_way", origin, dest, day, error=TIMEOUT)
        a, b, found = origin.split(",")[0], dest.split(",")[0], []
        for n in range(9):
            i = itin(seg("AA4821", a, "ORD", at(day, f"08:{n:02d}"), at(day, "11:05")), seg("EY7", "ORD", "AUH", at(day, "15:05"), at(day, "13:15", 1)),
                     seg("6E1408", "AUH", "BOM", at(day, "22:10", 1), at(day, "03:05", 2)), seg("AI2657", "BOM", b, at(day, "06:20", 2), at(day, "08:35", 2)),
                     duration_min=2285)
            i.segments[0].operating_carrier = "Republic Airways as American Eagle"
            found.append(offer(i, price=3480.55 + n * 212.4 + self.extra + day.day * 9))
        return answer("one_way", origin, dest, day, found)


def seed_stops(paths: services.Paths) -> None:
    store, now = services.open_store(paths), datetime.now()

    def save(name, places, leave, back, origin="BOS", **more):
        t = config(name, origin, places[0]["place"], {}, prefs={"max_stops": 3} | more.pop("prefs", {}),
                   tour={"leave": leave, "back": back, "places": places} | more.pop("tour", {}), **more)
        store.save_trip(t)
        return t

    def search(t, source, hours_ago):
        found = run_trip_search(t, source, services.rules(paths), include_round_trip=False, today=date(2037, 12, 1), cal=services.work_calendar(store))
        found.started_at = found.finished_at = when = now - timedelta(hours=hours_ago)
        for o in found.outcomes:
            for x in o.offers:
                x.observed_at = when
        return store.save_run(found)

    worst = save(TOUR, [{"place": p, "nights": 5} for p in ("TRV", "PKC", "TNR")] + [{"place": "BRC", "nights": 5, "by": "own", "overnight": True}]
                 + [{"place": p, "nights": 5} for p in ("VVI", "SVX")], "2038-02-04", "2038-03-18", HOMES, target_price=24999.99,
                 tour={"there": {"depart_between": ["00:05", "14:30"]}, "between": {"arrive_between": ["00:15", "23:45"]}, "home": {"depart_between": ["04:00", "22:30"]}},
                 prefs={"exclude_carriers": ["TK", "BA", "SQ", "VS"], "max_duration_hours": 47.5},
                 monitor={"enabled": True, "weekday": "wed", "times": ["06:15", "12:45", "18:30", "23:55"], "max_calls_per_run": 120, "verify_top": 1})
    for days, extra in ((420, 900.0), (31, -300.0)):
        search(worst, Anywhere(extra), days * 24)
    search(worst, Anywhere(0.0, lambda origin, day: origin == "PKC" and day.day % 3 == 0), 30)
    failed = save("stops-failed", [{"place": p, "nights": 3} for p in ("DEN", "SEA")], "2038-03-06", "2038-03-12", target_price=500)
    search(failed, Anywhere(bad=lambda *_: True), 3)
    save("stops-new", [{"place": p, "nights": 0} for p in ("TRV", "PKC")], "2038-03-06", "2038-03-08")
    store.db.close()


def job(store, kind: str, trip: str, status: str, detail: str, hours_ago: float, trigger="manual", calls=0, run: bool = False, problem=None) -> None:
    at_, run_id = (datetime.now() - timedelta(hours=hours_ago)).isoformat(timespec="seconds"), None
    if run:
        run_id = store.db.execute("SELECT MAX(id) FROM runs WHERE trip = ?", (trip,)).fetchone()[0]
    with store.db:
        store.db.execute("INSERT INTO job_runs (job, trip, trigger, started_at, finished_at, status, detail, serp_calls, run_id, problem) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (kind, trip, trigger, at_, None if status == "running" else at_, status, detail, calls, run_id, problem))


def seed_activity(paths: services.Paths) -> None:
    """Every way a run can end, on trips with long names, oldest first."""
    store = services.open_store(paths)
    alert = (f"alert sent: ✈️ {LONG}: {AGENCY.replace('&', 'and')} JFK to TRV and back is $10,250, $1,281 under the best price so far; "
             f"↓ {LONG}: watched flights dropped $1,337 to $11,531; ⚠️ {LONG}: some searches failed — prices for those dates are unknown")
    runs = [("track", "spring_break_with_the_whole_extended_family_2036", "ok", "searched 14 dates", 9000, "schedule", 12),
            ("search", LONG, "skipped", "another run for this trip is still going", 700), ("verify", "new", "failed", "no saved search to check", 400),
            ("search", "failed", "failed", TIMEOUT, 200, "schedule"), ("search", "huge", "failed", "interrupted by a restart", 100, "schedule"),
            ("search", "failed", "partial", "3 dates: 0 ok, 3 failed", 2, "manual", 0, True), ("search", "empty", "ok", "3 dates", 2, "manual", 0, True),
            ("search", "one", "ok", "1 date", 1, "manual", 0, True), ("track", TOUR, "partial", "searched 7 flights", 30, "schedule", 0, True),
            ("track", LONG, "partial", "34 dates searched; free search failed, so SerpApi backup filled in 10 search(es) for 10 paid call(s); " + alert, 30, "schedule", 120, True),
            ("verify", LONG, "ok", "checked 5 options", 29.02, "manual", 40, True)]
    for r in sorted(runs, key=lambda r: -r[4]):
        job(store, *r)
    now = datetime.now()
    for n in range(231):
        store.record_serp_call("options", {}, now.replace(day=1 + n * n % now.day))
    store.put_setting("calendar", {"country": "LK", "extra_days_off": [f"2038-{1 + n // 3:02d}-{4 + n % 3 * 9:02d}" for n in range(24)], "worked_holidays": []})
    store.put_setting("defaults", {"home_airport": HOMES, "quote_seller": AGENCY, "prefs": {"pto_day_cost": 12345.67, "extra_day_value": 9999.99, "carry_on_required": True},
                                   "monitor": {"enabled": True, "weekday": "wed", "times": ["06:15", "12:45", "18:30", "23:55"]}})
    store.db.close()


def seed_many(paths: services.Paths) -> None:
    """Forty trips to the same few cities, and three hundred runs."""
    from seed import Fares
    store, now = services.open_store(paths), datetime.now()
    for n in range(40):
        t = trip(f"weekend-{n + 1}", ("DEN", "ORD", "MIA", "SEA")[n % 4], date(2038, 1, 8 + n % 3 * 7))
        store.save_trip(t)
        found = run_trip_search(t, Fares(n * 11, n % 9 == 8), services.rules(paths), include_round_trip=False, today=date(2038, 1, 1))
        found.started_at = found.finished_at = when = now - timedelta(hours=n)
        for p in found.pairs:
            for e in p.passing + p.rejected:
                e.offer.observed_at = when
        store.save_run(found)
    for n in range(300, 0, -1):
        job(store, "search", f"weekend-{n % 40 + 1}", "ok", "3 dates", n * 3, "schedule", 0, True)
    store.put_setting("provider_usage", {"month": now.strftime("%Y-%m"), "used": 12345, "limit": 15000, "at": now.isoformat(timespec="seconds")})
    store.db.close()


def build(name: str, folder: str) -> str:
    home, person = Path(folder) / name, "f" * 32 if name == "friend" else ""
    home.mkdir()
    paths = services.Paths(home, person=person) if person else services.Paths(home)
    if name in ("demo", "worst"):
        seed(home)
    else:
        (home / "config").mkdir()
        shutil.copy(ROOT / "config" / "carry_on.yaml", home / "config" / "carry_on.yaml")
    if name in ("worst", "friend"):
        seed_worst(paths, huge=name == "worst")
        seed_stops(paths)
        if name == "friend":  # the runs of a trip that this one doesn't have would read as deleted
            store = services.open_store(paths)
            store.save_trip(config("huge", "BOS", "DEN", {"pairs": [["2038-01-15", "2038-01-16"]]}))
            store.db.close()
        seed_activity(paths)
    elif name == "one":
        store = services.open_store(paths)
        t = config("one", "BOS", "DEN", {"pairs": [["2038-01-15", "2038-01-16"]]}, target_price=1)
        store.save_trip(t)
        store.save_run(run_trip_search(t, Source("BOS", short_hop), services.rules(paths), include_round_trip=False, today=date(2037, 12, 1)))
        job(store, "search", "one", "ok", "1 date", 0, "manual", 1, True)
        store.record_serp_call("options", {}, datetime.now())
        store.put_setting("calendar", {"country": "US", "extra_days_off": ["2038-01-04"], "worked_holidays": []})
        store.db.close()
    elif name == "huge":
        seed_many(paths)
    return name


def ago(**since) -> str:
    return (datetime.now() - timedelta(**since)).astimezone().isoformat(timespec="seconds")


def person(n: int, email: str, **more) -> dict:
    return {"id": f"p{n}", "email": email, "invited_at": ago(days=400), "signed_in_at": ago(days=2), "last_run": ago(hours=3), "status": "ok", "errors": [],
            "paid_used": 12, "paid_cap": 250, "has_key": True, "assistant_used": 0.12, "assistant_limit": 1.0} | more


OWNER = {"email": EMAIL, "email_alerts": True, "offer_email": False, "role": "owner", "needs_key": False, "has_trips": True}
FRIEND = OWNER | {"role": "friend", "email_alerts": False, "offer_email": True}
REPLY = {"reply": "I set the stops, the days and the times.\n\n" + "Thiruvananthapuram is quiet in February, so four nights leave room for the backwaters. " * 6
         + "\nhttps://example.com/guides/kerala/backwaters/9f8e7d6c5b4a4c3d8e2f1a0b9c8d7e6f?tab=itinerary&season=february",
         "changes": {"destination": "TRV", "target_price": 11999.99, "prefs.exclude_carriers": ["TK", "BA", "SQ", "VS", "ET", "KE"],
                     "dates.exclude_dates": [f"2038-02-{d:02d}" for d in range(1, 15)], "name": LONG},
         "suggestions": ["Leave after work on Thursday and come home on Monday night", "Nonstop only", "Also search Petropavlovsk-Kamchatsky and San Carlos de Bariloche"],
         "rejected": [{"field": "prefs.max_duration_hours", "reason": "Input should be greater than 0"}], "left_percent": 3}


def answers(name: str) -> dict:
    """What the page is told in place of the server's own answer, by address."""
    friend, sent = name.startswith("friend"), name in ("worst", "friend")
    out = {"/api/me": (FRIEND if friend else OWNER) | {"has_trips": name not in ("empty", "friend-new"), "needs_key": name == "friend-new"},
           "/api/trip-assistant": {"available": True, "left_percent": 3 if friend else None}}
    if friend:
        return out | {"/api/alerts": {"alerts": [], "webhook_configured": False, "email": {"available": True, "on": True, "to": EMAIL}}}
    people = [person(1, "jo@example.com")]
    if sent:
        people = [person(1, EMAIL, signed_in_at=None, last_run=None, status=None, has_key=False, paid_used=0, assistant_used=0),
                  person(2, "a@example.com", status="failed", errors=[TIMEOUT, "SerpApi HTTP 429: Your account has run out of searches."], paid_used=14998, paid_cap=15000, last_run=ago(days=420)),
                  person(3, "first.last+billing-notifications@example.com", status="partial", errors=["timed out"], assistant_used=0.004),
                  person(4, "ops.sub.department.region@example.com", assistant_limit=0, assistant_used=0, paid_used=None, paid_cap=None)]
        out |= {"/api/home": {"online": False, "last_seen": ago(days=400)}, "/api/alerts": {"alerts": [], "webhook_configured": True, "email": {"available": True, "on": True, "to": EMAIL}}}
    elif name == "huge":
        people = [person(n, f"friend.number.{n}@example.com") for n in range(60)]
    elif name == "empty":
        people = []
    return out | {"/api/people": people, "/api/backup": {"on": name != "empty", "last_ok": ago(days=9) if sent else ago(hours=5), "overdue": sent, "problem": TIMEOUT if sent else None,
                                                        "stored_bytes": 48_318_382_080 if sent else 1_200_000}}


class Planned:
    """The coming automatic runs: every trip that has them, two at the same minute and one waiting for the home computer."""

    def __init__(self, name: str):
        self.name = name

    def reload(self) -> None:
        pass

    def upcoming(self, paths) -> list[dict]:
        names = {"worst": [LONG, TOUR, "nothing-fits", "one", "empty", "failed"], "friend": [LONG, TOUR, "one"], "one": ["one"], "demo": ["denver-weekend"],
                 "huge": [f"weekend-{n + 1}" for n in range(40)]}.get(self.name, [])
        soon = datetime.now().astimezone().replace(microsecond=0) + timedelta(hours=5)
        waits = self.name == "worst"
        return [{"id": n, "trip": n, "next_run": None if waits and n == "failed" else (soon + timedelta(hours=max(0, i - 1) * 7)).isoformat(),
                 "waiting_until": (soon.replace(tzinfo=None)).isoformat() if waits and n == "failed" else None} for i, n in enumerate(names)]


BAR = """<script>addEventListener("load", () => {
  const bar = document.createElement("div"), now = new URLSearchParams(location.search).get("name") ?? "";
  bar.id = "worst-case-toggle";
  bar.style.cssText = "all:initial;position:fixed;bottom:10px;left:50%;transform:translateX(-50%);z-index:99;display:flex;max-width:calc(100vw - 16px);overflow-x:auto;padding:3px;border-radius:9px;background:#d9d9dc;box-shadow:0 1px 6px #0004";
  for (const [label, name] of STATES) {
    const a = document.createElement("a");
    a.textContent = label; a.href = location.pathname + (NAMED ? "?data=" + (name ? "worst" : "demo") + (name ? "&name=" + encodeURIComponent(name) : "") : "?data=" + name);
    a.style.cssText = "all:initial;cursor:pointer;white-space:nowrap;padding:4px 10px;border-radius:7px;color:#222;font:12px system-ui;" + (name === (NAMED ? now : "DATASET") ? "background:#fff" : "");
    bar.append(a);
  }
  document.documentElement.append(bar);
});</script>"""
PAGES = {"/": "index", "/trip": "trip", "/edit": "edit", "/monitor": "monitor", "/settings": "settings", "/setup": "setup", "/admin": "admin"}


def main(port: int) -> None:
    if not (UI_DIR / "trip.html").exists():
        sys.exit("The dashboard isn't built. Run `npm run build` in web/ first.")
    with tempfile.TemporaryDirectory() as folder:
        for key in ("SERPAPI_API_KEY", "OPENAI_API_KEY", "DISCORD_WEBHOOK_URL", "RESEND_API_KEY"):
            os.environ.pop(key, None)
        with ProcessPoolExecutor(4) as pool:
            names = list(pool.map(build, ["worst", "friend", "huge", "demo", "one", "empty", "friend-new"], [folder] * 7))
        # Shown as if paid checks were set up, but nothing can use them.
        services.serpapi_key = lambda *_a, **_k: "none"
        services.needs_key = lambda *_a, **_k: False
        services.refresh_usage = lambda *_a, **_k: None
        plan = {"plan_name": "Developer Plan with Extended Monthly Searches", "searches_per_month": 15000, "plan_searches_left": 2655, "this_month_usage": 12345}
        services.reconcile_provider_usage = services.save_serpapi_key = lambda *_a, **_k: plan

        def offline(_run, paths, *_a, job_id, **_k):
            services.open_store(paths).finish_job(job_id, "failed", "searches are off in this preview")
        apps = {n: create_app(services.Paths(Path(folder) / n, **({"person": "f" * 32} if n == "friend" else {})), submit=offline, scheduler=Planned(n)) for n in names}

        async def toggle(scope, receive, send):
            if scope["type"] != "http":
                return await apps["demo"](scope, receive, send)
            request = Request(scope, receive)
            data = request.query_params.get("data") or request.cookies.get("data")
            data = data if data in apps else "worst"
            path = request.url.path
            if path in PAGES:
                named = path in ("/trip", "/edit")
                script = BAR.replace("STATES", json.dumps({"/trip": TRIPS, "/edit": FORMS}.get(path, DATA))).replace("NAMED", json.dumps(named)).replace("DATASET", data)
                response = HTMLResponse((UI_DIR / f"{PAGES[path]}.html").read_text().replace("</body>", f"{script}</body>"))
                response.set_cookie("data", data)
                return await response(scope, receive, send)
            if path == "/api/trip-assistant" and request.method == "POST":
                return await JSONResponse(REPLY)(scope, receive, send)
            if request.method == "GET" and path in (known := answers(data)):
                return await JSONResponse(known[path])(scope, receive, send)
            return await apps[data](scope, receive, send)
        print(f"http://127.0.0.1:{port}/?data=worst", flush=True)
        uvicorn.run(toggle, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 8124)
