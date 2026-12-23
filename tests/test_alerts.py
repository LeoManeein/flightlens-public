"""Discord alerts: deals that beat the price to beat, drops on watched flights, and failures."""
from datetime import datetime

import httpx

from flightlens.alerts import Alert, AlertEngine, DiscordNotifier
from flightlens.storage import Store
from flightlens.watch import option_key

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
              previous={option_key("2038-01-15", "2038-01-18", "WS100 WS200 / AC300 AC400"): 565})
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


def test_deals_found_together_are_one_message_and_none_repeats(tmp_path):
    n = Capture()
    e = engine(tmp_path, n)
    found = [check(280, key="B"), check(270, key="A"), check(270, key="C")]
    assert len(e.process("trip", checks=found, beat=300, target=None, failures=[], now=NOW)) == 1
    [a] = n.sent
    assert "$270" in a.title and "3 flight choices" in a.title and "$30 below" in a.title
    text = "\n".join(a.lines)
    assert all(f"`{k}`" in text for k in "ABC") and text.index("`A`") < text.index("`B`")
    e.process("trip", checks=found, beat=300, target=None, failures=[], now=NOW)
    assert len(n.sent) == 1  # each choice is remembered
    e.process("trip", checks=[check(280, key="B"), check(250, key="C")], beat=300, target=None, failures=[], now=NOW)
    assert len(n.sent) == 2 and "$250" in n.sent[1].title and "choices" not in n.sent[1].title


def test_a_grouped_message_that_fails_to_send_is_retried_whole(tmp_path):
    e = engine(tmp_path, Capture(ok=False))
    found = [check(280, key="B"), check(270, key="A")]
    assert e.process("trip", checks=found, beat=300, target=None, failures=[], now=NOW) == []
    e.notifier = n = Capture()
    e.process("trip", checks=found, beat=300, target=None, failures=[], now=NOW)
    assert "2 flight choices" in n.sent[0].title


def test_a_long_group_keeps_its_links_whole(tmp_path):
    n = Capture()
    many = [check(200 + i, key=f"K{i}") | {"links": [{"label": "BOS→DEN", "url": "https://g/" + "x" * 400}] * 2} for i in range(10)]
    engine(tmp_path, n).process("trip", checks=many, beat=300, target=None, failures=[], now=NOW)
    text = "\n".join(n.sent[0].lines)
    assert len(text) < 4000 and "10 flight choices" in n.sent[0].title and "more" in n.sent[0].lines[-1]


def test_alerts_use_plain_words(tmp_path):
    n = Capture()
    engine(tmp_path, n).process("trip", checks=[check(270)], beat=300, target=None, failures=[], now=NOW)
    assert "confirmed by the airline" in n.sent[0].title and "airline-direct" not in n.sent[0].title


def test_the_same_flights_on_one_ticket_or_two_count_once(tmp_path):
    n = Capture()
    engine(tmp_path, n).process("trip", checks=[check(280), check(270)], beat=300, target=None, failures=[], now=NOW)
    assert len(n.sent) == 1 and "$270" in n.sent[0].title and "choices" not in n.sent[0].title


def test_the_same_flight_numbers_on_other_dates_are_another_choice(tmp_path):
    n = Capture()
    e = engine(tmp_path, n)
    later = check(285) | {"depart": "2038-01-22", "ret": "2038-01-25"}
    e.process("trip", checks=[later, check(260)], beat=300, target=None, failures=[], now=NOW)
    [a] = n.sent
    text = "\n".join(a.lines)
    assert "2 flight choices" in a.title and "2038-01-15" in text and "2038-01-22" in text
    e.process("trip", checks=[later, check(260)], beat=300, target=None, failures=[], now=NOW)
    assert len(n.sent) == 1


def test_a_watched_flight_is_not_compared_with_other_dates(tmp_path):
    n = Capture()
    engine(tmp_path, n).process("trip", checks=[check(500, watched=True)], beat=400, target=None, failures=[], now=NOW,
                                previous={option_key("2038-01-22", "2038-01-25", "WS100 WS200 / AC300 AC400"): 700})
    assert n.sent == []
