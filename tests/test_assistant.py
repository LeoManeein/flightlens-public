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
    for want in (["DL"], []):  # an empty list is left out of a saved trip, but the form still has to hear of it
        replies.append({"reply": "ok", "changes": [change("prefs.only_carriers", want)]})
        assert say(client, blank(client)).json()["changes"] == {"prefs.only_carriers": want}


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


def stops(*codes, nights=2, **more):
    return [{"place": c, "nights": nights, "by": "fly", "overnight": False} | more for c in codes]


def with_stops(client, **more):
    """The form with a trip of several stops in it, as the browser sends it."""
    return {**blank(client), "name": "west", "origin": "BOS", "destination": "DEN",
            "tour": {"leave": "2038-03-05", "back": "2038-03-12", "flex_days": 0, "places": stops("DEN", "SEA"), "any_order": False,
                     "home_by": "fly", **more}}


def test_several_stops_arrive_as_one_change_so_undo_removes_them_all(llm):
    client, _, replies = llm
    replies.append({"reply": "ok", "changes": [
        change("tour.places", [{"place": "den", "nights": 3}, {"place": "SEA", "nights": 2, "by": "own"}]),
        change("tour.leave", "2038-03-05"), change("origin", "BOS")]})
    r = say(client, blank(client), "Denver 3 nights, then drive to Seattle for 2").json()
    assert r["rejected"] == [] and r["changes"] == {"origin": "BOS", "tour": {
        "leave": "2038-03-05", "back": "", "flex_days": 0, "any_order": False, "home_by": "fly",
        "places": [*stops("DEN", nights=3), *stops("SEA", by="own")]}}


def test_a_trip_that_has_stops_is_changed_part_by_part(llm):
    client, _, replies = llm
    replies.append({"reply": "ok", "changes": [change("tour.flex_days", 1), change("tour.places", stops("SEA", "DEN"))]})
    assert say(client, with_stops(client)).json()["changes"] == {"tour.flex_days": 1, "tour.places": stops("SEA", "DEN")}


def test_stops_can_become_one_stay_again(llm):
    client, _, replies = llm
    replies.append({"reply": "ok", "changes": [change("tour", None), change("destination", "DEN"),
                                               change("dates.pairs", [["2038-03-05", "2038-03-12"]])]})
    assert say(client, with_stops(client)).json()["changes"] == {
        "tour": None, "destination": "DEN", "dates.pairs": [["2038-03-05", "2038-03-12"]], "date_mode": "pairs"}


@pytest.mark.parametrize("changes, why", [
    ([change("tour.places", stops("DEN", "SEA", nights=6))], "you asked for 12 nights, but these dates leave room for 7"),
    ([change("tour.leave", "2020-03-05")], "in the past"),
    ([change("tour.places", stops("Denver", "SEA"))], "3-letter airport codes"),
    ([change("tour.places", stops("DEN"))], "at least 2 items"),
    ([change("tour.places", stops("DEN", "XYZ"))], "no airport has the code XYZ"),
    ([change("tour.leave", "2038-03-04"), change("outbound.depart_between", {"start": "17:00", "end": None})], "doesn't use this"),
    ([change("tour", {"leave": "2038-03-05"})], "can only be null"),
])
def test_stops_that_cannot_be_searched_go_back_to_the_model_with_the_reason(llm, changes, why):
    client, sent, replies = llm
    replies += [{"reply": "Done", "changes": changes}, {"reply": "Which should give?", "changes": []}]
    r = say(client, with_stops(client)).json()
    assert r["reply"] == "Which should give?" and r["changes"] == {} and r["rejected"] == []
    assert why in sent[1]["input"][-1]["content"]


def test_too_many_searches_come_back_with_what_does_fit(llm):
    client, sent, replies = llm
    wide = [change("tour.places", stops("DEN", "PHX", "SEA")), change("tour.any_order", True), change("tour.flex_days", 1),
            change("tour.back", "2038-03-14")]
    replies += [{"reply": "Done", "changes": wide}, {"reply": "Fixed days", "changes": [*wide[:2], wide[3]]}]
    r = say(client, with_stops(client)).json()
    assert "It fits with tour.flex_days 0 and tour.any_order true" in sent[1]["input"][-1]["content"]
    assert r["changes"]["tour.any_order"] is True and r["rejected"] == []


def test_flights_between_stops_get_their_own_days(llm):
    client, sent, replies = llm
    there, onward = stops("DEN", "SEA")
    dated = [there, {**onward, "day": "2038-03-08", "day_until": "2038-03-09"}]
    replies.append({"reply": "ok", "changes": [change("tour.places", dated), change("tour.leave_until", "2038-03-06")]})
    changes = say(client, with_stops(client, any_order=True)).json()["changes"]
    assert changes == {"tour.places": dated, "tour.leave_until": "2038-03-06", "tour.any_order": False}  # as in the form
    replies.append({"reply": "ok", "changes": []})
    say(client, with_stops(client, places=dated, leave_until="2038-03-06"))
    assert "Nights possible at each stop: DEN 2 to 4, SEA 3 to 4" in sent[-1]["input"][-1]["content"][0]["text"]


@pytest.mark.parametrize("field", ["leave_until", "back_until"])
def test_a_range_can_go_back_to_one_day(llm, field):
    client, _, replies = llm
    until = {"leave_until": "2038-03-06", "back_until": "2038-03-13"}[field]
    replies.append({"reply": "ok", "changes": [change(f"tour.{field}", None)]})
    r = say(client, with_stops(client, **{field: until}))
    assert r.status_code == 200 and r.json()["changes"] == {f"tour.{field}": None}


@pytest.mark.parametrize("form, sent, days", [
    # a range in place of days either side: the flight home keeps the days it had
    ({"flex_days": 1}, {"leave": "2038-03-04", "leave_until": "2038-03-06"}, ("2038-03-04", "2038-03-06", "2038-03-11", "2038-03-13", 0)),
    ({"flex_days": 1}, {"back_until": "2038-03-14"}, ("2038-03-04", "2038-03-06", "2038-03-11", "2038-03-14", 0)),
    ({"flex_days": 1}, {"leave": "2038-03-04"}, ("2038-03-04", None, "2038-03-12", None, 1)),
    # days either side in place of a range: from its middle
    ({"leave": "2038-03-04", "leave_until": "2038-03-06"}, {"flex_days": 2}, ("2038-03-05", None, "2038-03-12", None, 2)),
    # both at once: the range is what it says, and the other flight gets the days either side
    ({}, {"leave": "2038-03-04", "leave_until": "2038-03-05", "flex_days": 1}, ("2038-03-04", "2038-03-05", "2038-03-11", "2038-03-13", 0)),
])
def test_a_range_and_days_either_side_never_add_up(llm, form, sent, days):
    client, asked, replies = llm
    now = with_stops(client, **form)
    replies.append({"reply": "ok", "changes": [change(f"tour.{f}", v) for f, v in sent.items()]})
    r = say(client, now).json()
    after = now["tour"] | {f.removeprefix("tour."): v for f, v in r["changes"].items()}
    assert tuple(after.get(f) for f in ("leave", "leave_until", "back", "back_until", "flex_days")) == days and len(asked) == 1


def test_a_new_first_day_does_not_quietly_keep_the_old_last_day(llm):
    client, sent, replies = llm
    form = with_stops(client, leave_until="2038-03-07")
    replies += [{"reply": "Done", "changes": [change("tour.leave", "2038-03-03")]},
                {"reply": "Done", "changes": [change("tour.leave", "2038-03-03"), change("tour.leave_until", None)]}]
    r = say(client, form).json()
    assert "tour.leave_until is still 2038-03-07" in sent[1]["input"][-1]["content"]
    assert r["changes"] == {"tour.leave": "2038-03-03", "tour.leave_until": None} and r["rejected"] == []


def test_a_day_is_not_dropped_without_saying_so(llm):
    client, sent, replies = llm
    there, onward = stops("DEN", "SEA")
    form = with_stops(client, places=[there, {**onward, "day": "2038-03-08"}])
    longer = {"reply": "Done", "changes": [change("tour.places", [there, {**onward, "nights": 2}])]}
    replies += [longer, {**longer, "reply": "I took the day off"}]
    r = say(client, form).json()
    assert "the flight to SEA would lose its day" in sent[1]["input"][-1]["content"]
    assert r["changes"] and r["rejected"] == []  # sent again, so it was meant


@pytest.mark.parametrize("kept", [
    lambda there, onward: [there, {**onward, "day": "2038-03-09"}],      # moved
    lambda there, onward: [{**onward, "day": None}, there],              # first now: it leaves on the day they leave home
    lambda there, onward: [there, {**onward, "day": None, "by": "own"}],  # no flight any more
    lambda there, onward: [there, {**onward, "place": "PHX", "day": None}],
])
def test_a_day_that_moves_or_has_no_flight_left_is_not_questioned(llm, kept):
    client, sent, replies = llm
    there, onward = stops("DEN", "SEA")
    replies.append({"reply": "Done", "changes": [change("tour.places", kept(there, onward))]})
    say(client, with_stops(client, places=[there, {**onward, "day": "2038-03-08"}]))
    assert len(sent) == 1


def test_any_order_is_refused_while_a_flight_has_its_own_day(llm):
    client, sent, replies = llm
    there, onward = stops("DEN", "SEA")
    replies += [{"reply": "Done", "changes": [change("tour.any_order", True)]}, {"reply": "Which should give?", "changes": []}]
    r = say(client, with_stops(client, places=[there, {**onward, "day": "2038-03-08"}])).json()
    assert r["changes"] == {} and "has its own day" in sent[1]["input"][-1]["content"]


def test_a_range_that_has_passed_is_in_the_past(llm):
    client, sent, replies = llm
    replies += [{"reply": "Done", "changes": [change("tour.leave", "2020-03-05"), change("tour.leave_until", "2020-03-06")]},
                {"reply": "When?", "changes": []}]
    say(client, with_stops(client, back="2020-03-20"))
    assert "in the past" in sent[1]["input"][-1]["content"]


def test_stops_still_wrong_after_the_second_try_stay_because_the_form_says_why(llm):
    client, _, replies = llm
    wrong = {"reply": "Too many nights. Which should give?", "changes": [change("tour.places", stops("DEN", "SEA", nights=6))]}
    replies += [wrong, wrong]
    assert say(client, with_stops(client)).json()["changes"] == {"tour.places": stops("DEN", "SEA", nights=6)}


def test_the_model_is_told_the_nights_and_searches_worked_out_by_code(llm):
    client, sent, replies = llm
    replies += [{"reply": "ok", "changes": []}] * 3
    say(client, with_stops(client))
    told = json.dumps(sent[0]["input"])
    assert "This trip is several stops" in told and "7 nights for the stops, 3 of them spare" in told and "Still missing: nothing" in told
    assert "dates.patterns" not in told and "Round trips this form would search" not in told
    say(client, with_stops(client, back="", places=stops("DEN", "")))      # half filled in, as the browser sends it
    assert "Still missing: a city for every stop, the day they fly home" in json.dumps(sent[1]["input"])
    say(client, blank(client))
    assert "This trip is one stay" in json.dumps(sent[2]["input"])


LATE = {"start": "17:00:00", "end": None}


def test_flight_times_of_several_stops_are_set_part_by_part(llm):
    client, sent, replies = llm
    replies.append({"reply": "ok", "changes": [change("tour.there.depart_between", {"start": "17:00", "end": None}),
                                               change("tour.between.arrive_same_day", True), change("tour.home.arrive_between", None)]})
    r = say(client, with_stops(client)).json()
    assert len(sent) == 1 and r["changes"] == {
        "tour.there.depart_between": LATE, "tour.between.arrive_same_day": True, "tour.home.arrive_between": None}


def test_new_stops_bring_their_times_and_those_already_in_the_form(llm):
    client, _, replies = llm
    form = blank(client) | {"origin": "BOS"}
    form["return"] = {"depart_between": None, "arrive_between": {"start": None, "end": "21:00:00"}, "arrive_same_day": False}
    replies.append({"reply": "ok", "changes": [change("tour.places", stops("DEN", "SEA")),
                                               change("tour.there.depart_between", {"start": "17:00", "end": None})]})
    got = say(client, form).json()["changes"]
    assert list(got) == ["tour"] and got["tour"]["there"] == {"depart_between": LATE} and got["tour"]["home"] == form["return"]
    assert "between" not in got["tour"]


@pytest.mark.parametrize("window, why", [({"start": "20:00", "end": "08:00"}, "before its start"), ({"start": "late", "end": None}, "")])
def test_a_flight_time_that_cannot_be_is_refused(window, why):
    with pytest.raises(ValueError, match=why):
        assistant._check("tour.home.depart_between", json.dumps(window), set())


@pytest.mark.parametrize("own", [change("tour.places", [*stops("DEN", by="own"), *stops("SEA")]), change("tour.home_by", "own")])
def test_leaving_out_the_flight_from_or_to_home_is_questioned_once(llm, own):
    """Seen live: "Tokyo, Kyoto, then back to Tokyo" left out the flight from home without saying so."""
    client, sent, replies = llm
    replies += [{"reply": "Done", "changes": [own]}] * 2
    r = say(client, with_stops(client)).json()
    assert len(sent) == 2 and "no flight" in sent[1]["input"][-1]["content"]
    assert list(r["changes"]) == [own["field"]]  # they did ask for it, so it stays the second time
    form = with_stops(client, home_by="own", places=[*stops("DEN", by="own"), *stops("SEA")])
    replies.append({"reply": "ok", "changes": [change("tour.flex_days", 1)]})
    say(client, form)
    assert len(sent) == 3  # it was that way already


def test_a_train_between_stops_is_not_questioned(llm):
    client, sent, replies = llm
    replies.append({"reply": "ok", "changes": [change("tour.places", [*stops("DEN"), *stops("SEA", by="own")])]})
    say(client, with_stops(client))
    assert len(sent) == 1


def test_the_model_sees_what_its_earlier_answers_replaced(llm):
    """So "put it back" restores what was there. The form alone no longer shows it."""
    client, sent, replies = llm
    replies.append({"reply": "Seattle is back.", "changes": []})
    gone = {"role": "assistant", "content": "Removed Seattle.", "replaced": {"tour.places": stops("DEN", "SEA", nights=3), "nonsense": 1}}
    history = [{"role": "user", "content": "Remove Seattle"}, gone]
    assert say(client, with_stops(client, places=stops("DEN", "LAX")), "put it back", history).status_code == 200
    context = sent[0]["input"][-1]["content"][0]["text"]
    line = next(x for x in context.splitlines() if "Remove Seattle" in x)
    assert "tour.places" in line and '"SEA"' in line and "nonsense" not in context
    assert all(m.keys() == {"role", "content"} for m in sent[0]["input"])


def test_replaced_stops_are_listed_as_the_fields_that_bring_them_back(llm):
    client, sent, replies = llm
    replies.append({"reply": "ok", "changes": []})
    tour = with_stops(client, places=stops("DEN", "SEA", "LAX"))["tour"]
    gone = {"role": "assistant", "content": "One stay now.", "replaced": {"tour": tour, "destination": ""}}
    say(client, blank(client), "go back to the three cities", [{"role": "user", "content": "just Denver"}, gone])
    line = next(x for x in sent[0]["input"][-1]["content"][0]["text"].splitlines() if "just Denver" in x)
    assert "tour.places" in line and "tour.leave" in line and '"tour":' not in line
    assert '"destination"' not in line  # stops don't use it, so sending it back would be refused


def test_old_values_are_dropped_before_the_message_gets_too_long(llm, monkeypatch):
    client, sent, replies = llm
    replies += [{"reply": "ok", "changes": []}] * 2
    say(client, blank(client), "hi")
    monkeypatch.setattr(assistant, "MAX_INPUT_BYTES", assistant._size(sent[0]["input"]) + 1500)
    history = []
    for n in range(4):
        history += [{"role": "user", "content": f"change {n}"},
                    {"role": "assistant", "content": "ok", "replaced": {"name": f"old{n}-" + "x" * 600}}]
    assert say(client, blank(client), "hi", history).status_code == 200
    context = json.dumps(sent[1]["input"])
    assert "old3-" in context and "old0-" not in context


def test_the_newest_old_value_comes_first(llm):
    client, sent, replies = llm
    replies.append({"reply": "ok", "changes": []})
    history = []
    for asked, old in (("after 5", None), ("after 8", {"start": "17:00:00", "end": None})):
        history += [{"role": "user", "content": asked},
                    {"role": "assistant", "content": "ok", "replaced": {"outbound.depart_between": old}}]
    say(client, blank(client), "go back to the time before", history)
    context = sent[0]["input"][-1]["content"][0]["text"]
    assert context.index('"after 8"') < context.index('"after 5"')


def test_the_one_stay_still_in_the_form_is_mentioned_beside_the_stops(llm):
    """So "go back to just Denver" doesn't ask for dates that come back by themselves."""
    client, sent, replies = llm
    replies += [{"reply": "ok", "changes": []}] * 2
    form = with_stops(client)
    say(client, form)
    form["dates"] = {**form["dates"], "start": "2038-03-01", "end": "2038-03-31", "patterns": [{"depart": "fri", "return": "sun"}]}
    say(client, form)
    without, kept = (s["input"][-1]["content"][0]["text"] for s in sent)
    assert "one stay again" not in without
    line = next(x for x in kept.splitlines() if "one stay again" in x)
    assert "DEN" in line and "Fri 2038-03-05 to Sun 2038-03-07" in line


def test_flight_times_move_along_when_stops_become_one_stay(llm):
    """As the form does when the last but one stop is removed. Else "after 5 PM" would be gone without a word."""
    client, _, replies = llm
    none = {"depart_between": None, "arrive_between": None, "arrive_same_day": False}
    form = with_stops(client, there=none | {"depart_between": LATE}, between=none, home=none | {"arrive_same_day": True})
    replies.append({"reply": "ok", "changes": [change("tour", None), change("destination", "DEN"),
                                               change("return.arrive_same_day", False)]})
    got = say(client, form).json()["changes"]
    assert got["outbound.depart_between"] == LATE and got["return.arrive_same_day"] is False  # the answer's own value stays


@pytest.mark.parametrize("field", ["outbound.depart_between", "tour.home.arrive_between"])
def test_an_empty_time_limit_is_no_limit(field):
    assert assistant._check(field, '{"start": null, "end": null}', set()) is None


def test_a_proposed_name_keeps_to_the_limit():
    from flightlens.assistant import _check
    assert _check("name", '"' + "a" * 80 + '"', set()) == "a" * 80
    with pytest.raises(ValueError, match="80 characters"):
        _check("name", '"' + "a" * 81 + '"', set())


# ---- flexible dates ------------------------------------------------------------------------------
FLEX = {"one_way": False, "nights": None, "months": [], "leave_on": [], "home_on": [], "skip_weeks": [], "all": False, "estimate": False}


def flexible_form(client, **flex):
    form = blank(client)
    form["dates"] = {**form["dates"], "flex": {**FLEX, **flex}}
    return form


def test_two_weeks_in_august_fills_in_a_length_and_a_month(llm):
    client, _, replies = llm
    replies += [{"reply": "ok", "changes": [change("dates.flex.nights", [14, 14]), change("dates.flex.months", ["2038-08"])],
                     "suggestions": []}]
    form = flexible_form(client, one_way=True) | {"date_mode": "pairs"}
    form["dates"] |= {"start": "2038-01-01", "end": "2038-02-01"}
    got = say(client, form, "two weeks in August").json()
    assert got["rejected"] == [] and got["changes"] == {
        "dates.flex.nights": [14, 14], "dates.flex.months": ["2038-08"], "date_mode": "patterns", "dates.start": None, "dates.end": None,
        "dates.flex.one_way": False}


def test_a_length_that_never_comes_home_on_the_chosen_day_is_refused(llm):
    client, _, replies = llm
    bad = {"reply": "ok", "changes": [change("dates.flex.nights", [7, 7]), change("dates.flex.months", ["2038-08"]),
                                      change("dates.flex.leave_on", ["wed"]), change("dates.flex.home_on", ["sun"])], "suggestions": []}
    replies += [bad, bad]
    got = say(client, flexible_form(client)).json()
    assert got["changes"] == {} and {r["field"] for r in got["rejected"]} >= {"dates.flex.nights", "dates.flex.home_on"}


def test_the_model_is_told_the_days_of_a_one_way(llm):
    client, sent, replies = llm
    replies += [{"reply": "ok", "changes": [], "suggestions": []}]
    say(client, flexible_form(client, one_way=True, months=["2038-08"], leave_on=["wed"]) | {"date_mode": "patterns"})
    assert "One way. Days this form allows: Wed 2038-08-04" in str(sent[-1])


FRI_SUN = [{"depart": "fri", "return": "sun"}]


def test_weekends_can_be_left_out_and_put_back(llm):
    client, _, replies = llm
    form = flexible_form(client, months=["2038-02"])
    form["dates"]["patterns"] = FRI_SUN
    replies += [{"reply": "ok", "changes": [change("dates.flex.skip_weeks", ["2038-02-12"])], "suggestions": []},
                {"reply": "ok", "changes": [change("dates.flex.skip_weeks", [])], "suggestions": []}]
    got = say(client, form, "not the 12th").json()
    assert got["rejected"] == [] and got["changes"]["dates.flex.skip_weeks"] == ["2038-02-08"]  # the Monday of that week
    form["dates"]["flex"]["skip_weeks"] = ["2038-02-08"]
    assert say(client, form, "put it back").json()["changes"]["dates.flex.skip_weeks"] == []


def test_a_length_of_stay_has_no_fewest_hours_there(llm):
    client, _, replies = llm
    form = flexible_form(client, months=["2038-08"])
    form["prefs"]["min_hours_at_destination"] = 48
    replies += [{"reply": "ok", "changes": [change("dates.flex.nights", [7, 7])], "suggestions": []}]
    assert say(client, form, "a week").json()["changes"]["prefs.min_hours_at_destination"] is None
    form["dates"]["flex"]["nights"], form["prefs"]["min_hours_at_destination"] = [7, 7], None
    ask = {"reply": "ok", "changes": [change("prefs.min_hours_at_destination", 100)], "suggestions": []}
    replies += [ask, ask]
    got = say(client, form, "at least 100 hours").json()
    assert got["changes"] == {} and "nights" in got["rejected"][0]["reason"]


def test_a_holiday_replaces_the_months_and_gets_a_length(llm):
    client, _, replies = llm
    form = flexible_form(client, months=["2038-08"])
    form["dates"]["patterns"] = FRI_SUN
    replies += [{"reply": "ok", "changes": [change("dates.flex.around", "2038-02-15")], "suggestions": []},
                {"reply": "ok", "changes": [change("dates.flex.months", ["2038-08"])], "suggestions": []}]
    got = say(client, form, "around Presidents' Day").json()
    assert got["rejected"] == [] and got["changes"] == {
        "dates.flex.around": "2038-02-15", "dates.flex.months": [], "dates.flex.nights": [4, 9], "date_mode": "patterns"}
    form["dates"]["flex"] |= {"around": "2038-02-15", "months": [], "nights": [4, 9]}
    assert say(client, form, "August instead").json()["changes"]["dates.flex.around"] is None


def test_a_very_long_stay_is_ranked_by_price_alone(llm):
    client, _, replies = llm
    form = flexible_form(client, months=["2038-08"])
    replies += [{"reply": "ok", "changes": [change("dates.flex.nights", [55, 65])], "suggestions": []},
                {"reply": "ok", "changes": [change("dates.flex.nights", [7, 7])], "suggestions": []}]
    got = say(client, form, "two months").json()["changes"]
    assert got["prefs.pto_day_cost"] == got["prefs.extra_day_value"] == 0
    form["dates"]["flex"]["nights"], form["prefs"]["pto_day_cost"], form["prefs"]["extra_day_value"] = [55, 65], 0, 0
    got = say(client, form, "a week").json()["changes"]
    assert (got["prefs.pto_day_cost"], got["prefs.extra_day_value"]) == (150, 100)
