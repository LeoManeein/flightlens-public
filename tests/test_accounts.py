"""Invited friends: each person sees, changes and runs only their own trips. Emails and trips are invented."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from test_auth import AUD, KEY, TEAM, FakeJWKS

from flightlens import accounts, keys, services
from flightlens.scheduler import Scheduler
from flightlens.services import Paths
from flightlens.web.api import create_app
from flightlens.web.auth import AccessVerifier

OWNER, ANA, BEN = "owner@example.com", "ana@example.com", "ben@example.com"


def headers(email: str | None) -> dict:
    import time

    import jwt
    now = int(time.time())
    claims = {"aud": AUD, "iss": f"https://{TEAM}", "iat": now, "exp": now + 60} | ({"email": email} if email else {})
    return {"Cf-Access-Jwt-Assertion": jwt.encode(claims, KEY, algorithm="RS256")}


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setenv("FLIGHTLENS_KEY_ENCRYPTION_SECRET", "s" * 64)
    return Paths(tmp_path)


@pytest.fixture
def submitted():
    return []


@pytest.fixture
def app(paths, submitted):
    sched = Scheduler(paths)
    sched.sched.start(paused=True)
    app = create_app(paths, scheduler=sched, require_access=True, owner_email=OWNER,
                     verifier=AccessVerifier(TEAM, AUD, jwks_client=FakeJWKS()),
                     submit=lambda fn, *a, **kw: submitted.append((fn, a, kw)))
    yield app
    sched.shutdown()


@pytest.fixture
def as_(app):
    """as_(email) → a client signed in as that person."""
    return lambda email: TestClient(app, headers=headers(email))


@pytest.fixture
def friends(as_):
    for email in (ANA, BEN):
        assert as_(OWNER).post("/api/people", json={"email": email}).status_code == 200


def save_trip(client, name="beach", origin="BOS", times=("07:00",)):
    me = client.get("/api/me").json()
    if me["needs_key"]:
        paths = accounts.find(client.app.state.owner, me["email"])
        keys.save(services.open_store(paths), "k" * 64)
    trip = client.get("/api/settings/defaults").json()["new_trip"] | {"origin": origin, "destination": "DEN"}
    trip["monitor"] |= {"enabled": True, "times": list(times)}
    r = client.put(f"/api/trips/{name}", json=trip, headers={"If-None-Match": "*"})
    assert r.status_code == 200, r.text


def trip_names(client):
    return [t["trip"]["name"] for t in client.get("/api/trips").json()]


# ---- who gets in --------------------------------------------------------------------------------
def test_only_the_owner_and_invited_people_get_in(as_, friends):
    assert as_(OWNER).get("/api/me").json() == {"email": OWNER, "role": "owner", "needs_key": False,
                                                    "has_trips": False, "email_alerts": None, "offer_email": False}
    assert as_(ANA).get("/api/me").json()["role"] == "friend"
    for path in ("/api/me", "/api/trips", "/", "/api/docs"):
        assert as_("stranger@example.com").get(path).status_code == 403


def test_email_case_and_spaces_do_not_matter(as_):
    as_(OWNER).post("/api/people", json={"email": "  Ana@Example.com "})
    assert as_("ANA@example.com").get("/api/me").json()["role"] == "friend"
    assert as_("Owner@Example.com").get("/api/me").json()["role"] == "owner"
    assert len(as_(OWNER).get("/api/people").json()) == 1


def test_without_an_owner_nobody_gets_in(paths):
    c = TestClient(create_app(paths, require_access=True, verifier=AccessVerifier(TEAM, AUD, jwks_client=FakeJWKS())),
                   headers=headers(OWNER))
    assert c.get("/health").status_code == 200 and c.get("/api/trips").status_code == 503


def test_a_removed_person_is_locked_out_and_gets_their_trips_back_if_invited_again(as_, friends):
    save_trip(as_(ANA))
    ana = next(p for p in as_(OWNER).get("/api/people").json() if p["email"] == ANA)
    assert as_(OWNER).delete(f"/api/people/{ana['id']}").status_code == 200
    assert as_(ANA).get("/api/trips").status_code == 403
    assert as_(BEN).get("/api/trips").status_code == 200
    as_(OWNER).post("/api/people", json={"email": ANA})
    assert trip_names(as_(ANA)) == ["beach"]


def test_only_the_owner_manages_people(as_, friends):
    ben = next(p for p in as_(OWNER).get("/api/people").json() if p["email"] == BEN)
    ana = as_(ANA)
    assert ana.get("/api/people").status_code == 403
    assert ana.get("/api/backup").status_code == 403 and as_(OWNER).get("/api/backup").json()["on"] is False
    assert ana.post("/api/people", json={"email": "x@example.com"}).status_code == 403
    assert ana.delete(f"/api/people/{ben['id']}").status_code == 403
    assert as_(BEN).get("/api/me").status_code == 200


@pytest.mark.parametrize("email", ["", "ana", "*@example.com", "@example.com", "a@b@example.com", "a b@example.com", OWNER])
def test_only_one_exact_email_can_be_invited(as_, email):
    assert as_(OWNER).post("/api/people", json={"email": email}).status_code == 422
    assert as_(OWNER).get("/api/people").json() == []


def test_removing_an_unknown_person_is_a_404(as_):
    assert as_(OWNER).delete("/api/people/nobody").status_code == 404


# ---- what each person sees ----------------------------------------------------------------------
def test_each_person_sees_changes_and_deletes_only_their_own_trips(as_, friends):
    owner, ana, ben = as_(OWNER), as_(ANA), as_(BEN)
    save_trip(owner, origin="BOS")
    save_trip(ana, origin="ORD")  # the same name on purpose
    save_trip(ana, "ana-only")
    assert trip_names(owner) == ["beach"] and trip_names(ana) == ["ana-only", "beach"] and trip_names(ben) == []
    assert owner.get("/api/trips/beach").json()["origin"] == "BOS" and ana.get("/api/trips/beach").json()["origin"] == "ORD"
    for path in ("", "/results", "/history"):
        assert ben.get(f"/api/trips/ana-only{path}").status_code == 404
        assert owner.get(f"/api/trips/ana-only{path}").status_code == 404
    assert ben.delete("/api/trips/beach").status_code == 404
    assert ben.post("/api/trips/ana-only/rename", json={"name": "mine"}).status_code == 404
    assert ana.delete("/api/trips/beach").status_code == 200
    assert trip_names(owner) == ["beach"]


def test_settings_quotes_and_exports_are_separate(as_, friends):
    owner, ana = as_(OWNER), as_(ANA)
    save_trip(owner)
    save_trip(ana)
    owner.post("/api/trips/beach/quotes", json={"depart": "2038-01-08", "ret": "2038-01-10", "price": 321, "seller": "Portal"})
    owner.put("/api/settings/budget", json={"monthly_cap": 99, "reserve": 9})
    assert len(owner.get("/api/trips/beach/history").json()["quotes"]) == 1
    assert ana.get("/api/trips/beach/history").json()["quotes"] == []
    assert ana.get("/api/budget").json()["cap"] == 250
    assert "budget" not in ana.get("/api/export").json()["settings"]


def test_the_owners_starting_trips_are_never_given_to_a_friend(paths, as_, friends):
    paths.trips_yaml.parent.mkdir(parents=True)
    paths.trips_yaml.write_text("trips:\n  private:\n    origin: BOS\n    destination: DEN\n"
                                "    dates: {pairs: [[2038-01-08, 2038-01-10]]}\n")
    assert trip_names(as_(ANA)) == [] and as_(ANA).get("/api/export").json()["trips"] == []
    assert trip_names(as_(OWNER)) == ["private"]


def test_the_owner_keeps_the_existing_database(paths, as_):
    services.open_store(paths).put_setting("budget", {"monthly_cap": 77, "reserve": 7})
    assert as_(OWNER).get("/api/budget").json()["cap"] == 77
    assert paths.db.name == "flightlens.db"


# ---- jobs, schedule and keys --------------------------------------------------------------------
def test_a_job_runs_on_the_persons_own_data(as_, friends, submitted):
    save_trip(as_(ANA))
    job = as_(ANA).post("/api/trips/beach/jobs", json={"kind": "search"}).json()
    (_, (job_paths, _, name, _), _), = submitted
    assert job_paths.person and name == "beach"
    assert as_(ANA).get(f"/api/jobs/{job['id']}").status_code == 200
    assert as_(BEN).get(f"/api/jobs/{job['id']}").status_code == 404
    assert as_(OWNER).get("/api/jobs").json()["runs"] == []
    assert as_(BEN).post("/api/trips/beach/jobs", json={"kind": "search"}).status_code == 404


def test_schedules_are_per_person_and_stop_on_removal(app, as_, friends):
    save_trip(as_(OWNER))
    save_trip(as_(ANA))  # same trip name and time as the owner's
    for email in (OWNER, ANA):
        assert [u["trip"] for u in as_(email).get("/api/jobs").json()["upcoming"]] == ["beach"]
    assert as_(BEN).get("/api/jobs").json()["upcoming"] == []
    ana = next(p for p in as_(OWNER).get("/api/people").json() if p["email"] == ANA)
    as_(OWNER).delete(f"/api/people/{ana['id']}")
    assert len(as_(OWNER).get("/api/jobs").json()["upcoming"]) == 1
    as_(OWNER).post("/api/people", json={"email": ANA})
    assert len(as_(ANA).get("/api/jobs").json()["upcoming"]) == 1


def friend_paths(paths, email=ANA) -> Paths:
    accounts.invite(paths, email)
    return accounts.find(paths, email)


def test_a_friend_never_gets_the_owners_keys(paths, monkeypatch):  # except OpenAI, within a limit: test_assistant_allowance.py
    paths.env.write_text("SERPAPI_API_KEY=file\nOPENAI_API_KEY=file\nDISCORD_WEBHOOK_URL=file\n")
    for name in ("SERPAPI_API_KEY", "OPENAI_API_KEY", "DISCORD_WEBHOOK_URL"):
        monkeypatch.setenv(name, "env")
    ana = friend_paths(paths)
    for read in (services.serpapi_key, services.discord_url):
        assert read(paths) == "env" and read(ana) == ""


def test_a_friends_search_never_runs_on_the_owners_free_search(paths, monkeypatch):
    """Without a key of their own a run says so, and nothing is asked."""
    monkeypatch.setattr(services, "default_provider", lambda: pytest.fail("used the owner's search"))
    ana = friend_paths(paths)
    store = services.open_store(ana)
    from test_scheduler import trip
    store.save_trip(trip("beach"))
    job = store.job_run(services.run_job(ana, "track", "beach", "schedule"))
    assert job["status"] == "failed" and "SerpApi key" in job["detail"]


def test_a_removed_persons_queued_run_does_nothing(paths):
    ana = friend_paths(paths)
    accounts.remove(paths, ana.person)
    job = services.open_store(ana).job_run(services.run_job(ana, "track", "beach", "schedule", provider=object()))
    assert job["status"] == "skipped"


def test_two_people_can_run_trips_with_the_same_name_at_once(paths):
    assert services._lock_for(paths, "beach") is services._lock_for(paths, "beach")
    assert services._lock_for(paths, "beach") is not services._lock_for(friend_paths(paths), "beach")


def test_a_friends_missed_run_is_caught_up_as_theirs(paths, monkeypatch):
    from test_scheduler import trip

    from flightlens import scheduler
    ana = friend_paths(paths)
    services.open_store(ana).save_trip(trip("beach"))
    monkeypatch.setattr(scheduler, "missed_runs", lambda trips, *a: [t.name for t in trips])
    s = Scheduler(paths)
    s._catch_up()
    assert [j.args[0] for j in s.sched.get_jobs()] == [ana]


def spoil(paths):
    """Leave this person with a saved trip that can no longer be read."""
    store = services.open_store(paths)
    with store.db:
        store.db.execute("UPDATE trips SET body = '{}'")


def test_one_friends_unreadable_trips_stop_nobody_elses_searches(paths, monkeypatch):
    from test_scheduler import trip

    from flightlens import scheduler
    ana, ben = friend_paths(paths), friend_paths(paths, BEN)
    for p in (paths, ana, ben):
        services.open_store(p).save_trip(trip("beach"))
    spoil(ana)
    services.prepare_stores(paths)
    s = Scheduler(paths)
    s.sched.start(paused=True)
    try:
        s.reload()
        assert [len(s.upcoming(p)) for p in (paths, ana, ben)] == [1, 0, 1]
        monkeypatch.setattr(scheduler, "missed_runs", lambda trips, *a: [t.name for t in trips])
        s._catch_up()
        assert {j.args[0] for j in s.sched.get_jobs() if j.id.endswith("@catch-up")} == {paths, ben}
    finally:
        s.shutdown()


def test_the_owners_unreadable_trips_still_stop_the_start(paths):
    """So a deploy that can't read the owner's data is rolled back."""
    from test_scheduler import trip
    services.open_store(paths).save_trip(trip("beach"))
    spoil(paths)
    with pytest.raises(ValueError):
        services.prepare_stores(paths)


def test_a_new_friends_file_can_be_opened_by_many_requests_at_once(paths):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(8) as pool:
        for n in range(25):
            person = Paths(paths.root, person=f"new-{n}")
            assert [f.result().job_runs() for f in [pool.submit(services.open_store, person) for _ in range(8)]] == [[]] * 8


def test_people_saving_at_the_same_time_all_keep_their_schedules(paths):
    from concurrent.futures import ThreadPoolExecutor

    from test_scheduler import trip
    everyone = [paths, friend_paths(paths), friend_paths(paths, BEN)]
    s = Scheduler(paths)
    s.sched.start(paused=True)

    def save(p, name):
        services.open_store(p).save_trip(trip(name))
        s.reload()
    try:
        with ThreadPoolExecutor(6) as pool:
            for f in [pool.submit(save, p, f"trip-{i}") for i in range(5) for p in everyone]:
                f.result()
        assert [len(s.upcoming(p)) for p in everyone] == [5, 5, 5]
    finally:
        s.shutdown()


# ---- the home computer --------------------------------------------------------------------------
def test_a_friend_cannot_read_or_answer_the_owners_home_searches(as_, friends):
    ana = as_(ANA)
    assert ana.get("/api/home/next").status_code == 403
    assert ana.post(f"/api/home/searches/{'0' * 32}", json={}).status_code == 403
    assert ana.get("/api/home").json() == {"online": None, "last_seen": None}
    assert as_(None).get("/api/home/next").status_code == 200  # the helper's own token
    assert as_(None).get("/api/people").status_code == 403


def test_local_mode_is_the_owner(tmp_path):
    c = TestClient(create_app(Paths(tmp_path)))
    assert c.get("/api/me").json() == {"email": None, "role": "owner", "needs_key": False, "has_trips": False,
                                             "email_alerts": None, "offer_email": False}


def test_invites_record_when(paths):
    accounts.invite(paths, ANA)
    assert datetime.fromisoformat(accounts.people(paths)[0]["invited_at"])


# ---- when a friend's search fails ---------------------------------------------------------------
class FailingSearch:
    """Every search fails with an error that names the trip, as a provider's might."""
    name = "test"

    def search_one_way(self, origin, dest, day, **kw):
        from flightlens.models import SearchOutcome
        return SearchOutcome(provider="test", kind="one_way", query={"origin": origin, "dest": dest}, status="source_error",
                             error=f"HTTP 429: too many requests for {origin}-{dest} on {day}")

    def search_round_trip(self, origin, dest, day, ret, **kw):
        return self.search_one_way(origin, dest, day).model_copy(update={"kind": "round_trip"})


@pytest.fixture
def discord(monkeypatch, paths):
    """The owner's Discord channel. Friends have none."""
    paths.carry_on_yaml.parent.mkdir(parents=True)
    paths.carry_on_yaml.write_text("carriers: {}\n")
    from test_alerts import Capture
    channel, none = Capture(), Capture(ok=False)
    monkeypatch.setattr(services, "notifier_for", lambda p: none if p.person else channel)
    monkeypatch.setattr(services, "RETRY_AFTER_S", 0)
    return channel


def failed_run(paths, name="beach", alerts=True, at=datetime(2026, 12, 6, 7), trigger="schedule"):
    from test_scheduler import trip
    t = trip(name)
    services.open_store(paths).save_trip(t.model_copy(update={"monitor": t.monitor.model_copy(update={"alerts": alerts})}))
    return services.run_job(paths, "search", name, trigger, provider=FailingSearch(), now=lambda: at)


def test_a_friends_failure_reaches_the_owners_discord_once_a_day_without_trip_details(paths, discord, monkeypatch):
    monkeypatch.setenv("FLIGHTLENS_PUBLIC_URL", "https://flights.example")
    ana = friend_paths(paths)
    failed_run(ana, alerts=False)  # the friend turning alerts off doesn't hide it from the owner
    failed_run(ana, "city")
    [alert] = discord.sent
    text = " ".join([alert.title, *alert.lines])
    assert ANA in text and "HTTP 429" in text and alert.url == "https://flights.example/admin"
    for private in ("beach", "BOS", "DEN", "2038"):
        assert private not in text
    failed_run(ana, at=datetime(2026, 12, 7, 7))
    assert len(discord.sent) == 2


def test_an_unsent_failure_alert_is_tried_again(paths, discord):
    ana = friend_paths(paths)
    discord.ok = False
    failed_run(ana)
    discord.ok = True
    failed_run(ana)
    failed_run(ana)
    assert len(discord.sent) == 2


def test_a_crashed_friend_run_and_a_missing_key_reach_the_owner_too(paths, discord, monkeypatch):
    ana, ben = friend_paths(paths), friend_paths(paths, BEN)
    from test_scheduler import trip
    services.open_store(ana).save_trip(trip("beach"))
    services.run_job(ana, "track", "beach", "schedule")  # no key yet
    monkeypatch.setattr(services, "run_trip_search", lambda *a, **kw: 1 / 0)
    failed_run(ben)
    assert len(discord.sent) == 2
    assert "SerpApi key" in discord.sent[0].lines[0] and "ZeroDivisionError" in discord.sent[1].lines[0]


def test_a_friends_run_cut_off_by_a_restart_reaches_the_owner(paths, discord):
    ana = friend_paths(paths)
    for name in ("beach", "city"):
        services.open_store(ana).start_job("track", name, "schedule")
    services.open_store(paths).start_job("track", "beach", "schedule")  # the owner's own shows on their Activity page
    services.prepare_stores(paths)
    [alert] = discord.sent
    assert ANA in alert.title and "interrupted" in alert.lines[0]
    services.prepare_stores(paths)  # the next restart has nothing new to tell
    assert len(discord.sent) == 1


def test_two_failures_at_the_same_moment_send_one_message(paths, discord):
    import time
    from concurrent.futures import ThreadPoolExecutor
    ana, send = friend_paths(paths), discord.send
    discord.send = lambda alert: time.sleep(0.05) or send(alert)
    with ThreadPoolExecutor(4) as pool:
        for f in [pool.submit(failed_run, ana, f"trip-{i}") for i in range(4)]:
            f.result()
    assert len(discord.sent) == 1


def test_the_owners_own_failure_is_not_reported_as_a_friends(paths, discord):
    failed_run(paths)
    assert len(discord.sent) == 1 and "beach" in discord.sent[0].title


def test_a_discord_problem_never_breaks_a_friends_run(paths, discord):
    discord.send = lambda alert: 1 / 0
    ana = friend_paths(paths)
    assert services.open_store(ana).job_run(failed_run(ana))["status"] == "partial"


def test_the_owner_sees_each_friends_status_without_their_trips(paths, as_, friends, discord):
    ana = accounts.find(paths, ANA)
    failed_run(ana)
    services.open_store(ana).record_serp_call("schedule:beach", {"departure_id": "BOS"}, datetime.now())
    listed = as_(OWNER).get("/api/people")
    a, b = listed.json()
    assert a["status"] == "partial" and a["last_run"] and a["paid_used"] == 1 and a["paid_cap"] == 250
    assert len(a["errors"]) == 1 and "HTTP 429" in a["errors"][0]
    assert b["status"] is None and b["last_run"] is None and b["errors"] == [] and b["paid_used"] == 0
    for private in ("beach", "BOS", "DEN", "2038"):
        assert private not in listed.text


def test_a_later_good_run_on_another_trip_does_not_hide_a_failure(paths, discord):
    ana = friend_paths(paths)
    failed_run(ana)
    s = services.open_store(ana)
    from test_scheduler import trip
    s.save_trip(trip("city"))
    s.finish_job(s.start_job("track", "city", "schedule"), "ok", "fine")
    assert services.person_status(ana)["status"] == "partial"
    s.finish_job(s.start_job("track", "beach", "schedule"), "ok", "fine")
    assert services.person_status(ana)["status"] == "ok" and services.person_status(ana)["errors"] == []


def test_a_friend_whose_trips_cannot_be_read_never_looks_fine(paths, discord):
    """Their searches are no longer scheduled, whatever their last run said."""
    from test_scheduler import trip
    ana = friend_paths(paths)
    s = services.open_store(ana)
    s.save_trip(trip("beach"))
    s.finish_job(s.start_job("track", "beach", "schedule"), "ok", "fine")
    assert services.person_status(ana)["status"] == "ok"
    spoil(ana)
    assert services.person_status(ana)["status"] == "failed" and services.person_status(ana)["errors"]


def test_a_friend_whose_data_cannot_be_read_still_shows(paths, as_, friends):
    services.open_store(accounts.find(paths, ANA)).put_setting("budget", {"monthly_cap": "lots"})
    a, b = as_(OWNER).get("/api/people").json()
    assert a["status"] == "failed" and a["errors"] and b["status"] is None


def test_friends_new_trips_are_searched_overnight_unless_they_chose_a_time(as_, friends):
    def times(email):
        return as_(email).get("/api/settings/defaults").json()["new_trip"]["monitor"]["times"]
    assert times(ANA) == ["overnight"] and times(OWNER) == ["07:00"]
    d = as_(ANA).get("/api/settings/defaults").json()["defaults"]
    d["monitor"]["times"] = ["07:00"]
    assert as_(ANA).put("/api/settings/defaults", json=d).status_code == 200
    assert times(ANA) == ["07:00"] and times(BEN) == ["overnight"]


def signed_in(as_) -> dict:
    return {p["email"]: p["signed_in_at"] for p in as_(OWNER).get("/api/people").json()}


def test_the_owner_sees_who_has_not_signed_in_yet(as_, friends):
    assert signed_in(as_) == {ANA: None, BEN: None}
    as_(ANA).get("/api/trips")
    first = signed_in(as_)
    assert datetime.fromisoformat(first[ANA]).utcoffset() is not None and first[BEN] is None  # says its time zone
    as_(ANA).get("/api/trips")
    assert signed_in(as_) == first  # the first visit, not the latest


def test_a_person_invited_again_has_not_signed_in_yet(as_, friends):
    as_(ANA).get("/api/trips")
    as_(OWNER).post("/api/people", json={"email": ANA})  # already invited: nothing changes
    assert signed_in(as_)[ANA]
    ana = next(p for p in as_(OWNER).get("/api/people").json() if p["email"] == ANA)
    as_(OWNER).delete(f"/api/people/{ana['id']}")
    as_(OWNER).post("/api/people", json={"email": ANA})
    assert signed_in(as_)[ANA] is None


def test_a_list_made_before_sign_ins_were_recorded_still_opens(paths):
    paths.accounts.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(paths.accounts)) as db, db:
        db.execute("CREATE TABLE people (id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, "
                   "active INTEGER NOT NULL, invited_at TEXT NOT NULL)")
        db.execute("INSERT INTO people VALUES ('a1', ?, 1, '2026-12-01T09:00:00')", (ANA,))
    with ThreadPoolExecutor(8) as pool:  # the first requests after an update arrive together
        found = list(pool.map(lambda _: accounts.sign_in(paths, ANA), range(16)))
    assert {p.person for p in found} == {"a1"}
    assert accounts.people(paths)[0]["signed_in_at"]
