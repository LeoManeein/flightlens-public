"""Scheduled seller checks skip unchanged options; alerts fire from a run's airline-direct results."""
from datetime import date, datetime, timedelta

from conftest import offer
from test_alerts import Capture
from test_serpapi import alaska_one_way, client, fixture_handler

from flightlens import services
from flightlens.carry_on import CarryOnRules
from flightlens.config import LegPrefs, TripConfig, TripPrefs
from flightlens.filters import evaluate_offer

NOW = datetime(2026, 12, 6, 7, 0)


def setup(tmp_path):
    paths = services.Paths(tmp_path)
    trip = TripConfig(name="t", origin="BOS", destination="DEN", dates={"pairs": [["2038-01-08", "2038-01-10"]]},
                      prefs=TripPrefs(carry_on_required=False))
    return paths, services.open_store(paths), trip


def ev(trip, price):
    return evaluate_offer(offer(alaska_one_way(), price=price), [LegPrefs()], trip.prefs, CarryOnRules())


def test_scheduled_gate_skips_unchanged_and_rechecks_on_price_move(tmp_path):
    paths, store, trip = setup(tmp_path)
    c = client(fixture_handler)
    vs, _, skipped = services.verify_candidates(store, paths, trip, [ev(trip, 385)], None, 1, 6, "t", client=c,
                                                gate=services.make_gate(store, trip, NOW))
    assert len(vs) == 1 and c.calls == 2 and skipped == []
    vs, _, skipped = services.verify_candidates(store, paths, trip, [ev(trip, 389)], None, 1, 6, "t", client=c,
                                                gate=services.make_gate(store, trip, NOW + timedelta(hours=24)))
    assert vs == [] and c.calls == 2 and "unchanged" in skipped[0][1]
    vs, _, skipped = services.verify_candidates(store, paths, trip, [ev(trip, 370)], None, 1, 6, "t", client=c,
                                                gate=services.make_gate(store, trip, NOW + timedelta(hours=48)))
    assert len(vs) == 1 and c.calls == 4


def test_run_alerts_uses_price_to_beat_from_before_the_run(tmp_path):
    paths, store, trip = setup(tmp_path)
    store.add_quote("t", date(2038, 1, 8), date(2038, 1, 10), 265, "Portal")
    beat, previous = services.alert_baseline(store, trip, NOW)
    vs, _, _ = services.verify_candidates(store, paths, trip, [ev(trip, 385)], None, 1, 6, "t", client=client(fixture_handler))
    n = Capture()
    sent = services.run_alerts(store, trip, vs, beat, previous, failures=[], notifier=n, now=NOW)
    assert [a.kind for a in sent] == ["deal"] and "$250" in sent[0].title and "$15 below" in sent[0].title


def test_seller_check_categories_share_budget_and_store_oneways_separately(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from conftest import itin, seg

    from flightlens.models import CarryOn
    from flightlens.verify.verifier import FareQuote, TicketCheck, Verification, VerifyStatus, calls_needed

    paths, store, trip = setup(tmp_path)
    outbound = alaska_one_way()
    inbound = itin(seg('DL100', 'DEN', 'BOS', '2038-01-10T09:00', '2038-01-10T17:00'))
    roundtrip = evaluate_offer(offer(outbound, inbound, price=700), [LegPrefs(), LegPrefs()], trip.prefs, CarryOnRules())
    out = evaluate_offer(offer(outbound, price=300), [LegPrefs()], trip.prefs, CarryOnRules())
    ret = evaluate_offer(offer(inbound, price=200), [LegPrefs()], trip.prefs, CarryOnRules())
    c = SimpleNamespace(calls=0, cache_hits=0)

    def verify(o, client, carry_on_required, cache):
        client.calls += calls_needed(o)
        q = FareQuote(seller='Airline', airline_direct=True, price=o.price, fare_name='Main', carry_on=CarryOn.INCLUDED)
        return Verification(offer=o, status=VerifyStatus.VERIFIED, tickets=[TicketCheck(flights=[], found=True, chosen=q)])

    monkeypatch.setattr(services, 'verify_offer', verify)
    vs, _, _ = services.verify_candidates(store, paths, trip, [roundtrip], None, 3, 7, 'manual', client=c,
                                           oneway_groups=[[out], [ret]])
    assert len(vs) == 3 and c.calls == 7
    assert store.db.execute('SELECT count(*) FROM verifications').fetchone()[0] == 1
    assert store.db.execute('SELECT count(*) FROM oneway_verifications').fetchone()[0] == 2
    assert services.alert_baseline(store, trip, datetime.now())[0] == 700
    assert 'best round trip $700' in services._verify_summary(vs, c)


def test_scheduled_category_selection_skips_unchanged_before_allocating_budget(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from conftest import itin, seg

    from flightlens.verify.verifier import Verification, VerifyStatus

    paths, store, trip = setup(tmp_path)
    old = ev(trip, 300)
    new_it = itin(seg('DL100', 'DEN', 'BOS', '2038-01-10T09:00', '2038-01-10T17:00'))
    new = evaluate_offer(offer(new_it, price=200), [LegPrefs()], trip.prefs, CarryOnRules())
    monkeypatch.setattr(services, 'verify_offer', lambda o, c, carry_on_required, cache:
                        Verification(offer=o, status=VerifyStatus.NOT_FOUND))
    vs, _, skipped = services.verify_candidates(store, paths, trip, [], None, 1, 2, 'schedule',
                                                   client=SimpleNamespace(calls=0), oneway_groups=[[old], [new]],
                                                   gate=lambda e: (True, ''),
                                                   oneway_gate=lambda e: (e.offer.key != old.offer.key, 'unchanged'))
    assert len(skipped) == 1 and [v.offer.key for v in vs] == [new.offer.key]


def test_alerts_remembered_without_dates_go_to_the_dates_they_were_sent_for(tmp_path):
    """Alerts used to be remembered by flight numbers alone, which other weekends share."""
    from conftest import itin, seg

    from flightlens.alerts import AlertEngine
    from flightlens.models import CarryOn
    from flightlens.verify.verifier import FareQuote, TicketCheck, Verification, VerifyStatus
    from flightlens.watch import flights_text, option_key

    _, store, _ = setup(tmp_path)

    def save(depart, ret, price, at):
        o = offer(itin(seg("DL313", "BOS", "DEN", f"{depart}T08:00", f"{depart}T11:00")),
                  itin(seg("AA786", "DEN", "BOS", f"{ret}T12:00", f"{ret}T19:00")), price=price)
        q = FareQuote(seller="Delta", airline_direct=True, price=price, fare_name="Main", carry_on=CarryOn.INCLUDED)
        store.save_verification("t", 1, Verification(offer=o, status=VerifyStatus.VERIFIED, checked_at=at,
                                                     tickets=[TicketCheck(flights=[], found=True, chosen=q)]))
        return flights_text(o)
    save("2038-01-15", "2038-01-17", 285, NOW)
    flights = save("2038-01-08", "2038-01-10", 260, NOW)
    save("2038-01-22", "2038-01-24", 260, NOW + timedelta(days=5))
    store.record_alert(f"deal:t:{flights}", "deal", "t", 260, "✈️ t: $260", NOW + timedelta(minutes=1))
    services.date_old_alerts(store, "t")
    services.date_old_alerts(store, "t")  # nothing left to do
    assert [r["key"] for r in store.recent_alerts()] == [f"deal:t:{option_key('2038-01-08', '2038-01-10', flights)}"]
    n = Capture()
    checks = [{"key": flights, "price": p, "fares": "Delta Main", "depart": a, "ret": b}
              for p, a, b in ((260, "2038-01-08", "2038-01-10"), (285, "2038-01-15", "2038-01-17"))]
    AlertEngine(store, n).process("t", checks=checks, beat=300, target=None, failures=[], now=NOW)
    assert len(n.sent) == 1 and "$285" in n.sent[0].title and "choices" not in n.sent[0].title
