"""Free searches run on the home computer: the server queues them, the home helper asks for work and answers."""
import json
import threading
from datetime import date, datetime

import httpx
import pytest
from fastapi.testclient import TestClient
from test_auth import AUD, KEY, TEAM, FakeJWKS
from test_backup import DownProvider
from test_search import FakeProvider

from flightlens import home, services
from flightlens.config import LegPrefs, TimeWindow
from flightlens.models import SearchOutcome, SearchStatus, SellerConfidence
from flightlens.web.api import create_app

DAY = date(2038, 1, 8)


class Named(FakeProvider):
    name = "fli"

    def search_one_way(self, origin, dest, day, *, max_stops):  # Fli's answers name their route
        out = super().search_one_way(origin, dest, day, max_stops=max_stops)
        return out.model_copy(update={"query": {"origin": origin, "dest": dest, "date": day.isoformat()}})


@pytest.fixture
def queue(monkeypatch):
    q = home.HomeQueue()
    monkeypatch.setattr(home, "QUEUE", q)
    return q


def answer_with(queue, provider):
    """A home helper on another thread, answering straight from the queue."""
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            if work := queue.next():
                queue.answer(work["id"], home.run_search(provider, home.HomeSearch.model_validate(work["search"])))
            stop.wait(0.005)
    queue.next()  # connected before the first search
    threading.Thread(target=loop, daemon=True).start()
    return stop


def test_searches_go_home_when_the_helper_is_connected(queue):
    at_home, on_server = Named(), DownProvider()
    stop = answer_with(queue, at_home)
    out = home.HomeFirst(on_server, queue).search_one_way("BOS", "DEN", DAY, max_stops=1)
    stop.set()
    assert out.status == SearchStatus.OK and out.offers[0].price == 150
    assert at_home.calls == [("ow", "BOS", DAY)] and on_server.calls == []


def test_round_trip_rules_reach_the_home_search(queue):
    seen = {}

    class Spy(Named):
        def search_round_trip(self, *a, **kw):
            seen.update(kw)
            return super().search_round_trip(*a, **kw)

    stop = answer_with(queue, Spy())
    leg = LegPrefs(depart_between=TimeWindow(start="17:00", end="23:00"))
    out = home.HomeFirst(DownProvider(), queue).search_round_trip("BOS", "DEN", DAY, date(2038, 1, 10), max_stops=1, out_leg=leg, top_n=3)
    stop.set()
    assert out.offers[0].price == 290 and seen["out_leg"] == leg and seen["top_n"] == 3


@pytest.fixture
def deployed(monkeypatch):
    """The deployed server, where any connection Fli opens is recorded."""
    from fli.search import client
    opened = []

    def session(self):
        opened.append(1)
        raise RuntimeError("Google was contacted")
    monkeypatch.setenv("FLIGHTLENS_REQUIRE_ACCESS", "1")
    monkeypatch.setattr(client.Client, "_session", session)
    return opened


def test_the_server_never_contacts_google_when_home_is_offline(queue, deployed):
    p = services.default_provider()
    for out in (p.search_one_way("BOS", "DEN", DAY, max_stops=1),
                p.search_round_trip("BOS", "DEN", DAY, date(2038, 1, 10), max_stops=1)):
        assert out.status == SearchStatus.SOURCE_ERROR and "home computer isn't connected" in out.error  # unknown, not "no flights"
    assert deployed == []


def test_the_server_never_contacts_google_after_the_helper_vanishes(queue, deployed):
    from flightlens.providers.fli_provider import FliProvider
    queue.next()  # connected, then gone
    out = home.HomeFirst(FliProvider(), queue, timeout=0.02).search_one_way("BOS", "DEN", DAY, max_stops=1)
    assert out.status == SearchStatus.SOURCE_ERROR and deployed == []


@pytest.mark.parametrize("method", ["get", "post"])
def test_fli_itself_cannot_send_a_request_on_the_server(deployed, method):
    """The last stop: even code that skips FliProvider's searches is refused there."""
    from flightlens.providers.fli_provider import FliProvider
    with pytest.raises(home.HomeOffline):
        getattr(FliProvider().client.client, method)("https://www.google.com/travel/flights")
    assert deployed == []


def test_the_page_says_home_is_offline_only_where_that_stops_searches(queue, tmp_path, monkeypatch):
    c = TestClient(create_app(services.Paths(tmp_path)))
    assert c.get("/api/home").json()["online"] is None  # run locally, this computer searches
    monkeypatch.setenv("FLIGHTLENS_REQUIRE_ACCESS", "1")
    assert c.get("/api/home").json()["online"] is False
    queue.next()
    assert c.get("/api/home").json()["online"] is True


def test_the_free_search_button_is_refused_at_once_while_home_is_offline(queue, tmp_path, monkeypatch):
    from test_search import trip
    paths, started = services.Paths(tmp_path), []
    services.open_store(paths).save_trip(trip())
    c = TestClient(create_app(paths, submit=lambda *a, **kw: started.append(a[2])))
    start = lambda kind: c.post("/api/trips/test/jobs", json={"kind": kind})  # noqa: E731
    monkeypatch.setenv("FLIGHTLENS_REQUIRE_ACCESS", "1")
    r = start("search")
    assert r.status_code == 409 and "home computer" in r.json()["detail"] and started == []
    assert services.open_store(paths).job_runs(limit=5) == []  # nothing is recorded as a failed search
    assert start("track").status_code == 200  # may use paid checks instead
    queue.next()
    assert start("search").status_code == 200
    assert started == ["track", "search"]


def test_a_local_run_searches_itself_when_home_is_offline(queue):
    on_server = Named()
    assert home.HomeFirst(on_server, queue).search_one_way("BOS", "DEN", DAY, max_stops=1).status == SearchStatus.OK
    assert on_server.calls


def test_a_helper_that_vanishes_mid_search_costs_one_wait_then_the_server_takes_over(queue):
    queue.next()  # connected, then gone
    provider = home.HomeFirst(Named(), queue, timeout=0.02)
    assert provider.search_one_way("BOS", "DEN", DAY, max_stops=1).status == SearchStatus.OK
    assert not queue.online() and queue.next() is None  # nothing stale is handed out later


def test_busy_with_one_search_still_counts_as_connected(monkeypatch):
    now = [0.0]
    q = home.HomeQueue(clock=lambda: now[0])
    q.next()
    t = threading.Thread(target=lambda: q.ask(home.HomeSearch(kind="one_way", origin="A", dest="B", day=DAY, max_stops=0), 0.3))
    t.start()
    while not q.next():
        pass
    now[0] = home.ONLINE_FOR_S + 20
    assert q.online()
    t.join()


def test_a_failed_home_search_stays_unknown(queue):
    stop = answer_with(queue, DownProvider())
    out = home.HomeFirst(Named(), queue).search_one_way("BOS", "DEN", DAY, max_stops=1)
    stop.set()
    assert out.status == SearchStatus.SOURCE_ERROR and "HTTP 429" in out.error


def post(c, work, outcome, **headers):
    return c.post(f"/api/home/searches/{work['id']}", content=outcome.model_dump_json(),
                  headers={"Content-Type": "application/json", **headers})


def ask_in_background(queue):
    got = []
    s = home.HomeSearch(kind="one_way", origin="BOS", dest="DEN", day=DAY, max_stops=1)
    t = threading.Thread(target=lambda: got.append(queue.ask(s, 5)))
    t.start()
    return t, got


def test_answers_over_http_are_checked_and_timed_by_the_server(queue, tmp_path):
    c = TestClient(create_app(services.Paths(tmp_path)))
    assert c.get("/api/home/next").json() is None
    t, got = ask_in_background(queue)
    while not (work := c.get("/api/home/next").json()):
        pass
    good = Named().search_one_way("BOS", "DEN", DAY, max_stops=1)
    lying = good.model_copy(deep=True)
    lying.offers[0].seller = SellerConfidence.AIRLINE_SELLER_QUOTED
    r = post(c, work, lying)
    assert r.status_code == 422 and "who sells" in r.text          # a search never proves the seller
    other_day = Named().search_one_way("BOS", "DEN", date(2038, 1, 9), max_stops=1)
    r = post(c, work, other_day)
    assert r.status_code == 422 and "different search" in r.text  # prices for another date never land on this one
    assert post(c, work, good).status_code == 200
    t.join()
    assert (datetime.now() - got[0].offers[0].observed_at).total_seconds() < 5  # not the home computer's clock
    assert post(c, work, good).status_code == 409       # already answered


def test_an_answer_from_before_a_restart_never_lands_on_another_search(monkeypatch, tmp_path):
    c = TestClient(create_app(services.Paths(tmp_path)))
    ids = []
    for _ in range(2):  # a restart starts with a new, empty queue
        monkeypatch.setattr(home, "QUEUE", home.HomeQueue())
        t, got = ask_in_background(home.QUEUE)
        while not (work := c.get("/api/home/next").json()):
            pass
        ids.append(work["id"])
    no_flights = SearchOutcome.success("fli", "one_way", {"origin": "BOS", "dest": "DEN"}, [])
    assert ids[0] != ids[1] and post(c, {"id": ids[0]}, no_flights).status_code == 409
    elsewhere = SearchOutcome.success("fli", "one_way", {"origin": "BOS", "dest": "MIA"}, [])
    assert post(c, work, elsewhere).status_code == 422 and got == []
    assert post(c, work, no_flights).status_code == 200
    t.join()


def test_a_helper_that_never_delivers_costs_a_run_one_wait_not_one_per_search(queue):
    stop = threading.Event()

    def takes_work_only():
        while not stop.wait(0.002):
            queue.next()
    threading.Thread(target=takes_work_only, daemon=True).start()
    asked = []
    real = queue.ask
    queue.ask = lambda s, timeout: asked.append(s) or real(s, timeout)
    provider = home.HomeFirst(Named(), queue, timeout=0.05)
    while not queue.online():
        pass
    for d in range(8, 13):
        stop.wait(0.01)  # time for the helper to look connected again
        assert provider.search_one_way("BOS", "DEN", date(2038, 1, d), max_stops=1).status == SearchStatus.OK
    stop.set()
    assert len(asked) == 1


def service_token():
    import time

    import jwt
    now = int(time.time())
    return jwt.encode({"aud": AUD, "iss": f"https://{TEAM}", "iat": now, "exp": now + 60, "common_name": "abc.access", "sub": ""},
                      KEY, algorithm="RS256")


def test_the_helpers_token_can_only_reach_the_home_routes(tmp_path):
    from flightlens.web.auth import AccessVerifier
    c = TestClient(create_app(services.Paths(tmp_path), require_access=True, owner_email="me@example.com",
                              verifier=AccessVerifier(TEAM, AUD, jwks_client=FakeJWKS())))
    h = {"Cf-Access-Jwt-Assertion": service_token()}
    assert c.get("/api/home/next", headers=h).status_code == 200
    assert c.get("/api/home/next").status_code == 403
    assert c.post(f"/api/home/searches/{'0' * 32}", content=Named().search_one_way("A", "B", DAY, max_stops=0).model_dump_json(),
                  headers={**h, "Content-Type": "application/json"}).status_code == 409  # allowed in, nobody waiting
    for path in ("/api/trips", "/api/settings/export", "/", "/api/homework", "/api/home/../trips"):
        assert c.get(path, headers=h).status_code == 403, path
    assert c.post("/api/trips/x/jobs", json={"kind": "track"}, headers=h).status_code == 403


def helper(handler, provider=None):
    http = httpx.Client(base_url="https://flights.example", transport=httpx.MockTransport(handler))
    return home.Helper(http, provider or Named(), sleep=lambda s: None)


def test_the_helper_searches_and_sends_the_answer():
    sent = []

    def server(r):
        if r.method == "GET":
            s = home.HomeSearch(kind="one_way", origin="BOS", dest="DEN", day=DAY, max_stops=1)
            return httpx.Response(200, json={"id": "7", "search": s.model_dump(mode="json")})
        sent.append((r.url.path, r.read()))
        return httpx.Response(200, json={"ok": True})

    assert helper(server).step() is True
    assert sent[0][0] == "/api/home/searches/7" and b'"price":150' in sent[0][1]


@pytest.mark.parametrize("blip", ["drop", "502"])
def test_a_finished_answer_is_sent_again_after_a_blip(blip):
    provider, posts = Named(), []

    def server(r):
        if r.method == "GET":
            s = home.HomeSearch(kind="one_way", origin="BOS", dest="DEN", day=DAY, max_stops=1)
            return httpx.Response(200, json={"id": "7", "search": s.model_dump(mode="json")})
        posts.append(r.read())
        if len(posts) == 1:
            if blip == "drop":
                raise httpx.ConnectError("wifi")
            return httpx.Response(502)
        return httpx.Response(200, json={"ok": True})

    assert helper(server, provider).step() is True
    assert len(posts) == 2 and posts[0] == posts[1] and len(provider.calls) == 1  # sent again, not searched again


@pytest.mark.parametrize("response, says", [
    (httpx.Response(302, headers={"location": "https://x.cloudflareaccess.com/login"}), "sign-in"),
    (httpx.Response(403), "sign-in"), (httpx.Response(502), "HTTP 502")])
def test_the_helper_explains_a_refusal(response, says):
    with pytest.raises(home.HomeError, match=says):
        helper(lambda r: response).step()


def test_the_helper_refuses_to_send_its_token_unencrypted():
    with pytest.raises(home.HomeError, match="https"):
        home.connect("http://flights.example", "id", "secret")
    home.connect("http://127.0.0.1:8000", None, None)


def test_a_steady_connection_is_not_a_short_wake_up_and_survives_a_long_search():
    now = [0.0]
    q = home.HomeQueue(clock=lambda: now[0])
    assert not q.steady()
    for now[0] in range(0, 60, 5):
        q.next()
    assert q.online() and not q.steady()
    now[0] = 400.0  # asleep in between
    q.next()
    assert q.online() and not q.steady()
    for now[0] in range(405, 500, 5):
        q.next()
    assert q.steady()
    asked = threading.Thread(target=lambda: q.ask(home.HomeSearch(kind="one_way", origin="BOS", dest="DEN", day=DAY, max_stops=1), 5))
    asked.start()
    while not (work := q.next()):
        pass
    now[0] = 590.0  # one search took over a minute
    assert q.steady()
    q.answer(work["id"], Named().search_one_way("BOS", "DEN", DAY, max_stops=1))
    asked.join()
    q.next()
    assert q.steady()


def test_the_helper_keeps_the_mac_awake_only_while_it_searches():
    kept, jobs = [], [{"id": "7", "search": {"kind": "one_way", "origin": "BOS", "dest": "DEN", "day": "2038-01-08", "max_stops": 1}}, None]

    def server(request):
        return httpx.Response(200, content=json.dumps(jobs.pop(0) if request.method == "GET" else {"ok": True}))
    http = httpx.Client(base_url="https://app.test", transport=httpx.MockTransport(server))
    h = home.Helper(http, Named(), sleep=lambda s: None, keep_awake=lambda: kept.append(1))
    assert h.step() and kept == [1]
    assert not h.step() and kept == [1]


def test_keeping_awake_ends_by_itself_and_is_only_for_macs():
    started, now = [], [0.0]
    awake = home.KeepAwake(start=started.append, clock=lambda: now[0], platform="darwin")
    awake()
    awake()
    assert started == [["/usr/bin/caffeinate", "-i", "-s", "-t", "300"]]  # it lets go even if the helper dies
    now[0] = 200.0
    awake()
    assert len(started) == 2  # renewed before the first one ends
    home.KeepAwake(start=started.append, platform="linux")()
    assert len(started) == 2


def test_failing_to_keep_the_mac_awake_never_stops_a_search():
    def broken(cmd):
        raise OSError("no such file")
    home.KeepAwake(start=broken, platform="darwin")()
