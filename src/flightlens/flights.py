"""The flights for one choice of dates: departing and return flights to pick from, and what a picked pair has cost in each
search. From stored results only: nothing here searches or spends.

Prices are for the round trip. A pair costs the lower of what the search listed for it and its two one-way tickets.
A price from an earlier search is always kept apart from today's (`was`), never shown as current."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime

from flightlens import services
from flightlens.carry_on import CarryOnRules
from flightlens.combine import combine_one_ways
from flightlens.config import TripConfig
from flightlens.filters import Evaluation, evaluate_offer
from flightlens.models import CarryOn, CashOffer, Itinerary, Ticketing, lands_in_time
from flightlens.storage import Store
from flightlens.workdays import WorkCalendar

FITS, FARE, BREAKS = 0, 1, 2  # meets every rule; only the lowest fare lacks a carry-on; breaks another rule
GROUPS = ("fits", "fare", "breaks")


def split_key(key: str) -> tuple[str, str]:
    out, back = key.split(" || ")
    return out, back


def _raw_key(offer: dict) -> str:
    """`CashOffer.key` straight from the saved JSON: a long history is thousands of offers."""
    return " || ".join("|".join(f"{s['carrier']}{s['flight_number']}@{s['depart'][:16]}" for s in it["segments"])
                       for it in offer["itineraries"])


def group(e: Evaluation) -> int:
    return FITS if e.passes else FARE if e.carry_on_blocked and len(e.reasons) == 1 else BREAKS


@dataclass
class Run:
    id: int
    at: str
    status: str
    errors: bool
    saved: dict[str, dict[str, float]] = field(default_factory=dict)  # pair → ticketing → lowest price
    legs: dict[str, float] = field(default_factory=dict)              # one-way prices; searches before 2026-12-25 have none
    sides: tuple[set[str], set[str]] = field(default_factory=lambda: (set(), set()))  # the keys of `legs`: departing, returning
    best: str | None = None                                           # the pair the search ranked first

    def price(self, out: str, back: str) -> float | None:
        prices = list(self.saved.get(f"{out} || {back}", {}).values())
        if out in self.legs and back in self.legs:
            prices.append(round(self.legs[out] + self.legs[back], 2))
        return min(prices, default=None)


class Flights:
    def __init__(self, s: Store, trip: TripConfig, rules: CarryOnRules, cal: WorkCalendar, depart: date, ret: date,
                 leave: str | None = None):
        self.s, self.trip, self.rules, self.cal, self.leave = s, trip, rules, cal, leave
        self.dates = depart.isoformat(), ret.isoformat()
        self.its: dict[str, Itinerary] = {}
        self.fit: dict[tuple[str, str], int] = {}
        self.runs = self._runs()
        self.now = self.runs[-1] if self.runs else None
        self.offers: dict[str, list[CashOffer]] = {}  # what the latest search listed for each pair
        self.singles: tuple[dict[str, CashOffer], dict[str, CashOffer]] = ({}, {})
        if self.now:
            self._load_latest()

    # ---- reading what is stored ----------------------------------------------------------------
    def _runs(self) -> list[Run]:
        among = json.dumps(self.s.runs_for(self.trip))
        runs = {r["id"]: Run(r["id"], r["started_at"], r["status"], bool(json.loads(r["errors"] or "[]"))) for r in self.s.db.execute(
            "SELECT r.id, r.started_at, p.status, p.errors FROM runs r JOIN pair_results p ON p.run_id = r.id "
            "WHERE p.depart = ? AND p.ret = ? AND r.id IN (SELECT value FROM json_each(?)) ORDER BY r.id", (*self.dates, among))}
        inside = json.dumps(list(runs))
        raw: dict[str, dict] = {}
        for r in self.s.db.execute("SELECT run_id, price, ticketing, passes, offer FROM offers WHERE depart = ? AND ret = ? "
                                   "AND run_id IN (SELECT value FROM json_each(?)) ORDER BY rowid", (*self.dates, inside)):
            offer = json.loads(r["offer"])
            if self.leave and offer["itineraries"][0]["segments"][0]["origin"] != self.leave:
                continue
            key, run = _raw_key(offer), runs[r["run_id"]]
            for k, it in zip(split_key(key), offer["itineraries"], strict=True):
                raw[k] = it
            prices = run.saved.setdefault(key, {})
            prices[r["ticketing"]] = min(r["price"], prices.get(r["ticketing"], r["price"]))
            if run.best is None and r["passes"]:  # saved in the order the search ranked them
                run.best = key
        self.its = {k: Itinerary.model_validate(it) for k, it in raw.items()}
        legs = self.s.db.execute("SELECT run_id, depart, key, price FROM leg_prices WHERE depart IN (?, ?) "
                                 "AND run_id IN (SELECT value FROM json_each(?))", (*self.dates, inside)).fetchall()
        for r in self.s.db.execute("SELECT key, body FROM itineraries WHERE key IN (SELECT value FROM json_each(?))",
                                   (json.dumps(list({r["key"] for r in legs})),)):
            self.its[r["key"]] = Itinerary.model_validate_json(r["body"])
        for r in legs:
            side = self._side(r["key"], r["depart"])
            if side is not None:
                runs[r["run_id"]].legs[r["key"]] = r["price"]
                runs[r["run_id"]].sides[side].add(r["key"])
        return list(runs.values())

    def _side(self, key: str, depart: str) -> int | None:
        """0: a departing flight for these dates. 1: a return. None: neither, or from another airport than the chosen one."""
        origin = self.its[key].origin
        side = 0 if origin in self.trip.origins else 1
        return None if depart != self.dates[side] or (side == 0 and self.leave and origin != self.leave) else side

    def _load_latest(self) -> None:
        for r in self.s.db.execute("SELECT offer FROM offers WHERE run_id = ? AND depart = ? AND ret = ? ORDER BY price",
                                   (self.now.id, *self.dates)):
            o = CashOffer.model_validate_json(r["offer"])
            if not self.leave or o.itineraries[0].origin == self.leave:
                same = self.offers.setdefault(o.key, [])
                if o.ticketing not in {x.ticketing for x in same}:
                    same.append(o)
        for r in self.s.db.execute("SELECT * FROM leg_prices WHERE run_id = ? AND depart IN (?, ?) ORDER BY price",
                                   (self.now.id, *self.dates)):
            side = self._side(r["key"], r["depart"])
            if side is None:
                continue
            self.singles[side][r["key"]] = CashOffer(
                itineraries=[self.its[r["key"]]], price=r["price"], ticketing=Ticketing.SEPARATE_TICKETS, provider=r["provider"],
                observed_at=r["observed_at"], freshness=r["freshness"])

    def _price(self, run: Run, out: str, back: str) -> float | None:
        """What a pair cost in one search. A return that leaves before the first flight lands makes no trip."""
        return run.price(out, back) if lands_in_time(self.its[out], self.its[back]) else None

    def _fits(self, out: str, back: str) -> bool:
        """Whether the pair meets today's rules, a pricier fare for the carry-on aside."""
        if (out, back) not in self.fit:
            self.fit[out, back] = group(self.evaluate(CashOffer(
                itineraries=[self.its[out], self.its[back]], price=0, ticketing=Ticketing.SEPARATE_TICKETS, provider="",
                observed_at=datetime.min, freshness="live_search")))
        return self.fit[out, back] != BREAKS

    # ---- one pair --------------------------------------------------------------------------------
    def tickets(self, out: str, back: str) -> list[CashOffer]:
        """Every way to buy these two flights today, cheapest first."""
        found = list(self.offers.get(f"{out} || {back}", []))
        a, b = self.singles[0].get(out), self.singles[1].get(back)
        if a and b and not any(o.ticketing == Ticketing.SEPARATE_TICKETS for o in found):
            found += combine_one_ways([a], [b], limit=1)
        return sorted(found, key=lambda o: o.price)

    def evaluate(self, o: CashOffer, cal: WorkCalendar | None = None) -> Evaluation:
        return evaluate_offer(o, [self.trip.outbound, self.trip.return_], self.trip.prefs, self.rules, cal)

    def history(self, out: str, back: str) -> list[dict]:
        """What this pair cost in each search. No price is one of two things: the search failed, or it didn't list the pair."""
        key = f"{out} || {back}"
        checks = checked_prices(self.s, self.trip.name, [key])
        rows = []
        for r in self.runs:
            price = self._price(r, out, back)
            rows.append({"id": r.id, "started_at": r.at, "price": price, "airline": checks.get((r.id, key)),
                         "unknown": price is None and (r.errors or r.status == "source_error"),
                         "out": r.legs.get(out), "back": r.legs.get(back)})
        return rows

    # ---- the two lists ---------------------------------------------------------------------------
    def _alone(self, key: str, side: int) -> int:
        """How well one flight fits the rules by itself. No pair with it can do better."""
        leg = (self.trip.outbound, self.trip.return_)[side]
        o = CashOffer(itineraries=[self.its[key]], price=0, ticketing=Ticketing.SEPARATE_TICKETS, provider="", observed_at=datetime.min,
                      freshness="live_search")
        return group(evaluate_offer(o, [leg], self.trip.prefs, self.rules))

    def _best(self, pairs: list[tuple[str, str]], floor: int) -> tuple[int, Evaluation] | None:
        """The cheapest of these pairs among those that fit the rules best. `floor`: the best fit any of them can have."""
        best = None
        for _, out, back in sorted((p, o, b) for o, b in pairs if (p := self._price(self.now, o, b)) is not None):
            e = self.evaluate(self.tickets(out, back)[0])
            if best is None or group(e) < best[0]:
                best = group(e), e
            if best[0] <= floor:
                break
        return best

    def _was(self, out: str, back: str | None = None) -> dict | None:
        """The last earlier search with a price for a departing flight, or for one pair, and the lowest then that meets the rules."""
        for r in reversed(self.runs[:-1]):
            backs = {back} if back else {b for o, b in map(split_key, r.saved) if o == out} | (r.sides[1] if out in r.legs else set())
            for price, b in sorted((p, b) for b in backs if (p := self._price(r, out, b)) is not None):
                if self._fits(out, b):
                    return {"at": r.at, "price": price}
        return None

    def lists(self, out: str | None, back: str | None) -> tuple[list[dict], list[dict], str | None, str | None]:
        """(departing, returning, picked departing, picked returning). Departing prices are with the best return for each;
        return prices are with the picked departure."""
        listed = [split_key(k) for k in self.offers]
        now = [{*self.singles[i], *(p[i] for p in listed)} for i in (0, 1)]
        ever = [{split_key(key)[i] for r in self.runs for key in r.saved}.union(now[i], *(r.sides[i] for r in self.runs)) for i in (0, 1)]
        alone = [{k: self._alone(k, i) for k in ever[i]} for i in (0, 1)]

        def row(key: str, side: int, pairs: list[tuple[str, str]], was: tuple[str, ...]) -> dict | None:
            found = self._best(pairs, alone[side][key]) if key in now[side] else None
            if found:
                g, e = found
                return {"key": key, "flight": self.its[key], "price": e.offer.price, "group": GROUPS[g], "reasons": e.reasons, "was": None,
                        "needs_fare": alone[side][key] == FARE}
            if alone[side][key] == BREAKS or not (old := self._was(*was)):
                return None
            return {"key": key, "flight": self.its[key], "price": None, "group": GROUPS[alone[side][key]], "reasons": [], "was": old,
                    "needs_fare": alone[side][key] == FARE}

        def first(rows: list[dict]) -> str | None:
            ranked = sorted(rows, key=lambda r: (r["price"] is None, GROUPS.index(r["group"]), r["price"] or 0, r["key"]))
            return ranked[0]["key"] if ranked else None

        def by_time(r: dict) -> tuple:
            return r["flight"].depart, r["key"]

        departing = [r for k in ever[0] if (r := row(k, 0, [(k, b) for b in now[1]], (k,)))]
        if out not in {r["key"] for r in departing}:
            out = first(departing)
        if out is None:
            return [], [], None, None
        returning = [r for k in ever[1] if (r := row(k, 1, [(out, k)] if out in now[0] else [], (out, k)))]
        if back not in {r["key"] for r in returning}:  # never seen with this departure: take the best that was
            back = first(returning)
        return sorted(departing, key=by_time), sorted(returning, key=by_time), out, back

    def earlier_bests(self, limit: int = 3) -> list[dict]:
        """The flights earlier searches ranked first, newest first, each once, with the price they had then."""
        out, seen = [], set()
        for r in reversed(self.runs[:-1]):
            if r.best and r.best not in seen:
                seen.add(r.best)
                a, b = split_key(r.best)
                if not self._fits(a, b):
                    continue  # the rules have changed since
                out.append({"at": r.at, "price": self._price(r, a, b), "out": a, "back": b,
                            "depart": self.its[a].depart.isoformat(), "ret": self.its[b].depart.isoformat()})
        return out[:limit]


def latest_checks(s: Store, trip: TripConfig, run_id: int, since: str, key: str) -> dict[str, dict]:
    """The newest seller check of a pair for each way to buy it, as {ticketing: check}."""
    rows = s.db.execute("SELECT * FROM verifications WHERE trip = ? AND offer_key = ? AND (checked_at >= ? OR run_id = ?) ORDER BY id",
                        (trip.name, key, since, run_id))
    return {json.loads(r["detail"])["offer"]["ticketing"]: _check(r) for r in rows}


def checked_prices(s: Store, trip: str, keys: list[str], oneway: bool = False, carry_on: bool = False) -> dict[tuple[int, str], float]:
    """The airline's price in each search, as {(run, flights): price}: the newest answer for each way to buy them, and the lowest
    of those. `carry_on`: a fare without one doesn't count."""
    table = "oneway_verifications" if oneway else "verifications"
    newest: dict[tuple[int, str, str], float | None] = {}
    for r in s.db.execute("SELECT run_id, offer_key, verified_price, carry_on, json_extract(detail, '$.offer.ticketing') AS ticketing "
                          f"FROM {table} WHERE trip = ? AND status != 'source_error' "  # noqa: S608
                          "AND offer_key IN (SELECT value FROM json_each(?)) ORDER BY id", (trip, json.dumps(keys))):
        fits = not (carry_on and r["carry_on"] == CarryOn.EXCLUDED)
        newest[r["run_id"], r["offer_key"], r["ticketing"]] = r["verified_price"] if fits else None
    out: dict[tuple[int, str], float] = {}
    for (run, key, _), price in newest.items():
        if price is not None:
            out[run, key] = min(price, out.get((run, key), price))
    return out


def oneway_checks(s: Store, trip: str, since: str) -> dict[str, dict]:
    """The newest seller check of each one-way flight, as {flight: check}."""
    rows = s.db.execute("SELECT * FROM oneway_verifications WHERE trip = ? AND checked_at >= ? ORDER BY id", (trip, since))
    return {r["offer_key"]: _check(r) for r in rows}


def _check(r) -> dict:
    d = json.loads(r["detail"])
    chosen = [t.get("chosen") or {} for t in d["tickets"]]
    return {"status": r["status"], "price": r["verified_price"], "fares": r["fares"], "carry_on": r["carry_on"],
            "checked_at": services.priced_at(r["checked_at"], d),
            "book": [{"seller": c["seller"], "token": c["book"], "ticket": i} for i, c in enumerate(chosen) if c.get("book")]}
