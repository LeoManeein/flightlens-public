"""The carry-on rules FlightLens ships with."""
from datetime import date
from pathlib import Path

import pytest
import yaml
from conftest import itin, offer, seg

from flightlens.airports import _airports
from flightlens.carry_on import CarryOnRules
from flightlens.config import LegPrefs, TripPrefs
from flightlens.filters import evaluate_offer
from flightlens.models import CarryOn, Ticketing

SHIPPED = Path(__file__).parents[1] / "config" / "carry_on.yaml"


def test_airlines_whose_rule_was_wrong_or_missing():
    rules = CarryOnRules.load(SHIPPED)
    assert rules.for_carrier("B6") == CarryOn.INCLUDED  # every JetBlue fare has one
    assert rules.for_carrier("Y4") == CarryOn.EXCLUDED  # Volaris's cheapest fare doesn't
    assert "NK" not in rules.carriers  # Spirit stopped flying in May 2026


def test_every_rule_says_when_and_where_it_was_checked():
    for code, rule in yaml.safe_load(SHIPPED.read_text())["carriers"].items():
        assert isinstance(rule["verified"], date) and rule["source"].startswith("https://") and rule["note"], code


def fly(*flights: str, day: int = 8):
    """One direction, from flights such as "UA1 BOS-LHR"."""
    return itin(*(seg(f.split()[0], *f.split()[1].split("-"), f"2038-01-{day:02}T{6 + 5 * i:02}:00", f"2038-01-{day:02}T{10 + 5 * i:02}:00")
                  for i, f in enumerate(flights)))


@pytest.mark.parametrize("flights, expected", [
    (["UA1 BOS-DEN"], "excluded"), (["UA1 DEN-MEX"], "excluded"), (["UA1 DEN-PTY"], "excluded"), (["UA1 BOS-AUA"], "excluded"),
    (["UA1 DEN-HNL"], "excluded"), (["UA1 HNL-GUM"], "excluded"),  # across the Pacific, but not to another country
    (["UA1 BOS-LHR"], "included"), (["UA1 LHR-BOS"], "included"), (["UA1 DEN-NRT"], "included"), (["UA1 DEN-SYD"], "included"),
    (["UA1 BOS-GRU"], "included"), (["UA1 BOS-CTG"], "included"), (["UA1 BOS-ACC"], "included"),
    (["UA1 DEN-ORD", "UA2 ORD-LHR"], "included"),  # the first flight is part of the trip to London
    (["WS1 YYC-CDG"], "included"), (["WS1 YYC-NRT"], "included"), (["WS1 YYC-MEX"], "excluded"),
    (["WS1 YYC-GRU"], "excluded"), (["WS1 YYC-SYD"], "excluded"),  # WestJet names only Europe and Asia
    (["AC1 BOS-YYZ", "AC2 YYZ-FCO"], "included"), (["AC1 YYZ-GRU"], "included"), (["AC1 YYZ-HNL"], "excluded"),
    (["AC1 YYZ-SJU"], "excluded"), (["AC1 BOS-YYZ"], "excluded"),
    (["F91 BOS-CTG"], "excluded"), (["Y41 DEN-BOG"], "excluded"),  # these have no exception
    (["DL1 BOS-DEN"], "included"), (["UA1 BOS-LHR", "LH2 LHR-FRA"], "unknown"),  # Lufthansa has no rule
    (["UA1 BOS-ZZZ"], "unknown"),  # an airport FlightLens doesn't know may be far away
    (["F91 BOS-ZZZ"], "excluded"),
])
def test_the_rule_depends_on_the_route(flights, expected):
    assert CarryOnRules.load(SHIPPED).for_offer(offer(fly(*flights), price=100)) == expected


def test_each_direction_is_judged_on_its_own():
    rules, legs = CarryOnRules.load(SHIPPED), [LegPrefs(), LegPrefs()]
    there = offer(fly("UA1 BOS-LHR"), fly("UA2 LHR-BOS", day=10), price=500)
    assert evaluate_offer(there, legs, TripPrefs(max_stops=1), rules).passes
    mixed = evaluate_offer(offer(fly("UA1 BOS-LHR"), fly("UA2 DEN-BOS", day=10), price=500, ticketing=Ticketing.SEPARATE_TICKETS), legs,
                           TripPrefs(max_stops=1, other_city_home=True), rules)
    assert mixed.carry_on_blocked and mixed.reasons == [
        "lowest fare on UA excludes a full carry-on (basic economy) — higher fare needed"]


def test_only_the_airline_without_a_carry_on_is_named():
    e = evaluate_offer(offer(fly("WS1 YYC-CDG"), fly("AC2 YYZ-BOS", day=10), price=500, ticketing=Ticketing.SEPARATE_TICKETS),
                       [LegPrefs(), LegPrefs()], TripPrefs(max_stops=1, other_city_home=True, same_home_airport=False),
                       CarryOnRules.load(SHIPPED))
    assert e.reasons == ["lowest fare on AC excludes a full carry-on (basic economy) — higher fare needed"]


def test_a_misspelled_region_is_refused(tmp_path):
    (tmp_path / "r.yaml").write_text("carriers: {UA: {lowest_fare: excluded, included_to: [EUR]}}")
    with pytest.raises(ValueError):
        CarryOnRules.load(tmp_path / "r.yaml")


def test_every_airport_has_a_region():
    assert {a["region"] for a in _airports().values()} == {"NA", "SA", "EU", "AS", "AF", "OC"}
    assert [_airports()[c]["region"] for c in ("HNL", "GUM", "SPN", "PPG", "SJU", "SYD", "PPT", "TLV")] == [
        "NA", "NA", "NA", "NA", "NA", "OC", "OC", "AS"]
