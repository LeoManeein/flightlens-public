from __future__ import annotations

from datetime import date
from typing import Protocol

from flightlens.config import LegPrefs, TripPrefs
from flightlens.models import SearchOutcome


class CashProvider(Protocol):
    """A cash-fare source. Implementations must return SOURCE_ERROR outcomes, never raise."""

    name: str

    def search_one_way(self, origin: str, dest: str, day: date, *, max_stops: int) -> SearchOutcome: ...

    def search_round_trip(self, origin: str, dest: str, out_day: date, ret_day: date, *, max_stops: int,
                          out_leg: LegPrefs | None = None, ret_leg: LegPrefs | None = None,
                          top_n: int = 5, prefs: TripPrefs | None = None) -> SearchOutcome:
        """Return flights are listed for a few departures only. `prefs`: the trip's rules, to choose ones that fit."""
