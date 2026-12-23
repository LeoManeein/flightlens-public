from datetime import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from flightlens.config import TripConfig
from flightlens.storage import Store

YAML = Path(__file__).parent / "fixtures" / "trips.yaml"


def test_trips_seed_from_yaml_once_then_live_in_sqlite(tmp_path):
    store = Store(tmp_path / "t.db")
    trips = store.trips(seed=YAML)
    assert "weekend-trip" in trips
    v = trips["weekend-trip"]
    assert v.outbound.depart_between.start == time(5) and v.return_.arrive_between.end == time(23, 59)
    v2 = v.model_copy(update={"target_price": 300})
    store.save_trip(v2)
    assert store.trips(seed=YAML)["weekend-trip"].target_price == 300  # not re-seeded
    store.delete_trip("weekend-trip")
    assert "weekend-trip" not in store.trips(seed=YAML)


def test_invalid_trip_is_rejected():
    with pytest.raises(ValidationError):
        TripConfig.model_validate({"name": "x", "origin": "BOS", "destination": "DEN",
                                   "dates": {"patterns": [{"depart": "funday", "return": "sun"}]}})


def test_rename_moves_the_trip_and_its_history(tmp_path):
    from datetime import date as d

    store = Store(tmp_path / "t.db")
    store.trips(seed=YAML)
    store.add_quote("weekend-trip", d(2038, 1, 8), d(2038, 1, 11), 333, "Example Travel")
    job = store.start_job("search", "weekend-trip", "manual")
    store.rename_trip("weekend-trip", "weekend-mlk")
    trips = store.trips(seed=YAML)
    assert "weekend-mlk" in trips and "weekend-trip" not in trips and trips["weekend-mlk"].name == "weekend-mlk"
    assert store.quotes("weekend-mlk") and store.job_run(job)["trip"] == "weekend-mlk"
    with pytest.raises(ValueError):
        store.rename_trip("weekend-mlk", "fixed-dates")
