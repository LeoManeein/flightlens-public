"""SerpApi fills in searches Fli couldn't answer, within the run's paid-search limit. No live calls."""
import json
from datetime import UTC, date, datetime

import httpx
import pytest
from test_alerts import Capture
from test_search import FakeProvider, trip
from test_serpapi import SEARCH, client

from flightlens import services
from flightlens.carry_on import CarryOnRules
from flightlens.config import LegPrefs, MonitorConfig, TimeWindow, TripPrefs
from flightlens.models import Freshness, SearchStatus, SellerConfidence
from flightlens.providers.serpapi_provider import SerpApiProvider
from flightlens.search import PairStatus, run_trip_search

TODAY = date(2026, 12, 4)
ALL_DAYS = {date(2038, 1, d) for d in (8, 10, 15, 17, 18)}


def stamp():
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def row(code, origin, dest, dep, arr, price, **extra):
    return {"price": price, "total_duration": 300, **extra, "flights": [
        {"flight_number": code, "duration": 300, "airplane": "Boeing 737",
         "departure_airport": {"id": origin, "time": dep}, "arrival_airport": {"id": dest, "time": arr}}]}


def google(request: httpx.Request) -> httpx.Response:
    """A SerpApi stand-in: one flight each way that meets trip()'s rules."""
    p = request.url.params
    if p["type"] == "1" and "departure_token" in p:
        d, o, a, price, times = p["return_date"], p["arrival_id"], p["departure_id"], 280, ("09:00", "18:00")
    else:
        d, o, a = p["outbound_date"], p["departure_id"], p["arrival_id"]
        price, times = (140, ("07:00", "12:00")) if o == "BOS" else (150, ("09:00", "18:00"))
    r = row("DL 100", o, a, f"{d} {times[0]}", f"{d} {times[1]}", price, departure_token="tok")
    return httpx.Response(200, json={"search_metadata": {"created_at": stamp()}, "best_flights": [r]})


class DownProvider(FakeProvider):
    """Fli with every search refused."""

    def __init__(self):
        super().__init__(fail_dates=ALL_DAYS)

    def search_round_trip(self, origin, dest, out_day, ret_day, *, max_stops, **_):
        from flightlens.models import SearchOutcome
        return SearchOutcome.failure(self.name, "round_trip", {}, "HTTP 429")


def test_one_way_rows_become_search_prices_with_unknown_seller():
    out = SerpApiProvider(client(lambda r: httpx.Response(200, json=SEARCH)), 10).search_one_way(
        "BOS", "DEN", date(2038, 1, 8), max_stops=2)
    assert out.status == SearchStatus.OK and out.provider == "serpapi" and len(out.offers) == 6
    o = next(o for o in out.offers if o.price == 195)
    assert [s.code for s in o.itineraries[0].segments] == ["WS100", "WS210", "WS220"]
    assert o.itineraries[0].depart == datetime(2038, 1, 8, 8, 15) and o.itineraries[0].duration_min == 650
    assert o.seller == SellerConfidence.UNKNOWN  # a search row never proves who sells it
    created = datetime(2026, 12, 5, 6, 10, 15, tzinfo=UTC).astimezone().replace(tzinfo=None)
    assert o.observed_at == created and o.freshness == Freshness.CACHED  # an old answer is never passed off as live


def test_operating_airline_is_kept_so_excluded_airlines_still_apply():
    out = SerpApiProvider(client(lambda r: httpx.Response(200, json=SEARCH)), 10).search_one_way(
        "BOS", "DEN", date(2038, 1, 8), max_stops=2)
    by_code = {s.code: s.operating_carrier for o in out.offers for s in o.itineraries[0].segments}
    assert by_code["AS610"] == "OO"            # "SkyWest Airlines as Alaska SkyWest"
    assert by_code["AS620"] == "QX"            # "Horizon Air as Alaska Horizon"
    assert by_code["WS100"] is None


def test_empty_answer_is_retried_fresh_then_unknown_never_no_flights():
    seen = []

    def empty(request):
        seen.append(request.url.params.get("no_cache"))
        return httpx.Response(200, json={"error": "Google Flights hasn't returned any results for this query."})

    out = SerpApiProvider(client(empty), 10).search_one_way("BOS", "DEN", date(2038, 1, 8), max_stops=2)
    assert out.status == SearchStatus.SOURCE_ERROR and seen == [None, "true"]


def test_round_trip_follows_the_cheapest_outbound_that_fits_the_rules():
    asked = []

    def handler(request):
        p = request.url.params
        if "departure_token" in p:
            asked.append(p["departure_token"])
            return google(request)
        rows = [row("NK 3", "BOS", "DEN", "2038-01-08 07:00", "2038-01-08 12:00", 90, departure_token="excluded"),
                row("DL 1", "BOS", "DEN", "2038-01-08 13:00", "2038-01-08 18:00", 200, departure_token="late"),
                row("DL 2", "BOS", "DEN", "2038-01-08 07:00", "2038-01-08 12:00", 260, departure_token="fits")]
        return httpx.Response(200, json={"best_flights": rows})

    c = client(handler)
    out = SerpApiProvider(c, 10).search_round_trip("BOS", "DEN", date(2038, 1, 8), date(2038, 1, 10), max_stops=1,
                                                   out_leg=LegPrefs(depart_between=TimeWindow(start="05:00", end="09:00")),
                                                   prefs=TripPrefs(exclude_carriers=["NK"]))
    assert asked == ["fits"] and c.calls == 2
    assert out.offers[0].price == 280 and [i.origin for i in out.offers[0].itineraries] == ["BOS", "DEN"]


def test_backup_fills_only_failed_searches_after_the_retry():
    c, slept = client(google), []
    res = run_trip_search(trip(), FakeProvider(fail_dates={date(2038, 1, 10)}), CarryOnRules(), include_round_trip=False,
                          today=TODAY, retry_after=60, sleep=slept.append, backup=SerpApiProvider(c, 10))
    assert slept == [60] and c.calls == 1
    assert res.pairs[0].status == PairStatus.OK and "serpapi" in res.pairs[0].best.offer.provider
    assert [o.provider for o in res.outcomes].count("serpapi") == 1


def test_no_paid_search_when_fli_works_or_finds_no_flights():
    class Empty(FakeProvider):
        def search_one_way(self, *a, **kw):
            from flightlens.models import SearchOutcome
            return SearchOutcome.success(self.name, "one_way", {}, [])

    for prov in (FakeProvider(), Empty()):
        c = client(google)
        run_trip_search(trip(), prov, CarryOnRules(), today=TODAY, backup=SerpApiProvider(c, 10))
        assert c.calls == 0


def test_a_small_limit_completes_whole_trips_and_the_rest_stay_unknown():
    c = client(google)
    res = run_trip_search(trip(), DownProvider(), CarryOnRules(), today=TODAY, backup=SerpApiProvider(c, 2))
    assert c.calls == 2
    assert [p.status for p in res.pairs] == [PairStatus.PARTIAL, PairStatus.SOURCE_ERROR, PairStatus.SOURCE_ERROR]
    assert res.pairs[0].best.offer.price == 290  # both one-ways of the first trip, not two outbounds
    assert "HTTP 429" in res.pairs[1].errors[0] and "SerpApi backup" in res.pairs[1].errors[0]


def test_both_sources_failing_names_both_and_never_leaks_the_key():
    c = client(lambda r: httpx.Response(500, json={"error": "x" * 900}))
    res = run_trip_search(trip(), DownProvider(), CarryOnRules(), include_round_trip=False, today=TODAY,
                          backup=SerpApiProvider(c, 10))
    e = res.pairs[0].errors[0]
    assert res.pairs[0].status == PairStatus.SOURCE_ERROR and "HTTP 429" in e and "HTTP 500" in e
    assert "sk-test-secret" not in e and len(e) < 400


@pytest.fixture
def job(tmp_path, monkeypatch):
    paths = services.Paths(tmp_path)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "carry_on.yaml").write_text("carriers: {}\n")
    monkeypatch.setattr(services, "RETRY_AFTER_S", None)
    monkeypatch.setattr(services, "reconcile_provider_usage", lambda *a: None)
    monkeypatch.setenv("SERPAPI_API_KEY", "sk-test-secret")
    store = services.open_store(paths)

    def run(kind="track", trigger="manual", provider=None, monitor=None, budget=None):
        store.save_trip(trip().model_copy(update={"monitor": monitor or MonitorConfig()}))
        if budget:
            store.put_setting("budget", budget)
        c = client(google, on_call=store.serp_ledger("test"))
        monkeypatch.setattr(services, "serp_client", lambda s, p, max_calls, purpose: _capped(c, max_calls))
        job_id = services.run_job(paths, kind, "test", trigger, provider=provider or DownProvider(), notifier=Capture())
        return dict(store.db.execute("SELECT * FROM job_runs WHERE id = ?", (job_id,)).fetchone()), c
    return run


def _capped(c, max_calls):
    c.max_calls = max_calls
    return c


def test_the_free_search_button_never_spends(job):
    j, c = job(kind="search")
    assert c.calls == 0 and j["serp_calls"] == 0 and j["status"] == "partial"


def test_a_run_whose_searches_all_failed_says_there_was_nothing_to_confirm(job, monkeypatch):
    monkeypatch.setitem(globals(), "google", lambda request: httpx.Response(500))
    j, _ = job()
    assert "prices couldn't be checked" in j["detail"] and "nothing to confirm with the airline" in j["detail"]
    assert "0 seller-checked" not in j["detail"]


def test_backup_and_seller_checks_share_the_trips_paid_limit(job):
    j, c = job(monitor=MonitorConfig(max_calls_per_run=12))
    assert c.calls <= 12 and j["serp_calls"] == c.calls
    assert "SerpApi backup" in j["detail"]


def test_backup_stops_at_ten_even_when_the_trip_allows_more(job):
    _, c = job(monitor=MonitorConfig(max_calls_per_run=40, verify_top=1))
    assert services.BACKUP_MAX_SEARCHES == 10 and 10 <= c.calls <= 13  # 10 backup + at most one seller check


@pytest.mark.parametrize("kind, paid", [("track", True), ("search", False)])
def test_with_home_offline_the_deployed_server_uses_only_the_backup(job, monkeypatch, kind, paid):
    from fli.search.client import Client

    from flightlens import home
    monkeypatch.setenv("FLIGHTLENS_REQUIRE_ACCESS", "1")
    monkeypatch.setattr(home, "QUEUE", home.HomeQueue())
    monkeypatch.setattr(Client, "_session", lambda self: pytest.fail("Google was contacted"))
    j, c = job(kind=kind, provider=services.default_provider())
    assert (c.calls > 0) == paid and ("SerpApi backup" in j["detail"]) == paid
    if not paid:  # unknown, never "no flights"
        assert j["status"] == "partial" and "prices couldn't be checked" in j["detail"] and "home computer isn't connected" in j["problem"]


def test_scheduled_backup_never_touches_the_manual_reserve(job):
    _, c = job(trigger="schedule", monitor=MonitorConfig(enabled=True), budget={"monthly_cap": 40, "reserve": 40})
    assert c.calls == 0


def test_no_backup_when_the_trip_has_paid_checks_turned_off(job):
    _, c = job(monitor=MonitorConfig(verify_top=0))
    assert c.calls == 0


def test_backup_answer_is_reused_by_the_seller_check(tmp_path):
    """Same query as the seller check's first step, so the cached answer isn't paid for twice."""
    from datetime import timedelta

    from flightlens.verify.verifier import verify_offer
    store = services.open_store(services.Paths(tmp_path))
    c = client(google, cache=store.serp_cache(timedelta(hours=3)))
    out = SerpApiProvider(c, 10).search_one_way("BOS", "DEN", date(2038, 1, 8), max_stops=1)
    verify_offer(out.offers[0], c, False)
    assert c.calls == 1 and c.cache_hits == 1 and json.dumps(out.query)


def test_a_paid_search_asks_for_the_whole_list_unless_only_nonstops_count():
    """9 of 155 flights were listed without it (2026-12-26). The first page always has every nonstop; the whole list may not."""
    asked = []

    def handler(request):
        asked.append((request.url.params.get("show_hidden"), request.url.params.get("no_cache")))
        return google(request) if len(asked) != 1 else httpx.Response(200, json={})
    p = SerpApiProvider(client(handler), 10)
    assert p.search_one_way("BOS", "DEN", date(2038, 1, 8), max_stops=1).offers
    assert asked == [("true", None), (None, "true")]  # an empty answer is asked again as it always worked
    asked[1:] = []
    assert "max_stops" not in p.search_one_way("BOS", "DEN", date(2038, 1, 9), max_stops=1).query
    assert p.search_one_way("BOS", "DEN", date(2038, 1, 9), max_stops=0).query["max_stops"] == 0  # more stops need a new search
    p.search_round_trip("BOS", "DEN", date(2038, 1, 8), date(2038, 1, 10), max_stops=1)
    assert asked[1:] == [("true", None), (None, None), ("true", None), ("true", None)]
