import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_search import FakeProvider

from flightlens import services
from flightlens.web.api import create_app

ROOT = Path(__file__).parents[1]


@pytest.fixture
def env(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    shutil.copy(ROOT / "tests" / "fixtures" / "trips.yaml", tmp_path / "config" / "trips.yaml")
    shutil.copy(ROOT / "config" / "carry_on.yaml", tmp_path / "config" / "carry_on.yaml")
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)
    monkeypatch.setattr(services, "default_provider", lambda: FakeProvider())
    paths = services.Paths(tmp_path)
    ran = []

    def submit(fn, *a, **kw):  # run jobs inline so tests are deterministic
        ran.append(a)
        fn(*a, **kw)

    return paths, TestClient(create_app(paths, submit=submit))


def test_trips_are_seeded_and_editable(env):
    _, c = env
    names = [t["trip"]["name"] for t in c.get("/api/trips").json()]
    assert "weekend-trip" in names
    t = c.get("/api/trips/weekend-trip").json()
    t["target_price"] = 300
    t["return"]["depart_between"] = ["07:00", "12:00"]
    assert c.put("/api/trips/weekend-trip", json=t).status_code == 200
    again = c.get("/api/trips/weekend-trip").json()
    assert again["target_price"] == 300 and again["return"]["depart_between"]["start"] == "07:00:00"


def test_invalid_trip_returns_422_with_field_errors(env):
    _, c = env
    t = c.get("/api/trips/weekend-trip").json()
    t["dates"]["patterns"][0]["depart"] = "funday"
    r = c.put("/api/trips/weekend-trip", json=t)
    assert r.status_code == 422 and "funday" in r.text


def test_create_only_save_keeps_existing_trips_including_seeds(env):
    _, c = env
    new_trip = c.get("/api/settings/defaults").json()["new_trip"] | {"destination": "MIA"}
    headers = {"If-None-Match": "*"}
    assert c.put("/api/trips/weekend-trip", json=new_trip, headers=headers).status_code == 412
    assert c.get("/api/trips/weekend-trip").json()["destination"] != "MIA"
    assert c.put("/api/trips/miami", json=new_trip, headers=headers).status_code == 200
    assert c.put("/api/trips/miami", json=new_trip | {"destination": "SEA"}, headers=headers).status_code == 412
    assert c.get("/api/trips/miami").json()["destination"] == "MIA"


def test_manual_search_job_is_recorded_and_results_are_served(env):
    _, c = env
    job = c.post("/api/trips/weekend-trip/jobs", json={"kind": "track"}).json()
    done = c.get(f"/api/jobs/{job['id']}").json()
    # no SerpApi key in tests: search succeeds, seller check is skipped and the job says why
    assert done["status"] == "partial" and "SERPAPI_API_KEY not set" in done["detail"]
    res = c.get("/api/trips/weekend-trip/results").json()
    assert res["run"] and res["pairs"] and res["pairs"][0]["status"] in ("ok", "no_match")
    assert c.get("/api/trips/weekend-trip/history").json()["runs"]


def test_budget_endpoint_and_settings(env):
    _, c = env
    assert c.put("/api/settings/budget", json={"monthly_cap": 200, "reserve": 20}).status_code == 200
    b = c.get("/api/budget").json()
    assert (b["cap"], b["reserve"], b["used"], b["key_configured"]) == (200, 20, 0, False)


def test_unknown_trip_404(env):
    _, c = env
    assert c.get("/api/trips/nope/results").status_code == 404


def test_results_show_only_the_latest_check_per_option(env):
    paths, c = env
    from datetime import datetime as dt

    from conftest import itin, offer, seg

    from flightlens.verify.verifier import Verification, VerifyStatus
    c.post("/api/trips/weekend-trip/jobs", json={"kind": "search"})
    store = services.open_store(paths)
    run_id = store.latest_run("weekend-trip")[0]
    o = offer(itin(seg("DL1", "BOS", "DEN", "2038-01-08T07:00", "2038-01-08T12:00")), price=300)
    failed = Verification(offer=o, status=VerifyStatus.SOURCE_ERROR, error="x", checked_at=dt(2026, 12, 5, 1))
    store.save_verification("weekend-trip", run_id, failed)
    store.save_verification("weekend-trip", run_id, Verification(offer=o, status=VerifyStatus.NOT_FOUND, checked_at=dt(2026, 12, 5, 2)))
    vs = c.get("/api/trips/weekend-trip/results").json()["verifications"]
    assert [v["status"] for v in vs] == ["not_found"]


def test_rename_endpoint_and_conflict(env):
    _, c = env
    r = c.post("/api/trips/weekend-trip/rename", json={"name": "Weekend MLK"})
    assert r.status_code == 200 and r.json()["name"] == "weekend-mlk"
    assert c.get("/api/trips/weekend-mlk").status_code == 200 and c.get("/api/trips/weekend-trip").status_code == 404
    assert c.post("/api/trips/weekend-mlk/rename", json={"name": "fixed-dates"}).status_code == 409


def test_results_reflect_rule_edits_without_a_new_search(env):
    _, c = env
    c.post("/api/trips/weekend-trip/jobs", json={"kind": "search"})
    t = c.get("/api/trips/weekend-trip").json()
    t["prefs"]["carry_on_required"] = False
    c.put("/api/trips/weekend-trip", json=t)
    before = sum(p["n_passing"] for p in c.get("/api/trips/weekend-trip/results").json()["pairs"])
    t["prefs"]["min_hours_at_destination"] = 1000
    c.put("/api/trips/weekend-trip", json=t)
    pairs = c.get("/api/trips/weekend-trip/results").json()["pairs"]
    assert before > 0 and sum(p["n_passing"] for p in pairs) == 0
    assert any("min 1000h" in r for p in pairs for o in p["rejected"] for r in o["reasons"])
    # The page can say which rule hides them and undo it, without a new search.
    fix = pairs[0]["ruled_out"]["fix"]
    assert fix["field"] == "prefs.min_hours_at_destination" and fix["offer"]["price"] > 0
    t["prefs"]["min_hours_at_destination"] = fix["value"]
    c.put("/api/trips/weekend-trip", json=t)
    after = next(p for p in c.get("/api/trips/weekend-trip/results").json()["pairs"]
                 if (p["depart"], p["ret"]) == (pairs[0]["depart"], pairs[0]["ret"]))
    assert after["n_passing"] == fix["fits"] and after["ruled_out"] is None


def test_calendar_settings_and_holiday_labels(env):
    _, c = env
    cal = c.get("/api/settings/calendar").json()
    assert cal["calendar"]["country"] == "US"
    assert c.put("/api/settings/calendar", json={"country": "US", "extra_days_off": ["2038-01-15"]}).status_code == 200
    assert c.put("/api/settings/calendar", json={"country": "ZZ"}).status_code == 422
    # A calendar saved before these settings existed gets the defaults; a cleared time stays off.
    saved = c.get("/api/settings/calendar").json()["calendar"]
    assert (saved["free_from"], saved["back_by"]) == ("18:00:00", "08:00:00")
    assert c.put("/api/settings/calendar", json={**saved, "free_from": "17:30", "back_by": None}).status_code == 200
    saved = c.get("/api/settings/calendar").json()["calendar"]
    assert (saved["free_from"], saved["back_by"]) == ("17:30:00", None)


def test_price_to_beat_and_watch_endpoints(env):
    _, c = env
    c.post("/api/trips/weekend-trip/jobs", json={"kind": "search"})
    r = c.post("/api/trips/weekend-trip/quotes", json={"depart": "2038-01-15", "ret": "2038-01-18", "price": 500,
                                                         "seller": "Example Travel", "flights": "WS100 WS200 / AC300 AC400"})
    assert r.status_code == 200
    t = c.get("/api/trips/weekend-trip").json()
    t["watch"] = [{"label": "tracked flights", "out_date": "2038-01-15", "out_flights": ["WS100", "WS200"],
                   "ret_date": "2038-01-18", "ret_flights": ["AC300", "AC400"]}]
    assert c.put("/api/trips/weekend-trip", json=t).status_code == 200
    res = c.get("/api/trips/weekend-trip/results").json()
    assert res["price_to_beat"]["price"] == 500 and res["price_to_beat"]["source"] == "user_reported"
    w = res["watched"][0]
    assert w["flights"] == "WS100 WS200 / AC300 AC400" and w["in_latest_search"] is False and w["latest_check"] is None
    assert c.get("/api/trips").json()[1]["price_to_beat"]["price"] == 500
    qid = c.get("/api/trips/weekend-trip/history").json()["quotes"][0]["id"]
    assert c.delete(f"/api/trips/weekend-trip/quotes/{qid}").status_code == 200
    assert c.get("/api/trips/weekend-trip/results").json()["price_to_beat"] is None


def test_results_include_booking_links_and_days_there(env):
    _, c = env
    c.post("/api/trips/weekend-trip/jobs", json={"kind": "search"})
    t = c.get("/api/trips/weekend-trip").json()
    t["prefs"]["carry_on_required"] = False
    c.put("/api/trips/weekend-trip", json=t)
    o = next(p["options"][0] for p in c.get("/api/trips/weekend-trip/results").json()["pairs"] if p["options"])
    assert o["links"] and o["links"][0]["url"].startswith("https://www.google.com/travel/flights/booking?tfs=")
    assert o["days_there"] >= 1


def test_defaults_export_import_endpoints(env):
    _, c = env
    assert c.get("/api/settings/defaults").json()["new_trip"]["origin"] == ""
    assert c.put("/api/settings/defaults", json={"home_airport": "SLC", "quote_seller": "My portal"}).status_code == 200
    assert c.get("/api/settings/defaults").json()["new_trip"]["origin"] == "SLC"
    bundle = c.get("/api/export").json()
    assert {t["name"] for t in bundle["trips"]} >= {"weekend-trip"} and bundle["settings"]["defaults"]["home_airport"] == "SLC"
    c.delete("/api/trips/weekend-trip")
    assert c.post("/api/import", json=bundle).json()["trips"] == len(bundle["trips"])
    assert c.get("/api/trips/weekend-trip").status_code == 200
    assert c.post("/api/trips/weekend-trip/quotes", json={"depart": "2038-01-15", "ret": "2038-01-18", "price": 1}).status_code == 422



def _checked(o, price, fare):
    from flightlens.models import CarryOn
    from flightlens.verify.verifier import FareQuote, TicketCheck, Verification, VerifyStatus
    q = FareQuote(seller="Airline", airline_direct=True, price=price, fare_name=fare, carry_on=CarryOn.INCLUDED)
    return Verification(offer=o, status=VerifyStatus.VERIFIED, tickets=[TicketCheck(flights=[], found=True, quotes=[q], chosen=q)])


def test_pair_airline_direct_price_only_for_flights_in_the_latest_search(env):
    """A check on flights the latest search no longer lists is labelled as an older check, never shown as the pair's price."""
    paths, c = env
    from conftest import itin, offer, seg

    from flightlens.models import CashOffer, Ticketing
    t = c.get("/api/trips/weekend-trip").json()
    t["prefs"]["carry_on_required"] = False
    c.put("/api/trips/weekend-trip", json=t)
    c.post("/api/trips/weekend-trip/jobs", json={"kind": "search"})
    store = services.open_store(paths)
    run_id = store.latest_run("weekend-trip")[0]

    def pair(out, ret):
        return next(x for x in c.get("/api/trips/weekend-trip/results").json()["pairs"] if (x["depart"], x["ret"]) == (out, ret))

    first = next(p for p in c.get("/api/trips/weekend-trip/results").json()["pairs"] if p["options"])
    out, ret = first["depart"], first["ret"]
    # Flights the latest search does not list, checked cheaper than anything it found.
    gone = offer(itin(seg("WS1", "BOS", "DEN", f"{out}T07:00", f"{out}T12:00")),
                 itin(seg("UA2", "DEN", "BOS", f"{ret}T09:00", f"{ret}T18:00")), price=200, ticketing=Ticketing.SEPARATE_TICKETS)
    store.save_verification("weekend-trip", run_id, _checked(gone, 195, "Econo"))
    p = pair(out, ret)
    assert p["verified"] is None
    assert p["older_check"]["price"] == 195 and p["older_check"]["flights"] == "WS1 / UA2"
    assert p["older_check"]["why"] == "not in latest search" and p["older_check"]["offer"]["itineraries"]
    assert p["older_check"]["in_search"] is False and p["older_check"]["carry_on"] == "included"

    # A check on flights the search does list is the pair's price, shown next to THAT option's search price.
    listed = max(p["options"], key=lambda o: o["price"])
    o = next(o for r in store.db.execute("SELECT offer FROM offers WHERE run_id = ?", (run_id,))
             if (o := CashOffer.model_validate_json(r["offer"])).key == listed["key"] and o.ticketing == listed["ticketing"])
    store.save_verification("weekend-trip", run_id, _checked(o, o.price + 10, "Main"))
    p = pair(out, ret)
    assert p["verified"]["price"] == o.price + 10 and p["verified"]["search_price"] == o.price
    assert p["older_check"]["price"] == 195   # still cheaper, so still shown, labelled as not in the latest search


class _UnitedReturn(FakeProvider):
    """Adds two United returns: one fine but for the carry-on, one also leaving too late."""

    def search_one_way(self, origin, dest, day, *, max_stops):
        out = super().search_one_way(origin, dest, day, max_stops=max_stops)
        if origin == "DEN":
            from conftest import itin, offer, seg
            out.offers += [offer(itin(seg("UA1", "DEN", "BOS", f"{day}T09:00", f"{day}T18:00")), price=100),
                           offer(itin(seg("UA9", "DEN", "BOS", f"{day}T23:00", f"{day}T23:59")), price=50)]
        return out


def test_options_that_only_need_a_higher_fare_are_listed_apart_and_carry_their_checks(env, monkeypatch):
    paths, c = env
    from flightlens.models import CashOffer
    monkeypatch.setattr(services, "default_provider", lambda: _UnitedReturn())
    t = c.get("/api/trips/weekend-trip").json()
    t["return"]["depart_between"] = ["06:00", "20:00"]  # rules out UA9 for its time, not just the carry-on
    c.put("/api/trips/weekend-trip", json=t)
    c.post("/api/trips/weekend-trip/jobs", json={"kind": "search"})
    store = services.open_store(paths)
    run_id = store.latest_run("weekend-trip")[0]
    out, ret = next((p["depart"], p["ret"]) for p in c.get("/api/trips/weekend-trip/results").json()["pairs"] if p["options"])

    def pair():
        return next(x for x in c.get("/api/trips/weekend-trip/results").json()["pairs"] if (x["depart"], x["ret"]) == (out, ret))

    p = pair()
    fare_only = [o for o in p["needs_fare"] if "UA1" in o["key"]]
    assert fare_only and all(len(o["reasons"]) == 1 and "carry-on" in o["reasons"][0] for o in p["needs_fare"])
    assert not any("UA1" in o["key"] and "UA9" not in o["key"] for o in p["rejected"])
    assert any("UA9" in o["key"] for o in p["rejected"]) and p["n_needs_fare"] == len(p["needs_fare"])

    ua = fare_only[0]
    o = next(o for r in store.db.execute("SELECT offer FROM offers WHERE run_id = ?", (run_id,))
             if (o := CashOffer.model_validate_json(r["offer"])).key == ua["key"] and o.ticketing == ua["ticketing"])
    # A carry-on fare checked below today's lowest fare: prices moved since, so the check is outdated.
    store.save_verification("weekend-trip", run_id, _checked(o, o.price - 20, "Economy"))
    p = pair()
    card = next(x for x in p["needs_fare"] if x["key"] == ua["key"])
    assert card["check"]["price"] == o.price - 20 and card["check"]["outdated"] is True
    assert p["verified"] is None or p["verified"]["price"] != o.price - 20
    assert p["older_check"]["price"] == o.price - 20 and p["older_check"]["why"] == f"lowest fare now ${o.price:.0f}"
    assert p["older_check"]["in_search"] is True
    v = next(v for v in c.get("/api/trips/weekend-trip/results").json()["verifications"] if v["offer"]["key"] == ua["key"])
    assert v["outdated"] is True and v["now_search_price"] == o.price

    # A current check at or above the lowest fare is the pair's price, with its flights and what the search price means.
    store.save_verification("weekend-trip", run_id, _checked(o, o.price + 30, "Economy"))
    p = pair()
    assert p["verified"]["price"] == o.price + 30 and p["verified"]["search_price"] == o.price
    assert p["verified"]["search_carry_on"] == "excluded" and p["verified"]["offer"]["key"] == ua["key"]
    card = next(x for x in p["needs_fare"] if x["key"] == ua["key"])
    assert card["check"]["outdated"] is False and card["check"]["status"] == "verified"
    assert p["older_check"] is None


def test_outbound_only_results_are_separate_and_report_errors(env, monkeypatch):
    from datetime import date

    _, c = env
    trip = c.get('/api/trips/weekend-trip').json()
    trip['outbound_dates'] = ['2038-01-15', '2038-01-16']
    trip['prefs']['carry_on_required'] = True
    assert c.put('/api/trips/weekend-trip', json=trip).status_code == 200
    monkeypatch.setattr(services, 'default_provider', lambda: FakeProvider(fail_dates={date(2038, 1, 16)}))
    monkeypatch.setattr(services, 'RETRY_AFTER_S', 0)
    c.post('/api/trips/weekend-trip/jobs', json={'kind': 'search'})
    results = c.get('/api/trips/weekend-trip/results').json()
    first, second = results['outbound_only']
    assert first['depart'] == '2038-01-15' and first['options'][0]['price'] == 150
    assert first['options'][0]['carry_on'] == 'unknown'
    assert second['status'] == 'source_error' and 'HTTP 429' in second['error']
    assert all(p['depart'] != '2038-01-16' for p in results['pairs'])


def test_trips_list_airline_direct_price_ignores_outdated_checks(env, monkeypatch):
    paths, c = env
    from flightlens.models import CashOffer
    monkeypatch.setattr(services, "default_provider", lambda: _UnitedReturn())
    c.post("/api/trips/weekend-trip/jobs", json={"kind": "search"})
    store = services.open_store(paths)
    run_id = store.latest_run("weekend-trip")[0]
    ua = next(o for p in c.get("/api/trips/weekend-trip/results").json()["pairs"] for o in p["needs_fare"] if "UA1" in o["key"])
    o = next(o for r in store.db.execute("SELECT offer FROM offers WHERE run_id = ?", (run_id,))
             if (o := CashOffer.model_validate_json(r["offer"])).key == ua["key"] and o.ticketing == ua["ticketing"])

    def listed():
        return next(t for t in c.get("/api/trips").json() if t["trip"]["name"] == "weekend-trip")["best_verified_price"]

    store.save_verification("weekend-trip", run_id, _checked(o, o.price - 20, "Economy"))  # below today's lowest fare
    assert listed() is None
    store.save_verification("weekend-trip", run_id, _checked(o, o.price + 30, "Economy"))
    assert listed() == o.price + 30


def test_inbound_results_expose_oneway_checks_without_affecting_roundtrip_price(env):
    from flightlens.models import CashOffer

    paths, c = env
    t = c.get('/api/trips/weekend-trip').json()
    t['inbound_dates'] = ['2038-01-19']
    assert c.put('/api/trips/weekend-trip', json=t).status_code == 200
    c.post('/api/trips/weekend-trip/jobs', json={'kind': 'search'})
    store = services.open_store(paths)
    run_id = store.latest_run('weekend-trip')[0]
    import json
    row = store.db.execute('SELECT offers FROM inbound_results WHERE run_id = ?', (run_id,)).fetchone()
    o = CashOffer.model_validate(json.loads(row['offers'])[0])
    store.save_verification('weekend-trip', run_id, _checked(o, 170, 'Main'), oneway=True)
    res = c.get('/api/trips/weekend-trip/results').json()
    result = res['inbound_only'][0]['options'][0]
    assert result['check']['price'] == 170 and result['check']['carry_on'] == 'included'
    assert result['carry_on'] == 'unknown'
    assert not res['verifications']
    assert not res['price_to_beat']


def test_inbound_failure_marks_job_partial_and_remains_unknown(env, monkeypatch):
    from datetime import date

    _, c = env
    trip = c.get('/api/trips/weekend-trip').json()
    trip['inbound_dates'] = ['2038-01-19']
    assert c.put('/api/trips/weekend-trip', json=trip).status_code == 200
    monkeypatch.setattr(services, 'default_provider', lambda: FakeProvider(fail_dates={date(2038, 1, 19)}))
    monkeypatch.setattr(services, 'RETRY_AFTER_S', 0)
    job = c.post('/api/trips/weekend-trip/jobs', json={'kind': 'search'}).json()
    assert c.get(f"/api/jobs/{job['id']}").json()['status'] == 'partial'
    result = c.get('/api/trips/weekend-trip/results').json()['inbound_only'][0]
    assert result['status'] == 'source_error' and 'HTTP 429' in result['error']


def test_check_sellers_includes_saved_outbound_and_inbound_without_new_search(env, monkeypatch):
    from types import SimpleNamespace

    paths, c = env
    trip = c.get('/api/trips/weekend-trip').json()
    trip['dates']['patterns'] = []
    trip['dates']['pairs'] = []
    trip['outbound_dates'] = ['2038-01-15']
    trip['inbound_dates'] = ['2038-01-19']
    trip['monitor']['verify_top'] = 3
    assert c.put('/api/trips/weekend-trip', json=trip).status_code == 200
    c.post('/api/trips/weekend-trip/jobs', json={'kind': 'search'})
    fake = SimpleNamespace(calls=0, cache_hits=0)

    def verify(o, client, carry_on_required, cache):
        client.calls += 2
        return _checked(o, o.price + 20, 'Main')

    monkeypatch.setattr(services, 'serpapi_key', lambda paths: 'test-key')
    monkeypatch.setattr(services, 'serp_client', lambda *args: fake)
    monkeypatch.setattr(services, 'verify_offer', verify)
    monkeypatch.setattr(services, 'reconcile_provider_usage', lambda *args: None)
    monkeypatch.setattr(services, 'default_provider', lambda: (_ for _ in ()).throw(AssertionError('unexpected search')))
    job = c.post('/api/trips/weekend-trip/jobs', json={'kind': 'verify'}).json()
    assert c.get(f"/api/jobs/{job['id']}").json()['status'] == 'ok'
    result = c.get('/api/trips/weekend-trip/results').json()
    assert result['outbound_only'][0]['options'][0]['check']['price'] == 170
    assert result['inbound_only'][0]['options'][0]['check']['price'] == 180
    assert result['price_to_beat'] is None and result['verifications'] == []
    assert fake.calls == 4


def test_trip_dates_lists_exactly_what_a_search_would_cover(env):
    _, c = env
    dates = {"start": "2038-01-15", "end": "2038-01-22", "patterns": [{"depart": "fri", "return": "sun"}]}
    r = c.post("/api/trip-dates", json=dates).json()
    assert r["trips"] == [  # Jan 18, 2038 is MLK Day
        {"depart": "2038-01-15", "ret": "2038-01-17", "long_weekend": None},
        {"depart": "2038-01-15", "ret": "2038-01-18", "long_weekend": "Martin Luther King Jr. Day"},
        {"depart": "2038-01-22", "ret": "2038-01-24", "long_weekend": None}]
    r = c.post("/api/trip-dates", json={**dates, "extend_through_holidays": False}).json()
    assert [t["ret"] for t in r["trips"]] == ["2038-01-17", "2038-01-24"]


def test_trip_dates_uses_the_work_calendar_and_skipped_dates(env):
    _, c = env
    c.put("/api/settings/calendar", json={"country": "US", "worked_holidays": ["2038-01-18"]})
    r = c.post("/api/trip-dates", json={"pairs": [["2038-01-15", "2038-01-17"], ["2038-02-05", "2038-02-07"], ["2020-01-03", "2020-01-05"]],
                                        "exclude_dates": ["2038-02-07"]})
    assert r.json()["trips"] == [{"depart": "2038-01-15", "ret": "2038-01-17", "long_weekend": None}]


def test_trip_dates_rejects_unusable_dates(env):
    _, c = env
    assert c.post("/api/trip-dates", json={"start": "soon"}).status_code == 422
    assert c.post("/api/trip-dates", json={"start": "9999-12-01", "end": "9999-12-31"}).status_code == 422


@pytest.mark.parametrize("bad", [{"price": -5}, {"price": 0}, {"seller": "  "}, {"ret": "2038-01-14"}, {"depart": "soon"}])
def test_a_quote_that_cannot_be_right_is_refused(env, bad):
    """The lowest quote is the price to beat, so a wrong one would silence the deal alerts."""
    _, c = env
    good = {"depart": "2038-01-15", "ret": "2038-01-15", "price": 0.5, "seller": " Portal "}
    assert c.post("/api/trips/weekend-trip/quotes", json=good | bad).status_code == 422
    assert c.get("/api/trips/weekend-trip/history").json()["quotes"] == []
    assert c.post("/api/trips/weekend-trip/quotes", json=good).status_code == 200
    assert c.get("/api/trips/weekend-trip/history").json()["quotes"][0]["seller"] == "Portal"


def test_a_new_trip_name_has_a_limit_and_a_longer_saved_one_still_works(env):
    paths, c = env
    trip = c.get("/api/trips/weekend-trip").json()
    assert c.put(f"/api/trips/{'a' * 80}", json=trip).status_code == 200
    r = c.put(f"/api/trips/{'b' * 81}", json=trip)
    assert r.status_code == 422 and "80 characters" in r.json()["detail"]
    r = c.post("/api/trips/weekend-trip/rename", json={"name": "c" * 81})
    assert r.status_code == 422 and "80 characters" in r.json()["detail"]
    s = services.open_store(paths)
    s.rename_trip("weekend-trip", "d" * 90)  # from before the limit
    assert c.put(f"/api/trips/{'d' * 90}", json=trip | {"target_price": 111}).json()["target_price"] == 111
    assert c.post(f"/api/trips/{'d' * 90}/rename", json={"name": "d" * 90}).status_code == 200
