"""An invented BOS to DEN trip with three saved searches, and a BOS to ORD trip whose last search got no answer.

The searches go through the app's own search and storage code, answered by `Fares` instead of a provider."""
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

from conftest import itin, offer, seg

from flightlens import services
from flightlens.config import DatePattern, DateSpec, TripConfig, TripPrefs
from flightlens.models import SearchOutcome
from flightlens.search import run_trip_search

ROOT = Path(__file__).parents[2]
BEST = date(2038, 1, 15)     # leaving Friday, back Sunday: the cheapest weekend, but not the first
FAILED = date(2038, 1, 22)   # every search that touches this Friday fails

# Flight, local departure and arrival, one-way price in the latest search. DEN is two hours behind BOS.
OUT = [("DL101", "07:00", "10:00", 120), ("UA103", "12:00", "15:00", 150)]
BACK = [("DL201", "10:00", "16:00", 130), ("UA203", "17:00", "23:00", 145)]
# A trip with several stops, March 6 to 16: three nights in each at least, one to spare. The first flight is cheapest a day later.
HOPS = {("DEN", "SEA"): [("AS301", "09:00", "11:00", 90), ("UA303", "15:00", "17:00", 110)],
        ("SEA", "LAX"): [("AS305", "10:00", "13:00", 80), ("DL307", "16:00", "19:00", 95)]}
CHEAP_HOP = date(2038, 3, 10)
OTHER_WEEKEND = 60           # added each way on any weekend but the best one


class Fares:
    """Two flights each way. `extra` is added to every fare, so earlier searches cost more."""

    name = "test"

    def __init__(self, extra: int = 0, fail: bool = False):
        self.extra, self.fail = extra, fail

    def search_one_way(self, origin, dest, day, *, max_stops):
        query = {"origin": origin, "dest": dest, "date": day.isoformat()}
        if (origin, dest) in HOPS:
            return SearchOutcome.success(self.name, "one_way", query, [
                offer(itin(seg(code, origin, dest, f"{day}T{dep}", f"{day}T{arr}")),
                      price=price + self.extra - (40 if day == CHEAP_HOP else 0))
                for code, dep, arr, price in HOPS[origin, dest]])
        if self.fail or day == FAILED:
            return SearchOutcome.failure(self.name, "one_way", query, "HTTP 429")
        extra = self.extra + (0 if BEST <= day <= BEST + timedelta(2) else OTHER_WEEKEND)
        return SearchOutcome.success(self.name, "one_way", query, [
            offer(itin(seg(code, origin, dest, f"{day}T{dep}", f"{day}T{arr}")), price=price + extra)
            for code, dep, arr, price in (OUT if origin == "BOS" else BACK)])


class NoWayToPhoenix(Fares):
    def search_one_way(self, origin, dest, day, *, max_stops):
        if dest == "PHX":
            return SearchOutcome.failure(self.name, "one_way", {"origin": origin, "dest": dest, "date": day.isoformat()}, "timed out")
        return super().search_one_way(origin, dest, day, max_stops=max_stops)


def trip(name: str, destination: str, end: date) -> TripConfig:
    return TripConfig(
        name=name, origin="BOS", destination=destination, target_price=300, prefs=TripPrefs(carry_on_required=False),
        dates=DateSpec(start=date(2038, 1, 8), end=end, patterns=[DatePattern(depart="fri", return_="sun")],
                       extend_through_holidays=False))


def seed(home: Path) -> None:
    (home / "config").mkdir()
    shutil.copy(ROOT / "config" / "carry_on.yaml", home / "config" / "carry_on.yaml")
    paths = services.Paths(home)
    store, now = services.open_store(paths), datetime.now()

    def search(of: TripConfig, fares: Fares, days_ago: int) -> int:
        found = run_trip_search(of, fares, services.rules(paths), include_round_trip=False, today=date(2038, 1, 1))
        found.started_at = found.finished_at = at = now - timedelta(days=days_ago, hours=1)
        for p in found.pairs:
            for e in p.passing + p.rejected:
                e.offer.observed_at = at
        for _, listed in found.outbound_only:
            for o in listed.offers:
                o.observed_at = at
        return store.save_run(found)

    denver, chicago = trip("denver-weekend", "DEN", date(2038, 1, 22)), trip("chicago-weekend", "ORD", date(2038, 1, 8))
    for t in (denver, chicago):
        store.save_trip(t)
    for days_ago, extra in ((14, 40), (7, 20), (0, 0)):
        search(denver, Fares(extra), days_ago)
    search(chicago, Fares(), 7)
    search(chicago, Fares(fail=True), 0)
    store.save_trip(one := TripConfig.model_validate(trip("denver-one-way", "DEN", date(2038, 1, 8)).model_dump(by_alias=True) | {
        "target_price": 130, "dates": {}, "outbound_dates": ["2038-01-08", "2038-01-15", "2038-01-22"]}))
    for days_ago, extra in ((7, 20), (0, 0)):
        search(one, Fares(extra), days_ago)
    stops = trip("west-coast", "DEN", date(2038, 1, 8)).model_dump(by_alias=True) | {"target_price": None, "tour": {
        "leave": "2038-03-06", "back": "2038-03-16",
        "places": [{"place": p, "nights": 3} for p in ("DEN", "SEA", "LAX")]}}
    store.save_trip(west := TripConfig.model_validate(stops))
    search(west, Fares(20), 7)
    search(west, Fares(), 0)
    south = trip("sunshine", "MIA", date(2038, 1, 8)).model_dump(by_alias=True) | {"target_price": None, "tour": {
        "leave": "2038-04-03", "back": "2038-04-09", "places": [{"place": p, "nights": 3} for p in ("MIA", "PHX")]}}
    store.save_trip(south := TripConfig.model_validate(south))
    store.finish_job(store.start_job("search", south.name, "manual"), "ok", "", 0, search(south, NoWayToPhoenix(), 0))
    store.db.close()
