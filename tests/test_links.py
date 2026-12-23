from conftest import itin, offer, seg
from test_watch import winner_offer

from flightlens.links import booking_links
from flightlens.models import Ticketing


def test_separate_tickets_get_one_google_flights_link_per_ticket():
    links = booking_links(winner_offer())
    assert [lk["label"] for lk in links] == ["BOS→DEN Jan 15 (WS100 WS200)", "DEN→BOS Jan 18 (AC300 AC400)"]
    assert all(lk["url"].startswith("https://www.google.com/travel/flights/booking?tfs=") for lk in links)
    assert links[0]["url"] != links[1]["url"]
    assert booking_links(winner_offer()) == links  # deterministic: same flights, same URL


def test_single_ticket_round_trip_gets_one_link():
    rt = offer(itin(seg("DL1", "BOS", "DEN", "2038-01-15T07:00", "2038-01-15T12:00")),
               itin(seg("DL2", "DEN", "BOS", "2038-01-18T09:00", "2038-01-18T18:00")), price=600, ticketing=Ticketing.SINGLE_TICKET)
    links = booking_links(rt)
    assert len(links) == 1 and links[0]["label"] == "Round trip BOS⇄DEN (DL1 / DL2)"
