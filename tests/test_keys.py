"""Friends' own SerpApi keys: tested, encrypted, never shown again, and needed before adding trips. Keys are invented."""
import logging

import httpx
import pytest
from test_accounts import ANA, BEN, OWNER, app, as_, friend_paths, friends, paths, save_trip, submitted, trip_names  # noqa: F401

from flightlens import accounts, keys, services

KEY = "a1b2c3d4" * 8
ACCOUNT = {"api_key": KEY, "account_email": "private@example.com", "plan_name": "Starter Plan", "searches_per_month": 1000,
           "plan_searches_left": 990, "this_month_usage": 10}


@pytest.fixture(autouse=True)
def server_secret(monkeypatch):
    monkeypatch.setenv("FLIGHTLENS_KEY_ENCRYPTION_SECRET", "s" * 64)


@pytest.fixture
def serpapi(monkeypatch):
    """Stands in for SerpApi's account endpoint. Set .answer to a response or an exception, and .meanwhile to do something
    before it answers."""
    class Fake:
        answer, asked = httpx.Response(200, json=ACCOUNT), []

        def handle(self, request):
            assert request.url.path == "/account.json"  # the only call that is free
            self.asked.append(request.url.params["api_key"])
            self.meanwhile()
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer

    fake = Fake()
    fake.asked, fake.meanwhile = [], lambda: None
    monkeypatch.setattr("flightlens.verify.serpapi.new_http", lambda: httpx.Client(transport=httpx.MockTransport(fake.handle)))
    return fake


def save(client, key=KEY):
    return client.put("/api/settings/serpapi-key", json={"key": key})


def new_trip(client, name="beach"):
    trip = client.get("/api/settings/defaults").json()["new_trip"] | {"origin": "BOS", "destination": "DEN"}
    return client.put(f"/api/trips/{name}", json=trip)


# ---- saving -------------------------------------------------------------------------------------
def test_a_working_key_is_saved_and_only_plan_facts_come_back(paths, as_, friends, serpapi):  # noqa: F811
    r = save(as_(ANA), f"  {KEY}\n")
    assert r.status_code == 200 and serpapi.asked == [KEY]
    assert r.json() == {"plan_name": "Starter Plan", "searches_per_month": 1000, "plan_searches_left": 990}
    assert services.serpapi_key(accounts.find(paths, ANA)) == KEY
    assert services.serpapi_key(accounts.find(paths, BEN)) == ""
    assert as_(ANA).get("/api/me").json()["needs_key"] is False and as_(BEN).get("/api/me").json()["needs_key"] is True


def test_the_limit_and_use_come_from_the_persons_plan(as_, friends, serpapi):  # noqa: F811
    save(as_(ANA))
    b = as_(ANA).get("/api/budget").json()
    assert b["cap"] == 1000 and b["used"] == 10 and b["key_configured"]
    assert as_(OWNER).get("/api/budget").json()["cap"] == 250


def test_replacing_a_key_forgets_the_old_accounts_use(as_, friends, serpapi):  # noqa: F811
    save(as_(ANA))
    serpapi.answer = httpx.Response(200, json=ACCOUNT | {"searches_per_month": 250, "this_month_usage": 0})
    save(as_(ANA), "f" * 64)
    b = as_(ANA).get("/api/budget").json()
    assert b["cap"] == 250 and b["used"] == 0


@pytest.mark.parametrize(("answer", "status"), [
    (httpx.Response(401, json={"error": "Invalid API key."}), 422), (httpx.Response(403, json={}), 422),
    (httpx.Response(500, text="oops"), 502), (httpx.Response(200, text="<html>"), 502), (httpx.ConnectError("down"), 502)])
def test_a_key_that_was_not_confirmed_is_not_saved(paths, as_, friends, serpapi, answer, status):  # noqa: F811
    save(as_(ANA))
    serpapi.answer = answer
    r = save(as_(ANA), "f" * 64)
    assert r.status_code == status and "f" * 64 not in r.text
    assert services.serpapi_key(accounts.find(paths, ANA)) == KEY  # the working one stays


@pytest.mark.parametrize("bad", ["", "short", "https://serpapi.com/manage-api-key", "a b" * 20, "x" * 500])
def test_text_that_is_not_a_key_is_never_sent(as_, friends, serpapi, bad):  # noqa: F811
    assert save(as_(ANA), bad).status_code == 422 and serpapi.asked == []


def test_without_the_servers_secret_no_key_is_asked_for_or_saved(as_, friends, serpapi, monkeypatch):  # noqa: F811
    monkeypatch.delenv("FLIGHTLENS_KEY_ENCRYPTION_SECRET")
    assert save(as_(ANA)).status_code == 503 and serpapi.asked == []


def test_the_owners_key_stays_a_server_setting(as_, serpapi):  # noqa: F811
    assert save(as_(OWNER)).status_code == 403 and as_(OWNER).delete("/api/settings/serpapi-key").status_code == 403
    assert as_(OWNER).get("/api/me").json()["needs_key"] is False


# ---- keeping it secret --------------------------------------------------------------------------
def test_the_key_is_encrypted_and_in_no_answer_export_or_log(paths, as_, friends, serpapi, caplog):  # noqa: F811
    with caplog.at_level(logging.DEBUG):
        save(as_(ANA))
    ana, stored = as_(ANA), services.open_store(accounts.find(paths, ANA)).get_setting(keys.SETTING)
    assert stored and KEY not in stored
    for f in (paths.root / "data").rglob("*"):
        assert not f.is_file() or KEY.encode() not in f.read_bytes(), f
    for path in ("/api/me", "/api/budget", "/api/budget/provider", "/api/export", "/api/settings/defaults"):
        text = ana.get(path).text
        assert KEY not in text and stored not in text and "private@example.com" not in text, path
    assert KEY not in as_(OWNER).get("/api/people").text and KEY not in caplog.text


def test_an_import_cannot_change_the_saved_key(paths, as_, friends, serpapi):  # noqa: F811
    save(as_(ANA))
    as_(ANA).post("/api/import", json={"trips": [], "settings": {keys.SETTING: "junk"}})
    assert services.serpapi_key(accounts.find(paths, ANA)) == KEY


def test_a_key_saved_under_another_server_secret_counts_as_missing(paths, as_, friends, serpapi, monkeypatch):  # noqa: F811
    save(as_(ANA))
    monkeypatch.setenv("FLIGHTLENS_KEY_ENCRYPTION_SECRET", "t" * 64)
    assert services.serpapi_key(accounts.find(paths, ANA)) == "" and as_(ANA).get("/api/me").json()["needs_key"] is True


def test_removing_someone_deletes_their_key_but_not_their_trips(paths, as_, friends, serpapi):  # noqa: F811
    save(as_(ANA))
    new_trip(as_(ANA))
    ana = accounts.find(paths, ANA)
    as_(OWNER).delete(f"/api/people/{ana.person}")
    assert services.open_store(ana).get_setting(keys.SETTING) is None
    as_(OWNER).post("/api/people", json={"email": ANA})
    assert trip_names(as_(ANA)) == ["beach"] and as_(ANA).get("/api/me").json()["needs_key"] is True


def test_a_key_still_being_tested_is_not_saved_after_its_owner_is_removed(paths, as_, friends, serpapi):  # noqa: F811
    ana = accounts.find(paths, ANA)
    serpapi.meanwhile = lambda: as_(OWNER).delete(f"/api/people/{ana.person}")
    assert save(as_(ANA)).status_code == 403
    assert services.open_store(ana).get_setting(keys.SETTING) is None


# ---- what needs a key ---------------------------------------------------------------------------
def test_a_friend_cannot_add_trips_or_search_until_a_key_is_saved(as_, friends, serpapi, submitted):  # noqa: F811
    ana = as_(ANA)
    assert ana.get("/api/me").json() == {"email": ANA, "role": "friend", "needs_key": True, "has_trips": False,
                                             "email_alerts": None, "offer_email": False}
    r = new_trip(ana)
    assert r.status_code == 409 and "SerpApi key" in r.json()["detail"]
    trip = as_(OWNER).get("/api/settings/defaults").json()["new_trip"] | {"name": "beach", "origin": "BOS", "destination": "DEN"}
    assert ana.post("/api/import", json={"trips": [trip]}).status_code == 409
    assert trip_names(ana) == []
    save(ana)
    assert new_trip(ana).status_code == 200
    assert ana.post("/api/trips/beach/jobs", json={"kind": "track"}).status_code == 200 and len(submitted) == 1


def test_without_a_key_saved_trips_can_still_be_read_and_edited_but_not_searched(as_, friends, serpapi, submitted):  # noqa: F811
    ana = as_(ANA)
    save(ana)
    new_trip(ana)
    assert ana.delete("/api/settings/serpapi-key").status_code == 200
    assert trip_names(ana) == ["beach"] and ana.get("/api/trips/beach/results").status_code == 200
    assert new_trip(ana).status_code == 200  # an edit
    assert new_trip(ana, "another").status_code == 409
    assert ana.post("/api/trips/beach/jobs", json={"kind": "track"}).status_code == 409 and submitted == []


def test_the_owner_never_needs_a_saved_key(as_, submitted):  # noqa: F811
    assert new_trip(as_(OWNER)).status_code == 200
    assert as_(OWNER).post("/api/trips/beach/jobs", json={"kind": "search"}).status_code == 200


def test_the_owner_sees_who_has_not_added_a_key(as_, friends, serpapi):  # noqa: F811
    save(as_(ANA))
    assert [p["has_key"] for p in as_(OWNER).get("/api/people").json()] == [True, False]
