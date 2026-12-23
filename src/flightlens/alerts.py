"""Alerts: a deal (airline-direct below the price to beat, or at/under the stretch target), a drop on a
watched flight, or a failure (so silence never hides a broken search). Deduplicated in SQLite: an
option re-alerts only after dropping `min_drop` more; failures alert once per day. Discord webhook."""
from __future__ import annotations

import logging
from datetime import datetime

import httpx
from pydantic import BaseModel, Field

log = logging.getLogger(__name__)
COLORS = {"deal": 0x16A34A, "drop": 0x0284C7, "failure": 0xDC2626, "test": 0x64748B}


class Alert(BaseModel):
    kind: str                      # deal | drop | failure | test
    title: str
    lines: list[str] = Field(default_factory=list)
    url: str | None = None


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


def money(x: float) -> str:
    return f"${x:,.0f}"


class AlertEngine:
    def __init__(self, store, notifier, public_url: str | None = None, min_drop: float = 15):
        self.store, self.notifier, self.public_url, self.min_drop = store, notifier, public_url, min_drop

    def _trip_url(self, trip: str) -> str | None:
        return f"{self.public_url.rstrip('/')}/trip?name={trip}" if self.public_url else None

    def _fresh(self, key: str, price: float) -> bool:
        last = self.store.alert_state(key)
        return last is None or price <= last - self.min_drop

    def _send(self, key: str, trip: str, price: float | None, alert: Alert, now: datetime) -> bool:
        if self.notifier.send(alert):
            self.store.record_alert(key, alert.kind, trip, price, alert.title, now)
            return True
        return False

    def process(self, trip: str, *, checks: list[dict], beat: float | None, target: float | None,
                failures: list[str], now: datetime, previous: dict[str, float] | None = None) -> list[Alert]:
        """checks: this run's airline-direct results ({key, price, fares, depart, ret, watched, links}).
        beat: the price to beat *before* this run. previous: last airline-direct price per key."""
        sent: list[Alert] = []
        previous = previous or {}
        for c in checks:
            price, key = c["price"], c["key"]
            detail = [f"{c['fares']}", f"{c['depart']} → {c['ret']}  ·  `{key}`"]
            detail += [f"[{lk['label']}]({lk['url']})" for lk in c.get("links", [])]
            is_deal = (beat is not None and price < beat) or (target is not None and price <= target)
            if is_deal and self._fresh(f"deal:{trip}:{key}", price):
                vs = f" — {money(beat - price)} below your best ({money(beat)})" if beat is not None and price < beat else ""
                a = Alert(kind="deal", title=f"✈️ {trip}: {money(price)} airline-direct{vs}", lines=detail, url=self._trip_url(trip))
                if self._send(f"deal:{trip}:{key}", trip, price, a, now):
                    sent.append(a)
                continue
            before = previous.get(key)
            if c.get("watched") and before is not None and before - price >= self.min_drop \
                    and self._fresh(f"drop:{trip}:{key}", price):
                a = Alert(kind="drop", title=f"↓ {trip}: watched flights dropped {money(before - price)} to {money(price)}",
                          lines=detail + ([f"Your best is still {money(beat)}"] if beat is not None else []), url=self._trip_url(trip))
                if self._send(f"drop:{trip}:{key}", trip, price, a, now):
                    sent.append(a)
        if failures:
            key = f"failure:{trip}:{now.date().isoformat()}"
            if self.store.alert_state(key) is None:
                a = Alert(kind="failure", title=f"⚠️ {trip}: some searches failed — prices for those dates are unknown",
                          lines=failures[:5] + ([f"…and {len(failures) - 5} more"] if len(failures) > 5 else []),
                          url=self._trip_url(trip))
                if self._send(key, trip, None, a, now):
                    sent.append(a)
        return sent
