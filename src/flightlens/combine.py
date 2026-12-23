from __future__ import annotations

import heapq
from collections.abc import Callable

from flightlens.models import CashOffer, Freshness, Itinerary, Ticketing


def combine_one_ways(outs: list[CashOffer], rets: list[CashOffer], limit: int = 10,
                     cost: Callable[[list[Itinerary], float], float] | None = None) -> list[CashOffer]:
    """Cheapest outbound×return pairs of separately ticketed one-ways. With `cost` (what options are ranked by),
    the `limit` best by that too, so a dearer pair that ranks higher isn't cut before ranking."""
    pairs = heapq.nsmallest(limit, ((o, r) for o in outs for r in rets), key=lambda p: p[0].price + p[1].price)
    if cost:
        kept = {(id(o), id(r)) for o, r in pairs}
        best = heapq.nsmallest(limit, ((o, r) for o in outs for r in rets),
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
