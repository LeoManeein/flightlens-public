from conftest import itin, offer, seg

from flightlens.combine import combine_one_ways
from flightlens.models import Ticketing


def test_combines_cheapest_one_ways_into_separate_ticket_round_trips():
    outs = [offer(itin(seg("DL1", "BOS", "DEN", "2038-01-08T07:00", "2038-01-08T12:00")), price=p) for p in (200, 150)]
    rets = [offer(itin(seg("AS2", "DEN", "BOS", "2038-01-10T08:00", "2038-01-10T18:00")), price=p) for p in (180, 120)]
    combos = combine_one_ways(outs, rets, limit=3)
    assert [c.price for c in combos] == [270, 320, 330]
    assert all(c.ticketing == Ticketing.SEPARATE_TICKETS for c in combos)
    assert len(combos[0].itineraries) == 2
