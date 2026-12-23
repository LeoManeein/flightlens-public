"""Parsing tests against Fli-shaped responses with invented fares (tests/fixtures)."""
import json
from datetime import datetime
from pathlib import Path

from fli.models.google_flights.base import FlightResult

from flightlens.models import Freshness, SellerConfidence, Ticketing
from flightlens.providers.fli_provider import offer_from_fli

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
