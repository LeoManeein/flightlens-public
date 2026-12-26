"""Friends use the owner's OpenAI key within a monthly limit each. No live calls (MockTransport); emails are invented."""
import json
import threading
from datetime import datetime

import httpx2
import openai
import pytest
from test_accounts import ANA, BEN, OWNER, app, as_, friend_paths, friends, paths, submitted  # noqa: F401  (fixtures)

from flightlens import accounts, allowance, assistant, services

MILLION = 1_000_000


@pytest.fixture
def openai_(monkeypatch):
    """Scripted OpenAI. Each call takes the next of `replies` (default: an empty answer) and reports `usage`."""
    class Fake:
        sent, keys, replies = [], [], []
        usage = {"input_tokens": 4000, "output_tokens": 400, "cached": 0}
        during = staticmethod(lambda: None)

    def handler(request):
        Fake.sent.append(json.loads(request.content))
        Fake.during()
        r = Fake.replies.pop(0) if Fake.replies else {}
        if r == "timeout":
            raise httpx2.ReadTimeout("slow", request=request)
        if isinstance(r, int):
            return httpx2.Response(r, json={"error": {"type": "x", "code": "insufficient_quota" if r == 429 else None, "message": "boom"}})
        text = {"reply": "ok", "changes": [], "suggestions": []} | r
        u = Fake.usage
        return httpx2.Response(200, json={
            "id": "r", "object": "response", "created_at": 1, "model": assistant.MODEL, "status": "completed", "error": None,
            "incomplete_details": None, "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "output": [{"id": "m", "type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": json.dumps(text), "annotations": []}]}],
            "usage": {"input_tokens": u["input_tokens"], "input_tokens_details": {"cached_tokens": u["cached"], "cache_write_tokens": 0},
                      "output_tokens": u["output_tokens"], "output_tokens_details": {"reasoning_tokens": 0},
                      "total_tokens": u["input_tokens"] + u["output_tokens"]}})

    def make(key):
        Fake.keys.append(key)
        return openai.OpenAI(api_key="test", max_retries=0, http_client=openai.DefaultHttpxClient(
            transport=httpx2.MockTransport(handler))) if key else None
    Fake.sent, Fake.keys, Fake.replies = [], [], []
    monkeypatch.setattr(assistant, "make_client", make)
    monkeypatch.setenv("OPENAI_API_KEY", "owners-key")
    return Fake


def say(client, text="hi", history=(), form=None):
    if form is None:
        form = client.get("/api/settings/defaults").json()["new_trip"]
        form |= {"outbound_dates": [], "inbound_dates": [], "date_mode": "patterns"}
    return client.post("/api/trip-assistant", json={"form": form, "messages": [*history, {"role": "user", "content": text}]})


def listed(client, email):
    return next(p for p in client.get("/api/people").json() if p["email"] == email)


def spent(paths, email):  # noqa: F811
    return allowance.status(accounts.find(paths, email))["used"]


def test_a_friend_uses_the_owners_key_and_only_their_own_allowance(as_, friends, paths, openai_):  # noqa: F811
    assert say(as_(ANA)).status_code == 200
    assert openai_.keys == ["owners-key"] and openai_.sent[0]["model"] == "gpt-6-luna"
    assert spent(paths, ANA) == pytest.approx((4000 * 0.10 + 400 * 0.50) / MILLION)  # Luna's price per million tokens
    assert spent(paths, BEN) == 0


def test_cached_input_is_counted_at_its_own_price(as_, friends, paths, openai_):  # noqa: F811
    openai_.usage = {"input_tokens": 4000, "output_tokens": 0, "cached": 3000}
    say(as_(ANA))
    assert spent(paths, ANA) == pytest.approx((1000 * 0.10 + 3000 * 0.01) / MILLION)


def test_one_dollar_each_by_default_then_it_stops_until_next_month(as_, friends, paths, openai_, monkeypatch):  # noqa: F811
    assert as_(ANA).get("/api/trip-assistant").json() == {"available": True, "left_percent": 100}
    openai_.usage = {"input_tokens": 0, "output_tokens": 980_000, "cached": 0}  # $0.49
    assert say(as_(ANA)).json()["left_percent"] == 51
    openai_.usage["output_tokens"] = MILLION
    assert say(as_(ANA)).json()["left_percent"] == 0  # $0.01 left, too little for another message
    r = say(as_(ANA))
    assert r.status_code == 429 and "this month" in r.json()["detail"] and "form still works" in r.json()["detail"]
    assert len(openai_.sent) == 2                    # nothing more was sent or paid for
    assert as_(ANA).get("/api/trip-assistant").json() == {"available": True, "left_percent": 0}
    assert say(as_(BEN)).status_code == 200          # nobody else is affected
    monkeypatch.setattr(allowance, "month", lambda: "2099-01")
    assert say(as_(ANA)).status_code == 200


def test_the_owner_has_no_limit(as_, paths, openai_):  # noqa: F811
    openai_.usage = {"input_tokens": 0, "output_tokens": 10 * MILLION, "cached": 0}
    assert [say(as_(OWNER)).status_code for _ in range(2)] == [200, 200]
    assert as_(OWNER).get("/api/trip-assistant").json() == {"available": True, "left_percent": None}


def test_messages_sent_at_the_same_time_cannot_pass_the_limit_together(as_, friends, paths):  # noqa: F811
    ana = accounts.find(paths, ANA)
    nearly = allowance.reserve(ana, 0.97)
    allowance.settle(ana, nearly, 0.97)
    held = []
    threads = [threading.Thread(target=lambda: held.append(allowance.reserve(ana, 0.02))) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len([h for h in held if h]) == 1 and allowance.status(ana)["used"] <= 1


def test_the_worst_case_is_held_while_a_message_is_answered(as_, friends, paths, openai_):  # noqa: F811
    during = []
    openai_.during = lambda: during.append(spent(paths, ANA))
    say(as_(ANA))
    most = (len(json.dumps(openai_.sent[0])) * 0.10 + assistant.MAX_OUTPUT_TOKENS * 0.50) / MILLION
    assert during[0] > assistant.MAX_OUTPUT_TOKENS * 0.50 * 2 / MILLION and during[0] > most / 2
    assert spent(paths, ANA) < 0.001                 # only what it really cost is kept


def test_the_correction_pass_is_paid_for_too(as_, friends, paths, openai_):  # noqa: F811
    openai_.replies = [{"changes": [{"field": "origin", "value": '"Boston"'}]}, {}]
    say(as_(ANA))
    assert len(openai_.sent) == 2 and spent(paths, ANA) == pytest.approx(2 * (4000 * 0.10 + 400 * 0.50) / MILLION)


def test_a_refused_call_is_free_but_an_unknown_one_counts(as_, friends, paths, openai_):  # noqa: F811
    openai_.replies = [500]
    assert say(as_(ANA)).status_code == 502 and spent(paths, ANA) == 0
    openai_.replies = ["timeout"]
    assert say(as_(ANA)).status_code == 502 and spent(paths, ANA) > 0.008  # OpenAI may have charged for it


def test_a_crash_in_the_app_gives_nothing_back_it_may_have_spent(as_, friends, paths, openai_, monkeypatch):  # noqa: F811
    monkeypatch.setattr(assistant, "_review", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        say(as_(ANA))
    assert spent(paths, ANA) == pytest.approx((4000 * 0.10 + 400 * 0.50) / MILLION)


def test_being_removed_and_added_again_does_not_refill_it(as_, friends, paths, openai_):  # noqa: F811
    openai_.usage = {"input_tokens": 0, "output_tokens": 1_980_000, "cached": 0}
    say(as_(ANA))
    as_(OWNER).delete(f"/api/people/{listed(as_(OWNER), ANA)['id']}")
    assert say(as_(ANA), form={}).status_code == 403
    as_(OWNER).post("/api/people", json={"email": ANA})
    assert say(as_(ANA)).status_code == 429


def test_the_owner_sets_each_limit_and_sees_only_what_was_spent(as_, friends, paths, openai_):  # noqa: F811
    say(as_(ANA), "Surprise party in Lisbon")
    ana = listed(as_(OWNER), ANA)
    assert ana["assistant_limit"] == 1 and ana["assistant_used"] == pytest.approx(0.0006)
    assert "Lisbon" not in as_(OWNER).get("/api/people").text
    url = f"/api/people/{ana['id']}/assistant"
    assert as_(OWNER).put(url, json={"limit": 2.5}).status_code == 200
    assert listed(as_(OWNER), ANA)["assistant_limit"] == 2.5 and listed(as_(OWNER), BEN)["assistant_limit"] == 1
    for bad in (-1, 10.01, "NaN", None):
        assert as_(OWNER).put(url, json={"limit": bad}).status_code == 422
    assert as_(ANA).put(url, json={"limit": 10}).status_code == 403
    assert as_(OWNER).put("/api/people/nobody/assistant", json={"limit": 1}).status_code == 404


def test_a_limit_of_zero_turns_it_off(as_, friends, paths, openai_):  # noqa: F811
    as_(OWNER).put(f"/api/people/{listed(as_(OWNER), ANA)['id']}/assistant", json={"limit": 0})
    assert as_(ANA).get("/api/trip-assistant").json() == {"available": False, "left_percent": 0}
    assert say(as_(ANA)).status_code == 429 and openai_.sent == []


@pytest.mark.parametrize("problem", [429, 401])
def test_a_friend_is_not_told_about_the_owners_openai_account(as_, friends, openai_, problem):  # noqa: F811
    openai_.replies = [problem]
    r = say(as_(ANA))
    assert r.status_code == 502 and "OPENAI" not in r.text and "Billing" not in r.text and "form still works" in r.text


def test_without_a_key_on_the_server_it_is_not_offered(as_, friends, monkeypatch):  # noqa: F811
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert as_(ANA).get("/api/trip-assistant").json()["available"] is False
    r = say(as_(ANA))
    assert r.status_code == 503 and "OPENAI" not in r.text


def test_a_long_chat_drops_its_oldest_messages_and_a_huge_form_is_refused(as_, friends, paths, openai_):  # noqa: F811
    history = [{"role": r, "content": f"{i} " + "é" * 3900} for i in range(20) for r in ("user", "assistant")]
    assert say(as_(ANA), "the newest", history).status_code == 200
    sent = openai_.sent[0]["input"]
    assert len(json.dumps(sent, ensure_ascii=False).encode()) < assistant.MAX_INPUT_BYTES + 5000
    assert sent[0]["role"] == "user" and "the newest" in json.dumps(sent[-1]) and len(sent) > 3
    form = as_(ANA).get("/api/settings/defaults").json()["new_trip"] | {"origin": "A" * 200_000}
    r = say(as_(ANA), form=form)
    assert r.status_code == 422 and len(openai_.sent) == 1


def test_the_month_is_the_servers(monkeypatch):
    assert allowance.month() == f"{datetime.now():%Y-%m}"


def test_the_owners_other_secrets_stay_the_owners(paths, monkeypatch):  # noqa: F811
    for name in ("SERPAPI_API_KEY", "OPENAI_API_KEY", "DISCORD_WEBHOOK_URL"):
        monkeypatch.setenv(name, "env")
    ana = friend_paths(paths)
    assert services.openai_key(ana) == "env" and services.serpapi_key(ana) == "" and services.discord_url(ana) == ""


def test_openai_is_never_asked_again_behind_the_allowances_back():
    """The library's own retry after a timeout could be charged twice and counted once. Uses the real client."""
    client = assistant.make_client("test")
    assert client.max_retries == 0
    client.close()
