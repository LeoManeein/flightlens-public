"""Runs of trips with flexible dates: dates chosen by price estimate, round trips over 31 nights, one-way trips. No live calls."""
from datetime import date, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from test_alerts import Capture
from test_backup import row, stamp
from test_search import FakeProvider
from test_serpapi import client

from flightlens import flexible, services
from flightlens.config import DateSpec, MonitorConfig, TripConfig, TripPrefs
from flightlens.search import PARTLY
from flightlens.web.api import create_app
from flightlens.workdays import WorkCalendar

CAL = WorkCalendar(country="US")


class Google:
    """SerpApi's calendar and searches. Later days are cheaper, so the cheapest are the last ones."""

    def __init__(self, calendar=None):
        self.asked, self.calendar = [], calendar

    def __call__(self, request):
        p = dict(request.url.params)
        self.asked.append(p)
        if p["engine"] == "google_flights_calendar":
            if self.calendar:
                return self.calendar(p)
            a, b = date.fromisoformat(p["date_range_start"]), date.fromisoformat(p["date_range_end"])
            days = [a + timedelta(days=i) for i in range((b - a).days + 1)]
            return httpx.Response(200, json={"search_metadata": {"created_at": stamp()}, "prices": [
                {"outbound_date": f"{d}", "price": 900 - 10 * d.day,
                 **({"return_date": f"{d + timedelta(days=int(p['round_trip_days']))}"} if p["type"] == "1" else {})} for d in days]})
        back = "departure_token" in p
        day, o, a = (p["return_date"], p["arrival_id"], p["departure_id"]) if back else \
            (p["outbound_date"], p["departure_id"], p["arrival_id"])
        r = row("DL 100", o, a, f"{day} 07:00", f"{day} 12:00", 210, departure_token="tok")
        return httpx.Response(200, json={"search_metadata": {"created_at": stamp()}, "best_flights": [r]})

    def of(self, engine):
        return [p for p in self.asked if p["engine"] == engine]


def trip(dates, **more) -> TripConfig:
    t = TripConfig(name="t", origin="BOS", destination="DEN", dates=DateSpec.model_validate(dates),
                   prefs=TripPrefs(carry_on_required=False), **more)
    return flexible.settle(t, False, CAL)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(services, "RETRY_AFTER_S", 0)
    paths = services.Paths(tmp_path)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "carry_on.yaml").write_text("carriers: {}\n")
    store = services.open_store(paths)

    class World:
        google, provider, notifier = Google(), FakeProvider(), Capture()

        def save(self, *a, **k):
            store.save_trip(trip(*a, **k))

        def run(self, kind="search", trigger="manual", client_too=True, **more):
            c = client(self.google) if client_too else None
            return store.job_run(services.run_job(paths, kind, "t", trigger, provider=self.provider, client=c, notifier=self.notifier,
                                                  **more))

        def trip(self):
            return services.all_trips(store, paths)["t"]
    w = World()
    w.paths, w.store = paths, store
    return w


AUGUST = {"flex": {"nights": [14, 14], "months": ["2038-08"]}}


def test_a_first_search_chooses_the_cheapest_dates_by_estimate(world):
    world.save(AUGUST)
    j = world.run()
    assert j["status"] == "ok" and j["serp_calls"] == 1 and "best dates" in j["detail"]
    assert [d.day for d, _ in world.trip().dates.pairs] == [27, 28, 29, 30, 31]  # $10 a day less, and as many days off or fewer
    assert sum(c[0] == "rt" for c in world.provider.calls) == 5
    world.run()
    assert len(world.google.of("google_flights_calendar")) == 1  # chosen once, then kept


def test_without_paid_searches_it_says_so_and_searches_nothing(world):
    world.save(AUGUST)
    j = world.run(client_too=False)
    assert j["status"] == "skipped" and "not enough paid searches" in j["detail"] and world.provider.calls == []


def test_a_day_without_an_estimate_is_shown_as_unknown(world, api):
    world.google = Google(calendar=lambda p: httpx.Response(200, json={"prices": [
        {"outbound_date": "2038-08-03", "return_date": "2038-08-17", "price": 500}]}))
    got = api.post("/api/price-estimates", json=body(AUGUST)).json()
    assert len(got["prices"]) == 31 and sum(p["price"] is None for p in got["prices"]) == 30


def test_the_price_of_a_search_says_what_is_paid(world, api):
    world.save(AUGUST)
    assert api.get("/api/trips/t/search-cost").json() == {"owner": {"estimates": 1, "long": 0}}
    world.save({"pairs": [["2038-06-01", "2038-06-08"]]})
    assert api.get("/api/trips/t/search-cost").json() is None


def test_failed_estimates_are_a_failure_not_no_flights(world):
    world.google = Google(calendar=lambda p: httpx.Response(500, json={"error": "down"}))
    world.save(AUGUST)
    j = world.run()
    assert j["status"] == "failed" and "couldn't be checked" in j["detail"] and [a.kind for a in world.notifier.sent] == ["failure"]
    assert world.trip().dates.pairs == []


def test_an_empty_calendar_is_a_failure_too(world):
    world.google = Google(calendar=lambda p: httpx.Response(200, json={"prices": []}))
    world.save(AUGUST)
    assert world.run()["status"] == "failed"


def test_the_trip_page_offers_cheap_dates_that_are_not_searched(world):
    world.save(AUGUST)
    world.run()
    got = services.other_estimates(world.store, world.trip(), date.today())
    assert [(p["depart"], p["price"]) for p in got["prices"]][:2] == [("2038-08-26", 640), ("2038-08-25", 650)]
    other = world.trip().model_copy(update={"destination": "SEA"})
    assert services.other_estimates(world.store, other, date.today()) is None  # estimates are for one route only


def test_an_automatic_run_refreshes_week_old_estimates_last(world):
    world.save(AUGUST, monitor=MonitorConfig(enabled=True, verify_top=0))
    world.run()
    old = (datetime.now() - timedelta(days=8)).isoformat(timespec="seconds")
    world.store.db.execute("UPDATE estimates SET at = ?", (old,))
    world.store.db.commit()
    picked = world.trip().dates.pairs
    world.run("track")
    assert len(world.google.of("google_flights_calendar")) == 1  # only automatic runs do
    assert world.run("track", "schedule")["serp_calls"] == 1 and world.trip().dates.pairs == picked


def test_estimates_whose_days_have_all_passed_are_asked_for_again(world):
    """Only the first days got an estimate, and they are over while the estimates are still fresh. Never a run that searches nothing."""
    world.google = Google(calendar=lambda p: httpx.Response(200, json={"prices": [
        {"outbound_date": "2038-08-01", "return_date": "2038-08-15", "price": 500}]}))
    world.save(AUGUST)
    later = datetime(2038, 8, 5, 9)
    services.save_estimates(world.store, world.trip(), {"at": "2038-08-01T09:00:00", "prices": [["2038-08-01", "2038-08-15", 500]],
                                                        "failed": 0, "origin": None, "destination": None})
    assert services.estimates_needed(world.store, world.trip(), CAL, later.date()) == 1
    j = world.run("track", now=lambda: later)
    assert j["status"] == "failed" and "couldn't be checked" in j["detail"] and [a.kind for a in world.notifier.sent] == ["failure"]
    assert len(world.google.of("google_flights_calendar")) == 1 and world.provider.calls == []


def test_a_trip_whose_dates_are_over_is_not_a_failure(world):
    world.save(AUGUST)
    j = world.run("track", now=lambda: datetime(2038, 9, 5, 9))
    assert j["status"] != "failed" and world.notifier.sent == [] and world.google.of("google_flights_calendar") == []


# ---- round trips over 31 nights ------------------------------------------------------------------
LONG = {"pairs": [["2038-06-01", "2038-07-31"]]}


def test_a_long_round_trip_is_priced_in_full_with_paid_searches(world):
    world.save(LONG)
    j = world.run()
    assert j["serp_calls"] == 2 and not any(c[0] == "rt" for c in world.provider.calls)
    assert services.extra_cost(world.store, world.paths, world.trip()) == {"estimates": 0, "long": 2}


def test_without_paid_searches_a_long_round_trip_is_marked_partly_priced(world):
    world.save(LONG)
    j = world.run(client_too=False)
    assert j["status"] == "ok" and "only partly priced" in j["detail"] and world.notifier.sent == []
    assert [r[0] for r in world.store.db.execute("SELECT error FROM searches WHERE kind = 'round_trip'")] == [PARTLY]
    with TestClient(create_app(world.paths)) as api:
        assert api.get("/api/trips/t/results").json()["partly_priced"] == 1


def test_a_failed_paid_search_falls_back_to_the_free_one(world):
    world.google = lambda r: httpx.Response(500, json={"error": "down"})
    world.save(LONG)
    assert "only partly priced" in world.run()["detail"] and any(c[0] == "rt" for c in world.provider.calls)


def test_31_nights_stay_free(world):
    world.save({"pairs": [["2038-06-01", "2038-07-02"]]})
    assert world.run()["serp_calls"] == 0 and world.google.asked == []


def test_a_long_trip_with_several_stops_pays_only_for_its_round_trips(world):
    stops = [{"place": "DEN", "nights": 16}, {"place": "SEA", "nights": 16}, {"place": "DEN", "nights": 16}]
    world.store.save_trip(TripConfig.model_validate({
        "name": "t", "origin": "BOS", "destination": "Several stops", "dates": {}, "prefs": {"carry_on_required": False},
        "tour": {"leave": "2038-06-01", "back": "2038-07-20", "places": stops}}))
    j = world.run()
    paid = {(p["departure_id"], p["outbound_date"], p["return_date"]) for p in world.google.asked}
    assert all(p["type"] == "1" for p in world.google.asked) and len(paid) * 2 == j["serp_calls"] == len(world.google.asked) > 0


# ---- one way -------------------------------------------------------------------------------------
ONE_WAY = {"flex": {"one_way": True}, "start": "2038-06-01", "end": "2038-06-03"}


def test_a_one_way_trip_has_a_price_history_of_its_own(world):
    from flightlens.summary import run_prices
    world.save(ONE_WAY)
    world.run()
    world.provider = FakeProvider(fail_dates={date(2038, 6, 1)})
    world.run()
    world.provider = FakeProvider(fail_dates={date(2038, 6, d) for d in (1, 2, 3)})
    world.run()
    t = world.trip()
    rows = run_prices(world.store.db, "t", 3, world.store.runs_for(t), one_way=True)
    assert [(r["price"], r["failed"], r["missed"]) for r in rows] == [(150, 0, 0), (150, 0, 1), (None, 1, 3)]
    with TestClient(create_app(world.paths)) as api:
        assert [r["best_price"] for r in api.get("/api/trips/t/history").json()["runs"]] == [150, 150, None]
        [listed] = api.get("/api/trips").json()
        assert listed["trip"]["dates"]["flex"]["one_way"] is True


def test_a_one_way_never_compares_with_a_round_trip(world):
    world.save(ONE_WAY)
    world.store.add_quote("t", date(2038, 6, 1), date(2038, 6, 9), 90, "Portal")   # recorded while it was a round trip
    assert services.best_known(world.store, world.trip(), datetime.now()) is None
    world.store.add_quote("t", date(2038, 6, 1), date(2038, 6, 1), 240, "Portal")
    assert services.best_known(world.store, world.trip(), datetime.now())["price"] == 240


def test_a_one_way_deal_is_alerted(world, monkeypatch):
    from flightlens.models import CarryOn
    from flightlens.verify.verifier import FareQuote, TicketCheck, Verification, VerifyStatus

    def confirmed(offer, client, carry_on_required, cache=None):
        fare = FareQuote(price=140, fare_name="Main", seller="Delta", airline_direct=True, carry_on=CarryOn.INCLUDED)
        return Verification(offer=offer, status=VerifyStatus.VERIFIED,
                            tickets=[TicketCheck(flights=["DL100"], found=True, quotes=[fare], chosen=fare)])
    world.save(ONE_WAY, target_price=145)
    world.store.add_quote("t", date(2038, 6, 1), date(2038, 6, 1), 200, "Portal")
    monkeypatch.setattr(services, "verify_offer", confirmed)
    world.run("track")
    [alert] = world.notifier.sent
    assert alert.kind == "deal" and "$140" in alert.title and "$60 below" in alert.title


# ---- the form's requests -------------------------------------------------------------------------
@pytest.fixture
def api(world, monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "k" * 64)

    def answer(request):
        return httpx.Response(200, json={"searches_per_month": 250, "this_month_usage": 0, "plan_searches_left": 250}) \
            if request.url.path == "/account.json" else world.google(request)
    monkeypatch.setattr("flightlens.verify.serpapi.new_http", lambda: httpx.Client(transport=httpx.MockTransport(answer)))
    with TestClient(create_app(world.paths)) as c:
        yield c


def body(dates):
    return {"name": "t", "origin": "BOS", "destination": "DEN", "dates": dates}


def test_estimates_for_the_form_are_kept_when_the_trip_is_saved(world, api):
    got = api.post("/api/price-estimates", json=body(AUGUST)).json()
    assert got["used"] == 1 and len(got["prices"]) == 31 and [p["days_off"] for p in got["prices"][:2]] == [[10, 10], [10, 11]]
    chosen = {**AUGUST, "pairs": [["2038-08-10", "2038-08-24"]]}
    saved = api.put("/api/trips/t", json=body(chosen)).json()
    assert saved["dates"]["flex"]["estimate"] is True and saved["dates"]["pairs"] == [["2038-08-10", "2038-08-24"]]
    kept = api.get("/api/trips/t/price-estimates").json()
    assert kept["prices"] == got["prices"] and "used" not in kept
    assert api.post("/api/trip-dates", json=chosen).json()["chosen"] == [{"depart": "2038-08-10", "ret": "2038-08-24"}]
    assert len(world.google.asked) == 1 and services.other_estimates(world.store, world.trip(), date.today())


def test_a_trip_can_be_saved_with_no_dates_yet_but_not_with_impossible_ones(api):
    assert api.put("/api/trips/t", json=body({"flex": {"nights": [7, 7]}})).status_code == 200
    bad = api.put("/api/trips/t", json=body({"flex": {"nights": [7, 7]}, "start": "2038-01-01", "end": "2038-12-31"}))
    assert bad.status_code == 422 and "6 months" in bad.json()["detail"]


def test_the_form_is_told_what_flexible_dates_come_to(api):
    got = api.post("/api/trip-dates", json={"flex": {"nights": [60, 60]}, "start": "2038-06-01", "end": "2038-06-02"}).json()
    assert got["direct"] and got["paid"] == 4 and got["trips"][0]["ret"] == "2038-07-31"


def test_estimates_never_go_over_the_months_paid_searches(world, api):
    world.store.put_setting("budget", {"own_limit": 0})
    r = api.post("/api/price-estimates", json=body(AUGUST))
    assert r.status_code == 409 and world.google.asked == []


def test_a_round_trip_never_compares_with_a_one_way(world):
    """A price recorded while the trip was one way would be a price to beat that no round trip can, and silence its deals."""
    world.save({"pairs": [["2038-06-01", "2038-06-09"]]})
    world.store.add_quote("t", date(2038, 6, 1), date(2038, 6, 1), 150, "Portal")
    assert services.best_known(world.store, world.trip(), datetime.now()) is None
    world.store.add_quote("t", date(2038, 6, 1), date(2038, 6, 9), 400, "Portal")
    assert services.best_known(world.store, world.trip(), datetime.now())["price"] == 400
    world.save({"pairs": [["2038-06-01", "2038-06-01"]]})  # there and back in a day
    assert services.best_known(world.store, world.trip(), datetime.now())["price"] == 150


def test_an_automatic_run_that_cannot_choose_dates_says_so(world):
    world.save(AUGUST)
    assert world.run("track", "schedule", client_too=False)["status"] == "skipped"
    assert [a.kind for a in world.notifier.sent] == ["failure"]
    world.run("track", "schedule", client_too=False)
    assert len(world.notifier.sent) == 1  # once a day


def test_a_weekly_run_that_starts_a_little_early_still_refreshes_estimates(world):
    world.save(AUGUST, monitor=MonitorConfig(enabled=True, verify_top=0))
    world.run()
    world.store.db.execute("UPDATE estimates SET at = ?", ((datetime.now() - timedelta(days=7) + timedelta(minutes=20)).isoformat(),))
    world.store.db.commit()
    world.run("track", "schedule")
    assert len(world.google.of("google_flights_calendar")) == 2
