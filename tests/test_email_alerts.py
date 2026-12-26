"""Price alerts by email for invited friends: off until they turn it on, only to the address they were invited with.
Emails, trips and prices are invented, and nothing is really sent."""
import base64
import io
import json
from datetime import date, datetime

import httpx
import pytest
from PIL import Image
from test_accounts import ANA, BEN, OWNER, app, as_, discord, failed_run, friend_paths, friends, paths, submitted  # noqa: F401
from test_scheduler import trip

from flightlens import accounts, email_alerts, email_graph, services
from flightlens.alerts import Alert, Choice, Flight, NullNotifier, Past, Story
from flightlens.email_alerts import EmailNotifier

SENDER, KEY = "FlightLens <alerts@example.com>", "re_test"
DEAL = Alert(kind="deal", title="✈️ beach: $485 confirmed by the airline", url="https://flights.example/trip?name=beach",
             lines=["**$485**", "Main <Basic>", "2038-01-15 → 2038-01-18  ·  `WS100 / WS200`",
                    "[BOS→DEN Jan 15 (WS100)](https://www.google.com/travel/flights/booking?tfs=a&curr=USD)"])


@pytest.fixture
def resend(monkeypatch):
    """A stand-in for Resend. `answers`: status codes to give first; then 200."""
    class Fake:
        answers, seen = [], []

        def handle(self, request):
            self.seen.append(request)
            code = self.answers.pop(0) if self.answers else 200
            if code == "down":
                raise httpx.ConnectError("no route", request=request)
            return httpx.Response(code, json={"id": "1"})

        @property
        def mails(self):
            return [json.loads(r.content) for r in self.seen]
    fake = Fake()
    fake.answers, fake.seen = [], []
    monkeypatch.setattr(email_alerts, "client", lambda: httpx.Client(transport=httpx.MockTransport(fake.handle)))
    monkeypatch.setattr(email_alerts, "WAITS_S", (0, 0))
    monkeypatch.setenv("RESEND_API_KEY", KEY)
    monkeypatch.setenv("FLIGHTLENS_EMAIL_FROM", SENDER)
    monkeypatch.setenv("FLIGHTLENS_PUBLIC_URL", "https://flights.example")
    return fake


@pytest.fixture
def channel(monkeypatch):
    """The owner's Discord. Friends' own notifier stays the real one."""
    from test_alerts import Capture
    fake, real = Capture(), services.notifier_for
    monkeypatch.setattr(services, "notifier_for", lambda p: real(p) if p.person else fake)
    return fake


def notifier():
    return EmailNotifier(KEY, SENDER, ANA, "https://flights.example")


def test_an_alert_becomes_an_email_with_links_and_a_way_to_turn_it_off(resend):
    assert notifier().send(DEAL)
    [request], [mail] = resend.seen, resend.mails
    assert str(request.url) == "https://api.resend.com/emails" and request.headers["Authorization"] == f"Bearer {KEY}"
    assert mail["from"] == SENDER and mail["to"] == [ANA] and mail["subject"] == "beach: $485 confirmed by the airline"
    html, text = mail["html"], mail["text"]
    assert 'href="https://www.google.com/travel/flights/booking?tfs=a&amp;curr=USD"' in html and ">BOS→DEN Jan 15 (WS100)</a>" in html
    assert "<strong>$485</strong>" in html and "Main &lt;Basic&gt;" in html and "**" not in text and "`" not in text
    for body in (html, text):
        assert "https://flights.example/trip?name=beach" in body and "https://flights.example/settings" in body


def test_names_people_typed_cannot_add_html_or_headers(resend):
    notifier().send(Alert(kind="deal", title="a\r\nBcc: x@example.com <img src=x>", lines=["[x](javascript:alert(1))"]))
    [mail] = resend.mails
    assert "\n" not in mail["subject"] and "\r" not in mail["subject"]
    assert "<img src=x" not in mail["html"] and "&lt;img src=x&gt;" in mail["html"] and "<a href=\"javascript" not in mail["html"]


def test_a_blip_is_tried_again_with_the_same_key_so_it_never_arrives_twice(resend):
    resend.answers = [500, "down"]
    assert notifier().send(DEAL) and len({r.headers["Idempotency-Key"] for r in resend.seen}) == 1 and len(resend.seen) == 3


def test_a_refused_email_is_not_repeated_and_never_raises(resend, caplog):
    resend.answers = [403]
    n = notifier()
    assert not n.send(DEAL) and len(resend.seen) == 1 and n.failed == "HTTP 403"
    assert KEY not in caplog.text and ANA not in caplog.text and "beach" not in caplog.text
    resend.answers = ["down"] * 3
    assert not n.send(DEAL) and n.failed == "ConnectError"


def test_two_test_emails_are_two_emails(resend):
    test = Alert(kind="test", title="Test")
    assert notifier().send(test) and notifier().send(test)
    assert len({r.headers["Idempotency-Key"] for r in resend.seen}) == 2


# ---- who gets them ------------------------------------------------------------------------------------

def test_emails_are_off_until_the_friend_turns_them_on(as_, friends, paths, resend):  # noqa: F811
    ana, ben = as_(ANA), as_(BEN)
    assert ana.get("/api/alerts").json()["email"] == {"available": True, "on": False, "to": ANA, "answered": False}
    assert isinstance(services.notifier_for(accounts.find(paths, ANA)), NullNotifier)
    assert ana.get("/api/me").json()["email_alerts"] is False
    assert ana.put("/api/alerts/email", json={"on": True}).json()["on"]
    assert ana.get("/api/me").json()["email_alerts"] is True and ben.get("/api/me").json()["email_alerts"] is False
    assert services.notifier_for(accounts.find(paths, ANA)).to == ANA
    ana.put("/api/alerts/email", json={"on": False})
    assert isinstance(services.notifier_for(accounts.find(paths, ANA)), NullNotifier)


def test_a_friend_is_asked_about_emails_until_they_answer(as_, friends, paths, resend):  # noqa: F811
    asked = lambda who: as_(who).get("/api/me").json()["offer_email"]  # noqa: E731
    assert asked(ANA) and not asked(OWNER)
    as_(ANA).put("/api/alerts/email", json={"on": False})      # "Not now"
    assert not asked(ANA)
    as_(ANA).put("/api/alerts/email", json={"on": True})
    as_(ANA).put("/api/alerts/email", json={"on": False})      # turned off later: never asked again
    assert not asked(ANA)


def test_nobody_can_choose_where_the_emails_go(as_, friends, resend):  # noqa: F811
    assert as_(ANA).put("/api/alerts/email", json={"on": True, "to": BEN}).status_code == 422
    as_(ANA).put("/api/alerts/email", json={"on": True})
    assert as_(ANA).post("/api/alerts/test").status_code == 200
    assert [m["to"] for m in resend.mails] == [[ANA]]


def test_the_owner_says_where_flight_alerts_go_and_discord_keeps_the_problems(as_, friends, paths, resend, channel):  # noqa: F811
    me = as_(OWNER)
    assert me.get("/api/alerts").json()["email"] == {"available": True, "on": False, "to": None, "answered": False}  # not the sign-in one
    services.alerts_for(paths).send(DEAL)
    assert [a.kind for a in channel.sent] == ["deal"]  # until email is on, nothing goes missing
    for bad in (None, "", "nobody", "a@example.com, b@example.com"):
        assert me.put("/api/alerts/email", json={"on": True, "to": bad}).status_code == 422
    assert me.put("/api/alerts/email", json={"on": True, "to": " me@example.com "}).json()["to"] == "me@example.com"
    failure = Alert(kind="failure", title="beach: some searches failed")
    services.alerts_for(paths).send(DEAL)
    services.alerts_for(paths).send(failure)
    assert [m["to"] for m in resend.mails] == [["me@example.com"]] and [a.kind for a in channel.sent] == ["deal", "failure"]
    me.put("/api/alerts/email", json={"on": False})
    assert me.get("/api/alerts").json()["email"]["to"] == "me@example.com"  # kept for next time
    services.alerts_for(paths).send(DEAL)
    assert len(resend.mails) == 1 and len(channel.sent) == 3


def test_problems_go_by_email_when_the_owner_has_no_discord(paths, resend, monkeypatch):  # noqa: F811
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    services.set_email_alerts(paths, True, "me@example.com")
    assert services.alerts_for(paths).send(Alert(kind="failure", title="beach: some searches failed")) and len(resend.mails) == 1


def test_the_owner_can_test_each_of_them(as_, friends, paths, resend, channel, monkeypatch):  # noqa: F811
    monkeypatch.setattr(services, "discord_url", lambda p: "set")
    me = as_(OWNER)
    assert me.post("/api/alerts/test?by=email").status_code == 400
    me.put("/api/alerts/email", json={"on": True, "to": "me@example.com"})
    assert me.post("/api/alerts/test?by=email").status_code == 200 and me.post("/api/alerts/test").status_code == 200
    assert len(resend.mails) == 1 and [a.kind for a in channel.sent] == ["test"]


def test_the_owner_hears_once_a_day_that_their_email_was_not_sent(ana, paths, resend, channel, monkeypatch):  # noqa: F811
    services.set_email_alerts(paths, True, "me@example.com")
    deal_run(paths, monkeypatch, resend, [403])
    deal_run(paths, monkeypatch, resend, [403])
    [told] = channel.sent
    assert "email" in told.title and "HTTP 403" in told.lines[0]


def test_without_a_key_or_sender_nothing_is_offered(as_, friends, resend, monkeypatch):  # noqa: F811
    as_(ANA).put("/api/alerts/email", json={"on": True})
    monkeypatch.delenv("FLIGHTLENS_EMAIL_FROM")
    assert as_(ANA).get("/api/alerts").json()["email"]["available"] is False
    assert as_(ANA).get("/api/me").json()["email_alerts"] is None
    assert as_(ANA).put("/api/alerts/email", json={"on": True}).status_code == 503
    assert as_(ANA).put("/api/alerts/email", json={"on": False}).status_code == 200  # stopping always works
    assert as_(ANA).post("/api/alerts/test").status_code == 400


def test_a_removed_friend_gets_no_more_emails(as_, friends, paths, resend):  # noqa: F811
    as_(ANA).put("/api/alerts/email", json={"on": True})
    ana = accounts.find(paths, ANA)
    services.remove_friend(ana)
    assert isinstance(services.notifier_for(ana), NullNotifier)
    accounts.invite(paths, ANA)
    assert isinstance(services.notifier_for(ana), NullNotifier)  # they choose again when they are back


def test_test_emails_are_limited_so_one_person_cannot_use_up_everyones(as_, friends, resend):  # noqa: F811
    ana = as_(ANA)
    assert ana.post("/api/alerts/test").status_code == 400  # not turned on
    ana.put("/api/alerts/email", json={"on": True})
    assert [ana.post("/api/alerts/test").status_code for _ in range(4)] == [200, 200, 200, 429]
    ana.put("/api/alerts/email", json={"on": False})
    ana.put("/api/alerts/email", json={"on": True})
    assert ana.post("/api/alerts/test").status_code == 429 and len(resend.seen) == 3


def test_an_imported_file_does_not_turn_emails_on(as_, friends, resend):  # noqa: F811
    ana, ben = as_(ANA), as_(BEN)
    ana.put("/api/alerts/email", json={"on": True})
    bundle = ana.get("/api/export").json()
    assert "email_alerts" not in bundle["settings"]
    ben.post("/api/import", json=bundle | {"settings": {"email_alerts": {"on": True}}})
    assert ben.get("/api/me").json()["email_alerts"] is False


# ---- from a run ---------------------------------------------------------------------------------------

@pytest.fixture
def ana(paths, monkeypatch, resend):  # noqa: F811
    paths.carry_on_yaml.parent.mkdir(parents=True)
    paths.carry_on_yaml.write_text("carriers: {}\n")
    monkeypatch.setattr(services, "RETRY_AFTER_S", 0)
    who = friend_paths(paths)
    services.set_email_alerts(who, True)
    return who


def test_a_run_that_could_not_check_emails_the_friend_once_a_day(ana, resend):
    failed_run(ana)
    failed_run(ana)
    [mail] = resend.mails
    assert mail["to"] == [ANA] and "beach" in mail["subject"]
    failed_run(ana, at=datetime(2026, 12, 7, 7))
    assert len(resend.mails) == 2


def test_a_trip_with_alerts_off_sends_nothing(ana, resend):
    failed_run(ana, alerts=False)
    assert resend.mails == []


def test_an_email_that_fails_is_tried_again_and_the_owner_is_told_without_trip_details(ana, paths, resend, channel, monkeypatch):  # noqa: F811
    job = deal_run(ana, monkeypatch, resend, [403])
    [told] = channel.sent
    assert "email" in told.title and "search failed" not in told.title and "HTTP 403" in told.lines[0]
    assert "beach" not in told.title + told.lines[0]
    assert services.open_store(ana).job_run(job)["status"] == "ok"  # the search itself worked


def deal_run(who, monkeypatch, resend, answers):
    """A run that finds a deal, with what Resend answers."""
    t = trip("beach")
    services.open_store(who).save_trip(t)
    monkeypatch.setattr(services, "run_trip_search", lambda *a, **k: _quiet(t))
    monkeypatch.setattr(services, "run_alerts", lambda *a, **k: a[6].send(DEAL) and [DEAL] or [])
    resend.answers = answers
    return services.run_job(who, "search", "beach", "schedule", provider=object(), now=lambda: datetime(2026, 12, 6, 7))


def _quiet(t):
    from flightlens.search import TripSearchResult
    at = datetime(2026, 12, 6, 7)
    return TripSearchResult(trip=t, started_at=at, finished_at=at, pairs=[], outcomes=[])


# ---- what they look like ------------------------------------------------------------------------------

def story(**kw):
    flights = [Flight(label="Boston to Denver", when="Fri, Jan 15, 8:05 AM to 10:20 AM", about="WestJet 100, nonstop"),
               Flight(label="Denver to Boston", when="Mon, Jan 18, 4:00 PM to 9:45 PM", about="WestJet 200, nonstop")]
    return Story(**{"route": "Boston to Denver", "price": 485, "beat": 535, "target": 500, "history_of": "Lowest airline price",
                    "history": [Past(on=date(2026, 12, 4), price=560),
                                Past(on=date(2026, 12, 5), price=535), Past(on=date(2026, 12, 6), price=485)],
                    "choices": [Choice(price=485, dates="Fri, Jan 15 to Mon, Jan 18", nights=3, fares="Main <Basic>", flights=flights,
                                       url="https://www.google.com/travel/flights/booking?tfs=a&curr=USD")]} | kw)


def email_of(resend, **kw):
    notifier().send(DEAL.model_copy(update={"story": story(**kw)}))
    return resend.mails[-1]


def test_a_deal_reads_at_a_glance(resend):
    mail = email_of(resend)
    assert mail["subject"] == "$485 for Boston to Denver, $50 below your best"
    for body in (mail["html"], mail["text"]):
        for x in ("Boston to Denver", "$485", "$50 below your best", "Fri, Jan 15 to Mon, Jan 18", "3 nights", "8:05 AM", "WestJet 100",
                  "Dec 4", "$560", "Dec 6", "Lowest airline price", "can change"):
            assert x in body, x
    assert "Main &lt;Basic&gt;" in mail["html"] and "tfs=a&amp;curr=USD" in mail["html"]
    assert "<script" not in mail["html"]


def test_history_is_left_out_until_there_is_some(resend):
    for few in ([], [Past(on=date(2026, 12, 6), price=485)]):
        assert "Price history" not in email_of(resend, history=few)["html"]


def test_the_history_is_a_line_graph_that_travels_with_the_email(resend):
    mail = email_of(resend)
    icon, graph = mail["attachments"]
    assert all(f'src="cid:{x["content_id"]}"' in mail["html"] for x in (icon, graph)) and graph["content_type"] == "image/png"
    assert 'src="http' not in mail["html"]  # nothing is loaded when the email is opened
    image = Image.open(io.BytesIO(base64.b64decode(graph["content"])))
    assert image.format == "PNG" and image.width > image.height
    alt = mail["html"].split('alt="')[2].split('"')[0]  # for a screen reader, or an app that hides pictures
    assert "Dec 4: $560" in alt and "Dec 6: $485" in alt


def test_a_graph_that_cannot_be_drawn_leaves_the_prices_in_words(resend, monkeypatch):
    monkeypatch.setattr(email_alerts.email_graph, "draw", lambda *a: 1 / 0)
    mail = email_of(resend)
    assert len(mail["attachments"]) == 1 and mail["html"].count("cid:") == 1 and "Dec 4: $560" in mail["html"]


def test_graphs_for_odd_histories():
    day = lambda n, price: Past(on=date(2026, 12, n), price=price)  # noqa: E731
    for history in ([day(1, 300), day(2, 300)], [day(1, 1), day(30, 9999)], [day(n, 500 - n) for n in range(1, 31)]):
        for target in (None, 1, 290, 99999):
            assert email_graph.draw(history, target).startswith(b"\x89PNG")


def test_the_history_says_which_way_the_price_went(resend):
    assert "The price fell from $560 to $485 between Dec 4 and Dec 6." in email_of(resend)["text"]
    day = lambda n, price: Past(on=date(2026, 12, n), price=price)  # noqa: E731
    assert "rose from $400 to $450" in email_graph.trend([day(1, 400), day(2, 450)])
    assert "back at $400" in email_graph.trend([day(1, 400), day(2, 500), day(3, 400)])


def test_every_email_has_the_icon(resend):
    notifier().send(Alert(kind="test", title="FlightLens test email", lines=["Hello"]))
    [icon] = resend.mails[0]["attachments"]
    assert f'src="cid:{icon["content_id"]}"' in resend.mails[0]["html"]


def test_only_a_target_or_a_watched_drop_says_so(resend):
    assert email_of(resend, beat=None)["subject"] == "$485 for Boston to Denver, within your $500 target"
    dropped = email_of(resend, was=520, beat=400, target=None)
    assert dropped["subject"] == "$485 for Boston to Denver, down $35" and "Your best is still $400" in dropped["text"]


def test_a_run_tells_the_whole_story(tmp_path):
    from test_alerts import Capture
    from test_serpapi import client, fixture_handler
    from test_smart_run import NOW, ev, setup
    p, store, t = setup(tmp_path)
    store.add_quote("t", date(2038, 1, 8), date(2038, 1, 8), 265, "Portal")
    vs, _, _ = services.verify_candidates(store, p, t, [ev(t, 385)], None, 1, 6, "t", client=client(fixture_handler))
    [sent] = services.run_alerts(store, t, vs, 265, {}, failures=[], notifier=Capture(), now=NOW)
    s = sent.story
    assert (s.route, s.price, s.beat) == ("Boston to Denver", 250, 265)
    [c] = s.choices
    assert c.price == 250 and c.flights[0].label == "Boston to Denver" and "Alaska" in c.flights[0].about and c.flights[0].when


def test_history_that_cannot_be_read_never_stops_an_alert(tmp_path, monkeypatch):
    from test_alerts import Capture
    from test_serpapi import client, fixture_handler
    from test_smart_run import NOW, ev, setup
    p, store, t = setup(tmp_path)
    vs, _, _ = services.verify_candidates(store, p, t, [ev(t, 385)], None, 1, 6, "t", client=client(fixture_handler))
    monkeypatch.setattr(services, "price_history", lambda *a: 1 / 0)
    [sent] = services.run_alerts(store, t, vs, 265, {}, failures=[], notifier=Capture(), now=NOW)
    assert sent.story is None and "$250" in sent.title


def test_a_failure_says_unknown_and_never_no_flights(resend):
    notifier().send(Alert(kind="failure", title="⚠️ beach: some searches failed — prices for those dates are unknown", lines=["HTTP 429"]))
    [mail] = resend.mails
    assert mail["subject"] == "beach: some prices couldn't be checked"
    for body in (mail["html"], mail["text"]):
        assert "mean there are no flights" in body and "unknown" in body and "HTTP 429" in body


def test_several_tickets_are_confirmed_by_the_airlines(resend):
    flights = [Flight(label=x, when="", price=100) for x in ("Boston to Denver", "Denver to Boston")]
    text = email_of(resend, choices=[Choice(price=200, dates="Fri, Jan 15 to Mon, Jan 18", flights=flights)])["text"]
    assert "Confirmed by the airlines." in text
