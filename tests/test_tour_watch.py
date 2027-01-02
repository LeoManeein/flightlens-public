"""Confirming and watching one plan of a trip with several stops, the one picked on its page. Routes, flights and prices are invented."""
from datetime import datetime, timedelta

from test_api import env  # noqa: F401
from test_tour import FIXED, NAME, URL, Fares, app, body, make, seller  # noqa: F401
from test_tour_alerts import HOP, age, run, store_of  # noqa: F401

from flightlens import services
from flightlens.config import TripConfig
from flightlens.search import plan_paid
from flightlens.tour import Hop

SPARE = (("DEN", 4), ("SEA", 7))  # one night to spare, so two plans: HOP's day, or the day after
CHEAP = {HOP: 60}
WATCH = f"{URL}/watch"


def pick(c, plan: str | None = None, *picks) -> dict:
    """What the page sends for the plan it shows."""
    chosen = c.get(URL, params={"plan": plan, "pick": picks} if plan else {}).json()["chosen"]
    return {"plan": chosen["id"], "tickets": list(dict.fromkeys(f["picked"] for f in chosen["flights"] if f["picked"]))}


def second(c) -> dict:
    """The dearer of the two plans."""
    return pick(c, c.get(URL).json()["plans"][1]["id"])


def watch(c, selection: dict):
    r = c.put(WATCH, json=selection)
    assert r.status_code == 200, r.text
    return r


def days(asked) -> list[str]:
    return [f"{o.itineraries[0].origin} {o.itineraries[0].depart:%d}" for o in asked]


# ---- confirming the plan that is picked --------------------------------------------------------------

def test_the_plan_picked_is_confirmed_not_the_cheapest(app, seller):  # noqa: F811
    c, search = app
    search(Fares(CHEAP), body(*SPARE))
    r = c.post(f"/api/trips/{NAME}/jobs", json={"kind": "verify", "selection": second(c)})
    assert r.status_code == 200
    assert sorted(days(seller[0])) == ["BOS 06", "DEN 11", "SEA 18"]


def test_a_flight_picked_by_hand_is_confirmed(app, seller):  # noqa: F811
    c, search = app
    search(Fares(), body(*FIXED))
    r = c.get(URL).json()["chosen"]
    evening = r["flights"][1]["options"][-1]["key"]
    c.post(f"/api/trips/{NAME}/jobs", json={"kind": "verify", "selection": pick(c, r["id"], evening)})
    assert evening in [o.key for o in seller[0]] and len(seller[0]) == 4


def test_a_picked_flight_that_breaks_a_rule_is_confirmed_too(run, seller):  # noqa: F811
    """The page lets you pick one, so it is asked about as well, when it is watched and when everything is asked again."""
    c, early = run.client, {"between": {"depart_between": {"start": None, "end": "15:00"}}}
    trip = body(*FIXED)
    trip["tour"] |= early
    run(Fares(), trip, kind="search")
    r = c.get(URL).json()["chosen"]
    evening = r["flights"][1]["options"][-1]
    assert not evening["fits"] and evening["key"].startswith("DL18")
    mine = pick(c, r["id"], evening["key"])
    services.serp_client().calls = 0
    c.post(f"/api/trips/{NAME}/jobs", json={"kind": "verify", "selection": mine})
    assert sorted(o.key for o in seller[0]) == sorted(mine["tickets"])
    watch(c, mine)
    assert c.get(URL).json()["watch"]["confirmed"]
    for _ in range(2):
        seller[0].clear()
        run(Fares())
        assert evening["key"] in [o.key for o in seller[0]]


def test_flights_that_are_no_longer_found_are_not_confirmed(app, seller):  # noqa: F811
    c, search = app
    search(Fares(), body(*FIXED))
    old = pick(c)
    search(Fares(noon=13))
    r = c.post(f"/api/trips/{NAME}/jobs", json={"kind": "verify", "selection": old})
    assert r.status_code == 409 and "latest search" in r.json()["detail"] and seller[0] == []
    assert c.put(WATCH, json=old).status_code == 409


def test_a_selection_is_only_for_confirming_a_trip_with_several_stops(app):  # noqa: F811
    c, search = app
    search(Fares(), body(*FIXED))
    assert c.post(f"/api/trips/{NAME}/jobs", json={"kind": "track", "selection": pick(c)}).status_code == 422


# ---- watching it -------------------------------------------------------------------------------------

def test_the_page_says_which_plan_is_watched_and_what_it_costs_now(app):  # noqa: F811
    c, search = app
    search(Fares(CHEAP), body(*SPARE))
    assert c.get(URL).json()["watch"] is None
    mine = second(c)
    watch(c, mine)
    r = c.get(URL).json()
    w = r["watch"]
    assert (w["price"], w["confirmed"], w["plan"]) == (300, False, mine["plan"]) and not r["chosen"]["watched"]
    shown = c.get(URL, params={"plan": w["plan"], "pick": [k for k in w["picks"] if k]}).json()["chosen"]
    assert shown["watched"] and shown["price"] == 300
    search(Fares(CHEAP | {("DEN", "SEA", "2038-02-11"): 80}))
    assert c.get(URL).json()["watch"]["price"] == 280
    c.delete(WATCH)
    assert c.get(URL).json()["watch"] is None


def test_a_watched_flight_without_a_price_says_why(app):  # noqa: F811
    c, search = app
    search(Fares(CHEAP), body(*SPARE))
    watch(c, second(c))

    def states():
        w = c.get(URL).json()["watch"]
        assert w["price"] is None
        return [t["state"] for t in w["tickets"]]
    search(Fares(CHEAP, fail=[("DEN", "SEA", "2038-02-11")]))
    assert states() == ["ok", "failed", "ok"]
    search(Fares(CHEAP, noon=13))  # every flight got another number
    assert states() == ["empty", "empty", "empty"]
    c.put(f"/api/trips/{NAME}", json=body(("DEN", 4), ("MIA", 7)))
    assert states() == ["ok" if s == "ok" else s for s in states()] and "left_out" in states()


def test_a_flight_that_only_moves_a_little_is_still_the_same(app):  # noqa: F811
    c, search = app
    search(Fares(), body(*FIXED))
    watch(c, pick(c))

    class Later(Fares):
        def search_one_way(self, *args, **more):
            found = super().search_one_way(*args, **more)
            for o in found.offers:
                for s in o.itineraries[0].segments:
                    s.depart += timedelta(minutes=10)
                    s.arrive += timedelta(minutes=10)
            return found
    search(Later())
    assert c.get(URL).json()["watch"]["price"] == 400


def test_watching_survives_an_edit_and_a_new_name_but_not_a_deleted_trip(app, env):  # noqa: F811
    c, search = app
    search(Fares(), body(*FIXED))
    watch(c, pick(c))
    c.put(f"/api/trips/{NAME}", json=body(*FIXED) | {"target_price": 300})
    assert c.get(URL).json()["watch"]["price"] == 400
    c.post(f"/api/trips/{NAME}/rename", json={"name": "other"})
    assert c.get("/api/trips/other/tour").json()["watch"]["price"] == 400
    c.delete("/api/trips/other")
    assert store_of(env).watched_plan("other") is None


def test_automatic_runs_confirm_the_watched_plan_first(run, env, seller, monkeypatch):  # noqa: F811
    paths, c = env
    run(Fares(CHEAP), body(*SPARE), kind="search")
    watch(c, second(c))
    monkeypatch.setattr(services, "default_provider", lambda: Fares(CHEAP))
    budget = services.current_budget
    monkeypatch.setattr(services, "current_budget", lambda *a, **k: budget(*a, **k).model_copy(update={"per_run_allowance": 6}))
    services.run_job(paths, "track", NAME, "schedule")
    assert sorted(days(seller[0])) == ["BOS 06", "DEN 11", "SEA 18"]


def test_asking_again_by_hand_leaves_room_for_the_cheapest_plan(run, seller):  # noqa: F811
    """What the watched plan already has a current price for waits, so a small limit still reaches the cheapest plan."""
    small = body(*SPARE) | {"monitor": {"max_calls_per_run": 6}}
    run(Fares(CHEAP), small, kind="search")
    watch(run.client, second(run.client))
    run(Fares(CHEAP))
    seller[0].clear()
    run(Fares(CHEAP))
    assert "DEN 10" in days(seller[0])


def test_the_number_of_checks_covers_both_plans(app):  # noqa: F811
    c, search = app
    search(Fares(CHEAP), body(*SPARE))
    assert c.get(URL).json()["run_checks"] == 6
    watch(c, second(c))
    assert c.get(URL).json()["run_checks"] == 8  # the flights there and home are shared


# ---- alerts ------------------------------------------------------------------------------------------

LATER = ("DEN", "SEA", "2038-02-11")


def start(run) -> None:  # noqa: F811
    """Watch the dearer plan, at $360 once the airlines confirm it. The cheapest is $320."""
    run(Fares(CHEAP), body(*SPARE), kind="search")
    watch(run.client, second(run.client))
    assert run(Fares(CHEAP)) == []


def test_a_drop_of_the_watched_plan_is_sent_though_another_is_cheaper(run):  # noqa: F811
    start(run)
    [a] = run(Fares(CHEAP | {LATER: 70}))
    assert a.kind == "drop" and "the plan you watch dropped $30 to $330" in a.title
    assert sum("https://" in x for x in a.lines) == 3
    assert a.story.was == 360 and a.story.price == 330 and [p.price for p in a.story.history] == [330]
    assert run(Fares(CHEAP | {LATER: 70})) == []


def test_slow_drops_add_up_and_small_ones_are_not_sent(run):  # noqa: F811
    start(run)
    assert run(Fares(CHEAP | {LATER: 91})) == [] and len(run(Fares(CHEAP | {LATER: 82}))) == 1
    assert run(Fares(CHEAP | {LATER: 75})) == [] and len(run(Fares(CHEAP | {LATER: 65}))) == 1


def test_the_watched_plan_becoming_the_best_is_one_message(run):  # noqa: F811
    start(run)
    [a] = run(Fares(CHEAP | {LATER: 30}))
    assert a.kind == "deal" and run(Fares(CHEAP | {LATER: 30})) == []


def test_a_price_confirmed_before_watching_is_what_it_is_compared_with(run):  # noqa: F811
    c = run.client
    run(Fares(CHEAP), body(*SPARE), kind="search")
    services.serp_client().calls = 0
    c.post(f"/api/trips/{NAME}/jobs", json={"kind": "verify", "selection": second(c)})
    watch(c, second(c))
    w = c.get(URL).json()["watch"]
    assert w["confirmed"] and w["first"] == 360
    assert [a.kind for a in run(Fares(CHEAP | {LATER: 70}))] == ["drop"]
    assert c.get(URL).json()["watch"]["first"] == 360


def test_a_watched_plan_that_could_not_be_checked_is_never_a_drop(run):  # noqa: F811
    start(run)
    run.down.add("DEN")
    assert [a.kind for a in run(Fares(CHEAP | {LATER: 70}))] == ["failure"]
    run.down.clear()
    assert [a.kind for a in run(Fares(CHEAP | {LATER: 70}))] == ["drop"]


def test_a_drop_that_was_not_sent_is_tried_again(run):  # noqa: F811
    start(run)
    run.sent.ok = False
    run(Fares(CHEAP | {LATER: 70}))
    run.sent.ok = True
    assert len(run(Fares(CHEAP | {LATER: 70}))) == 1


def test_an_alert_from_before_watching_does_not_silence_it(run, env):  # noqa: F811
    """The same plan was a deal at $300 a while ago. Watched at $360, a drop to $330 counts."""
    run(Fares(CHEAP), body(*SPARE), kind="search")
    mine, s = second(run.client), store_of(env)
    watch(run.client, mine)
    run(Fares(CHEAP))
    total = services.watched_total(s, make(*SPARE), env[0], datetime.now())
    s.record_alert(f"drop:{NAME}:{total['watch']}", "drop", NAME, 300, "", datetime.now() - timedelta(days=5))
    assert [a.kind for a in run(Fares(CHEAP | {LATER: 70}))] == ["drop"]


def test_watched_totals_never_become_the_price_to_beat(run):  # noqa: F811
    """The watched plan has a flight that breaks the rules, so its price says nothing about the best plan."""
    start(run)
    run(Fares(CHEAP | {LATER: 70}))
    assert run(Fares(CHEAP | {LATER: 70})) == []


def test_a_friends_limit_covers_the_watched_plan_first():
    trip = TripConfig(name=NAME, **body(*SPARE))
    assert Hop(datetime(2038, 2, 11).date(), "DEN", "SEA") not in plan_paid(trip, 3, today=datetime(2038, 1, 1).date()).keys
    mine = {Hop(datetime(2038, 2, 11).date(), "DEN", "SEA")}
    assert mine <= plan_paid(trip, 3, today=datetime(2038, 1, 1).date(), first=mine).keys


def test_confirming_a_dearer_plan_does_not_make_the_cheapest_look_like_a_drop(run):  # noqa: F811
    c = run.client
    run(Fares(CHEAP), body(*SPARE), kind="search")
    c.post(f"/api/trips/{NAME}/jobs", json={"kind": "verify", "selection": second(c)})
    assert run(Fares(CHEAP)) == []
    assert [a.kind for a in run(Fares({HOP: 40}))] == ["deal"]  # a real one still counts


def test_a_plan_with_a_round_trip_can_be_watched(app):  # noqa: F811
    c, search = app
    search(Fares(both=150), body(("DEN", 5), ("SEA", 4), ("DEN", 3)))
    mine = pick(c)
    assert len(mine["tickets"]) == 3
    watch(c, mine)
    r = c.get(URL).json()
    assert r["watch"]["price"] == 350 and r["chosen"]["watched"] and r["watch"]["picks"][0] == r["watch"]["picks"][-1]


def test_two_connections_that_start_with_the_same_flight_are_different_plans():
    from types import SimpleNamespace

    from conftest import itin, offer, seg
    first = seg("DL1", "BOS", "ORD", "2038-02-06T08:00", "2038-02-06T10:00")
    onward = [seg(code, "ORD", "DEN", "2038-02-06T12:00", "2038-02-06T14:00") for code in ("DL2", "DL3")]
    a, b = (SimpleNamespace(tickets=[SimpleNamespace(offer=offer(itin(first, second), price=100))]) for second in onward)
    assert services._watch_key(a) != services._watch_key(b)
