"""Confirm who sells a shortlisted option, at what price, with which fare and baggage.

Uses SerpApi's Google Flights booking options: each seller row says whether it is the airline,
the fare brand (e.g. Saver / Main) and that fare's baggage allowance.
"""
from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from flightlens.filters import Evaluation
from flightlens.models import CarryOn, CashOffer, Itinerary, SellerConfidence, Ticketing
from flightlens.verify.serpapi import WHOLE_LIST, SerpApiClient, SerpApiError, asked_at, carry_on_from_baggage, flight_code, listed


class VerifyStatus(StrEnum):
    VERIFIED = "verified"                      # every ticket has an airline-direct fare meeting the rules
    NO_QUALIFYING_FARE = "no_qualifying_fare"  # found, but no airline-direct fare (with carry-on, if required)
    NOT_FOUND = "not_found"                    # SerpApi's results didn't include these exact flights
    SOURCE_ERROR = "source_error"              # request failed / budget hit — unknown


class FareQuote(BaseModel):
    seller: str
    airline_direct: bool
    price: float
    fare_name: str | None = None
    carry_on: CarryOn
    baggage: list[str] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)
    book: str | None = None  # an airline's own fares: what Google's redirect needs to open this fare on the airline's site


class TicketCheck(BaseModel):
    flights: list[str]
    found: bool
    quotes: list[FareQuote] = Field(default_factory=list)
    chosen: FareQuote | None = None
    priced_at: datetime | None = None  # when the sellers were asked; earlier than the check when a saved answer was reused

    @property
    def cheapest_third_party(self) -> FareQuote | None:
        return min((q for q in self.quotes if not q.airline_direct), key=lambda q: q.price, default=None)


class Verification(BaseModel):
    offer: CashOffer
    status: VerifyStatus
    tickets: list[TicketCheck] = Field(default_factory=list)
    calls: int = 0
    error: str | None = None
    checked_at: datetime = Field(default_factory=datetime.now)
    # Chosen by hand, and not what a run would have found: dearer than the best, or against the trip's rules. Neither says what the
    # trip costs (services.best_known, summary.airline_prices).
    picked: bool = False
    breaks: bool = False

    @property
    def priced_at(self) -> datetime:
        """How old the price is: the oldest answer it is made of."""
        return min([self.checked_at, *(t.priced_at for t in self.tickets if t.priced_at)])

    @property
    def price(self) -> float | None:
        if self.status != VerifyStatus.VERIFIED:
            return None
        return round(sum(t.chosen.price for t in self.tickets), 2)

    @property
    def carry_on(self) -> CarryOn:
        if self.status != VerifyStatus.VERIFIED:
            return CarryOn.UNKNOWN
        order = [CarryOn.INCLUDED, CarryOn.UNKNOWN, CarryOn.EXCLUDED]
        return max((t.chosen.carry_on for t in self.tickets), key=order.index)

    @property
    def verified_offer(self) -> CashOffer | None:
        if self.status != VerifyStatus.VERIFIED:
            return None
        sellers = " + ".join(dict.fromkeys(t.chosen.seller for t in self.tickets))
        return self.offer.model_copy(update={"price": self.price, "seller": SellerConfidence.AIRLINE_SELLER_QUOTED,
                                             "seller_name": sellers, "observed_at": self.checked_at})

    @property
    def fares(self) -> str:
        def name(q: FareQuote) -> str:  # some fare names already start with the airline: "Delta Main Basic"
            fare = q.fare_name or ""
            return fare if fare.lower().startswith(q.seller.lower()) else f"{q.seller} {fare}".strip()
        return " + ".join(name(t.chosen) for t in self.tickets if t.chosen)


def calls_needed(offer: CashOffer) -> int:
    if offer.ticketing == Ticketing.SINGLE_TICKET and len(offer.itineraries) == 2:
        return 3
    return 2 * len(offer.itineraries)


def select_candidates(evals: list[Evaluation], limit: int, max_calls: int,
                      priority: list[Evaluation] | None = None) -> list[Evaluation]:
    """Watched options first (always, if the budget allows; they don't count toward `limit`), then the
    best-value unique options that pass, or fail only on the carry-on rules table, within budget."""
    priority = priority or []
    eligible = [e for e in evals if e.passes or (e.carry_on_blocked and len(e.reasons) == 1)]
    seen, out, budget = set(), [], max_calls
    for e in priority:
        k = (e.offer.key, e.offer.ticketing)
        if k not in seen and calls_needed(e.offer) <= budget:
            seen.add(k)
            budget -= calls_needed(e.offer)
            out.append(e)
    limit += len(out)
    for e in sorted(eligible, key=lambda e: (e.rank_cost, e.offer.price)):
        k = (e.offer.key, e.offer.ticketing)
        if k in seen:
            continue
        seen.add(k)
        cost = calls_needed(e.offer)
        if cost > budget:
            continue
        budget -= cost
        out.append(e)
        if len(out) == limit:
            break
    return out


def select_categories(groups: list[list[Evaluation]], limit: int, max_calls: int,
                      priority: list[Evaluation] | None = None) -> list[Evaluation]:
    """Pick watched options first, then alternate categories within a shared call budget."""
    queues = [sorted((e for e in group if e.passes or (e.carry_on_blocked and len(e.reasons) == 1)),
                     key=lambda e: (e.rank_cost, e.offer.price)) for group in groups]
    selected, seen = [], set()
    budget = max_calls
    for e in priority or []:
        key = (e.offer.key, e.offer.ticketing)
        if key not in seen and calls_needed(e.offer) <= budget:
            seen.add(key)
            selected.append(e)
            budget -= calls_needed(e.offer)
    count = 0
    while any(queues) and count < limit:
        for queue in queues:
            while queue and count < limit:
                e = queue.pop(0)
                key = (e.offer.key, e.offer.ticketing)
                if key in seen or calls_needed(e.offer) > budget:
                    continue
                seen.add(key)
                selected.append(e)
                budget -= calls_needed(e.offer)
                count += 1
                break
    return selected


def _match(rows: list[dict], it: Itinerary) -> dict | None:
    codes = [s.code for s in it.segments]
    dep = it.depart.strftime("%Y-%m-%d %H:%M")
    for r in rows:
        fl = r.get("flights") or []
        if [flight_code(f.get("flight_number", "")) for f in fl] == codes and fl[0]["departure_airport"].get("time") == dep:
            return r
    return None


REDIRECT = "https://www.google.com/travel/clk/f"


def _book(t: dict) -> str | None:
    """Only Google's own redirect, and only its one token: this is sent from the browser."""
    request = t.get("booking_request") or {}
    data = str(request.get("post_data") or "")
    return data[2:] if t.get("airline") and request.get("url") == REDIRECT and data.startswith("u=") and "&" not in data else None


def _quotes(data: dict) -> list[FareQuote]:
    default_bags = (data.get("baggage_prices") or {}).get("together") or []
    out = []
    for opt in data.get("booking_options") or []:
        t = opt.get("together")
        if not t or t.get("price") is None:
            continue  # departing/returning-only rows (Google splitting tickets) are skipped
        bags = t.get("baggage_prices") or default_bags
        out.append(FareQuote(seller=t.get("book_with") or "?", airline_direct=bool(t.get("airline")), price=float(t["price"]),
                             fare_name=t.get("option_title"), carry_on=carry_on_from_baggage(bags), baggage=bags,
                             conditions=t.get("extensions") or [], book=_book(t)))
    return out


def _choose(quotes: list[FareQuote], carry_on_required: bool) -> FareQuote | None:
    direct = sorted((q for q in quotes if q.airline_direct), key=lambda q: q.price)
    if not carry_on_required:
        return direct[0] if direct else None
    for wanted in (CarryOn.INCLUDED, CarryOn.UNKNOWN):
        if q := next((q for q in direct if q.carry_on == wanted), None):
            return q
    return None


def _priced(codes: list[str], data: dict, carry_on_required: bool) -> TicketCheck:
    quotes = _quotes(data)
    chosen = _choose(quotes, carry_on_required)
    # Several kB each, so only the fare that is used keeps its link.
    return TicketCheck(flights=codes, found=True, quotes=[q.model_copy(update={"book": None}) for q in quotes],
                       chosen=chosen, priced_at=asked_at(data))


def _base(it: Itinerary) -> dict:
    # Never with `stops`: together with `show_hidden` it made SerpApi return nothing for some dates (2026-12-05).
    return {"departure_id": it.origin, "arrival_id": it.destination, "outbound_date": it.depart.date().isoformat()}


def _find(c: SerpApiClient, it: Itinerary, **params) -> dict | None:
    """The search row of this flight: from an answer already paid for, or from the list that is sure to have it."""
    lists = [WHOLE_LIST, {}] if it.stops else [{}, WHOLE_LIST]
    for which in lists:
        if (paid := c.cached(**params, **which)) and (row := _match(listed(paid), it)):
            c.cache_hits += 1
            return row
    rows, fresh = listed(c.flights(**params, **lists[0])), False
    if not rows:
        # SerpApi caches Google's occasional empty answer for ~1h; a fresh retry usually succeeds (seen 2026-12-05).
        rows, fresh = listed(c.flights(**params, no_cache="true")), True
    row = _match(rows, it)
    if not rows or fresh and it.stops and not row:  # the retry has only the first page, so it proves nothing about this flight
        raise SerpApiError("SerpApi returned no flights for a route the search provider just listed — likely transient")
    return row


def _check_one_way(c: SerpApiClient, it: Itinerary, carry_on_required: bool) -> TicketCheck:
    params = {**_base(it), "type": "2"}
    codes = [s.code for s in it.segments]
    row = _find(c, it, **params)
    if not row or not row.get("booking_token"):
        return TicketCheck(flights=codes, found=False)
    return _priced(codes, c.flights(**params, booking_token=row["booking_token"]), carry_on_required)


def _check_round_trip(c: SerpApiClient, out: Itinerary, ret: Itinerary, carry_on_required: bool) -> TicketCheck:
    # Coming home to, or leaving from, another airport than on the way out is found only when both are asked for.
    ends = {"departure_id": ",".join(dict.fromkeys([out.origin, ret.destination])),
            "arrival_id": ",".join(dict.fromkeys([out.destination, ret.origin]))}
    params = {**_base(out), **ends, "type": "1", "return_date": ret.depart.date().isoformat()}
    codes = [s.code for s in out.segments + ret.segments]
    o_row = _find(c, out, **params)
    if not o_row or not o_row.get("departure_token"):
        return TicketCheck(flights=codes, found=False)
    r_row = _find(c, ret, **params, departure_token=o_row["departure_token"])
    if not r_row or not r_row.get("booking_token"):
        return TicketCheck(flights=codes, found=False)
    return _priced(codes, c.flights(**params, booking_token=r_row["booking_token"]), carry_on_required)


def verify_offer(offer: CashOffer, client: SerpApiClient, carry_on_required: bool,
                 cache: dict | None = None) -> Verification:
    """`cache` (shared across calls) reuses ticket checks so the same flights aren't paid for twice."""
    cache = {} if cache is None else cache
    start = client.calls
    tickets: list[TicketCheck] = []

    def cached(key, fn):
        if key not in cache:
            cache[key] = fn()
        return cache[key]

    try:
        if offer.ticketing == Ticketing.SINGLE_TICKET and len(offer.itineraries) == 2:
            out, ret = offer.itineraries
            tickets.append(cached(("rt", out.key, ret.key, carry_on_required),
                                  lambda: _check_round_trip(client, out, ret, carry_on_required)))
        else:
            for it in offer.itineraries:
                t = cached(("ow", it.key, carry_on_required), lambda it=it: _check_one_way(client, it, carry_on_required))
                tickets.append(t)
                if not t.found:
                    break
    except SerpApiError as e:
        return Verification(offer=offer, status=VerifyStatus.SOURCE_ERROR, tickets=tickets,
                            calls=client.calls - start, error=str(e))
    if not all(t.found for t in tickets):
        status = VerifyStatus.NOT_FOUND
    elif all(t.chosen for t in tickets):
        status = VerifyStatus.VERIFIED
    else:
        status = VerifyStatus.NO_QUALIFYING_FARE
    return Verification(offer=offer, status=status, tickets=tickets, calls=client.calls - start)
