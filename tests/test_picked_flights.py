"""Confirming the exact flights someone is looking at on a round trip or a one-way trip, and watching any pair the page can price.
Routes, flights and prices are invented."""
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import itin, offer, seg
from fastapi.testclient import TestClient
from test_api import _checked

from flightlens import services
from flightlens.config import TripConfig
from flightlens.models import CashOffer, SearchOutcome
from flightlens.web.api import create_app

OUT = {f"DL{n}": (f"{6 + n // 4:02d}:{n % 4 * 15:02d}", 100 + 10 * n) for n in range(20)}
BACK = {f"UA{n}": (f"{6 + n // 4:02d}:{n % 4 * 15:02d}", 100 + 10 * n) for n in range(20)}
CHEAP, DEAR = "DL0@2038-01-15T06:00", "DL19@2038-01-15T10:45"
HOME = "UA19@2038-01-17T10:45"
PAIR = f"{DEAR} || {HOME}"


class Provider:
    name = "test"

    def search_one_way(self, origin, dest, day, *, max_stops):
        return SearchOutcome.success("test", "one_way", {"origin": origin, "dest": dest, "date": day.isoformat()}, [
            offer(itin(seg(c, origin, dest, f"{day}T{at}", f"{day}T20:00")), price=p)
            for c, (at, p) in (OUT if origin == "BOS" else BACK).items()])

    def search_round_trip(self, origin, dest, out, back, *, max_stops, **_):
        return SearchOutcome.success("test", "round_trip", {"origin": origin, "dest": dest, "date": out.isoformat(),
                                                            "ret": back.isoformat()}, [])


@pytest.fixture
def app(tmp_path, monkeypatch):
    """Opens a searched trip with paid checks that cost nothing here: (client, flights asked about, paths)."""
    (tmp_path / "config").mkdir()
    shutil.copy(Path(__file__).parents[1] / "config" / "carry_on.yaml", tmp_path / "config")
    paths, asked = services.Paths(tmp_path), []
    fake = SimpleNamespace(calls=0, cache_hits=0)

    def verify(o, client, carry_on_required, cache):
        client.calls += 2 * len(o.itineraries)
        asked.append((o.key, o.ticketing))
        return _checked(o, o.price + 20, "Main")
    for name, stand_in in {"default_provider": Provider, "serpapi_key": lambda p: "test-key", "serp_client": lambda *a: fake,
                           "verify_offer": verify, "reconcile_provider_usage": lambda *a: None}.items():
        monkeypatch.setattr(services, name, stand_in)
    client = TestClient(create_app(paths, submit=lambda fn, *a, **kw: fn(*a, **kw)))

    def start(**changes):
        services.open_store(paths).save_trip(TripConfig.model_validate({
            "name": "t", "origin": "BOS", "destination": "DEN", "dates": {"pairs": [["2038-01-15", "2038-01-17"]]},
            "prefs": {"carry_on_required": False}, "monitor": {"verify_top": 1, "max_calls_per_run": 8}} | changes))
        job = client.post("/api/trips/t/jobs", json={"kind": "search"}).json()
        assert client.get(f"/api/jobs/{job['id']}").json()["status"] == "ok"
        return client, asked, paths
    return start


ONE_WAY = {"dates": {}, "outbound_dates": ["2038-01-15"]}


def confirm(c, key, ticketing, kind="verify"):
    r = c.post("/api/trips/t/jobs", json={"kind": kind, "selection": {"flights": key, "ticketing": ticketing}})
    return r.status_code, r.status_code == 200 and c.get(f"/api/jobs/{r.json()['id']}").json()


@pytest.mark.parametrize("changes, key, ticketing", [({}, PAIR, "separate_tickets"), (ONE_WAY, DEAR, "single_ticket")])
def test_only_the_flights_on_the_page_are_confirmed(app, changes, key, ticketing):
    c, asked, _ = app(**changes)
    status, job = confirm(c, key, ticketing)
    assert (status, job["status"], asked) == (200, "ok", [(key, ticketing)])
    [v] = c.get("/api/trips/t/results").json()["verifications"]
    assert v["offer"]["key"] == key and v["verified_price"] == v["search_price"] + 20


@pytest.mark.parametrize("changes, key, ticketing, kind, code", [
    ({}, "DL77@2038-01-15T06:00 || " + HOME, "separate_tickets", "verify", 409),  # not in the search
    ({}, DEAR, "single_ticket", "verify", 409), (ONE_WAY, PAIR, "separate_tickets", "verify", 409),  # the other kind of trip
    ({}, PAIR, "single_ticket", "verify", 409), ({}, "nonsense", "single_ticket", "verify", 409),
    ({}, PAIR, "separate_tickets", "track", 422)])
def test_flights_that_cannot_be_confirmed_spend_nothing(app, changes, key, ticketing, kind, code):
    c, asked, _ = app(**changes)
    assert confirm(c, key, ticketing, kind)[0] == code and asked == []


def test_too_small_a_limit_spends_nothing_and_says_so(app):
    c, asked, _ = app(monitor={"verify_top": 1, "max_calls_per_run": 3})
    _, job = confirm(c, PAIR, "separate_tickets")
    assert asked == [] and "these flights take 4" in job["detail"]


@pytest.mark.parametrize("changes, dear, cheap, ticketing", [({}, PAIR, f"{CHEAP} || UA0@2038-01-17T06:00", "separate_tickets"),
                                                             (ONE_WAY, DEAR, CHEAP, "single_ticket")])
def test_a_dear_pick_alone_is_not_the_price_to_beat(app, changes, dear, cheap, ticketing):
    """Otherwise the usual price would be announced as a deal after it."""
    c, _, paths = app(**changes)
    store = services.open_store(paths)

    def beat():
        b = services.best_known(store, store.trips()["t"], datetime.now())
        return b and b["price"]
    confirm(c, dear, ticketing)
    assert beat() is None
    confirm(c, cheap, ticketing)  # what a search would have confirmed anyway
    assert beat() == (220 if not changes else 120)


def test_a_watched_pair_the_search_did_not_save_together_is_still_confirmed(app):
    """The page prices any departure with any return, so any pair of them can be watched."""
    c, asked, paths = app(watch=[{"out_date": "2038-01-15", "out_flights": ["DL19"], "ret_date": "2038-01-17", "ret_flights": ["UA19"]}])
    saved = [CashOffer.model_validate_json(r["offer"]).key for r in services.open_store(paths).db.execute("SELECT offer FROM offers")]
    assert saved and PAIR not in saved
    w = c.get("/api/trips/t/results").json()["watched"][0]
    assert (w["in_latest_search"], w["search_price"], w["key"]) == (True, 580, PAIR)
    c.post("/api/trips/t/jobs", json={"kind": "verify"})
    assert asked[0] == (PAIR, "separate_tickets") and len(asked) == 2


# ---- what a flight confirmed by hand must not change ---------------------------------------------------
BEST = "DL0@2038-01-15T06:00 || UA0@2038-01-17T06:00"
SECOND = "DL1@2038-01-15T06:15 || UA0@2038-01-17T06:00"
WATCH = [{"out_date": "2038-01-15", "out_flights": ["DL19"], "ret_date": "2038-01-17", "ret_flights": ["UA19"]}]
MANY = {"verify_top": 3, "max_calls_per_run": 20}


class Sent(list):
    def send(self, alert):
        self.append(alert.title)
        return True


@pytest.fixture
def sent(monkeypatch):
    found = Sent()
    monkeypatch.setattr(services, "alerts_for", lambda paths: found)
    return found


def beat(paths):
    store = services.open_store(paths)
    found = services.best_known(store, store.trips()["t"], datetime.now())
    return found and found["price"]


def earlier(paths, minutes=5):
    """As if everything so far had happened some minutes ago."""
    db = services.open_store(paths).db
    for table, column in (("runs", "started_at"), ("verifications", "checked_at"), ("oneway_verifications", "checked_at")):
        for r in db.execute(f"SELECT id, {column} AS at FROM {table}").fetchall():
            at = (datetime.fromisoformat(r["at"]) - timedelta(minutes=minutes)).isoformat(timespec="seconds")
            db.execute(f"UPDATE {table} SET {column} = ? WHERE id = ?", (at, r["id"]))
    db.commit()


@pytest.mark.parametrize("today", [datetime(2037, 12, 1, 12), datetime(2038, 1, 20, 12)])
def test_a_watched_pair_the_latest_search_did_not_cover_has_no_price_and_is_not_paid_for(app, today):
    c, asked, paths = app(watch=WATCH)
    store, trip = services.open_store(paths), services.open_store(paths).trips()["t"]

    def dates(*pairs):
        store.save_trip(TripConfig.model_validate(trip.model_dump(by_alias=True) | {"dates": {"pairs": pairs}}))
    dates(("2038-01-22", "2038-01-24"))
    c.post("/api/trips/t/jobs", json={"kind": "search"})
    dates(("2038-01-15", "2038-01-17"), ("2038-01-22", "2038-01-24"))
    w = c.get("/api/trips/t/results").json()["watched"][0]
    assert (w["in_latest_search"], w["search_price"]) == (False, None)
    services.run_job(paths, "verify", "t", "manual", now=lambda: today)
    assert asked and PAIR not in [key for key, _ in asked]
    assert confirm(c, PAIR, "separate_tickets")[0] == 409


def test_a_watched_pair_that_has_left_is_not_paid_for(app):
    _, asked, paths = app(watch=WATCH)
    services.run_job(paths, "verify", "t", "manual", now=lambda: datetime(2038, 1, 16, 12))
    assert PAIR not in [key for key, _ in asked]


def test_confirming_the_second_best_does_not_make_the_usual_price_a_deal(app, sent):
    c, _, paths = app(monitor=MANY)
    confirm(c, SECOND, "separate_tickets")
    assert beat(paths) is None
    c.post("/api/trips/t/jobs", json={"kind": "verify"})
    assert sent == [] and beat(paths) == 220


def test_flights_that_break_a_rule_are_no_deal_and_no_price_to_beat(app, sent):
    c, asked, paths = app(target_price=230, outbound={"depart_between": {"start": "09:00"}})
    _, job = confirm(c, BEST, "separate_tickets")
    assert job["status"] == "ok" and len(asked) == 1
    assert sent == [] and beat(paths) is None
    c.post("/api/trips/t/jobs", json={"kind": "verify"})
    assert beat(paths) == 340  # the cheapest that fits, though the other one costs less
    [run] = c.get("/api/trips/t/history").json()["runs"]
    assert run["best_verified"] == 340


@pytest.mark.parametrize("changes, key, ticketing, usual, price", [
    ({}, PAIR, "separate_tickets", 220, 600), (ONE_WAY, DEAR, "single_ticket", 120, 310)])
def test_a_dear_pick_stays_out_of_the_price_history(app, changes, key, ticketing, usual, price):
    c, _, paths = app(**changes)

    def history():
        return [r["best_verified"] for r in c.get("/api/trips/t/history").json()["runs"]]
    confirm(c, key, ticketing)
    assert history() == [None]
    job = c.get("/api/jobs").json()["runs"][0]  # its own summary still says what the airline asks
    assert (job["confirmed_price"] or job["one_way_confirmed"], job["checked"]) == (price, 1)
    earlier(paths)
    c.post("/api/trips/t/jobs", json={"kind": "track"})
    assert history() == [None, usual]
    assert c.get("/api/jobs").json()["runs"][0]["previous_confirmed"] is None


def test_a_pair_put_together_by_hand_is_in_the_latest_search(app):
    c, _, _ = app()
    confirm(c, PAIR, "separate_tickets")
    r = c.get("/api/trips/t/results").json()
    [v] = r["verifications"]
    assert (v["now_search_price"], v["outdated"]) == (580, False)
    [pair] = [p for p in r["pairs"] if p["ret"] == "2038-01-17"]
    assert pair["older_check"] is None and pair["pick"]["price"] == 200  # nor is it the best for its dates
