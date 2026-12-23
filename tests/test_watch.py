"""Watched itineraries (exact flights to track) and the 'price to beat'."""
import sqlite3
from datetime import date, datetime

from conftest import itin, offer, seg

from flightlens.carry_on import CarryOnRules
from flightlens.config import LegPrefs, TripPrefs, WatchedOption
from flightlens.filters import evaluate_offer
from flightlens.models import Ticketing
from flightlens.storage import Store
from flightlens.verify.verifier import select_candidates
from flightlens.watch import matches_watch, price_to_beat

WATCH = WatchedOption(label="tracked flights", out_date=date(2038, 1, 15), out_flights=["WS100", "WS200"],
                      ret_date=date(2038, 1, 18), ret_flights=["AC300", "AC400"])


def winner_offer(price=521.0, ret_day="2038-01-18"):
    out = itin(seg("WS100", "BOS", "ORD", "2038-01-15T08:15", "2038-01-15T12:05"),
               seg("WS200", "ORD", "DEN", "2038-01-15T14:15", "2038-01-15T15:00"))
    back = itin(seg("AC300", "DEN", "DTW", f"{ret_day}T10:15", f"{ret_day}T17:45"),
                seg("AC400", "DTW", "BOS", f"{ret_day}T19:15", f"{ret_day}T21:17"))
    return offer(out, back, price=price, ticketing=Ticketing.SEPARATE_TICKETS)


def test_watch_matches_exact_flights_and_dates_only():
    assert matches_watch(winner_offer(), WATCH)
    assert not matches_watch(winner_offer(ret_day="2038-01-17"), WATCH)
    other = offer(itin(seg("DL1", "BOS", "DEN", "2038-01-15T07:00", "2038-01-15T12:00")),
                  itin(seg("DL2", "DEN", "BOS", "2038-01-18T09:00", "2038-01-18T18:00")), price=500)
    assert not matches_watch(other, WATCH)


def test_watched_options_are_checked_first_even_when_not_cheapest():
    prefs = TripPrefs(carry_on_required=False)
    cheap = [evaluate_offer(offer(itin(seg(f"DL{i}", "BOS", "DEN", "2038-01-15T07:00", "2038-01-15T12:00")),
                                  itin(seg(f"DL{i + 50}", "DEN", "BOS", "2038-01-18T09:00", "2038-01-18T18:00")), price=300 + i),
                            [LegPrefs(), LegPrefs()], prefs, CarryOnRules()) for i in range(5)]
    watched = evaluate_offer(winner_offer(), [LegPrefs(), LegPrefs()], prefs, CarryOnRules())
    chosen = select_candidates(cheap + [watched], limit=2, max_calls=7, priority=[watched])
    assert chosen[0] is watched and len(chosen) == 2   # 4 calls for the watch + 3 for one single-ticket option


def test_price_to_beat_is_the_lowest_recent_quote_or_airline_direct_price():
    now = datetime(2026, 12, 5, 12)
    quotes = [{"price": 500.0, "seller": "Example Travel", "created_at": "2026-12-04T20:41:00", "depart": "2038-01-15",
               "ret": "2038-01-18", "flights": "WS100 WS200 / AC300 AC400", "note": None}]
    checks = [{"verified_price": 521.0, "sellers": "WestJet + Air Canada", "checked_at": "2026-12-05T10:43:00",
               "depart": "2038-01-15", "ret": "2038-01-18", "flights": "WS100 WS200 / AC300 AC400"}]
    best = price_to_beat(quotes, checks, now)
    assert (best["price"], best["seller"], best["source"]) == (500.0, "Example Travel", "user_reported")
    cheaper_check = [{**checks[0], "verified_price": 475.0}]
    assert price_to_beat(quotes, cheaper_check, now)["source"] == "airline_direct"
    assert price_to_beat([], [], now) is None


def test_quotes_store_flights_and_old_databases_are_migrated(tmp_path):
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE quotes (id INTEGER PRIMARY KEY, trip TEXT, depart TEXT, ret TEXT, price REAL, seller TEXT, "
                "note TEXT, freshness TEXT, created_at TEXT)")
    con.commit()
    con.close()
    store = Store(db)
    store.add_quote("t", date(2038, 1, 15), date(2038, 1, 18), 500, "Example Travel", flights="WS100 WS200 / AC300 AC400")
    q = store.quotes("t")[0]
    assert q["flights"] == "WS100 WS200 / AC300 AC400"
    store.delete_quote(q["id"])
    assert store.quotes("t") == []
