from __future__ import annotations

import heapq

from flightlens.models import CashOffer, Ticketing


def combine_one_ways(outs: list[CashOffer], rets: list[CashOffer], limit: int = 10) -> list[CashOffer]:
    """Cheapest outbound×return pairs of separately ticketed one-ways."""
    pairs = heapq.nsmallest(limit, ((o, r) for o in outs for r in rets), key=lambda p: p[0].price + p[1].price)
    return [
        CashOffer(
            itineraries=o.itineraries + r.itineraries,
            price=round(o.price + r.price, 2),
            currency=o.currency,
            ticketing=Ticketing.SEPARATE_TICKETS,
            provider=o.provider if o.provider == r.provider else f"{o.provider}+{r.provider}",
            observed_at=min(o.observed_at, r.observed_at),
            freshness=o.freshness,
        )
        for o, r in pairs
    ]
