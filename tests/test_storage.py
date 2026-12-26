from datetime import date

from test_search import FakeProvider, trip

from flightlens.carry_on import CarryOnRules
from flightlens.search import run_trip_search
from flightlens.storage import Store


def test_saved_runs_produce_price_history_and_errors_are_kept(tmp_path):
    store = Store(tmp_path / "t.db")
    ok = run_trip_search(trip(), FakeProvider(), CarryOnRules(), today=date(2026, 12, 4))
    bad = run_trip_search(trip(), FakeProvider(fail_dates={date(2038, 1, 10)}), CarryOnRules(),
                          include_round_trip=False, today=date(2026, 12, 4))
    store.save_run(ok)
    store.save_run(bad)
    hist = store.best_price_history("test")
    jan8 = [h for h in hist if h["depart"] == "2038-01-08"]
    assert [h["best_price"] for h in jan8] == [290.0, None]
    assert jan8[1]["status"] == "source_error"


def test_manual_quote_is_stored_as_user_reported(tmp_path):
    store = Store(tmp_path / "t.db")
    store.add_quote("test", date(2038, 1, 8), date(2038, 1, 10), 333.0, "Example Travel", "DL nonstop")
    q = store.quotes("test")[0]
    assert q["freshness"] == "user_reported" and q["price"] == 333.0


def test_latest_run_offers_round_trip_through_storage(tmp_path):
    store = Store(tmp_path / "t.db")
    assert store.latest_run("test") is None
    store.save_run(run_trip_search(trip(), FakeProvider(), CarryOnRules(), today=date(2026, 12, 4)))
    run_id, _, offers = store.latest_run("test")
    assert run_id == 1 and offers and offers == sorted(offers, key=lambda o: o.price)
    assert len({(o.key, o.ticketing) for o in offers}) == len(offers)


def test_paid_answers_too_old_to_use_are_removed(tmp_path):
    from datetime import timedelta
    s = Store(tmp_path / "x.db")
    c = s.serp_cache(timedelta(hours=3))
    c.put("old", {"best_flights": [1]})
    s.db.execute("UPDATE serp_cache SET fetched_at = '2026-01-01T00:00:00'")
    c.put("new", {"best_flights": [2]})
    assert [r[0] for r in s.db.execute("SELECT key FROM serp_cache")] == ["new"] and c.get("new") == {"best_flights": [2]}
