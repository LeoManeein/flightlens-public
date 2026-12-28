"""Loosening a rule that was part of the search needs a new search, and the page says so."""
import json

import pytest
from test_api import env  # noqa: F401
from test_search import FakeProvider
from test_summary import TRIP, app  # noqa: F401
from test_tour import FIXED, Fares, body
from test_tour import app as tour_app  # noqa: F401

from flightlens import services


class Told(FakeProvider):
    """Says how many stops it was asked for, as the free search does."""

    def search_one_way(self, *a, max_stops):
        out = super().search_one_way(*a, max_stops=max_stops)
        return out.model_copy(update={"query": out.query | {"max_stops": max_stops}})


@pytest.mark.parametrize("before, after, needed", [
    ({"max_stops": 0}, {"max_stops": 1}, True), ({"max_stops": 1}, {"max_stops": 0}, False),
    ({"max_duration_hours": 6}, {"max_duration_hours": 8}, True), ({"max_duration_hours": 6}, {"max_duration_hours": None}, True),
    ({"max_duration_hours": None}, {"max_duration_hours": 6}, False), ({"exclude_carriers": ["NK"]}, {"exclude_carriers": []}, True),
    ({"only_carriers": ["DL"]}, {"only_carriers": []}, True), ({"only_carriers": ["DL"]}, {"only_carriers": ["DL", "UA"]}, True),
    ({"only_carriers": []}, {"only_carriers": ["DL"]}, False), ({"only_carriers": ["DL", "UA"]}, {"only_carriers": ["UA"]}, False),
    ({"min_hours_at_destination": 24}, {"min_hours_at_destination": None}, False)])
def test_looser_rules_ask_for_a_new_search(app, monkeypatch, before, after, needed):  # noqa: F811
    paths, c = app
    monkeypatch.setattr(services, "default_provider", Told)
    t = c.get(f"/api/trips/{TRIP}").json()

    def save(prefs):
        assert c.put(f"/api/trips/{TRIP}", json=t | {"prefs": t["prefs"] | prefs}).status_code == 200

    def says():
        return c.get(f"/api/trips/{TRIP}/results").json()["needs_search"]
    save(before)
    c.post(f"/api/trips/{TRIP}/jobs", json={"kind": "search"})
    assert not says()
    save(after)
    assert says() == needed
    c.post(f"/api/trips/{TRIP}/jobs", json={"kind": "search"})
    assert not says()


def test_a_failed_search_does_not_show_its_rules_in_the_error(app, monkeypatch):  # noqa: F811
    paths, c = app

    class Down(Told):
        def search_round_trip(self, *a, **kw):
            return self.search_one_way("BOS", "DEN", a[2], max_stops=1).model_copy(
                update={"kind": "round_trip", "status": "source_error", "error": "HTTP 429", "offers": []})
    monkeypatch.setattr(services, "default_provider", Down)
    monkeypatch.setattr(services, "RETRY_AFTER_S", 0)
    c.post(f"/api/trips/{TRIP}/jobs", json={"kind": "search"})
    errors = json.dumps([p["errors"] for p in c.get(f"/api/trips/{TRIP}/results").json()["pairs"]])
    assert "HTTP 429" in errors and "rules" not in errors


def test_more_stops_on_a_several_stop_trip_ask_for_a_new_search(tour_app):  # noqa: F811
    c, search = tour_app

    class Stops(Fares):
        def search_one_way(self, *a, max_stops):
            out = super().search_one_way(*a, max_stops=max_stops)
            return out.model_copy(update={"query": {"max_stops": max_stops}})

    def trip(stops):
        return body(*FIXED) | {"prefs": {"carry_on_required": False, "max_stops": stops}}
    search(Stops(), trip(0))
    missing = lambda: c.get("/api/trips/west-loop/tour").json()["searches"]["missing"]  # noqa: E731
    assert missing() == 0
    c.put("/api/trips/west-loop", json=trip(1))
    assert missing() == 4
