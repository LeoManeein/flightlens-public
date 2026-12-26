"""The trip-form assistant: it proposes field changes, never saves. No live calls (MockTransport)."""
import json

import httpx2
import openai
import pytest
from test_api import env  # noqa: F401  (fixture)

from flightlens import assistant


@pytest.fixture
def llm(env, monkeypatch):  # noqa: F811
    """Scripted OpenAI: `replies` are returned in order; request bodies are recorded."""
    _, client = env
    sent, replies = [], []

    def handler(request):
        assert request.url.path == "/v1/responses"
        sent.append(json.loads(request.content))
        r = replies.pop(0)
        if isinstance(r, int):
            return httpx2.Response(r, json={"error": {"type": "server_error", "code": None, "param": None, "message": "boom"}})
        if isinstance(r, str) and r.startswith("quota"):
            return httpx2.Response(429, json={"error": {"type": "insufficient_quota", "code": "insufficient_quota", "message": "boom"}})
        text, stop = (r, "completed") if not isinstance(r, tuple) else r
        if isinstance(text, dict):
            text = {"suggestions": [], **text}  # the schema makes the model always send it
        part = {"type": "output_text", "text": text if isinstance(text, str) else json.dumps(text), "annotations": []}
        if stop == "refusal":
            part, stop = {"type": "refusal", "refusal": "no"}, "completed"
        return httpx2.Response(200, json={
            "id": "resp_1", "object": "response", "created_at": 1, "model": assistant.MODEL, "status": stop, "error": None,
            "incomplete_details": {"reason": "max_output_tokens"} if stop == "incomplete" else None,
            "output": [{"id": "msg_1", "type": "message", "role": "assistant", "status": stop, "content": [part]}],
            "parallel_tool_calls": True, "tool_choice": "auto", "tools": []})

    monkeypatch.setattr(assistant, "make_client", lambda key: openai.OpenAI(
        api_key="test", max_retries=0, http_client=openai.DefaultHttpxClient(transport=httpx2.MockTransport(handler))))
    return client, sent, replies


def blank(client):
    form = client.get("/api/settings/defaults").json()["new_trip"]
    return {**form, "outbound_dates": [], "inbound_dates": [], "date_mode": "patterns"}


def say(client, form, text="hi", history=(), editing=None):
    return client.post("/api/trip-assistant", json={
        "form": form, "editing": editing, "messages": [*history, {"role": "user", "content": text}]})


def change(field, value):
    return {"field": field, "value": json.dumps(value)}


def test_changes_come_back_validated_and_nothing_is_saved(llm):
    client, _, replies = llm
    before = client.get("/api/trips").json()
    replies.append({"reply": "Which weekends?", "changes": [
        change("name", "Denver Ski"), change("destination", "den"), change("prefs.max_stops", 0),
        change("target_price", 300), change("outbound.depart_between", {"start": "17:00", "end": None})]})
    r = say(client, blank(client), "Denver, nonstop, after 5pm, under $300").json()
    assert r["reply"] == "Which weekends?" and r["rejected"] == []
    assert r["changes"] == {"name": "denver-ski", "destination": "DEN", "prefs.max_stops": 0, "target_price": 300,
                            "outbound.depart_between": {"start": "17:00:00", "end": None}}
    assert client.get("/api/trips").json() == before


def test_every_message_carries_the_current_form_and_the_history(llm):
    client, sent, replies = llm
    form = blank(client)
    form["destination"] = "SEA"          # typed by hand after the chat said DEN
    form["outbound_dates"] = [""]        # a half-filled row must not break the chat
    replies.append({"reply": "ok", "changes": []})
    assert say(client, form, "where am I going?", [{"role": "user", "content": "Denver"},
                                                   {"role": "assistant", "content": "Set to DEN."}]).status_code == 200
    msgs = sent[0]["input"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    last = json.dumps(msgs[-1])
    assert "SEA" in last and "where am I going?" in last
    assert "SEA" not in json.dumps(msgs[:-1])


def test_dates_that_will_be_searched_and_gaps_are_computed_by_code(llm):
    client, sent, replies = llm
    form = blank(client)
    form["dates"] |= {"start": "2038-03-05", "end": "2038-03-12", "extend_through_holidays": False}
    form["origin"] = "BOS"
    replies.append({"reply": "ok", "changes": []})
    say(client, form)
    context = sent[0]["input"][-1]["content"][0]["text"]
    assert "Fri 2038-03-05 to Sun 2038-03-07" in context and "Fri 2038-03-12 to Sun 2038-03-14" in context
    assert "Still missing: name, destination" in context


def test_an_inactive_date_mode_does_not_count_as_dates(llm):
    client, sent, replies = llm
    form = blank(client) | {"date_mode": "pairs"}
    form["dates"] |= {"start": "2038-03-05", "end": "2038-03-12"}   # patterns are dropped on save in this mode
    replies.append({"reply": "ok", "changes": []})
    say(client, form)
    context = sent[0]["input"][-1]["content"][0]["text"]
    assert "2038-03-05 to" not in context and "travel dates" in context


def test_date_preview_includes_only_searchable_one_way_dates(llm):
    client, sent, replies = llm
    form = blank(client) | {"outbound_dates": ["", "2000-01-01"], "inbound_dates": ["2038-03-12"]}
    replies.append({"reply": "ok", "changes": []})
    say(client, form)
    context = sent[0]["input"][-1]["content"][0]["text"]
    assert "Outbound-only dates this form would search: none" in context
    assert "Inbound-only dates this form would search: Fri 2038-03-12" in context
    assert "travel dates" not in context


def test_date_preview_handles_an_invalid_date_object(llm):
    client, sent, replies = llm
    replies.append({"reply": "ok", "changes": []})
    assert say(client, blank(client) | {"dates": ["2038-03-12"]}).status_code == 200
    assert "a date in the form is incomplete" in sent[0]["input"][-1]["content"][0]["text"]


def test_setting_pairs_also_switches_the_date_mode(llm):
    client, _, replies = llm
    replies.append({"reply": "ok", "changes": [change("dates.pairs", [["2038-03-05", "2038-03-08"]])]})
    assert say(client, blank(client)).json()["changes"] == {
        "dates.pairs": [["2038-03-05", "2038-03-08"]], "date_mode": "pairs"}


def test_date_changes_in_an_explicitly_inactive_mode_are_rejected(llm):
    client, _, replies = llm
    replies += [{"reply": "ok", "changes": [change("date_mode", "patterns"),
                                           change("dates.pairs", [["2038-03-05", "2038-03-08"]])]}] * 2
    result = say(client, blank(client)).json()
    assert "dates.pairs" not in result["changes"]
    assert [item["field"] for item in result["rejected"]] == ["dates.pairs"]


@pytest.mark.parametrize("bad", [
    change("destination", "Denver"), change("dates.start", "next friday"), change("dates.pairs", [["2038-03-08", "2038-03-05"]]),
    change("prefs.max_stops", 7), change("target_price", -5), change("target_price", "NaN"),
    change("outbound.depart_between", {"start": "17:00Z"}), change("name", "weekend-trip"),
    {"field": "name", "value": "{oops"}])
def test_invalid_values_are_retried_once_then_reported_not_applied(llm, bad):
    client, sent, replies = llm
    replies += [{"reply": "done", "changes": [bad, change("origin", "BOS")]}] * 2
    r = say(client, blank(client)).json()
    assert len(sent) == 2 and "origin" in r["changes"] and bad["field"] not in r["changes"]
    assert [x["field"] for x in r["rejected"]] == [bad["field"]]


def test_a_corrected_retry_is_used(llm):
    client, sent, replies = llm
    replies += [{"reply": "Denver it is", "changes": [change("destination", "Denver")]},
                {"reply": "Set to DEN", "changes": [change("destination", "DEN")]}]
    r = say(client, blank(client)).json()
    assert r == {"reply": "Set to DEN", "changes": {"destination": "DEN"}, "rejected": [], "suggestions": [], "left_percent": None}
    assert [m["role"] for m in sent[1]["input"]] == ["user", "assistant", "user"]


def test_editing_a_trip_may_keep_its_own_name(llm):
    client, _, replies = llm
    form = client.get("/api/trips/weekend-trip").json() | {"date_mode": "patterns"}
    replies.append({"reply": "ok", "changes": [change("name", "weekend-trip")]})
    assert say(client, form, editing="weekend-trip").json()["rejected"] == []


@pytest.mark.parametrize("reply", [500, ("", "refusal"), ('{"reply": "cut', "incomplete")])
def test_llm_failures_are_errors_not_empty_answers(llm, reply):
    client, _, replies = llm
    replies.append(reply)
    r = say(client, blank(client))
    assert r.status_code == 502 and "form still works" in r.json()["detail"]


def test_without_a_key_it_says_how_to_set_one(env, monkeypatch):  # noqa: F811
    _, client = env
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    r = say(client, blank(client))
    assert r.status_code == 503 and "OPENAI_API_KEY" in r.json()["detail"]


def test_a_key_without_api_credit_says_so(llm):
    client, _, replies = llm
    replies.append("quota")
    assert "credit" in say(client, blank(client)).json()["detail"]


def test_openai_is_asked_not_to_store_the_conversation(llm):
    client, sent, replies = llm
    replies.append({"reply": "ok", "changes": []})
    say(client, blank(client))
    assert sent[0]["store"] is False and sent[0]["model"] == "gpt-6-luna"


def test_airline_codes_are_uppercased(llm):
    client, _, replies = llm
    replies.append({"reply": "ok", "changes": [change("prefs.exclude_carriers", ["nk", "F9"])]})
    assert say(client, blank(client)).json()["changes"] == {"prefs.exclude_carriers": ["NK", "F9"]}


@pytest.mark.parametrize("changes", [
    [change("prefs.exclude_carriers", ["Spirit"])],
    [change("dates.pairs", [["2020-03-06", "2020-03-08"]])],                                # already past
    [change("dates.start", "2038-03-26"), change("dates.end", "2038-03-05")],               # reversed
    [change("dates.start", "2038-03-08"), change("dates.end", "2038-03-10")],               # Mon-Wed, but the pattern leaves on Fridays
    [change("outbound_dates", ["2020-03-06"])]])
def test_values_that_would_silently_do_nothing_are_rejected(llm, changes):
    client, sent, replies = llm
    replies += [{"reply": "Press Save trip", "changes": [*changes, change("origin", "BOS")]}] * 2
    r = say(client, blank(client)).json()
    assert len(sent) == 2 and r["changes"] == {"origin": "BOS"}
    assert [x["field"] for x in r["rejected"]] == [c["field"] for c in changes]


@pytest.mark.parametrize("changes", [
    [change("dates.start", "2038-03-05")],                                                  # the end date is still to come
    [change("dates.pairs", [["2020-03-06", "2020-03-08"], ["2038-03-05", "2038-03-08"]])],   # an old pair kept beside a new one
    [change("dates.pairs", [])], [change("outbound_dates", [])]])
def test_unfinished_or_cleared_dates_are_accepted(llm, changes):
    client, sent, replies = llm
    replies.append({"reply": "ok", "changes": changes})
    r = say(client, blank(client)).json()
    assert len(sent) == 1 and r["rejected"] == [] and changes[0]["field"] in r["changes"]


def test_suggested_replies_are_short_unique_and_few(llm):
    client, sent, replies = llm
    replies.append({"reply": "Which airport?", "changes": [],
                    "suggestions": [" MIA ", "MIA", "", "x" * 61, "JFK", "EWR", "Any of them", "One too many"]})
    assert say(client, blank(client), "New York").json()["suggestions"] == ["MIA", "JFK", "EWR", "Any of them"]
    schema = sent[0]["text"]["format"]
    assert schema["strict"] is True and "suggestions" in schema["schema"]["required"]


def test_a_skipped_date_not_filled_in_yet_does_not_hide_the_searched_dates(llm):
    client, sent, replies = llm
    form = blank(client)
    form["dates"] = {**form["dates"], "start": "2038-03-05", "end": "2038-03-05",
                     "patterns": [{"depart": "fri", "return": "sun"}], "exclude_dates": [""]}
    replies.append({"reply": "ok", "changes": []})
    say(client, form)
    assert "Fri 2038-03-05 to Sun 2038-03-07" in json.dumps(sent[0])


def test_a_search_window_can_be_chosen(llm):
    client, _, replies = llm
    replies.append({"reply": "ok", "changes": [change("monitor.times", ["early morning"])]})
    assert say(client, blank(client)).json()["changes"] == {"monitor.times": ["early morning"]}


def test_a_weekly_search_can_be_chosen(llm):
    client, _, replies = llm
    replies.append({"reply": "ok", "changes": [change("monitor.enabled", True), change("monitor.weekday", "Thursday")]})
    assert say(client, blank(client)).json()["changes"] == {"monitor.enabled": True, "monitor.weekday": "thu"}


def test_a_city_can_fill_in_several_airports():
    assert assistant._check("origin", '"jfk, LGA"', set()) == "JFK,LGA"
    for bad in ('"New York"', '"JFK,NYCX"', '""'):
        with pytest.raises(ValueError):
            assistant._check("origin", bad, set())
