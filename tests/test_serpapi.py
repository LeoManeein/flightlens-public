"""Seller verification via SerpApi, driven through httpx.MockTransport with SerpApi-shaped responses (invented fares)."""
import json
from pathlib import Path

import httpx
import pytest
from conftest import itin, offer, seg

from flightlens.models import CarryOn, SellerConfidence, Ticketing
from flightlens.verify.serpapi import SerpApiClient, carry_on_from_baggage
from flightlens.verify.verifier import VerifyStatus, verify_offer

FIX = Path(__file__).parent / "fixtures"
SEARCH = json.loads((FIX / "serpapi_oneway_bos_den.json").read_text())
BOOKING = json.loads((FIX / "serpapi_booking_bos_den.json").read_text())
KEY = "sk-test-secret"


def client(handler, **kw) -> SerpApiClient:
    return SerpApiClient(KEY, http=httpx.Client(transport=httpx.MockTransport(handler)), **kw)


def fixture_handler(request: httpx.Request) -> httpx.Response:
    p = request.url.params
    assert p["api_key"] == KEY and p["engine"] == "google_flights"
    return httpx.Response(200, json=BOOKING if "booking_token" in p else SEARCH)


def alaska_one_way():
    return itin(seg("AS500", "BOS", "SLC", "2038-01-08T07:00", "2038-01-08T09:41"),
                seg("AS600", "SLC", "DEN", "2038-01-08T11:29", "2038-01-08T13:35"))


@pytest.mark.parametrize("bags,expected", [
    (["1 free carry-on", "1st checked bag: 45"], CarryOn.INCLUDED),
    (["Carry-on bag: 35"], CarryOn.EXCLUDED),
    (["No carry-on bag"], CarryOn.EXCLUDED),
    (["1st checked bag: 45"], CarryOn.UNKNOWN),
    ([], CarryOn.UNKNOWN),
])
def test_carry_on_parsed_from_fare_baggage(bags, expected):
    assert carry_on_from_baggage(bags) == expected


def test_one_way_picks_cheapest_airline_direct_fare_with_carry_on():
    v = verify_offer(offer(alaska_one_way(), price=270), client(fixture_handler), carry_on_required=True)
    assert v.status == VerifyStatus.VERIFIED and v.calls == 2
    t = v.tickets[0]
    assert (t.chosen.seller, t.chosen.price, t.chosen.fare_name) == ("Alaska", 250, "Saver")
    assert t.chosen.carry_on == CarryOn.INCLUDED
    assert t.cheapest_third_party.price == 265  # Farewell Travel, shown for context only
    o = v.verified_offer
    assert o.price == 250 and o.seller == SellerConfidence.AIRLINE_SELLER_QUOTED and o.seller_name == "Alaska"


def test_flight_absent_from_serpapi_results_is_not_found_not_error():
    missing = itin(seg("DL999", "BOS", "DEN", "2038-01-08T06:00", "2038-01-08T12:00"))
    v = verify_offer(offer(missing, price=300), client(fixture_handler), carry_on_required=True)
    assert v.status == VerifyStatus.NOT_FOUND and v.calls == 1 and v.verified_offer is None


def test_no_qualifying_fare_when_airline_fares_lack_carry_on():
    booking = json.loads(json.dumps(BOOKING))
    for o in booking["booking_options"]:
        o["together"]["baggage_prices"] = ["Carry-on bag: 35"]

    def handler(request):
        return httpx.Response(200, json=booking if "booking_token" in request.url.params else SEARCH)

    v = verify_offer(offer(alaska_one_way(), price=270), client(handler), carry_on_required=True)
    assert v.status == VerifyStatus.NO_QUALIFYING_FARE
    v2 = verify_offer(offer(alaska_one_way(), price=270), client(handler), carry_on_required=False)
    assert v2.status == VerifyStatus.VERIFIED and v2.tickets[0].chosen.price == 250


def _row(code, origin, dest, dep, arr, token_key, token):
    return {"flights": [{"flight_number": code, "departure_airport": {"id": origin, "time": dep},
                         "arrival_airport": {"id": dest, "time": arr}}], "price": 700, token_key: token}


def test_round_trip_follows_departure_then_booking_token():
    seen = []

    def handler(request):
        p = dict(request.url.params)
        seen.append({k: p.get(k) for k in ("type", "return_date", "departure_token", "booking_token")})
        if "booking_token" in p:
            assert p["booking_token"] == "BOOK-RET"
            return httpx.Response(200, json={"booking_options": [{"together": {
                "book_with": "Delta", "airline": True, "price": 512, "option_title": "Main Cabin",
                "baggage_prices": ["1 free carry-on"]}}]})
        if "departure_token" in p:
            return httpx.Response(200, json={"best_flights": [
                _row("DL 200", "DEN", "BOS", "2038-01-10 09:00", "2038-01-10 18:00", "booking_token", "BOOK-RET")]})
        return httpx.Response(200, json={"other_flights": [
            _row("DL 100", "BOS", "DEN", "2038-01-08 07:00", "2038-01-08 12:00", "departure_token", "DEP-1")]})

    rt = offer(itin(seg("DL100", "BOS", "DEN", "2038-01-08T07:00", "2038-01-08T12:00")),
               itin(seg("DL200", "DEN", "BOS", "2038-01-10T09:00", "2038-01-10T18:00")), price=600)
    v = verify_offer(rt, client(handler), carry_on_required=True)
    assert v.status == VerifyStatus.VERIFIED and v.calls == 3 and v.verified_offer.price == 512
    assert seen[0]["type"] == "1" and seen[0]["return_date"] == "2038-01-10"
    assert seen[1]["departure_token"] == "DEP-1"


def test_separate_tickets_are_each_checked_and_summed():
    both = offer(alaska_one_way(), alaska_one_way(), price=540, ticketing=Ticketing.SEPARATE_TICKETS)
    v = verify_offer(both, client(fixture_handler), carry_on_required=True)
    # identical flights on both tickets: the second check is served from the per-call cache
    assert v.calls == 2 and len(v.tickets) == 2 and v.verified_offer.price == 500


def test_http_errors_become_source_error_without_leaking_the_key():
    v = verify_offer(offer(alaska_one_way(), price=270), client(lambda r: httpx.Response(500, text="boom")),
                     carry_on_required=True)
    assert v.status == VerifyStatus.SOURCE_ERROR
    assert KEY not in (v.error or "") and "500" in v.error


def test_empty_serpapi_result_is_a_source_error_not_proof_of_absence():
    # Seen live 2026-12-05: a filtered query returned nothing for flights Fli had just listed.
    v = verify_offer(offer(alaska_one_way(), price=270),
                     client(lambda r: httpx.Response(200, json={"error": "Google Flights hasn't returned any results for this query."})),
                     carry_on_required=True)
    assert v.status == VerifyStatus.SOURCE_ERROR and "no flights" in v.error


def test_empty_result_is_retried_once_without_cache():
    seen = []

    def handler(request):
        p = dict(request.url.params)
        seen.append(p.get("no_cache"))
        if len(seen) == 1:
            return httpx.Response(200, json={"error": "Google Flights hasn't returned any results for this query."})
        return fixture_handler(request)

    v = verify_offer(offer(alaska_one_way(), price=270), client(handler), carry_on_required=True)
    assert v.status == VerifyStatus.VERIFIED and v.calls == 3 and seen[:2] == [None, "true"]


def test_queries_never_combine_stops_with_the_whole_list():
    params = []

    def handler(request):
        params.append(dict(request.url.params))
        return fixture_handler(request)

    verify_offer(offer(alaska_one_way(), price=270), client(handler), carry_on_required=True)
    assert all("stops" not in p for p in params)


def test_ticket_checks_are_shared_across_offers_via_cache():
    c, cache = client(fixture_handler), {}
    a = offer(alaska_one_way(), alaska_one_way(), price=540, ticketing=Ticketing.SEPARATE_TICKETS)
    b = offer(alaska_one_way(), price=270)
    verify_offer(a, c, carry_on_required=True, cache=cache)
    v = verify_offer(b, c, carry_on_required=True, cache=cache)
    assert c.calls == 2 and v.calls == 0 and v.status == VerifyStatus.VERIFIED


def test_call_budget_is_enforced():
    c = client(fixture_handler, max_calls=1)
    v = verify_offer(offer(alaska_one_way(), price=270), c, carry_on_required=True)
    assert v.status == VerifyStatus.SOURCE_ERROR and "budget" in v.error and c.calls == 1


# ---- the first page has every nonstop, the whole list has the flights with a stop -----------------

class Kept(dict):
    put = dict.__setitem__


def two_lists(asked, hidden_empty=False):
    """The first page has only the nonstop, the whole list only the flight with a stop (as when Google cuts it off)."""
    def handler(request):
        p = dict(request.url.params)
        if "booking_token" in p:
            return httpx.Response(200, json={"booking_options": [{"together": {"book_with": "Delta", "airline": True, "price": 200}}]})
        asked.append("whole" if "show_hidden" in p else "fresh" if "no_cache" in p else "first")
        whole = _row("DL 7", "BOS", "ORD", "2038-01-08 07:00", "2038-01-08 09:00", "booking_token", "B")
        whole["flights"] += _row("DL 8", "ORD", "DEN", "2038-01-08 10:00", "2038-01-08 12:00", "x", "x")["flights"]
        first = _row("DL 1", "BOS", "DEN", "2038-01-08 07:00", "2038-01-08 12:00", "booking_token", "B")
        rows = [first] if "show_hidden" not in p else [] if hidden_empty else [whole]
        return httpx.Response(200, json={"other_flights": rows})
    return handler


NONSTOP = itin(seg("DL1", "BOS", "DEN", "2038-01-08T07:00", "2038-01-08T12:00"))
ONE_STOP = itin(seg("DL7", "BOS", "ORD", "2038-01-08T07:00", "2038-01-08T09:00"),
                seg("DL8", "ORD", "DEN", "2038-01-08T10:00", "2038-01-08T12:00"))


def test_a_flight_with_a_stop_is_checked_against_the_whole_list():
    for flight, expected in ((ONE_STOP, ["whole"]), (NONSTOP, ["first"])):
        asked = []
        v = verify_offer(offer(flight, price=200), client(two_lists(asked)), carry_on_required=False)
        assert v.status == VerifyStatus.VERIFIED and asked == expected and v.calls == 2


def test_a_list_already_paid_for_is_used_whichever_it_is():
    from flightlens.verify.serpapi import WHOLE_LIST, SerpApiClient
    asked = []

    def everything(request):
        if "booking_token" in request.url.params:
            return two_lists([])(request)
        asked.append(1)
        return httpx.Response(200, json={"other_flights": [
            _row("DL 1", "BOS", "DEN", "2038-01-08 07:00", "2038-01-08 12:00", "booking_token", "B")]})
    c = SerpApiClient(KEY, http=httpx.Client(transport=httpx.MockTransport(everything)), cache=Kept())
    c.flights(departure_id="BOS", arrival_id="DEN", outbound_date="2038-01-08", type="2", **WHOLE_LIST)
    assert verify_offer(offer(NONSTOP, price=200), c, carry_on_required=False).status == VerifyStatus.VERIFIED
    assert len(asked) == 1


def test_a_flight_missing_from_the_short_retry_is_unknown_not_gone():
    asked = []
    v = verify_offer(offer(ONE_STOP, price=200), client(two_lists(asked, hidden_empty=True)), carry_on_required=False)
    assert asked == ["whole", "fresh"] and v.status == VerifyStatus.SOURCE_ERROR
