"""Trips that use several airports on a side: one search covers them all."""
import re
from datetime import date, timedelta

import pytest
from conftest import itin, offer, seg
from test_api import env  # noqa: F401  (fixture)

from flightlens import services
from flightlens.airports import airport_name, cities, place, same_city
from flightlens.carry_on import CarryOnRules
from flightlens.combine import combine_one_ways
from flightlens.config import TripConfig, TripPrefs
from flightlens.filters import evaluate_offer
from flightlens.links import booking_links
from flightlens.models import CashOffer, SearchOutcome
from flightlens.providers.fli_provider import FliProvider, Pacer
from flightlens.search import plan_paid, run_trip_search
from flightlens.verify.verifier import _check_round_trip

OUT, BACK = date(2038, 1, 8), date(2038, 1, 10)
FARES = {"JFK": 180, "LGA": 100, "EWR": 120}


def trip(origin="JFK,LGA,EWR", destination="DEN", **kw):
    return TripConfig.model_validate({"name": "t", "origin": origin, "destination": destination,
                                      "dates": {"pairs": [[OUT, BACK]]}, "prefs": {"carry_on_required": False}, **kw})


def one_way(o, d, day, price, n=1):
    return offer(itin(seg(f"DL{n}", o, d, f"{day}T08:00", f"{day}T11:00")), price=price)


class City:
    """Answers a search for several airports with flights from each, as Google does."""
    name = "fli"

    def __init__(self):
        self.asked = []

    def search_one_way(self, origin, dest, day, *, max_stops):
        self.asked.append((origin, dest))
        found = [one_way(o, d, day, FARES.get(o, FARES.get(d, 100)) + 10 * k, n=100 * i + 10 * j + k)
                 for i, o in enumerate(origin.split(",")) for j, d in enumerate(dest.split(",")) for k in range(9)]
        return SearchOutcome.success(self.name, "one_way", {"origin": origin, "dest": dest, "date": day.isoformat()}, found)

    def search_round_trip(self, origin, dest, out_day, ret_day, **kw):
        return SearchOutcome.success(self.name, "round_trip", {"origin": origin, "dest": dest}, [])


def test_airports_are_cleaned_up_and_the_order_does_not_change_the_route():
    t = trip("lga, jfk LGA")
    assert (t.origin, t.origins) == ("LGA,JFK", ["LGA", "JFK"])
    assert t.route == trip("JFK,LGA").route == ("JFK,LGA", "DEN")
    assert trip("BOS").to_json()["origin"] == "BOS"


def test_one_search_covers_every_airport_and_costs_the_same():
    p = City()
    run_trip_search(trip(), p, CarryOnRules(), include_round_trip=False, today=OUT)
    assert p.asked == [("EWR,JFK,LGA", "DEN"), ("DEN", "EWR,JFK,LGA")]
    assert plan_paid(trip(), 20, today=OUT).needs == plan_paid(trip("BOS"), 20, today=OUT).needs


def test_every_airport_keeps_a_place_in_the_results():
    [pair] = run_trip_search(trip(), City(), CarryOnRules(), include_round_trip=False, today=OUT).pairs
    routes = {(e.offer.itineraries[0].origin, e.offer.itineraries[1].destination) for e in pair.passing}
    assert {(a, a) for a in FARES} <= routes and ("LGA", "EWR") in routes
    assert pair.best.offer.price == 200


def test_the_same_airport_rule_rejects_the_others_and_never_hides_a_match():
    t = trip(prefs={"carry_on_required": False, "same_home_airport": True})
    [pair] = run_trip_search(t, City(), CarryOnRules(), include_round_trip=False, today=OUT).pairs
    assert pair.passing and all(e.offer.itineraries[0].origin == e.offer.itineraries[1].destination for e in pair.passing)
    mixed = offer(one_way("JFK", "DEN", OUT, 1).itineraries[0], one_way("DEN", "EWR", BACK, 1).itineraries[0], price=1)
    assert evaluate_offer(mixed, [t.outbound, t.return_], t.prefs, CarryOnRules()).reasons == ["leaves from JFK but lands back at EWR"]
    assert not evaluate_offer(mixed, [t.outbound, t.return_], TripPrefs(carry_on_required=False), CarryOnRules()).reasons


def test_combining_for_the_same_airport_looks_past_cheaper_pairs():
    outs = [one_way("LGA", "DEN", OUT, 50, n) for n in range(5)] + [one_way("JFK", "DEN", OUT, 90, 9)]
    rets = [one_way("DEN", "JFK", BACK, 90, 7)]
    assert [o.price for o in combine_one_ways(outs, rets, limit=2, same_home=True)] == [180]


def test_fli_is_asked_for_all_airports_at_once():
    class Client:
        def search(self, f, **kw):
            self.filters = f
            return []
    c = Client()
    FliProvider(c, Pacer(0, 0)).search_one_way("EWR,JFK", "LIS,OPO", OUT, max_stops=1)
    s = c.filters.flight_segments[0]
    assert [a[0].name for a in s.departure_airport] == ["EWR", "JFK"] and [a[0].name for a in s.arrival_airport] == ["LIS", "OPO"]


def test_checking_a_ticket_that_comes_home_to_another_airport_asks_for_both():
    class Client:
        asked = []

        def cached(self, **params):
            return None

        def flights(self, **params):
            self.asked.append(params)
            return {"best_flights": [{"flights": [{"flight_number": "XX 1", "departure_airport": {}}]}]}
    c = Client()
    out, back = one_way("JFK", "LIS", OUT, 1).itineraries[0], one_way("OPO", "EWR", BACK, 1).itineraries[0]
    _check_round_trip(c, out, back, False)
    assert (c.asked[0]["departure_id"], c.asked[0]["arrival_id"]) == ("JFK,EWR", "LIS,OPO")
    o = offer(out, back, price=1)
    assert "JFK→LIS, OPO→EWR" in booking_links(o)[0]["label"]


def test_errors_for_the_owner_name_none_of_a_friends_airports():
    assert re.findall("JFK|LGA|EWR|DEN", services.without_trip(trip(), "no flights EWR,JFK,LGA to DEN, or JFK→DEN")) == []


def test_places_are_named_by_city():
    assert place("JFK,LGA,EWR")["city"] == "New York" and place("EWR")["city"] == "Newark"
    assert place("LIS,OPO,FAO")["city"] == "Lisbon, Porto or Faro"
    assert airport_name("LGA", ["JFK", "LGA"]) == "LaGuardia" and airport_name("EWR", ["EWR", "BOS"]) == "Newark"
    assert airport_name("FCO", ["FCO", "FAO"]) == "Fiumicino, Rome"
    assert (place("JFK,LGA")["label"], place("LIS,OPO,FAO")["label"]) == ("New York", "LIS +2")
    by_city = {}
    for c in cities():
        by_city.setdefault(c["name"], []).append([a["code"] for a in c["airports"]])
    assert by_city["New York"] == [["JFK", "LGA", "EWR"]]
    assert sorted(by_city["Portland"]) == [["PDX"], ["PWM"]]
    codes = [a["code"] for c in cities() for a in c["airports"]]
    assert len(codes) == len(set(codes))


@pytest.fixture
def app(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(services, "RETRY_AFTER_S", 0)
    monkeypatch.setattr(services, "default_provider", City)
    _, c = env
    assert c.put("/api/trips/city", json=trip().to_json()).status_code == 200
    c.post("/api/trips/city/jobs", json={"kind": "search"})
    return c


def test_results_by_departure_airport(app):
    res = app.get("/api/trips/city/results").json()
    assert {x["code"]: x["price"] for x in res["leave_from"]} == {"JFK": 280, "LGA": 200, "EWR": 220}
    assert not any(x["confirmed"] for x in res["leave_from"])  # nobody asked the airlines
    jfk = app.get("/api/trips/city/results?leave=JFK").json()["pairs"][0]
    assert jfk["pick"]["price"] == 280 and {o["itineraries"][0]["origin"] for o in jfk["options"]} == {"JFK"}
    assert app.get("/api/trips/weekend-trip/results").json()["leave_from"] == []


def test_reordering_airports_keeps_the_results_and_changing_them_does_not(app):
    def save(origin):
        assert app.put("/api/trips/city", json=trip(origin).to_json()).status_code == 200
        return app.get("/api/trips/city/results").json()["run"]
    assert save("EWR,LGA,JFK")
    assert save("JFK,LGA") is None


@pytest.mark.parametrize("bad", [("JFK,NYCX", "DEN"), ("JFK,DEN", "DEN")])
def test_airports_that_cannot_work_are_refused(app, bad):
    assert app.put("/api/trips/bad", json=trip(*bad).to_json()).status_code == 422


def test_the_airport_list_is_served(app):
    assert app.get("/api/airports").json()[0]["name"] == "New York"


def test_offers_are_on_the_route_only_with_current_airports():
    o: CashOffer = offer(one_way("JFK", "DEN", OUT, 1).itineraries[0], one_way("DEN", "EWR", BACK, 1).itineraries[0], price=1)
    assert services.on_route(o, trip()) and not services.on_route(o, trip("JFK,LGA"))


def test_turning_off_the_same_airport_rule_shows_more_without_a_new_search(app):
    def save(same):
        t = trip(prefs={"carry_on_required": False, "same_home_airport": same})
        assert app.put("/api/trips/city", json=t.to_json()).status_code == 200

    def homes():
        [pair] = app.get("/api/trips/city/results?full=2038-01-08|2038-01-10").json()["pairs"]
        return {(o["itineraries"][0]["origin"], o["itineraries"][1]["destination"]) for o in pair["options"]}
    save(True)
    app.post("/api/trips/city/jobs", json={"kind": "search"})
    assert all(a == b for a, b in homes())
    save(False)
    assert any(a != b for a, b in homes())


def test_choosing_an_airport_narrows_one_ways_out(app):
    t = trip(outbound_dates=[OUT], inbound_dates=[BACK])
    assert app.put("/api/trips/city", json=t.to_json()).status_code == 200
    app.post("/api/trips/city/jobs", json={"kind": "search"})
    res = app.get("/api/trips/city/results?leave=JFK").json()
    assert {o["itineraries"][0]["origin"] for o in res["outbound_only"][0]["options"]} == {"JFK"}
    assert len(res["outbound_only"][0]["options"]) == 9
    assert res["inbound_only"][0]["options"]  # the way home may land at any of them


def test_an_airport_without_flights_is_not_said_to_have_some(app, monkeypatch):
    class NoJfk(City):
        def search_one_way(self, origin, dest, day, **kw):
            got = super().search_one_way(origin, dest, day, **kw)
            return got.model_copy(update={"offers": [o for o in got.offers if o.itineraries[0].origin != "JFK"]})
    monkeypatch.setattr(services, "default_provider", NoJfk)
    app.post("/api/trips/city/jobs", json={"kind": "search"})
    assert app.get("/api/trips/city/results?leave=JFK").json()["pairs"][0]["status"] == "no_results"
    assert app.get("/api/trips/city/results?leave=LGA").json()["pairs"][0]["status"] == "ok"


def test_an_airport_whose_flights_all_break_a_rule_is_still_saved():
    class LateJfk(City):
        def search_one_way(self, origin, dest, day, **kw):
            got = super().search_one_way(origin, dest, day, **kw)
            offers = [o.model_copy(update={"price": 900.0}) if o.itineraries[0].origin == "JFK" else o for o in got.offers]
            return got.model_copy(update={"offers": offers})
    t = trip(outbound={"depart_between": ["12:00", "20:00"]})
    [pair] = run_trip_search(t, LateJfk(), CarryOnRules(), include_round_trip=False, today=OUT).pairs
    assert not pair.passing and {e.offer.itineraries[0].origin for e in pair.rejected} == set(FARES)


@pytest.mark.parametrize(("origin", "refused"), [("JFK,XYZ", "XYZ"), ("XYZ", "XYZ"), ("JFK,KBP,LGA", None)])
def test_an_unknown_airport_is_refused_because_it_would_fail_the_whole_search(app, origin, refused):
    r = app.put("/api/trips/bad", json=trip(origin).to_json())
    assert (r.status_code, refused is None or refused in r.json()["detail"]) == (422 if refused else 200, True)


def test_an_airport_the_free_search_does_not_know_is_kept_apart(app):
    from fli.models import Airport

    from flightlens.airports import _airports
    code = next(c for c in _airports() if c not in Airport.__members__)
    assert app.put("/api/trips/alone", json=trip(code).to_json()).status_code == 200
    assert app.put("/api/trips/mixed", json=trip(f"JFK,{code}").to_json()).status_code == 422


THREE = "LAX,BUR,DEN"  # two airports in Los Angeles, one in Denver


def ends(offers):
    """Where each option lands, and where it flies home from."""
    return {(o["itineraries"][0]["destination"], o["itineraries"][1]["origin"]) for o in offers}


def test_same_city_covers_a_citys_airports_and_not_its_neighbours():
    assert same_city("LAX", "BUR") and same_city("JFK", "EWR") and same_city("DEN", "DEN")
    assert not same_city("LAX", "DEN")
    assert not same_city("ZZZ", "QQQ")  # unknown airports are never assumed to be close


def test_a_trip_flies_home_from_the_city_it_landed_in_unless_told_otherwise():
    prefs = {"carry_on_required": False}
    far = offer(one_way("BOS", "LAX", OUT, 1).itineraries[0], one_way("DEN", "BOS", BACK, 1).itineraries[0], price=1)
    near = offer(one_way("BOS", "LAX", OUT, 1).itineraries[0], one_way("BUR", "BOS", BACK, 1).itineraries[0], price=1)

    def reasons(o, **more):
        t = trip("BOS", THREE, prefs=prefs | more)
        return evaluate_offer(o, [t.outbound, t.return_], t.prefs, CarryOnRules()).reasons
    assert reasons(far) == ["lands at LAX but flies home from DEN, another city"]
    assert not reasons(near) and not reasons(far, other_city_home=True)


def test_the_same_city_rule_never_hides_a_match_behind_cheaper_mixed_ones():
    class Lopsided(City):
        """Cheap into Los Angeles and cheap out of Denver, so the cheapest pairs all mix cities."""
        def search_one_way(self, origin, dest, day, **kw):
            got = super().search_one_way(origin, dest, day, **kw)
            cheap = {"LAX", "BUR"} if origin == "BOS" else {"DEN"}
            offers = [o if {o.itineraries[0].origin, o.itineraries[0].destination} & cheap
                      else o.model_copy(update={"price": o.price + 500}) for o in got.offers]
            return got.model_copy(update={"offers": offers})
    [pair] = run_trip_search(trip("BOS", THREE), Lopsided(), CarryOnRules(), include_round_trip=False, today=OUT).pairs
    assert pair.passing and all(same_city(e.offer.itineraries[0].destination, e.offer.itineraries[1].origin) for e in pair.passing)


@pytest.mark.parametrize("first", [False, True])
def test_the_other_city_box_applies_both_ways_without_a_new_search(app, first):
    def cities_mixed(allowed):
        t = trip("BOS", THREE, prefs={"carry_on_required": False, "other_city_home": allowed})
        assert app.put("/api/trips/city", json=t.to_json()).status_code == 200
        if allowed == first:
            app.post("/api/trips/city/jobs", json={"kind": "search"})
        [pair] = app.get("/api/trips/city/results?full=2038-01-08|2038-01-10").json()["pairs"]
        assert pair["options"]
        return any(not same_city(a, b) for a, b in ends(pair["options"]))
    assert cities_mixed(first) == first
    assert cities_mixed(not first) == (not first)


def test_airport_prices_leave_out_dates_that_have_passed(env):  # noqa: F811
    today = date.today()
    gone, ahead = [today - timedelta(3), today - timedelta(1)], [today + timedelta(30), today + timedelta(32)]

    class CheapBefore(City):
        def search_one_way(self, origin, dest, day, **kw):
            got = super().search_one_way(origin, dest, day, **kw)
            return got if day > today else got.model_copy(update={"offers": [o.model_copy(update={"price": 1.0}) for o in got.offers]})
    paths, c = env
    store, t = services.open_store(paths), trip(
        dates={"pairs": [gone, ahead], "extend_through_holidays": False},
        prefs={"carry_on_required": False, "pto_day_cost": 0, "extra_day_value": 0})
    store.save_trip(t)
    store.save_run(run_trip_search(t, CheapBefore(), CarryOnRules(), include_round_trip=False, today=gone[0]))
    res = c.get("/api/trips/t/results").json()
    assert len(res["pairs"]) == 2
    assert {x["code"]: x["price"] for x in res["leave_from"]} == {"JFK": 280, "LGA": 200, "EWR": 220}


@pytest.mark.parametrize("code, city", [("ATH", "Athens"), ("BRU", "Brussels"), ("KUL", "Kuala Lumpur"), ("FLR", "Florence"),
                                        ("VCE", "Venice"), ("PTY", "Panama City"), ("PBI", "West Palm Beach"), ("LIN", "Milan")])
def test_an_airport_goes_by_the_city_it_serves(code, city):
    """The source names the suburb it stands in ("Spata-Artemida"), or uses the local name, and then nobody finds it."""
    assert place(code)["city"] == city
    assert any(code in [a["code"] for a in c["airports"]] and c["name"] == city for c in cities())


def test_cities_that_share_a_name_stay_apart():
    assert same_city("PTY", "BLB") and not same_city("PTY", "ECP")
    assert not same_city("ATH", "AHN") and not same_city("NAP", "APF")


@pytest.mark.parametrize("city, main", [("Dubai", "DXB"), ("San Juan", "SJU"), ("Melbourne", "MEL"),
                                        ("Panama City", "PTY"), ("Johannesburg", "JNB"), ("Warsaw", "WAW")])
def test_the_main_airport_of_a_city_comes_first(city, main):
    assert next(c for c in cities() if c["name"] == city)["airports"][0]["code"] == main
