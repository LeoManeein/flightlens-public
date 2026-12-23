"""Discord alerts: deals that beat the price to beat, drops on watched flights, and failures."""
from datetime import datetime

import httpx

from flightlens.alerts import Alert, AlertEngine, DiscordNotifier
from flightlens.storage import Store

NOW = datetime(2026, 12, 6, 7, 5)


class Capture:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def send(self, alert: Alert) -> bool:
        self.sent.append(alert)
        return self.ok


def check(price, key="WS100 WS200 / AC300 AC400", watched=False):
    return {"key": key, "price": price, "fares": "WestJet Econo + Air Canada Standard", "depart": "2038-01-15",
            "ret": "2038-01-18", "watched": watched, "links": [{"label": "BOS→DEN", "url": "https://g/1"}]}


def engine(tmp_path, notifier):
    return AlertEngine(Store(tmp_path / "t.db"), notifier, public_url="https://flights.example")


def test_deal_alert_when_airline_direct_beats_price_to_beat_and_not_repeated(tmp_path):
    n = Capture()
    e = engine(tmp_path, n)
    e.process("trip", checks=[check(485)], beat=500, target=None, failures=[], now=NOW)
    assert [a.kind for a in n.sent] == ["deal"] and "$485" in n.sent[0].title and "$15 below" in n.sent[0].title
    e.process("trip", checks=[check(485)], beat=500, target=None, failures=[], now=NOW)
    e.process("trip", checks=[check(480)], beat=500, target=None, failures=[], now=NOW)   # only $5 lower
    assert len(n.sent) == 1
    e.process("trip", checks=[check(465)], beat=500, target=None, failures=[], now=NOW)   # $20 lower than last alert
    assert len(n.sent) == 2


def test_no_alert_when_not_cheaper_than_price_to_beat(tmp_path):
    n = Capture()
    engine(tmp_path, n).process("trip", checks=[check(521)], beat=500, target=None, failures=[], now=NOW)
    assert n.sent == []


def test_watched_flight_drop_alerts_even_above_price_to_beat(tmp_path):
    n = Capture()
    e = engine(tmp_path, n)
    e.process("trip", checks=[check(545, watched=True)], beat=500, target=None, failures=[], now=NOW,
              previous={"WS100 WS200 / AC300 AC400": 565})
    assert [a.kind for a in n.sent] == ["drop"] and "$20" in n.sent[0].title


def test_failure_alert_once_per_day(tmp_path):
    n = Capture()
    e = engine(tmp_path, n)
    for _ in range(2):
        e.process("trip", checks=[], beat=500, target=None, failures=["round_trip: HTTP 429"], now=NOW)
    assert [a.kind for a in n.sent] == ["failure"]


def test_failed_send_is_retried_next_time(tmp_path):
    e = engine(tmp_path, Capture(ok=False))
    e.process("trip", checks=[check(485)], beat=500, target=None, failures=[], now=NOW)
    n = Capture()
    e.notifier = n
    e.process("trip", checks=[check(485)], beat=500, target=None, failures=[], now=NOW)
    assert len(n.sent) == 1


def test_discord_notifier_posts_an_embed_and_never_raises():
    seen = []

    def handler(request):
        seen.append(request.read())
        return httpx.Response(204)

    d = DiscordNotifier("https://discord.com/api/webhooks/1/x", http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert d.send(Alert(kind="deal", title="t", lines=["a"], url="https://flights.example/trip?name=trip"))
    assert b'"embeds"' in seen[0]
    broken = DiscordNotifier("https://discord.com/api/webhooks/1/x",
                             http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    assert broken.send(Alert(kind="deal", title="t", lines=[])) is False
