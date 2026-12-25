"""SerpApi spend control: response cache, call ledger, monthly cap and per-run allowance."""
from datetime import datetime, timedelta

import httpx
import pytest
from conftest import itin, offer, seg
from test_serpapi import BOOKING, KEY, SEARCH, alaska_one_way

from flightlens.budget import BudgetSettings, budget_status, scheduled_runs_left
from flightlens.config import MonitorConfig, TripConfig
from flightlens.storage import Store
from flightlens.verify.serpapi import SerpApiClient, SerpApiError
from flightlens.verify.verifier import VerifyStatus, verify_offer

NOW = datetime(2026, 12, 5, 6, 0)


def counting_client(store, http_calls):
    def handler(request):
        http_calls.append(dict(request.url.params))
        return httpx.Response(200, json=BOOKING if "booking_token" in request.url.params else SEARCH)

    return SerpApiClient(KEY, http=httpx.Client(transport=httpx.MockTransport(handler)),
                         cache=store.serp_cache(ttl=timedelta(hours=3)), on_call=store.serp_ledger("test"))


def westjet_one_way():
    return itin(seg("WS100", "BOS", "ORD", "2038-01-08T08:15", "2038-01-08T12:05"),
                seg("WS200", "ORD", "DEN", "2038-01-08T14:15", "2038-01-08T15:00"))


def test_same_route_and_date_search_is_paid_once_across_offers(tmp_path):
    store, calls = Store(tmp_path / "t.db"), []
    c = counting_client(store, calls)
    for it in (alaska_one_way(), westjet_one_way()):
        assert verify_offer(offer(it, price=300), c, carry_on_required=False).status == VerifyStatus.VERIFIED
    searches = [p for p in calls if "booking_token" not in p]
    assert len(searches) == 1 and len(calls) == 3
    assert store.serp_usage(datetime.now().strftime("%Y-%m")) == 3


def test_cached_responses_survive_a_new_client_but_expire(tmp_path):
    store, calls = Store(tmp_path / "t.db"), []
    verify_offer(offer(alaska_one_way(), price=300), counting_client(store, calls), carry_on_required=True)
    verify_offer(offer(alaska_one_way(), price=300), counting_client(store, calls), carry_on_required=True)
    assert len(calls) == 2  # second run fully served from the SQLite cache
    cache = store.serp_cache(ttl=timedelta(hours=3))
    key = next(iter(store.db.execute("SELECT key FROM serp_cache")))[0]
    store.db.execute("UPDATE serp_cache SET fetched_at = ?", ((datetime.now() - timedelta(hours=4)).isoformat(),))
    assert cache.get(key) is None


def test_empty_responses_are_never_cached(tmp_path):
    store = Store(tmp_path / "t.db")
    store.serp_cache(ttl=timedelta(hours=3)).put("k", {})
    assert store.db.execute("SELECT COUNT(*) FROM serp_cache").fetchone()[0] == 0


def trip(times=("07:00",), enabled=True):
    return TripConfig(name="t", origin="BOS", destination="DEN", dates={"pairs": [["2038-01-08", "2038-01-10"]]},
                      monitor=MonitorConfig(enabled=enabled, times=list(times), verify_top=3, max_calls_per_run=12))


def test_scheduled_runs_left_counts_remaining_slots_this_month():
    assert scheduled_runs_left([trip()], NOW) == 27                     # Dec 5..31 at 07:00
    assert scheduled_runs_left([trip()], NOW.replace(hour=8)) == 26     # today's slot has passed
    assert scheduled_runs_left([trip(("07:00", "19:00")), trip(enabled=False)], NOW) == 54


def test_allowance_spreads_remaining_quota_and_keeps_a_manual_reserve(tmp_path):
    store = Store(tmp_path / "t.db")
    for _ in range(30):
        store.record_serp_call("test", {"q": 1}, NOW)
    s = budget_status(store, [trip()], BudgetSettings(monthly_cap=250, reserve=40), NOW)
    assert (s.used, s.remaining, s.runs_left) == (30, 220, 27)
    assert s.per_run_allowance == (220 - 40) // 27  # 6
    assert s.manual_available == 220


def test_allowance_is_zero_when_only_reserve_is_left(tmp_path):
    store = Store(tmp_path / "t.db")
    for _ in range(215):
        store.record_serp_call("test", {}, NOW)
    s = budget_status(store, [trip()], BudgetSettings(monthly_cap=250, reserve=40), NOW)
    assert s.per_run_allowance == 0 and s.manual_available == 35


def serpapi_says(store, used, limit=250, month="2026-12", **more):
    return {"month": month, "used": used, "left": limit - used, "limit": limit, "ledger_id": store.serp_checkpoint(),
            "checked_at": "2026-12-05T05:00:00"} | more


def test_serpapis_count_decides_and_our_later_calls_are_added(tmp_path):
    store = Store(tmp_path / "t.db")
    for _ in range(134):
        store.record_serp_call("test", {}, NOW)
    said = serpapi_says(store, 137)  # 3 were made outside FlightLens
    s = budget_status(store, [], BudgetSettings(), NOW, said)
    assert (s.used, s.cap, s.remaining, s.ledger_used) == (137, 250, 113, 134)
    store.record_serp_call("test", {}, NOW)
    s = budget_status(store, [], BudgetSettings(), NOW, said)
    assert (s.used, s.remaining) == (138, 112)
    assert budget_status(store, [], BudgetSettings(), NOW, serpapi_says(store, 120)).used == 120  # also when it is lower


def test_the_plan_sets_the_limit_unless_a_lower_one_was_chosen(tmp_path):
    store = Store(tmp_path / "t.db")
    said = serpapi_says(store, 0, limit=1000)
    assert budget_status(store, [], BudgetSettings(), NOW, said).cap == 1000
    assert budget_status(store, [], BudgetSettings(own_limit=300), NOW, said).cap == 300
    assert budget_status(store, [], BudgetSettings(own_limit=5000), NOW, said).cap == 1000
    older = BudgetSettings.model_validate({"monthly_cap": 250, "reserve": 40})  # the old default
    assert budget_status(store, [], older, NOW, said).cap == 1000
    assert budget_status(store, [], BudgetSettings(), NOW).cap == 250


def test_never_more_than_serpapi_says_is_left(tmp_path):
    store = Store(tmp_path / "t.db")
    assert budget_status(store, [], BudgetSettings(), NOW, serpapi_says(store, 10, left=3)).remaining == 3


def test_last_months_count_is_not_used_but_the_limit_is(tmp_path):
    store = Store(tmp_path / "t.db")
    store.record_serp_call("test", {}, NOW)
    s = budget_status(store, [], BudgetSettings(), NOW, serpapi_says(store, 900, limit=1000, month="2026-11"))
    assert (s.used, s.cap, s.provider_used, s.checked_at) == (1, 1000, None, None)


def test_the_count_is_asked_for_again_when_old_and_kept_when_serpapi_is_down(tmp_path, monkeypatch):
    from flightlens import services
    monkeypatch.setenv("SERPAPI_API_KEY", KEY)
    paths, asked, up = services.Paths(tmp_path), [], [True]
    store = services.open_store(paths)

    def handler(request):
        asked.append(request.url.path)
        return httpx.Response(200, json={"this_month_usage": 137, "plan_searches_left": 113, "searches_per_month": 250}) if up[0] \
            else httpx.Response(500)

    monkeypatch.setattr("flightlens.verify.serpapi.new_http", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    services.refresh_usage(store, paths)
    services.refresh_usage(store, paths)
    assert asked == ["/account.json"] and services.current_budget(store, paths).used == 137
    up[0] = False
    store.put_setting("provider_usage", store.get_setting("provider_usage") | {
        "checked_at": (datetime.now() - timedelta(hours=1)).isoformat(timespec="seconds")})
    services.refresh_usage(store, paths)
    services.refresh_usage(store, paths)
    assert len(asked) == 2 and services.current_budget(store, paths).used == 137


def test_a_count_saved_before_the_update_is_not_added_to_our_own(tmp_path):
    """Those counts don't say which of our calls they include, so the higher of the two stands until SerpApi is asked again."""
    store = Store(tmp_path / "t.db")
    for _ in range(130):
        store.record_serp_call("test", {}, NOW)
    for used, expected in ((130, 130), (137, 137), (120, 130)):
        older = {"month": "2026-12", "used": used, "left": 250 - used, "checked_at": "2026-12-05T05:00:00"}
        s = budget_status(store, [], BudgetSettings(), NOW, older)
        assert (s.used, s.remaining) == (expected, 250 - expected)


def test_a_search_running_while_serpapi_is_asked_is_still_counted(tmp_path, monkeypatch):
    from flightlens import services
    monkeypatch.setenv("SERPAPI_API_KEY", KEY)
    paths = services.Paths(tmp_path)
    store, searching = services.open_store(paths), []

    def account(request):
        if not searching:  # a search starts after SerpApi has counted
            searching.append(store.serp_ledger("test")({}))
        return httpx.Response(200, json={"this_month_usage": 10, "plan_searches_left": 240, "searches_per_month": 250})

    monkeypatch.setattr("flightlens.verify.serpapi.new_http", lambda: httpx.Client(transport=httpx.MockTransport(account)))
    services.reconcile_provider_usage(store, paths)
    assert services.current_budget(store, paths).used == 11
    services.reconcile_provider_usage(store, paths)  # asked again while the search still runs
    assert services.current_budget(store, paths).used == 11
    searching[0]()  # it finished, so SerpApi's next count includes it
    services.reconcile_provider_usage(store, paths)
    assert services.current_budget(store, paths).used == 10


def test_a_failed_request_does_not_stay_running(tmp_path):
    store = Store(tmp_path / "t.db")

    def down(request):
        raise httpx.ConnectError("down")
    c = SerpApiClient(KEY, http=httpx.Client(transport=httpx.MockTransport(down)), on_call=store.serp_ledger("test"))
    with pytest.raises(SerpApiError):
        c.flights(departure_id="BOS")
    assert store.serp_checkpoint() == 1
