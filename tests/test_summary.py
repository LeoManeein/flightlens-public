"""What the dashboard shows about a trip and a run, worked out from stored results only."""
import json
from datetime import date, datetime, timedelta

import pytest
from conftest import itin, offer, seg
from test_api import env  # noqa: F401  (fixture)
from test_search import FakeProvider

from flightlens import services
from flightlens.airports import place
from flightlens.alerts import AlertEngine
from flightlens.summary import pick, trip_summary
from flightlens.verify.verifier import CarryOn, FareQuote, TicketCheck, Verification, VerifyStatus

TRIP = "weekend-trip"
FRIDAYS = [date(2038, 1, d) for d in (1, 8, 15, 22, 29)]


class Down(FakeProvider):
    """Every search fails, round trips included."""

    def search_one_way(self, origin, dest, day, **kw):
        self.fail_dates = {day}
        return super().search_one_way(origin, dest, day, **kw)

    def search_round_trip(self, *a, **kw):
        from flightlens.models import SearchOutcome
        return SearchOutcome.failure(self.name, "round_trip", {}, "HTTP 429")


@pytest.fixture
def app(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(services, "RETRY_AFTER_S", 0)
    return env


def search(c, kind="search"):
    job = c.post(f"/api/trips/{TRIP}/jobs", json={"kind": kind}).json()
    return next(j for j in c.get("/api/jobs").json()["runs"] if j["id"] == job["id"])


def summary(c):
    return next(t for t in c.get("/api/trips").json() if t["trip"]["name"] == TRIP)


def confirm(paths, depart, ret, price, at=None, status=VerifyStatus.VERIFIED):
    """A check with the airline on the fake search's own flights for these dates. Only a verified one has a price."""
    s = services.open_store(paths)
    o = offer(itin(seg("DL100", "BOS", "DEN", f"{depart}T07:00", f"{depart}T12:00")),
              itin(seg("DL200", "DEN", "BOS", f"{ret}T09:00", f"{ret}T18:00")), price=290)
    q = FareQuote(seller="Delta", airline_direct=True, price=price, fare_name="Main", carry_on=CarryOn.INCLUDED)
    s.save_verification(TRIP, s.latest_run(TRIP)[0], Verification(
        offer=o, status=status,
        tickets=[TicketCheck(flights=["DL100", "DL200"], found=True, quotes=[q], chosen=q)] if status == VerifyStatus.VERIFIED else [],
        checked_at=at or datetime.now()))


def test_airports_are_known_or_left_out_never_guessed():
    assert place("bos") == {"code": "BOS", "city": "Boston", "lat": 42.36, "lon": -71.01}
    assert place("QQQ") == {"code": "QQQ", "city": None, "lat": None, "lon": None}


def test_a_trip_that_was_never_searched_has_no_price(app):
    _, c = app
    t = summary(c)
    assert t["best"] is None and t["recent"] == []
    assert t["dates"] == {"total": 0, "failed": 0}
    assert (t["from"]["city"], t["to"]["city"]) == ("Boston", "Denver")


def test_the_best_trip_is_the_first_one_on_the_trip_page(app):
    _, c = app
    search(c)
    first = c.get(f"/api/trips/{TRIP}/results").json()["pairs"][0]
    t = summary(c)
    assert t["best"] == {"depart": first["depart"], "ret": first["ret"], **first["pick"]}
    assert t["best"]["price"] == 290 and t["best"]["confirmed"] is False and t["best"]["at"]
    assert t["dates"]["failed"] == 0 and t["dates"]["total"] >= 10
    assert t["recent"][-1]["price"] == 290 and t["recent"][-1]["confirmed"] is None


def test_only_an_airline_check_makes_a_price_confirmed(app):
    paths, c = app
    search(c)
    confirm(paths, "2038-01-08", "2038-01-10", 310)
    pairs = {(p["depart"], p["ret"]): p for p in c.get(f"/api/trips/{TRIP}/results").json()["pairs"]}
    shown = pairs["2038-01-08", "2038-01-10"]["pick"]
    assert shown["confirmed"] is True and shown["price"] == 310 and shown["cheaper"] is None
    # The order still comes from the cheaper search price, so the explanation shows that number too.
    assert shown["rank_price"] == 290
    assert shown["rank_cost"] == pairs["2038-01-08", "2038-01-10"]["options"][0]["effective_cost"]
    assert pairs["2038-01-15", "2038-01-17"]["pick"]["confirmed"] is False


def priced(price, cost, key="A", ticketing="single_ticket", home="LGA", check=None, was=None):
    o = {"key": key, "ticketing": ticketing, "carriers": ["DL"],
         "itineraries": [{"origin": home, "destination": "DEN"}, {"origin": "DEN", "destination": home}]}
    return {**o, "price": price, "effective_cost": cost, "observed_at": "2038-01-01T07:00:00", "provider": "fli", "carry_on": "included",
            "pto_days": 0, "stay_hours": 48, "days_there": 3, "checked_at": "2038-01-01T07:05:00", "offer": o,
            "check": check and {"status": check, "price": 183 if check == "verified" else None, "outdated": False,
                                "search_price": was or price}}


def test_better_flights_that_cost_less_are_named_beside_a_confirmed_price():
    def cheaper(option, checked, *rest):
        shown = pick({"options": [o for o in (option, *rest) if o], "verified": checked})
        # The main price stays the confirmed one.
        assert shown["price"] == (checked or option)["price"] and shown["confirmed"] is bool(checked)
        return shown["cheaper"]

    sold = priced(183, 40, "A", home="EWR")
    assert cheaper(priced(123, 10, "B"), sold) == {"price": 123, "carriers": ["DL"], "legs": [["LGA", "DEN"], ["DEN", "LGA"]]}
    assert cheaper(priced(123, 10, "A", "separate_tickets", "EWR"), sold)["price"] == 123  # the same flights, sold another way
    assert cheaper(priced(171, 28, "A", home="EWR", check="verified"), sold) is None  # its search price was replaced by the airline's
    # An airline already answered for these, so "not confirmed" would be wrong. The next best flights count instead.
    for answer in ("verified", "no_qualifying_fare", "not_found"):
        assert cheaper(priced(123, 10, "B", check=answer), sold) is None
        assert cheaper(priced(123, 10, "B", check=answer), sold, priced(140, 20, "C"))["price"] == 140
    assert cheaper(priced(123, 10, "B", check="source_error"), sold)["price"] == 123  # a failed check is unknown
    for answer in ("no_qualifying_fare", "not_found"):  # the lowest fare has dropped since, so that answer is old
        assert cheaper(priced(123, 10, "B", check=answer, was=160), sold)["price"] == 123
    assert cheaper(priced(123.4, 10, "B", check="not_found", was=123.49), sold)["price"] == 123.4
    moved = priced(123, 10, "B", check="verified")
    moved["check"]["outdated"] = True
    assert cheaper(moved, sold)["price"] == 123  # the airline's answer is from before the fare moved
    assert cheaper(priced(200, 10, "B"), sold) is None  # ranks better but costs more
    assert cheaper(priced(123, 90, "B"), sold) is None  # costs less but ranks worse
    assert cheaper(priced(182.8, 10, "B"), sold) is None  # both read $183
    assert cheaper(None, sold) is None and cheaper(priced(123, 10), None) is None


class Nothing(FakeProvider):
    """Every search works and lists no flights."""

    def search_one_way(self, origin, dest, day, **kw):
        from flightlens.models import SearchOutcome
        return SearchOutcome.success(self.name, "one_way", {}, [])

    search_round_trip = lambda self, *a, **kw: Nothing.search_one_way(self, None, None, None)  # noqa: E731


def test_no_flights_listed_is_told_apart_from_none_that_fit(app, monkeypatch):
    _, c = app
    assert summary(c)["none_listed"] is False  # never searched
    assert search(c)["none_listed"] is False and summary(c)["none_listed"] is False
    trip = c.get(f"/api/trips/{TRIP}").json()
    trip["prefs"]["max_duration_hours"] = 1  # flights are listed, none fit
    c.put(f"/api/trips/{TRIP}", json=trip)
    assert summary(c)["best"] is None and summary(c)["none_listed"] is False
    assert search(c)["none_listed"] is False
    monkeypatch.setattr(services, "default_provider", Nothing)
    assert search(c)["none_listed"] is True and summary(c)["none_listed"] is True
    monkeypatch.setattr(services, "default_provider", Down)
    assert search(c)["none_listed"] is False and summary(c)["none_listed"] is False  # unknown


def test_failed_dates_are_counted_and_have_no_price(app, monkeypatch):
    _, c = app
    monkeypatch.setattr(services, "default_provider", lambda: Down())
    job = search(c)
    t = summary(c)
    assert t["best"] is None and t["dates"]["failed"] == t["dates"]["total"] > 0
    assert job["dates_failed"] == job["dates_total"] == t["dates"]["total"]
    assert job["price"] is None and job["confirmed_price"] is None


def test_the_job_text_says_prices_could_not_be_checked(app, monkeypatch):
    _, c = app
    monkeypatch.setattr(services, "default_provider", lambda: Down())
    detail = search(c)["detail"]
    assert "no dates got an answer, so prices couldn't be checked" in detail
    assert "meet the rules" not in detail


def test_the_job_text_separates_failed_dates_from_dates_without_a_match(app):
    _, c = app
    t = c.get(f"/api/trips/{TRIP}").json()
    t["prefs"]["min_hours_at_destination"] = 1000
    c.put(f"/api/trips/{TRIP}", json=t)
    assert "no round-trip options meet the rules" in search(c)["detail"]


def test_worked_holidays_keep_their_names(app):
    _, c = app
    c.put("/api/settings/calendar", json={"country": "US", "worked_holidays": ["2038-01-18", "2038-01-19"]})
    names = c.get("/api/settings/calendar").json()["worked"]
    assert names == [{"date": "2038-01-18", "name": "Martin Luther King Jr. Day"}, {"date": "2038-01-19", "name": None}]


def test_an_old_price_is_kept_apart_when_every_search_fails(app, monkeypatch):
    _, c = app
    search(c)
    monkeypatch.setattr(services, "default_provider", lambda: Down())
    search(c)
    t = summary(c)
    assert t["best"] is None
    assert [r["price"] for r in t["recent"]] == [290, None]
    assert [r["failed"] for r in c.get(f"/api/trips/{TRIP}/history").json()["runs"]] == [False, True]


def test_a_run_says_what_it_found_and_what_the_one_before_found(app):
    paths, c = app
    first = search(c)
    assert (first["price"], first["previous_price"], first["city"]) == (290, None, "Denver")
    s = services.open_store(paths)
    s.db.execute("UPDATE offers SET price = 350 WHERE run_id = ?", (first["run_id"],))
    s.db.commit()
    second = search(c)
    assert (second["price"], second["previous_price"]) == (290, 350)


def note_alerts(paths, job_id, *titles):
    """What run_job writes on a run after sending these alerts."""
    s = services.open_store(paths)
    s.db.execute("UPDATE job_runs SET detail = detail || '; alert sent: ' || ? WHERE id = ?", ("; ".join(titles), job_id))
    s.db.commit()


def test_a_run_lists_its_own_alerts_and_checks(app):
    paths, c = app
    first = search(c)
    s = services.open_store(paths)
    start = datetime.fromisoformat(first["started_at"])
    s.db.execute("UPDATE job_runs SET finished_at = ? WHERE id = ?", ((start + timedelta(minutes=2)).isoformat(), first["id"]))
    s.db.commit()
    titles = ["✈️ a; b: $310 airline-direct", "⚠️ a; b: some searches failed"]
    note_alerts(paths, first["id"], *titles)
    confirm(paths, "2038-01-08", "2038-01-10", 310, start + timedelta(minutes=1))
    j = c.get("/api/jobs").json()["runs"][0]
    assert j["alerts"] == titles
    assert (j["checked"], j["confirmed_price"]) == (1, 310)


def test_a_failed_airline_check_is_counted_apart_from_one_without_a_price(app):
    paths, c = app
    first = search(c)
    s = services.open_store(paths)
    start = datetime.fromisoformat(first["started_at"])
    s.db.execute("UPDATE job_runs SET finished_at = ? WHERE id = ?", ((start + timedelta(minutes=2)).isoformat(), first["id"]))
    s.db.commit()
    at = start + timedelta(minutes=1)
    confirm(paths, "2038-01-08", "2038-01-10", 310, at, VerifyStatus.SOURCE_ERROR)
    confirm(paths, "2038-01-15", "2038-01-17", 310, at, VerifyStatus.NO_QUALIFYING_FARE)
    j = c.get("/api/jobs").json()["runs"][0]
    assert (j["checked"], j["checks_failed"], j["confirmed_price"]) == (2, 1, None)


def test_one_way_airline_checks_count_but_keep_their_own_price(app):
    paths, c = app
    first = search(c)
    s = services.open_store(paths)
    start = datetime.fromisoformat(first["started_at"])
    s.db.execute("UPDATE job_runs SET finished_at = ? WHERE id = ?", ((start + timedelta(minutes=2)).isoformat(), first["id"]))
    s.db.commit()
    q = FareQuote(seller="Delta", airline_direct=True, price=160, fare_name="Main", carry_on=CarryOn.INCLUDED)
    o = offer(itin(seg("DL100", "BOS", "DEN", "2038-01-14T07:00", "2038-01-14T12:00")), price=150)
    at = start + timedelta(minutes=1)
    s.save_verification(TRIP, first["run_id"], Verification(offer=o, status=VerifyStatus.VERIFIED, checked_at=at,
        tickets=[TicketCheck(flights=["DL100"], found=True, quotes=[q], chosen=q)]), oneway=True)
    unanswered = Verification(offer=o, status=VerifyStatus.SOURCE_ERROR, checked_at=at, tickets=[])
    s.save_verification(TRIP, first["run_id"], unanswered, oneway=True)
    j = c.get("/api/jobs").json()["runs"][0]
    assert (j["checked"], j["checks_failed"]) == (2, 1)
    assert (j["one_way_confirmed"], j["confirmed_price"]) == (160, None)


def test_one_way_dates_are_summarized_apart_from_round_trips(app):
    _, c = app
    t = c.get(f"/api/trips/{TRIP}").json()
    t["outbound_dates"] = ["2038-01-14"]
    c.put(f"/api/trips/{TRIP}", json=t)
    search(c)
    assert summary(c)["one_way"] == {"total": 1, "failed": 0, "price": 150}


def test_dates_that_have_passed_are_never_the_best_trip(app):
    paths, c = app
    t = c.get(f"/api/trips/{TRIP}").json()
    t["outbound_dates"] = ["2038-01-14"]
    c.put(f"/api/trips/{TRIP}", json=t)
    search(c)
    s = services.open_store(paths)
    trip, res = services.all_trips(s, paths)[TRIP], c.get(f"/api/trips/{TRIP}/results").json()
    cal = services.work_calendar(s)
    now = trip_summary(s.db, trip, res, s.runs_for(trip), cal, today=date(2038, 1, 14))
    assert now["best"]["depart"] >= "2038-01-14" and now["one_way"]["price"] == 150 and now["dates_left"] is True
    later = trip_summary(s.db, trip, res, s.runs_for(trip), cal, today=date(2039, 1, 1))
    assert later["best"] is None and later["dates"]["total"] == 0 and later["dates_left"] is False
    assert later["one_way"] == {"total": 0, "failed": 0, "price": None}


def test_an_alert_stays_on_its_run_after_a_repeat_or_a_rename(app):
    paths, c = app
    job = search(c)
    s = services.open_store(paths)
    note_alerts(paths, job["id"], "✈️ New low")
    s.record_alert("deal:weekend-trip:a", "deal", TRIP, 310, "✈️ Lower still", datetime.now() + timedelta(days=9))
    c.post(f"/api/trips/{TRIP}/rename", json={"name": "renamed"})
    assert c.get("/api/jobs").json()["runs"][0]["alerts"] == ["✈️ New low"]
    assert s.alert_state("deal:renamed:a") == 310  # found under the new name, so it can't alert twice
    assert s.alert_state("deal:weekend-trip:a") is None


def test_a_renamed_trip_does_not_repeat_an_alert(scheduled):
    from test_alerts import Capture
    paths, c, run = scheduled
    s = services.open_store(paths)
    s.save_trip(services.all_trips(s, paths)[TRIP].model_copy(update={"target_price": 400}))
    run(300)
    c.post(f"/api/trips/{TRIP}/rename", json={"name": "renamed"})
    told = Capture()
    engine = AlertEngine(s, told)
    [known] = [r for r in services.check_rows(s, "renamed") if r["verified_price"] == 300][:1]
    check = {"key": known["flights"], "price": 300, "fares": "Delta Main", "depart": known["depart"], "ret": known["ret"]}
    engine.process("renamed", checks=[check], beat=None, target=400, failures=[], now=datetime(2037, 12, 3))
    assert told.sent == []
    engine.process("renamed", checks=[check | {"price": 280}], beat=None, target=400, failures=[], now=datetime(2037, 12, 3))
    assert len(told.sent) == 1  # a real further drop still alerts


def test_history_says_how_many_dates_a_search_could_not_check(app):
    paths, c = app
    job = search(c)
    s = services.open_store(paths)
    s.db.execute("UPDATE offers SET passes = 0 WHERE run_id = ?", (job["run_id"],))
    s.db.execute("UPDATE pair_results SET status = 'no_match', best_price = NULL WHERE run_id = ?", (job["run_id"],))
    s.db.execute("UPDATE pair_results SET status = 'source_error' WHERE run_id = ? AND rowid IN "
                 "(SELECT rowid FROM pair_results WHERE run_id = ? LIMIT 1)", (job["run_id"], job["run_id"]))
    s.db.commit()
    run = c.get(f"/api/trips/{TRIP}/history").json()["runs"][0]
    assert (run["failed"], run["dates_failed"], run["best_price"]) == (False, 1, None)


def test_airport_cities_read_well_in_a_heading():
    from flightlens.airports import _airports
    assert not [a["city"] for a in _airports().values() if "," in a["city"] or not a["city"].strip()]
    assert [place(c)["city"] for c in ("CXR", "HNL", "EDI", "LYS")] == ["Nha Trang", "Honolulu", "Edinburgh", "Lyon"]


def test_alerts_are_listed_however_many_searches_came_after(app):
    paths, c = app
    first = search(c)
    note_alerts(paths, first["id"], "✈️ New low")
    search(c), search(c)
    assert first["id"] not in [j["id"] for j in c.get("/api/jobs?limit=2").json()["runs"]]
    assert [j["id"] for j in c.get("/api/jobs?limit=2&alerts=true").json()["runs"]] == [first["id"]]


@pytest.fixture
def scheduled(app, monkeypatch):
    """Automatic runs that confirm one flight each. Checks and searches are fakes; nothing is spent or sent."""
    from test_alerts import Capture
    paths, c = app
    monkeypatch.setenv("SERPAPI_API_KEY", "test-only")
    monkeypatch.setattr(services, "reconcile_provider_usage", lambda *a: None)
    monkeypatch.setattr(services, "serp_client", lambda *a: type("NoCalls", (), {"calls": 0, "cache_hits": 0})())
    prices, now = [], [datetime(2037, 12, 1, 7)]

    def check(o, *a, **kw):
        q = FareQuote(seller="Delta", airline_direct=True, price=prices.pop(0), fare_name="Main", carry_on=CarryOn.INCLUDED)
        return Verification(offer=o, status=VerifyStatus.VERIFIED, checked_at=now[0],
                            tickets=[TicketCheck(flights=["DL100"], found=True, quotes=[q], chosen=q)])

    monkeypatch.setattr(services, "verify_offer", check)
    s = services.open_store(paths)
    t = services.all_trips(s, paths)[TRIP]
    s.save_trip(t.model_copy(update={"monitor": t.monitor.model_copy(update={"enabled": True, "verify_top": 1})}))
    s.put_setting("budget", {"monthly_cap": 5000, "reserve": 0})

    def run(*confirmed, after=timedelta(days=1)):
        now[0] += after
        prices[:] = confirmed
        job = services.run_job(paths, "track", TRIP, "schedule", provider=FakeProvider(), notifier=Capture(), now=lambda: now[0])
        ends = [(now[0] + timedelta(minutes=m)).isoformat(timespec="seconds") for m in (-1, 1)]
        s.db.execute("UPDATE job_runs SET started_at = ?, finished_at = ? WHERE id = ?", (*ends, job))
        s.db.commit()
        return next(j for j in c.get("/api/jobs").json()["runs"] if j["id"] == job)
    return paths, c, run


def test_a_reused_airline_check_still_counts_so_checking_other_flights_is_not_a_rise(scheduled):
    _, c, run = scheduled
    assert run(300)["confirmed_price"] == 300
    second = run(340)  # the $300 flights are unchanged, so this run confirms the next best ones
    assert (second["checked"], second["reused"]) == (1, 1)
    assert (second["confirmed_price"], second["previous_confirmed"]) == (300, 300)
    assert [r["best_verified"] for r in c.get(f"/api/trips/{TRIP}/history").json()["runs"]] == [300, 300]


def test_a_new_lower_airline_price_is_still_a_drop(scheduled):
    _, _, run = scheduled
    run(320)
    second = run(295)
    assert (second["confirmed_price"], second["previous_confirmed"]) == (295, 320)


def test_an_earlier_airline_price_stops_counting_when_it_is_old_or_the_fare_rose(scheduled):
    paths, c, run = scheduled
    run(300)
    second = run(340)
    s = services.open_store(paths)
    s.db.execute("UPDATE offers SET price = 330, offer = json_set(offer, '$.price', 330) WHERE run_id = ?", (second["run_id"],))
    s.db.commit()
    again = next(j for j in c.get("/api/jobs").json()["runs"] if j["id"] == second["id"])
    assert (again["confirmed_price"], again["previous_confirmed"]) == (340, 300)  # $300 is below today's lowest fare, so it's gone
    third = run(360, after=timedelta(days=9))
    assert third["confirmed_price"] == 360


def test_a_free_search_never_claims_an_airline_price(scheduled):
    _, c, run = scheduled
    run(300)
    assert search(c)["confirmed_price"] is None


class Planned:
    """A schedule with one search for each trip named."""

    def __init__(self, *trips):
        self.trips = trips

    def reload(self):
        pass

    def upcoming(self, paths):
        return [{"id": t, "trip": t, "next_run": "2037-12-10T07:00:00-05:00"} for t in self.trips]


@pytest.mark.parametrize("key, monitor, budget, expected", [
    ("test-only", {"max_calls_per_run": 12}, {"monthly_cap": 5000, "reserve": 0}, 12),    # the trip's own limit
    ("test-only", {"max_calls_per_run": 5000}, {"monthly_cap": 250, "reserve": 40}, 9),   # 210 left over this run and the 21 after it
    ("test-only", {"max_calls_per_run": 12}, {"monthly_cap": 40, "reserve": 40}, 0),      # all kept for searches you start
    ("test-only", {"verify_top": 0}, {"monthly_cap": 5000, "reserve": 0}, 0),             # set to confirm nothing
    ("", {"max_calls_per_run": 12}, {"monthly_cap": 5000, "reserve": 0}, 0),              # paid checks aren't set up
])
def test_the_schedule_says_what_each_search_may_really_spend(app, monkeypatch, key, monitor, budget, expected):
    from fastapi.testclient import TestClient

    from flightlens.web.api import create_app
    paths, _ = app
    monkeypatch.setenv("SERPAPI_API_KEY", key)
    s = services.open_store(paths)
    for t in services.all_trips(s, paths).values():
        mine = {"enabled": t.name == TRIP, "times": ["07:00"]} | (monitor if t.name == TRIP else {})
        s.save_trip(t.model_copy(update={"monitor": t.monitor.model_copy(update=mine)}))
    s.put_setting("budget", budget)
    c = TestClient(create_app(paths, scheduler=Planned(TRIP)))
    assert [u["paid_limit"] for u in c.get("/api/jobs").json()["upcoming"]] == [expected]


def test_all_flights_for_one_choice_of_dates_can_be_listed(app, monkeypatch):
    paths, c = app
    job = search(c)
    s = services.open_store(paths)
    row = s.db.execute("SELECT * FROM offers WHERE run_id = ? AND passes = 1 LIMIT 1", (job["run_id"],)).fetchone()
    for i in range(12):  # the same flights on other airlines' numbers
        o = json.loads(row["offer"])
        o["itineraries"][0]["segments"][0]["flight_number"] = str(3000 + i)
        new = dict(row) | {"offer": json.dumps(o)}
        s.db.execute(f"INSERT INTO offers ({', '.join(new)}) VALUES ({', '.join('?' * len(new))})", tuple(new.values()))
    s.db.commit()

    def pair(url):
        return next(p for p in c.get(url).json()["pairs"] if (p["depart"], p["ret"]) == (row["depart"], row["ret"]))
    short, full = pair(f"/api/trips/{TRIP}/results"), pair(f"/api/trips/{TRIP}/results?full={row['depart']}|{row['ret']}")
    assert len(short["options"]) == 8 < short["n_passing"]
    assert len(full["options"]) == full["n_passing"] == short["n_passing"]
    assert full["options"][:8] == short["options"]


def test_the_schedule_also_says_the_limit_set_for_the_trip(app):
    from fastapi.testclient import TestClient

    from flightlens.web.api import create_app
    paths, _ = app
    limit = services.all_trips(services.open_store(paths), paths)[TRIP].monitor.max_calls_per_run
    [u] = TestClient(create_app(paths, scheduler=Planned(TRIP))).get("/api/jobs").json()["upcoming"]
    assert u["trip_limit"] == limit


@pytest.mark.parametrize("fare, text", [("Delta Main Basic", "Delta Main Basic"), ("Main", "Delta Main"), (None, "Delta")])
def test_a_fare_names_its_airline_once(fare, text):
    q = FareQuote(seller="Delta", airline_direct=True, price=300, fare_name=fare, carry_on=CarryOn.INCLUDED)
    v = Verification(offer=offer(itin(seg("DL100", "BOS", "DEN", "2038-01-08T08:00", "2038-01-08T11:00")), price=300),
                     status=VerifyStatus.VERIFIED, checked_at=datetime(2037, 12, 1),
                     tickets=[TicketCheck(flights=["DL100"], found=True, quotes=[q], chosen=q)])
    assert v.fares == text


def test_pages_are_checked_for_a_newer_version_on_every_visit(tmp_path, monkeypatch):
    """A page kept by the browser points at style files that the next deploy removes."""
    from fastapi.testclient import TestClient

    from flightlens.web import api
    (tmp_path / "out" / "_next").mkdir(parents=True)
    for f in ("index.html", "trip.html"):
        (tmp_path / "out" / f).write_text("<p>hi</p>")
    monkeypatch.setattr(api, "UI_DIR", tmp_path / "out")
    c = TestClient(api.create_app(services.Paths(tmp_path)))
    assert [c.get(u).headers.get("cache-control") for u in ("/", "/trip", "/nowhere")] == ["no-cache"] * 3
