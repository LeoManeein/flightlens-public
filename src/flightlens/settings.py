"""User settings that used to be hard-coded: defaults for new trips, plus export/import of every
trip and setting (backups, and moving from the laptop to a server)."""
from __future__ import annotations

from pydantic import BaseModel, Field

from flightlens.config import MonitorConfig, TripConfig, TripPrefs, split_airports
from flightlens.email_alerts import SETTING as EMAIL_ALERTS
from flightlens.keys import SETTING as SERPAPI_KEY
from flightlens.storage import Store

BUNDLE_VERSION = 1
NOT_EXPORTED = {"provider_usage", SERPAPI_KEY, EMAIL_ALERTS}  # machine state, secrets and what each person agreed to


class Defaults(BaseModel):
    """Pre-filled values for a new trip and for recorded quotes. Nothing personal is in code."""

    home_airport: str | None = None   # or several: "JFK,LGA,EWR"
    quote_seller: str | None = None   # e.g. your card's travel portal
    prefs: TripPrefs = Field(default_factory=TripPrefs)
    monitor: MonitorConfig = Field(default_factory=MonitorConfig)

    @classmethod
    def load(cls, store: Store, friend: bool = False) -> Defaults:
        """Friends' trips start out searched overnight, so theirs don't all run at the same time."""
        saved = store.get_setting("defaults", {})
        if friend:
            saved = {**saved, "monitor": {"times": ["overnight"], **saved.get("monitor", {})}}
        return cls.model_validate(saved)

    def save(self, store: Store) -> None:
        store.put_setting("defaults", self.model_dump(mode="json"))

    def new_trip(self) -> dict:
        """Template for the 'New trip' form (name/destination/dates left for the user)."""
        return {"name": "", "origin": ",".join(split_airports(self.home_airport or "")), "destination": "", "target_price": None,
                "reference_observations": [], "watch": [],
                "dates": {"start": None, "end": None, "patterns": [{"depart": "fri", "return": "sun"}], "pairs": [],
                          "exclude_dates": [], "extend_through_holidays": True},
                "outbound": {"depart_between": None, "arrive_between": None, "arrive_same_day": False},
                "return": {"depart_between": None, "arrive_between": None, "arrive_same_day": False},
                "prefs": self.prefs.model_dump(mode="json"), "monitor": self.monitor.model_dump(mode="json")}


def export_bundle(store: Store) -> dict:
    settings = {r[0]: store.get_setting(r[0]) for r in store.db.execute("SELECT key FROM settings ORDER BY key")
                if r[0] not in NOT_EXPORTED}
    return {"version": BUNDLE_VERSION, "trips": [t.to_json() for t in store.trips().values()], "settings": settings}


def import_bundle(store: Store, bundle: dict) -> dict:
    """Upsert trips and settings from an export (or a trips YAML loaded as {'trips': {...}})."""
    raw = bundle.get("trips") or []
    trips = [TripConfig.model_validate(t) for t in raw] if isinstance(raw, list) else \
        [TripConfig.model_validate({"name": name, **body}) for name, body in raw.items()]
    for t in trips:
        store.save_trip(t)
    settings = {k: v for k, v in (bundle.get("settings") or {}).items() if k not in NOT_EXPORTED}
    for k, v in settings.items():
        store.put_setting(k, v)
    return {"trips": len(trips), "settings": len(settings)}
