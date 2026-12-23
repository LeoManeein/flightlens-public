"""SerpApi spend control: response cache, call ledger, monthly cap and per-run allowance."""
from datetime import datetime, timedelta

import httpx
from conftest import itin, offer, seg
from test_serpapi import BOOKING, KEY, SEARCH, alaska_one_way

from flightlens.budget import BudgetSettings, budget_status, scheduled_runs_left
from flightlens.config import MonitorConfig, TripConfig
from flightlens.storage import Store
from flightlens.verify.serpapi import SerpApiClient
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


def test_provider_count_wins_when_higher_than_ledger(tmp_path):
    store = Store(tmp_path / "t.db")
    store.record_serp_call("test", {}, NOW)
    s = budget_status(store, [trip()], BudgetSettings(monthly_cap=250, reserve=40), NOW, provider_used=23)
    assert (s.used, s.ledger_used, s.provider_used, s.remaining) == (23, 1, 23, 227)
