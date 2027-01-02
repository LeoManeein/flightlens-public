"""Alerts: a deal (airline-direct below the price to beat, or at/under the stretch target), a drop on a
watched flight, or a failure (so silence never hides a broken search). Deduplicated in SQLite: an
option re-alerts only after dropping `min_drop` more; failures alert once per day. Deals found in one run
go out as one message. Sent to Discord, or by email (email_alerts.py)."""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime

import httpx
from pydantic import BaseModel, Field

from flightlens.watch import option_key

log = logging.getLogger(__name__)
COLORS = {"deal": 0x16A34A, "drop": 0x0284C7, "failure": 0xDC2626, "test": 0x64748B}
MAX_CHOICES = 5   # in an email; the trip page has them all
MAX_TEXT = 3800  # Discord shows at most 4096 characters; stop before a link is cut in half


class Flight(BaseModel):
    """One flight of a choice. `price`, `fares`, `url`: only when it is a ticket of its own."""
    label: str
    when: str
    about: str = ""
    price: float | None = None
    fares: str = ""
    url: str | None = None


class Choice(BaseModel):
    price: float
    dates: str
    nights: int | None = None
    fares: str = ""
    flights: list[Flight] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    url: str | None = None


class Past(BaseModel):
    on: date
    price: float


class Story(BaseModel):
    """A deal or a drop in parts, for the email's layout (email_page.py). Discord shows the alert's `lines`."""
    route: str
    price: float
    beat: float | None = None
    was: float | None = None       # what a watched flight, or a watched plan, cost before
    was_when: str = "at the last check"
    target: float | None = None
    choices: list[Choice] = Field(default_factory=list)
    history: list[Past] = Field(default_factory=list)  # one a day, oldest first, all of the kind `history_of` names
    history_of: str = ""


class Alert(BaseModel):
    kind: str                      # deal | drop | failure | test
    title: str
    lines: list[str] = Field(default_factory=list)
    url: str | None = None
    story: Story | None = None


class DiscordNotifier:
    def __init__(self, webhook_url: str, http: httpx.Client | None = None):
        self.url = webhook_url
        self.http = http or httpx.Client(timeout=15)

    def send(self, alert: Alert) -> bool:
        embed = {"title": alert.title[:256], "description": "\n".join(alert.lines)[:4000], "color": COLORS.get(alert.kind, 0)}
        if alert.url:
            embed["url"] = alert.url
        try:
            r = self.http.post(self.url, json={"username": "FlightLens", "embeds": [embed]})
            return r.status_code in (200, 204)
        except httpx.HTTPError as e:   # never let a notification failure break a run
            log.warning("discord send failed: %s", type(e).__name__)
            return False


class NullNotifier:
    def send(self, alert: Alert) -> bool:
        return False


class ByKind:
    """Flight prices go to one place, and a search that couldn't check to another."""
    def __init__(self, flights, problems):
        self.flights, self.problems = flights, problems

    @property
    def failed(self) -> str | None:
        return getattr(self.flights, "failed", None)

    def send(self, alert: Alert) -> bool:
        return (self.problems if alert.kind == "failure" else self.flights).send(alert)


def money(x: float) -> str:
    return f"${x:,.0f}"


def _details(c: dict) -> list[str]:
    if "lines" in c:  # a trip with several stops: every ticket has its own
        return c["lines"]
    links = [f"[{lk['label']}]({lk['url']})" for lk in c.get("links", [])]
    return [f"{c['fares']}", f"{c['depart']}{f" → {c['ret']}" if ' / ' in c['key'] else ''}  ·  `{c['key']}`", *links]


class AlertEngine:
    def __init__(self, store, notifier, public_url: str | None = None, min_drop: float = 15):
        self.store, self.notifier, self.public_url, self.min_drop = store, notifier, public_url, min_drop

    def _trip_url(self, trip: str) -> str | None:
        return f"{self.public_url.rstrip('/')}/trip?name={trip}" if self.public_url else None

    def _fresh(self, key: str, price: float) -> bool:
        last = self.store.alert_state(key)
        return last is None or price <= last - self.min_drop

    def _send(self, prices: dict[str, float | None], trip: str, alert: Alert, now: datetime) -> bool:
        """Send once and remember every option (key → price) the message covers."""
        if self.notifier.send(alert):
            for key, price in prices.items():
                self.store.record_alert(key, alert.kind, trip, price, alert.title, now)
            return True
        return False

    def _deals(self, trip: str, deals: list[dict], beat: float | None, story: Callable) -> Alert:
        """One message for all the deals a run found, cheapest first."""
        deals = sorted(deals, key=lambda c: c["price"])
        low, many = deals[0]["price"], len(deals) > 1
        vs = f", {money(beat - low)} below your best ({money(beat)})" if beat is not None and low < beat else ""
        lines: list[str] = []
        for i, c in enumerate(deals):
            block = ([f"**{money(c['price'])}**"] if many else []) + _details(c)
            if i and sum(len(x) + 1 for x in lines + block) > MAX_TEXT:
                lines.append(f"…and {len(deals) - i} more")
                break
            lines += block
        choices = f" ({len(deals)} flight choices)" if many else ""
        title = f"✈️ {trip}: {money(low)} confirmed by the {'airlines' if deals[0].get('tickets', 1) > 1 else 'airline'}{vs}{choices}"
        return Alert(kind="deal", title=title, lines=lines, url=self._trip_url(trip), story=story(deals))

    def process(self, trip: str, *, checks: list[dict], beat: float | None, target: float | None,
                failures: list[str], now: datetime, previous: dict[str, float] | None = None,
                about: dict | None = None) -> list[Alert]:
        """checks: this run's airline-direct results ({key, price, fares, depart, ret, watched, links}), or the total of a
        trip with several stops ({key, price, depart, ret, tickets, lines}), and of the plan it watches, which also has what to call it
        and what to compare it with ({plan, was, was_when}, and `drop_only` and its own `about` when it isn't the cheapest).
        beat: the price to beat *before* this run. previous: last airline-direct price per `option_key`. about: the rest of an email's
        `Story`; each check then has its `choice`."""
        def story(found: list[dict], was: float | None = None) -> Story | None:
            facts = found[0].get("about") or about
            return Story(price=found[0]["price"], beat=beat, was=was, target=target, choices=[c["choice"] for c in found[:MAX_CHOICES]],
                         **{k: found[0][k] for k in ("was_when",) if k in found[0]}, **facts) if facts else None

        sent: list[Alert] = []
        previous = previous or {}
        deals: dict[str, dict] = {}  # the same flights can be checked as one ticket and as two: keep the cheaper
        for c in checks:
            price, key = c["price"], option_key(c["depart"], c["ret"], c["key"])
            is_deal = not c.get("drop_only") and ((beat is not None and price < beat) or (target is not None and price <= target))
            if is_deal and self._fresh(f"deal:{trip}:{key}", price):
                if key not in deals or price < deals[key]["price"]:
                    deals[key] = c
                continue
            if plan := c.get("plan"):
                key = c["watch"]  # a watched plan, whose `was` already counts the last alert
            before = c["was"] if plan else previous.get(key)
            if (plan or c.get("watched")) and before is not None and before - price >= self.min_drop \
                    and (plan or self._fresh(f"drop:{trip}:{key}", price)):
                a = Alert(kind="drop", title=f"↓ {trip}: {plan or 'watched flights'} dropped {money(before - price)} to {money(price)}",
                          lines=_details(c) + ([f"Your best is still {money(beat)}"] if beat is not None else []),
                          url=self._trip_url(trip), story=story([c], before))
                if self._send({f"drop:{trip}:{key}": price}, trip, a, now):
                    sent.append(a)
        if deals:
            a = self._deals(trip, list(deals.values()), beat, story)
            watched = {f"drop:{trip}:{c['watch']}": c["price"] for c in deals.values() if "watch" in c}  # told of this price too
            if self._send({f"deal:{trip}:{k}": c["price"] for k, c in deals.items()} | watched, trip, a, now):
                sent.append(a)
        if failures:
            key = f"failure:{trip}:{now.date().isoformat()}"
            if self.store.alert_state(key) is None:
                a = Alert(kind="failure", title=f"⚠️ {trip}: some searches failed — prices for those dates are unknown",
                          lines=failures[:5] + ([f"…and {len(failures) - 5} more"] if len(failures) > 5 else []),
                          url=self._trip_url(trip))
                if self._send({key: None}, trip, a, now):
                    sent.append(a)
        return sent
