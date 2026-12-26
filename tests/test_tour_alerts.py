"""Price alerts for trips with several stops: they compare the total, and only once the airlines confirmed every ticket in it.
Routes, flights and prices are invented."""
from datetime import datetime, timedelta

import pytest
from test_alerts import Capture
from test_api import env  # noqa: F401
from test_tour import FIXED, LOOP, NAME, Fares, app, body, seller  # noqa: F401

from flightlens import services

HOP = ("DEN", "SEA", "2038-02-10")  # the second flight of FIXED


@pytest.fixture
def run(app, seller, monkeypatch):  # noqa: F811
    """Search and confirm. The airlines ask $20 more than the search for each of the 4 tickets: $480 by default."""
    c, search = app
    sent = Capture()
    monkeypatch.setattr(services, "notifier_for", lambda paths: sent)

    def go(fares=None, trip=None, kind="track"):
        before = len(sent.sent)
        services.serp_client().calls = 0  # each run has its own client
        search(fares or Fares(), trip, kind=kind)
        return sent.sent[before:]
    go.sent, go.client, go.down = sent, c, seller[1]
    return go


def store_of(env):  # noqa: F811
    return services.open_store(env[0])


def age(env, **ago):  # noqa: F811
    """Make everything the airlines and the runs said so far that much older."""
    s, back = store_of(env), timedelta(**ago)
    with s.db:
        for table, col in (("oneway_verifications", "checked_at"), ("tour_totals", "at")):
            for r in s.db.execute(f"SELECT id, {col} FROM {table}").fetchall():
                s.db.execute(f"UPDATE {table} SET {col} = ? WHERE id = ?",
                             ((datetime.fromisoformat(r[1]) - back).isoformat(timespec="seconds"), r[0]))


def test_a_lower_total_is_one_message_with_every_ticket(run):
    assert run(trip=body(*FIXED)) == []  # nothing to compare the first total with
    [a] = run(Fares({HOP: 50}))
    assert a.kind == "deal" and "$430 confirmed by the airlines, $50 below your best ($480)" in a.title
    text = "\n".join(a.lines)
    assert all(x in text for x in ("BOS→DEN", "DEN→SEA", "SEA→MIA", "MIA→BOS")) and "$70" in text
    assert text.count("https://www.google.com/travel/flights/booking") == 4


def test_the_same_total_is_not_sent_again_and_a_higher_one_never(run):
    run(trip=body(*FIXED))
    assert len(run(Fares({HOP: 50}))) == 1
    assert run(Fares({HOP: 50})) == [] and run(Fares({HOP: 45})) == []  # $5 less is under the least drop
    assert run(Fares({HOP: 90})) == []
    assert len(run(Fares({HOP: 30}))) == 1


def test_a_total_under_the_target_is_sent_the_first_time(run):
    [a] = run(trip=body(*FIXED) | {"target_price": 500})
    assert "$480" in a.title and "below" not in a.title


def test_a_total_with_an_unconfirmed_ticket_is_not_a_deal(run):
    run(trip=body(*FIXED))
    run.down.add("DEN")
    assert [a.kind for a in run(Fares({HOP: 50}))] == ["failure"]
    run.down.clear()
    assert [a.kind for a in run(Fares({HOP: 50}))] == ["deal"]  # confirmed at the next run


def test_a_search_alone_sends_no_deal(run):
    run(trip=body(*FIXED))
    assert run(Fares({HOP: 50}), kind="search") == []
    assert len(run(kind="verify")) == 1


def test_a_failed_search_does_not_make_the_usual_price_look_like_a_drop(run, env):  # noqa: F811
    """The cheapest day gets no answer, so a dearer plan is confirmed. When it is back, nothing has dropped."""
    trip = body(("DEN", 4), ("SEA", 7)) | {"monitor": {"weekday": "mon"}}
    cheap = {HOP: 40}
    run(Fares(cheap), trip)
    age(env, days=7)
    assert [a.kind for a in run(Fares(cheap, fail=[HOP]))] == ["failure"]
    age(env, days=7)
    assert run(Fares(cheap)) == []


def test_changing_the_trip_starts_the_comparison_over(run):
    run(trip=body(*FIXED))
    assert run(trip=body(("DEN", 4), ("SEA", 8))) == []  # one flight less costs less, which is no drop


def test_a_reused_check_still_counts(run, env, monkeypatch):  # noqa: F811
    """A scheduled run only asks again about the flight whose price moved. The others were asked 2.5 days ago."""
    paths, _ = env
    run(trip=body(*FIXED))
    age(env, hours=60)
    fares = Fares({HOP: 50})
    monkeypatch.setattr(services, "default_provider", lambda: fares)
    budget = services.current_budget
    monkeypatch.setattr(services, "current_budget", lambda *a, **k: budget(*a, **k).model_copy(update={"per_run_allowance": 12}))
    services.serp_client().calls = 0
    services.run_job(paths, "track", NAME, "schedule")
    assert services.serp_client().calls == 2  # one ticket
    [a] = run.sent.sent
    assert "$430" in a.title and "Oldest airline price" in "\n".join(a.lines)


def test_a_day_without_a_confirmed_total_does_not_silence_the_next_drop(run, env):  # noqa: F811
    run(trip=body(*FIXED))
    age(env, days=6)
    assert len(run(Fares({HOP: 50}))) == 1


def test_a_message_that_was_not_sent_is_tried_again(run):
    run(trip=body(*FIXED))
    run.sent.ok = False
    run(Fares({HOP: 50}))
    run.sent.ok = True
    assert len(run(Fares({HOP: 50}))) == 1 and run(Fares({HOP: 50})) == []


def test_turned_off_sends_nothing_but_remembers_the_total(run):
    trip = body(*FIXED)
    run(trip=trip | {"monitor": {"alerts": False}})
    assert run(Fares({HOP: 50}), trip | {"monitor": {"alerts": False}}) == []
    assert run(Fares({HOP: 50}), trip) == []  # $430 is what it costs by now


def test_a_renamed_trip_keeps_its_price_to_beat(run, env):  # noqa: F811
    run(trip=body(*FIXED))
    s = store_of(env)
    s.rename_trip(NAME, "other")
    assert [r["price"] for r in s.tour_totals("other")] == [480] and s.tour_totals(NAME) == []


def test_a_round_trip_counts_once_in_the_total(run):
    run(Fares(both=150), body(*LOOP))
    [a] = run(Fares(both=100))
    assert "$360" in a.title and "$50 below" in a.title and sum("https://" in x for x in a.lines) == 3


def test_a_trip_you_get_to_yourself_everywhere_has_no_deal(run):
    own = {"by": "own"}
    assert run(trip=body(("DEN", 4, own), ("SEA", 8, own), home_by="own") | {"target_price": 1000}) == []


def test_totals_of_a_different_trip_are_not_compared(run, env):  # noqa: F811
    from test_tour import make
    t = make(*FIXED)
    run(trip=body(*FIXED))
    now = datetime.now()
    s = store_of(env)
    full = services.confirmed_total(s, t, env[0], now)
    assert services.tour_beat(s, t, full, now) == 480
    s.save_tour_total(NAME, now, full | {"needs": "", "price": 100})  # of a trip that asked for something else
    assert services.tour_beat(s, t, full, now) == 480
    s.save_tour_total(NAME, now, full | {"depart": "2020-02-06", "price": 100})  # left already
    assert services.tour_beat(s, t, full, now) == 480


def test_a_total_that_cuts_a_stay_short_waits_while_another_does_not(run, env):  # noqa: F811
    """Only the evening flight, which lands after midnight, has an airline price. The noon one keeps every night."""
    from test_api import _checked
    from test_tour import make
    t, s, now = make(*FIXED), store_of(env), datetime.now()
    run(Fares(hours=7), body(*FIXED))
    assert services.confirmed_total(s, t, env[0], now)["price"] == 480
    prices = services.tour_prices(s, t, env[0])
    [noon, evening] = next(fs for h, fs in prices.options(prices.now).items() if h.frm == "DEN")
    with s.db:
        s.db.execute("DELETE FROM oneway_verifications WHERE offer_key = ?", (noon.offer.key,))
    s.save_verification(NAME, None, _checked(evening.offer, 150, "Main").model_copy(update={"checked_at": now}), oneway=True)
    assert services.tour_prices(s, t, env[0], sure=True).best().short
    assert services.confirmed_total(s, t, env[0], now) is None


def test_the_email_has_every_flight_and_earlier_totals(run):
    run(trip=body(*FIXED))
    [a] = run(Fares({HOP: 50}))
    s = a.story
    assert s.route == "Denver, Seattle and Miami" and (s.price, s.beat) == (430, 480)
    [c] = s.choices
    assert [f.label for f in c.flights] == ["Boston to Denver", "Denver to Seattle", "Seattle to Miami", "Miami to Boston"]
    assert sum(f.price for f in c.flights) == 430 and all(f.url for f in c.flights)
    assert s.history[-1].price == 430  # two searches on one day show the later one


def test_earlier_totals_are_one_a_day(run, env):  # noqa: F811
    run(trip=body(*FIXED))
    age(env, days=1)
    [a] = run(Fares({HOP: 50}))
    assert [x.price for x in a.story.history] == [480, 430]


def test_a_round_trip_ticket_shows_both_of_its_flights(run):
    run(trip=body(*LOOP) | {"target_price": 5000}, fares=Fares(both=100))
    [a] = run.sent.sent
    first, *_, last = a.story.choices[0].flights
    assert (first.label, last.label) == ("Boston to Denver", "Denver to Boston")
    assert first.price and last.price is None and "Same round-trip ticket" in last.fares
