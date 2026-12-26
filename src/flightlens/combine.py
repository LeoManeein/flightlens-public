from __future__ import annotations

import heapq
from collections.abc import Callable

from flightlens.airports import same_city as in_same_city
from flightlens.models import CashOffer, Freshness, Itinerary, Ticketing, hours_there, lands_in_time


def combine_one_ways(outs: list[CashOffer], rets: list[CashOffer], limit: int = 10,
                     cost: Callable[[list[Itinerary], float], float] | None = None, same_home: bool = False,
                     same_city: bool = False, min_hours: float | None = None, flyable: bool = True) -> list[CashOffer]:
    """Cheapest outbound×return pairs of separately ticketed one-ways. With `cost` (what options are ranked by),
    the `limit` best by that too, so a dearer pair that ranks higher isn't cut before ranking. `same_home`: only pairs
    that return to the airport they left from. `same_city`: only pairs that fly home from the city they landed in.
    `min_hours`: only pairs that leave at least that long there. Pairs that fly home before landing are left out, unless
    `flyable` is off."""
    # A full list can be 300 flights each way, so go through the pairs once.
    tickets = [(o, r) for o in outs for r in rets
               if (not same_home or o.itineraries[0].origin == r.itineraries[-1].destination)
               and (not same_city or in_same_city(o.itineraries[-1].destination, r.itineraries[0].origin))
               and (not flyable or lands_in_time(o.itineraries[-1], r.itineraries[0]))
               and (not min_hours or hours_there(o.itineraries[-1], r.itineraries[0]) >= min_hours)]
    pairs = heapq.nsmallest(limit, tickets, key=lambda p: p[0].price + p[1].price)
    if cost:
        kept = {(id(o), id(r)) for o, r in pairs}
        best = heapq.nsmallest(limit, tickets,
                               key=lambda p: cost(p[0].itineraries + p[1].itineraries, p[0].price + p[1].price))
        pairs += [(o, r) for o, r in best if (id(o), id(r)) not in kept]
    return [
        CashOffer(
            itineraries=o.itineraries + r.itineraries,
            price=round(o.price + r.price, 2),
            currency=o.currency,
            ticketing=Ticketing.SEPARATE_TICKETS,
            provider=o.provider if o.provider == r.provider else f"{o.provider}+{r.provider}",
            observed_at=min(o.observed_at, r.observed_at),
            freshness=Freshness.CACHED if Freshness.CACHED in (o.freshness, r.freshness) else o.freshness,
        )
        for o, r in pairs
    ]
