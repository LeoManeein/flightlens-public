"""Seller checks are spent only when something changed since the last check."""
from datetime import datetime, timedelta

from flightlens.config import MonitorConfig
from flightlens.recheck import LastCheck, needs_check

NOW = datetime(2026, 12, 6, 7, 0)
CFG = MonitorConfig(recheck_after_days=3, recheck_price_move=10)


def last(hours_ago=20, search_price=656.0, status="verified"):
    return LastCheck(checked_at=NOW - timedelta(hours=hours_ago), search_price=search_price, status=status)


def test_never_checked_is_checked():
    assert needs_check(656, None, NOW, CFG) == (True, "never checked")


def test_unchanged_recent_check_is_skipped():
    ok, why = needs_check(660, last(), NOW, CFG)
    assert not ok and "unchanged" in why


def test_price_move_of_ten_dollars_or_more_triggers_a_check():
    assert needs_check(646, last(), NOW, CFG)[0]           # dropped $10
    assert needs_check(667, last(), NOW, CFG)[0]           # rose $11
    assert not needs_check(665, last(), NOW, CFG)[0]       # moved $9


def test_stale_or_failed_checks_are_redone():
    assert needs_check(656, last(hours_ago=73), NOW, CFG) == (True, "last check over 3 days old")
    assert needs_check(656, last(status="source_error"), NOW, CFG)[0]
