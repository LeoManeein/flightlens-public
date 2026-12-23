"""Decide whether a scheduled run should spend SerpApi on an option, or reuse its last check."""
from __future__ import annotations

from datetime import datetime, timedelta

from pydantic import BaseModel

from flightlens.config import MonitorConfig


class LastCheck(BaseModel):
    checked_at: datetime
    search_price: float           # the free search's price when it was last seller-checked
    status: str
    verified_price: float | None = None


def needs_check(search_price: float, last: LastCheck | None, now: datetime, cfg: MonitorConfig) -> tuple[bool, str]:
    if last is None:
        return True, "never checked"
    if last.status == "source_error":
        return True, "last check failed"
    if now - last.checked_at > timedelta(days=cfg.recheck_after_days):
        return True, f"last check over {cfg.recheck_after_days:g} days old"
    moved = search_price - last.search_price
    if abs(moved) >= cfg.recheck_price_move:
        return True, f"search price moved {'+' if moved > 0 else '-'}${abs(moved):,.0f}"
    return False, f"unchanged since {last.checked_at:%b %d %H:%M}"
