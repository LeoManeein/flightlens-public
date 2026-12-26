"""Alerts by email, sent through Resend's API with the server's RESEND_API_KEY, from FLIGHTLENS_EMAIL_FROM (email_page.py: how
they look). Off until someone turns them on. A friend's go only to the address they were invited with; the owner names an address
for theirs, and until then they stay on Discord (services.alerts_for). Logs never name the person, the trip or the key.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import time
import uuid

import httpx

from flightlens import email_graph, email_page
from flightlens.alerts import Alert

log = logging.getLogger(__name__)
# In each person's database: {"on", "to" (the owner's only), "tests": {day: how many}}. Never exported or imported (settings.py)
SETTING = "email_alerts"
TESTS_A_DAY = 3           # everyone shares one daily limit at Resend
URL = "https://api.resend.com/emails"
WAITS_S = (1, 4)          # before the second and third try


def client() -> httpx.Client:
    return httpx.Client(timeout=15)


def _picture(name: str, png: bytes) -> dict:
    return {"filename": f"{name}.png", "content": base64.b64encode(png).decode(), "content_id": name, "content_type": "image/png"}


def _message(alert: Alert, sender: str, to: str, site: str) -> dict:
    pictures, s = [_picture(email_page.ICON, (email_graph.ASSETS / "icon.png").read_bytes())], alert.story
    if s and len(s.history) > 1:
        try:
            pictures.append(_picture(email_page.GRAPH, email_graph.draw(s.history, s.target)))
        except Exception as e:  # noqa: BLE001 — the prices are then in words
            log.warning("an alert email goes out without its graph: %s", type(e).__name__)
    return {"from": sender, "to": [to], "subject": email_page.subject(alert), "text": email_page.text(alert, site),
            "html": email_page.html(alert, site, graph=len(pictures) > 1), "attachments": pictures}


class EmailNotifier:
    def __init__(self, key: str, sender: str, to: str, site: str = ""):
        self.key, self.sender, self.to, self.site = key, sender, to, site.rstrip("/")
        self.failed: str | None = None  # why the last email wasn't sent, without naming anything private

    def send(self, alert: Alert) -> bool:
        body = _message(alert, self.sender, self.to, self.site)
        # Resend sends a message with the same key once, so trying again after a lost answer never sends it twice.
        same = uuid.uuid4().hex if alert.kind == "test" else hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        headers = {"Authorization": f"Bearer {self.key}", "Idempotency-Key": f"alert/{same}"}
        with client() as http:
            for wait in (*WAITS_S, None):
                try:
                    r = http.post(URL, json=body, headers=headers)
                    self.failed = None if r.is_success else f"HTTP {r.status_code}"
                    again = r.status_code == 429 or r.status_code >= 500
                except httpx.HTTPError as e:  # never let a notification failure break a run
                    self.failed, again = type(e).__name__, True
                if self.failed is None:
                    return True
                if not again or wait is None:
                    break
                time.sleep(wait)
        log.warning("an alert email wasn't sent: %s", self.failed)
        return False
