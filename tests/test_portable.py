"""No personal data in code: defaults live in settings, trips move via export/import."""
from pathlib import Path

from flightlens.config import TripConfig, load_trips
from flightlens.settings import Defaults, export_bundle, import_bundle
from flightlens.storage import Store

ROOT = Path(__file__).parents[1]
EXAMPLE = ROOT / "config" / "trips.example.yaml"


def test_example_config_is_valid_and_generic():
    trips = load_trips(EXAMPLE)
    assert trips and all(isinstance(t, TripConfig) for t in trips.values())
    assert {(t.origin, t.destination) for t in trips.values()} == {("JFK", "MIA"), ("ORD", "LHR")}


def test_personal_trip_file_is_not_tracked():
    assert "config/trips.yaml" in (ROOT / ".gitignore").read_text()


def test_defaults_start_empty_and_build_a_new_trip(tmp_path):
    store = Store(tmp_path / "t.db")
    d = Defaults.load(store)
    assert d.home_airport is None and d.quote_seller is None
    d = d.model_copy(update={"home_airport": "SLC", "quote_seller": "My portal"})
    d.save(store)
    t = Defaults.load(store).new_trip()
    assert t["origin"] == "SLC" and t["prefs"]["min_hours_at_destination"] is None  # a minimum nobody chose can hide every weekend flight


def test_export_then_import_restores_trips_and_settings(tmp_path):
    a = Store(tmp_path / "a.db")
    a.trips(seed=EXAMPLE)
    a.put_setting("calendar", {"country": "US", "extra_days_off": ["2038-03-01"]})
    Defaults(home_airport="SLC").save(a)
    bundle = export_bundle(a)
    assert set(bundle) == {"version", "trips", "settings"}
    b = Store(tmp_path / "b.db")
    summary = import_bundle(b, bundle)
    assert summary == {"trips": len(bundle["trips"]), "settings": len(bundle["settings"])}
    assert set(b.trips()) == set(a.trips())
    assert b.get_setting("calendar")["extra_days_off"] == ["2038-03-01"]
    assert Defaults.load(b).home_airport == "SLC"


def test_no_seed_means_no_trips(tmp_path):
    assert Store(tmp_path / "t.db").trips(seed=tmp_path / "missing.yaml") == {}
