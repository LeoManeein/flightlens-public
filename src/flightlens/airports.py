"""City and location of airports with scheduled flights, bundled from OurAirports (public domain, ourairports.com/data).
City names are shortened to read well in a heading, and a suburb is replaced by the city it serves.
An airport that isn't listed has no city or location: the dashboard shows its code and leaves it off the globe."""
from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _airports() -> dict[str, dict]:
    with (Path(__file__).parent / "airports.csv").open(encoding="utf-8", newline="") as f:
        return {r["code"]: {"city": r["city"], "lat": float(r["lat"]), "lon": float(r["lon"])} for r in csv.DictReader(f)}


def place(code: str) -> dict:
    code = code.upper()
    return {"code": code, **_airports().get(code, {"city": None, "lat": None, "lon": None})}
