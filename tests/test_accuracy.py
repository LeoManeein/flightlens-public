"""Numbers and labels on the dashboard must be about the flights, dates and moment they claim to be."""
import json
from datetime import date, datetime, timedelta

import httpx
from conftest import itin, offer, seg
from test_api import env  # noqa: F401  (fixture)
from test_search import FakeProvider, trip
from test_serpapi import BOOKING, SEARCH, alaska_one_way, client
from test_summary import TRIP, app, confirm, summary  # noqa: F401  (fixture)

from flightlens import services
from flightlens.carry_on import CarryOnRules
from flightlens.models import CarryOn, SearchOutcome
from flightlens.search import run_trip_search
from flightlens.verify.verifier import FareQuote, TicketCheck, Verification, VerifyStatus, verify_offer


def results(c):
    return c.get(f"/api/trips/{TRIP}/results").json()


def run(c, kind="search"):
    return c.post(f"/api/trips/{TRIP}/jobs", json={"kind": kind}).json()


class Priced(FakeProvider):
    """Round trips as given: (carrier, price, out times, back times). No one-ways, so nothing else is combined."""

    def __init__(self, *flights):
        super().__init__()
        self.flights = flights

    def search_one_way(self, origin, dest, day, *, max_stops):
        return SearchOutcome.success(self.name, "one_way", {"origin": origin, "dest": dest, "date": str(day)}, [])

    def search_round_trip(self, origin, dest, a, b, **_):
        return SearchOutcome.success(self.name, "round_trip", {"origin": origin, "dest": dest, "out": str(a), "ret": str(b)}, [
            offer(itin(seg(f"{c}100", origin, dest, f"{a}T{t[0]}", f"{a}T{t[1]}")),
                  itin(seg(f"{c}200", dest, origin, f"{b}T{t[2]}", f"{b}T{t[3]}")), price=price) for c, price, *t in self.flights])


# ---- how old a price is ------------------------------------------------------------------------

def test_a_confirmed_price_is_as_old_as_the_airline_answer_not_the_run_that_reused_it():
    booking = BOOKING | {"search_metadata": {"created_at": "2026-12-05 15:00:00 UTC"}}
    v = verify_offer(offer(alaska_one_way(), price=385), client(
        lambda r: httpx.Response(200, json=booking if "booking_token" in r.url.params else SEARCH)), carry_on_required=True)
    asked = datetime.fromisoformat("2026-12-05T15:00:00+00:00").astimezone().replace(tzinfo=None)
    assert v.priced_at == asked and v.checked_at > asked


def test_the_page_shows_when_the_airline_answered(app):  # noqa: F811
    paths, c = app
    run(c)
    p = results(c)["pairs"][0]
    confirm(paths, p["depart"], p["ret"], 300)
    asked = (datetime.now() - timedelta(hours=2)).replace(microsecond=0)
    s = services.open_store(paths)
    d = json.loads(s.db.execute("SELECT detail FROM verifications").fetchone()[0])
    d["tickets"][0]["priced_at"] = asked.isoformat()
    s.db.execute("UPDATE verifications SET detail = ?", (json.dumps(d),))
    s.db.commit()
    res = results(c)
    p = next(p for p in res["pairs"] if p["verified"])
    for shown in (p["pick"]["at"], p["verified"]["checked_at"], p["options"][0]["check"]["checked_at"],
                  res["verifications"][0]["checked_at"], res["price_to_beat"]["at"]):
        assert datetime.fromisoformat(shown).replace(tzinfo=None) == asked


def test_times_say_which_time_zone_they_are_in_so_a_browser_elsewhere_is_not_hours_off(app):  # noqa: F811
    _, c = app
    run(c)
    res, job = results(c), c.get("/api/jobs").json()["runs"][0]
    o = res["pairs"][0]["options"][0]
    for at in (res["run"]["started_at"], o["observed_at"], job["started_at"], job["finished_at"], summary(c)["last_search"],
               summary(c)["best"]["at"], c.get(f"/api/trips/{TRIP}/history").json()["runs"][0]["started_at"]):
        assert datetime.fromisoformat(at).utcoffset() is not None, at
    assert datetime.fromisoformat(o["itineraries"][0]["depart"]).tzinfo is None  # flights stay in airport-local time


# ---- which price is shown -----------------------------------------------------------------------

def test_lowest_price_is_the_lowest_that_fits_not_the_price_of_the_best_match(app, monkeypatch):  # noqa: F811
    paths, c = app
    # AA is cheaper, but DL ranks first: it leaves much later on the way back.
    cheap, best = ("AA", 300, "08:00", "13:00", "08:00", "17:30"), ("DL", 310, "08:00", "13:00", "14:00", "23:30")
    monkeypatch.setattr(services, "default_provider", lambda: Priced(cheap, best))
    run(c)
    assert results(c)["pairs"][0]["options"][0]["price"] == 310
    assert c.get(f"/api/trips/{TRIP}/history").json()["runs"][0]["best_price"] == 300
    assert summary(c)["best_price"] == 300 and summary(c)["recent"][0]["price"] == 300
    assert c.get("/api/jobs").json()["runs"][0]["price"] == 300
    run(c)
    assert c.get("/api/jobs").json()["runs"][0]["previous_price"] == 300


def test_days_off_belong_to_the_flights_whose_price_is_shown(app, monkeypatch):  # noqa: F811
    paths, c = app
    t = c.get(f"/api/trips/{TRIP}").json()
    t["outbound"] = {"depart_between": None, "arrive_between": None, "arrive_same_day": False}
    t["dates"] = {"pairs": [["2038-01-08", "2038-01-10"]]}
    c.put(f"/api/trips/{TRIP}", json=t)
    # The evening flight needs no day off and ranks first. The airline confirmed the morning one, which needs one.
    monkeypatch.setattr(services, "default_provider", lambda: Priced(
        ("DL", 290, "07:00", "12:00", "09:00", "18:00"), ("AA", 291, "19:00", "23:00", "09:00", "18:00")))
    run(c)
    confirm(paths, "2038-01-08", "2038-01-10", 295)
    p = results(c)["pairs"][0]
    assert p["options"][0]["carriers"] == ["AA"] and p["options"][0]["pto_days"] == 0
    pick = p["pick"]
    assert (pick["price"], pick["carriers"], pick["pto_days"]) == (295, ["DL"], 1)
    assert (pick["rank_price"], pick["rank_pto_days"]) == (291, 0)
    assert pick["stay_hours"] == 45 and pick["rank_stay_hours"] == 34


def test_cheap_flights_that_cannot_qualify_do_not_push_out_the_ones_that_do():
    class Crowded(FakeProvider):
        def search_one_way(self, origin, dest, day, *, max_stops):
            dep, arr = ("07:00", "12:00") if origin == "BOS" else ("09:00", "18:00")
            return SearchOutcome.success(self.name, "one_way", {}, [
                offer(itin(seg(f"{c}{n}", origin, dest, f"{day}T{dep}", f"{day}T{arr}")), price=price + n)
                for c, price, count in (("F9", 40, 6), ("NK", 50, 6), ("DL", 200, 1)) for n in range(1, count + 1)])

        def search_round_trip(self, *a, **kw):
            return SearchOutcome.success(self.name, "round_trip", {}, [])

    t = trip()
    t.prefs.exclude_carriers, t.prefs.carry_on_required = ["F9"], True
    res = run_trip_search(t, Crowded(), CarryOnRules(carriers={"NK": CarryOn.EXCLUDED}), today=date(2026, 12, 4))
    assert [p.best and p.best.offer.price for p in res.pairs] == [402] * 3


# ---- which trip it is about --------------------------------------------------------------------

def test_prices_for_the_old_route_are_not_shown_after_the_destination_changes(app, monkeypatch):  # noqa: F811
    paths, c = app
    monkeypatch.setattr(services, "default_provider", lambda: Priced(("DL", 290, "07:00", "12:00", "09:00", "18:00")))
    run(c)
    p = results(c)["pairs"][0]
    confirm(paths, p["depart"], p["ret"], 295)
    t = c.get(f"/api/trips/{TRIP}").json()
    c.put(f"/api/trips/{TRIP}", json=t | {"destination": "SEA"})
    res, home = results(c), summary(c)
    assert (res["run"], res["pairs"], res["verifications"], res["price_to_beat"]) == (None, [], [], None)
    assert home["best"] is None and home["dates_left"] and home["last_search"] is None and home["best_price"] is None
    assert c.get(f"/api/trips/{TRIP}/history").json()["runs"] == []
    s = services.open_store(paths)
    assert services.evaluations_for_run(s, services.all_trips(s, paths)[TRIP], paths) is None  # nothing to pay a check for
    assert c.get("/api/jobs").json()["runs"][0]["city"] == "Denver"  # that run did search Denver
    run(c)
    assert c.get("/api/jobs").json()["runs"][0]["previous_price"] is None  # nothing earlier for Seattle to compare with
    c.put(f"/api/trips/{TRIP}", json=t)
    assert results(c)["pairs"][0]["options"][0]["itineraries"][0]["destination"] == "DEN"


def test_a_return_only_search_is_kept_when_round_trip_dates_are_added(app, monkeypatch):  # noqa: F811
    paths, c = app
    monkeypatch.setattr(services, "default_provider", lambda: Priced())
    t = c.get(f"/api/trips/{TRIP}").json()
    back = t | {"dates": {}, "inbound_dates": ["2038-01-10"]}
    c.put(f"/api/trips/{TRIP}", json=back)
    run(c)
    c.put(f"/api/trips/{TRIP}", json=back | {"dates": t["dates"]})
    assert results(c)["run"] and len(results(c)["inbound_only"]) == 1
    # Swapping the airports makes it another route, however few dates it had.
    c.put(f"/api/trips/{TRIP}", json=back | {"origin": t["destination"], "destination": t["origin"]})
    assert results(c)["run"] is None


def test_dates_taken_out_of_the_trip_are_not_ranked_any_more(app):  # noqa: F811
    _, c = app
    run(c)
    t = c.get(f"/api/trips/{TRIP}").json()
    gone = results(c)["pairs"][0]
    t["dates"]["exclude_dates"] = [gone["depart"]]
    c.put(f"/api/trips/{TRIP}", json=t)
    left = results(c)["pairs"]
    assert left and gone["depart"] not in {p["depart"] for p in left}
    assert summary(c)["dates"]["total"] == len(left)


def test_a_one_way_fare_without_a_carry_on_says_so_and_is_not_the_lowest_that_fits(app, monkeypatch):  # noqa: F811
    _, c = app

    class OneWays(FakeProvider):
        def search_one_way(self, origin, dest, day, *, max_stops):
            return SearchOutcome.success(self.name, "one_way", {"origin": origin, "dest": dest, "date": str(day)}, [
                offer(itin(seg(f"{a}{price}", origin, dest, f"{day}T07:00", f"{day}T12:00")), price=price)
                for a, price in [("F9", 60 + n) for n in range(11)] + [("DL", 150)]])

    monkeypatch.setattr(services, "default_provider", OneWays)
    t = c.get(f"/api/trips/{TRIP}").json()
    c.put(f"/api/trips/{TRIP}", json=t | {"dates": {}, "outbound_dates": ["2038-01-08"]})
    run(c)
    shown = [(o["price"], o["carry_on"]) for o in results(c)["outbound_only"][0]["options"]]
    assert shown[:2] == [(150, "unknown"), (60, "excluded")] and len(shown) == 10  # the ones that fit are never crowded out
    assert summary(c)["one_way"]["price"] == 150


def test_a_one_way_fare_the_airline_confirmed_with_a_carry_on_counts_as_the_lowest_that_fits(app, monkeypatch):  # noqa: F811
    paths, c = app
    flight = offer(itin(seg("F960", "BOS", "DEN", "2038-01-08T07:00", "2038-01-08T12:00")), price=127)

    class OneFare(FakeProvider):
        def search_one_way(self, origin, dest, day, *, max_stops):
            return SearchOutcome.success(self.name, "one_way", {"origin": origin, "dest": dest, "date": str(day)}, [flight])

    monkeypatch.setattr(services, "default_provider", OneFare)
    t = c.get(f"/api/trips/{TRIP}").json()
    c.put(f"/api/trips/{TRIP}", json=t | {"dates": {}, "outbound_dates": ["2038-01-08"]})
    run(c)
    assert summary(c)["one_way"]["price"] is None  # the lowest fare has no carry-on, and nobody confirmed another

    def checked(price, bag):
        q = FareQuote(seller="Frontier", airline_direct=True, price=price, fare_name="Fare", carry_on=bag)
        services.open_store(paths).save_verification(TRIP, results(c)["run"]["id"], Verification(
            offer=flight, status=VerifyStatus.VERIFIED,
            tickets=[TicketCheck(flights=["F960"], found=True, quotes=[q], chosen=q)]), oneway=True)
        return results(c)["outbound_only"][0]["options"][0]["fit_price"], summary(c)["one_way"]["price"]

    assert checked(180, CarryOn.INCLUDED) == (180, 180)
    assert checked(130, CarryOn.EXCLUDED) == (None, None)  # confirmed, but still without a carry-on
    assert checked(120, CarryOn.INCLUDED) == (None, None)  # below today's lowest fare, so out of date


def test_dates_taken_out_of_the_trip_are_not_sent_to_a_paid_check_or_called_gone(app):  # noqa: F811
    paths, c = app
    run(c)
    t, pairs = c.get(f"/api/trips/{TRIP}").json(), results(c)["pairs"]
    gone, kept = pairs[0], next(p for p in pairs if p["depart"] != pairs[0]["depart"])
    for p in (gone, kept):
        confirm(paths, p["depart"], p["ret"], 300)
    t["dates"]["exclude_dates"] = [gone["depart"]]
    c.put(f"/api/trips/{TRIP}", json=t)
    s = services.open_store(paths)
    _, evals = services.evaluations_for_run(s, services.all_trips(s, paths)[TRIP], paths)
    days = {e.offer.itineraries[0].depart.date().isoformat() for e in evals}
    assert kept["depart"] in days and gone["depart"] not in days
    # The latest search did list the removed flight, so its check can't say "not in the latest search".
    assert [(v["offer"]["itineraries"][0]["depart"][:10], v["now_search_price"]) for v in results(c)["verifications"]] == [
        (kept["depart"], 290)]


def test_an_answer_time_in_another_format_never_fails_a_paid_check():
    def check(created_at):
        booking = BOOKING | {"search_metadata": {"created_at": created_at}}
        return verify_offer(offer(alaska_one_way(), price=385), client(
            lambda r: httpx.Response(200, json=booking if "booking_token" in r.url.params else SEARCH)), carry_on_required=True)

    asked = datetime.fromisoformat("2026-12-05T15:00:00+00:00").astimezone().replace(tzinfo=None)
    assert check("2026-12-05T15:00:00Z").priced_at == asked
    for unreadable in ("yesterday", 1796482800):
        v = check(unreadable)
        assert v.status == VerifyStatus.VERIFIED and v.price and v.tickets[0].priced_at is None
