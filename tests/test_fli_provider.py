"""Parsing tests against Fli-shaped responses with invented fares (tests/fixtures)."""
import json
from datetime import date, datetime
from pathlib import Path

import pytest
from fli.models.google_flights.base import FlightResult

from flightlens.models import Freshness, SearchStatus, SellerConfidence, Ticketing
from flightlens.providers.fli_provider import FliProvider, Pacer, offer_from_fli

FIX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 4, 21, 0)


def load(name):
    return json.loads((FIX / name).read_text())


def test_one_way_result_maps_to_offer_with_iata_codes_and_local_times():
    raw = load("fli_oneway_bos_den.json")[0]
    o = offer_from_fli([FlightResult.model_validate(raw)], observed_at=NOW)
    it = o.itineraries[0]
    assert [s.code for s in it.segments] == ["WS100", "WS200"]
    assert (it.origin, it.destination, it.stops) == ("BOS", "DEN", 1)
    assert it.depart == datetime(2038, 1, 8, 8, 15)
    assert o.price == 210.0 and o.ticketing == Ticketing.SINGLE_TICKET
    assert o.freshness == Freshness.LIVE_SEARCH and o.seller == SellerConfidence.UNKNOWN
    assert o.provider == "fli"


def test_round_trip_price_is_taken_from_the_return_row_which_carries_the_total():
    out_raw, ret_raw = load("fli_roundtrip_bos_den.json")[0]
    o = offer_from_fli([FlightResult.model_validate(out_raw), FlightResult.model_validate(ret_raw)], observed_at=NOW)
    assert len(o.itineraries) == 2
    assert o.itineraries[1].origin == "DEN"
    assert o.price == 410.0


def test_searches_pin_usd_us_english_so_server_location_cannot_change_prices():
    from datetime import date

    from flightlens.providers.fli_provider import FliProvider

    seen = {}

    class Client:
        def search(self, filters, **kw):
            seen.update(kw)
            return []

    FliProvider(client=Client()).search_one_way("BOS", "DEN", date(2038, 1, 15), max_stops=1)
    assert seen == {"currency": "USD", "country": "US", "language": "en"}


class FakeClock:
    def __init__(self):
        self.now, self.slept = 0.0, []

    def time(self):
        return self.now

    def sleep(self, s):
        self.slept.append(s)
        self.now += s


def test_pacer_spaces_requests_so_google_does_not_throttle_a_burst():
    from flightlens.providers.fli_provider import Pacer

    c = FakeClock()
    p = Pacer(min_gap=2, max_gap=4, clock=c.time, sleep=c.sleep, rand=lambda a, b: 3)
    p.wait()                      # first request goes straight out
    c.now += 1                    # the request itself took 1 s
    p.wait()                      # waits out the rest of the 3 s gap
    c.now += 10                   # a long gap already passed: no extra wait
    p.wait()
    assert c.slept == [2]


def test_every_provider_search_waits_on_the_pacer():
    from datetime import date

    from flightlens.providers.fli_provider import FliProvider

    waits = []

    class Client:
        def search(self, filters, **kw):
            raise RuntimeError("boom")  # failures are paced too: retries must not burst

    class P:
        def wait(self):
            waits.append(1)

    prov = FliProvider(client=Client(), pacer=P())
    prov.search_one_way("BOS", "DEN", date(2038, 1, 15), max_stops=1)
    prov.search_round_trip("BOS", "DEN", date(2038, 1, 15), date(2038, 1, 18), max_stops=1)
    assert len(waits) == 2


ERROR_ANSWER = '[13,null,[["type.googleapis.com/travel.frontend.flights.ErrorResponse",[[null,[[]],0,"x","y"],0]]]]'


FULL_LENGTH_EMPTY_LIST = json.dumps([None] * 3 + [[]] + [None] * 27)  # as long as real results, but Fli can't read it


@pytest.mark.parametrize("data", [ERROR_ANSWER, "[]", FULL_LENGTH_EMPTY_LIST])
def test_a_google_error_sent_as_results_is_retried_and_named(monkeypatch, data):
    """Seen live 2026-12-23: a blank answer arrived where results go, so Fli skipped its retry and blamed a format change."""
    from fli.search import SearchFlights, _tfs

    class Page:
        url = "https://www.google.com/travel/flights"
        text = f"AF_initDataCallback({{key: 'ds:1', isError: true, hash: '2', data:{data}, sideChannel: {{}}}});"

        def raise_for_status(self):
            pass

    fetched = []

    class Client:
        def get(self, url, **kw):
            fetched.append(url)
            return Page()

    monkeypatch.setattr(_tfs, "_sleep", lambda s: None)
    search = SearchFlights()
    search.client = Client()
    out = FliProvider(search, Pacer(0, 0)).search_one_way("BOS", "MIA", date(2038, 1, 15), max_stops=0)
    assert out.status == SearchStatus.SOURCE_ERROR
    assert len(fetched) == _tfs.PAGE_FETCH_ATTEMPTS
    assert "Google didn't return results" in out.error
    assert f"Google sent: {json.dumps(json.loads(data))[:200]}" in out.error  # Discord and the dashboard show this text


def test_the_alert_shows_what_google_sent_when_a_return_lookup_fails(monkeypatch):
    """Return flights are looked up in Fli's worker threads; the answer must still reach the alert, within Discord's limit."""
    from fli.search import _tfs, flights

    from flightlens.alerts import AlertEngine

    class Answers:
        def get(self, url, **kw):
            data = json.dumps([13, None, [["ErrorResponse", "x" * 5000]]])
            return type("Page", (), {"url": url, "raise_for_status": lambda self: None,
                                     "text": f"AF_initDataCallback({{key: 'ds:1', data:{data}, sideChannel: {{}}}});"})()

    monkeypatch.setattr(_tfs, "_sleep", lambda s: None)
    search = flights.SearchFlights()
    search.client = Answers()
    outbound = [FlightResult.model_validate(r) for r in load("fli_oneway_bos_den.json")[:3]]
    real = search._fetch_flights
    monkeypatch.setattr(search, "_fetch_flights", lambda f, **kw: outbound if kw["capture_session"] else real(f, **kw))
    out = FliProvider(search, Pacer(0, 0)).search_round_trip("BOS", "DEN", date(2038, 1, 8), date(2038, 1, 10), max_stops=1)
    assert out.status == SearchStatus.SOURCE_ERROR

    class Store:
        def alert_state(self, key):
            return None

        def record_alert(self, *a):
            pass

    class Discord:
        def send(self, alert):
            self.text = "\n".join(alert.lines)
            return True

    discord = Discord()
    failure = f"round_trip {out.query}: {out.error}"
    AlertEngine(Store(), discord).process("trip", checks=[], beat=None, target=None, failures=[failure] * 6, now=NOW)
    assert discord.text.count('Google sent: [13, null, [["ErrorResponse"') == 5
    assert len(discord.text) < 4000  # longer alerts are cut off


# ---- the whole list, and only what was asked for -------------------------------------------------

def _pages(monkeypatch, answer):
    """A provider whose pages come from `answer(url, filters)` as Fli results."""
    from fli.search import flights
    urls = []
    p = FliProvider(pacer=Pacer(0, 0))
    real = p.client._fetch_flights

    def fetch(filters, **kw):
        monkeypatch.setattr(flights, "fetch_payload", lambda client, url: urls.append(url) or [None] * 4)
        real(filters, **kw)
        return answer(filters)
    monkeypatch.setattr(p.client, "_fetch_flights", fetch)
    return p, urls


def _row(frm, to, leaves, hours, price, number="1", currency="USD"):
    from datetime import timedelta

    from fli.models import Airline, Airport, FlightLeg
    at = datetime.fromisoformat(leaves)
    return FlightResult(price=price, currency=currency, duration=hours * 60, stops=0, legs=[FlightLeg(
        airline=Airline.DL, flight_number=number, departure_airport=Airport[frm], arrival_airport=Airport[to], departure_datetime=at,
        arrival_datetime=at + timedelta(hours=hours), duration=hours * 60)])


def test_every_page_asks_for_the_whole_list(monkeypatch):
    """Google's page has only about 9 flights until "View more flights" is pressed (2026-12-26: 9 of 126)."""
    from flightlens.providers.fli_provider import EVERY_FLIGHT
    there, home = _row("BOS", "DEN", "2038-01-08T08:00", 4, 200), _row("DEN", "BOS", "2038-01-10T08:00", 4, 300)
    p, urls = _pages(monkeypatch, lambda f: [home if f.flight_segments[0].selected_flight else there])
    assert len(p.search_round_trip("BOS", "DEN", date(2038, 1, 8), date(2038, 1, 10), max_stops=1).offers) == 1
    p.search_one_way("BOS", "DEN", date(2038, 1, 8), max_stops=1)
    assert len(urls) == 3 and all(u.endswith(f"&{EVERY_FLIGHT}") for u in urls)


def test_return_flights_are_looked_up_for_departures_that_fit_the_rules(monkeypatch):
    """The cheapest five were all too long, so the round trip that fits was never priced."""
    from flightlens.config import TripPrefs
    long = [_row("BOS", "DEN", f"2038-01-08T0{n}:00", 14, 100 + n, str(n)) for n in range(1, 7)]
    fits = _row("BOS", "DEN", "2038-01-08T08:00", 4, 200, "77")
    home = _row("DEN", "BOS", "2038-01-10T08:00", 4, 300, "88")
    p, _ = _pages(monkeypatch, lambda f: [home] if f.flight_segments[0].selected_flight else [*long, fits])

    def numbers(prefs):
        out = p.search_round_trip("BOS", "DEN", date(2038, 1, 8), date(2038, 1, 10), max_stops=1, prefs=prefs)
        return {o.itineraries[0].segments[0].flight_number for o in out.offers}
    assert numbers(TripPrefs(max_duration_hours=6)) == {"77"}
    assert numbers(TripPrefs(max_duration_hours=2)) == {"1", "2", "3", "4", "5"}  # none fits: the cheapest show why


@pytest.mark.parametrize("day, hour, looked_up", [
    ("2038-01-08", 18, {"1", "2", "3", "4", "77"}),        # Friday, after work
    ("2038-01-08", 17, {"1", "2", "3", "4", "5"}),
    ("2038-01-09", 18, {"1", "2", "3", "4", "5"})])        # Saturday: no day off to save
def test_a_departure_after_work_is_always_priced_as_a_round_trip(monkeypatch, day, hour, looked_up):
    """It saves a day off, but is rarely one of the five cheapest, so its round-trip fare was never asked for."""
    early = [_row("BOS", "DEN", f"{day}T0{n}:00", 4, 100 + n, str(n)) for n in range(1, 7)]
    late = [_row("BOS", "DEN", f"{day}T{hour}:30", 4, 200, "77"), _row("BOS", "DEN", f"{day}T{hour}:45", 4, 210, "78")]
    home = _row("DEN", "BOS", "2038-01-12T08:00", 4, 300, "88")
    p, _ = _pages(monkeypatch, lambda f: [home] if f.flight_segments[0].selected_flight else [*early, *late])
    out = p.search_round_trip("BOS", "DEN", date.fromisoformat(day), date(2038, 1, 12), max_stops=1)
    assert {o.itineraries[0].segments[0].flight_number for o in out.offers} == looked_up


def test_a_flight_that_was_not_asked_for_is_never_shown(monkeypatch):
    good = _row("BOS", "DEN", "2038-01-08T08:00", 4, 200)
    wrong = [_row("BOS", "COS", "2038-01-08T08:00", 4, 90), _row("BOS", "DEN", "2038-01-09T08:00", 4, 80),
             _row("BOS", "DEN", "2038-01-08T09:00", 4, 70, currency="CAD")]
    p, _ = _pages(monkeypatch, lambda f: [*wrong, good])
    assert [o.price for o in p.search_one_way("BOS", "DEN", date(2038, 1, 8), max_stops=1).offers] == [200]
    p, _ = _pages(monkeypatch, lambda f: wrong)
    out = p.search_one_way("BOS", "DEN", date(2038, 1, 8), max_stops=1)
    assert out.status == SearchStatus.SOURCE_ERROR and "another route" in out.error  # unknown, not "no flights"


def test_a_list_cut_off_by_google_gets_the_nonstops_added(monkeypatch):
    """Google stops at the 300 cheapest, which left out dear nonstops from New York to London (2026-12-26)."""
    from fli.models import MaxStops
    from fli.search import SearchFlights
    cheap = [_row("BOS", "DEN", "2038-01-08T08:00", 9, 100, str(n)) for n in range(300)]
    nonstops, asked = [cheap[0], _row("BOS", "DEN", "2038-01-08T09:00", 4, 900, "9999")], []

    def fetch(self, filters, *, tracker, **kw):
        asked.append(filters.stops)
        rows = nonstops if filters.stops == MaxStops.NON_STOP else cheap
        tracker.record(len(rows))
        return rows
    monkeypatch.setattr(SearchFlights, "_fetch_flights", fetch)
    out = FliProvider(pacer=Pacer(0, 0)).search_one_way("BOS", "DEN", date(2038, 1, 8), max_stops=1)
    assert len(out.offers) == 301 and out.offers[-1].price == 900
    assert asked == [MaxStops.ONE_STOP_OR_FEWER, MaxStops.NON_STOP]
    asked.clear()
    FliProvider(pacer=Pacer(0, 0)).search_one_way("BOS", "DEN", date(2038, 1, 8), max_stops=0)
    assert asked == [MaxStops.NON_STOP]
