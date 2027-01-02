"""One plan of a trip with several stops, picked on its page: to confirm with the airlines, or to watch. What is watched is the
exact flights, kept as they were picked (`Store.watch_plan`), and found again in each search by number, day and airports."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from flightlens.models import CashOffer, Itinerary
from flightlens.tour import Chosen, Flight, Hop, Plan, TourPrices, _covers, searches


def picked(prices: TourPrices, plan: str, tickets: list[str], today: date) -> Chosen | None:
    """The plan someone has on their screen, or None once the latest search has other flights for it, or it can't be flown."""
    found = next((p for p in prices.plans if p.id == plan), None)
    if not prices.now or not found or found.leave < today:
        return None
    c = prices.choose(prices.now, found, set(tickets))
    return c if c.price is not None and not c.conflict and {f.offer.key for f in c.tickets} == set(tickets) != set() else None


@dataclass
class Ticket:
    offer: CashOffer        # as it was picked
    flight: Flight | None   # as it is in the latest search
    state: str              # ok | empty (not listed) | failed | limited | new | left_out (the trip doesn't search its day any more)


@dataclass
class Watched:
    since: str
    tickets: list[Ticket]
    plan: Plan | None       # None: the trip has changed, and these flights are no longer a way to do it
    picks: list[str | None]  # the flight of each leg, None where there is none to pick
    chosen: Chosen | None   # None unless every flight is in the latest search
    left: bool              # it has started
    hops: frozenset[Hop] = frozenset()  # the searches it needs, as one-way flights

    @property
    def price(self) -> float | None:
        return self.chosen.price if self.chosen and not self.chosen.conflict else None

    @property
    def confirmed(self) -> bool:
        return self.price is not None and all(f.confirmed for f in self.chosen.tickets)


def same(a: CashOffer, b: CashOffer) -> bool:
    """The same flights, though their times may have moved a little."""
    def what(o: CashOffer) -> list[tuple]:
        return [(it.origin, it.destination, it.depart.date(), [s.code for s in it.segments]) for it in o.itineraries]
    return what(a) == what(b)


def _flown(offers: list[CashOffer]) -> list[tuple[Itinerary, int]]:
    """Every flight with the number of its ticket, in the order they leave."""
    return sorted(((it, n) for n, o in enumerate(offers) for it in o.itineraries), key=lambda x: x[0].depart)


def _plan(prices: TourPrices, offers: list[CashOffer]) -> tuple[Plan, list[int | None]] | None:
    """The plan these flights are, and the number of each leg's ticket."""
    flown = _flown(offers)

    def flies(hop: Hop, it: Itinerary) -> bool:
        return hop.day == it.depart.date() and it.origin in hop.frm.split(",") and it.destination in hop.to.split(",")
    for plan, (legs, _) in prices.every.items():
        hops = [h for _, h, _ in legs if h]
        if len(hops) == len(flown) and all(flies(h, it) for h, (it, _) in zip(hops, flown, strict=True)):
            numbers = iter(n for _, n in flown)
            return plan, [next(numbers) if h else None for _, h, _ in legs]
    return None


def follow(prices: TourPrices, offers: list[CashOffer], since: str, today: date) -> Watched:
    """A watched plan in the latest search, at the prices it has now."""
    need, found = searches(prices.trip, today), prices.options(prices.now) if prices.now else {}
    left = _flown(offers)[0][0].depart.date() < today

    def ticket(o: CashOffer) -> Ticket:
        hops = [h for h in found if _covers(h, o)]
        if not left and not any(_covers(h, o) for h in need):
            return Ticket(o, None, "left_out")
        f = min((f for h in hops for f in found[h] if same(f.offer, o)), key=lambda f: f.price, default=None)
        states = {prices.now.state(h, found[h]) for h in hops}
        why = next((s for s in ("failed", "limited") if s in states), "empty" if hops else "new")
        return Ticket(o, f, "ok" if f else why)
    tickets = [ticket(o) for o in offers]
    at = _plan(prices, offers)
    if not at:
        return Watched(since, tickets, None, [], None, left)
    picks = [None if n is None else tickets[n].flight and tickets[n].flight.offer.key for n in at[1]]
    chosen = prices.choose(prices.now, at[0], {t.flight.offer.key for t in tickets}) if all(t.flight for t in tickets) else None
    return Watched(since, tickets, at[0], picks, chosen, left, frozenset(h for _, h, _ in prices.legs(at[0])[0] if h))
