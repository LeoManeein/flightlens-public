"""Chat helper for the trip form. An OpenAI model proposes field changes and asks about gaps; the user reviews
and saves. It never saves a trip, starts a search, or supplies prices.

The browser's form is the only state: every message carries the whole current form, so hand edits are
always seen. Every proposed value goes through TripConfig before it reaches the form."""
from __future__ import annotations

import json
import re
from copy import deepcopy
from datetime import date, time
from math import isfinite
from typing import Any, Literal

import openai
from pydantic import BaseModel, Field, ValidationError

from flightlens.config import WINDOWS, DateSpec, TripConfig, split_airports
from flightlens.dates import expand_date_pairs
from flightlens.workdays import WorkCalendar

MODEL = "gpt-6-luna"  # as good as GPT-6.1 Terra at filling this form, for a tenth of the price (docs/providers.md)
MAX_DATES_SHOWN = 40
# Dollars per token (developers.openai.com/api/docs/pricing, 2026-12-25). Change them together with MODEL.
INPUT_PRICE, CACHED_PRICE, OUTPUT_PRICE = 0.10 / 1e6, 0.01 / 1e6, 0.50 / 1e6
MAX_OUTPUT_TOKENS = 16_000
MAX_INPUT_BYTES = 60_000  # the form and the chat together; older messages are left out to fit

# Every field the form shows, with what it means. This is both the allow-list and the model's guide.
FIELDS = {
    "name": "short trip name, lowercase-with-dashes, e.g. \"denver-ski\"",
    "origin": "departure airports, 3-letter IATA codes joined by commas, e.g. \"BOS\" or \"JFK,LGA,EWR\". One search covers them all",
    "destination": "arrival airports, same form. Several cities are fine (\"LIS,OPO,FAO\") when any of them would do for one trip",
    "target_price": "target round-trip price in USD, or null",
    "date_mode": "\"patterns\" (repeating weekdays in a range) or \"pairs\" (specific dates). Only the active mode's dates are saved",
    "dates.start": "patterns mode: first possible departure date, YYYY-MM-DD or null",
    "dates.end": "patterns mode: last possible departure date (not return date), YYYY-MM-DD or null",
    "dates.patterns": "patterns mode: list of {\"depart\": \"fri\", \"return\": \"sun\"}; "
                      "the return is the next such weekday, so a trip is 1-7 days",
    "dates.pairs": "pairs mode: list of [departure, return] dates, e.g. [[\"2030-03-01\", \"2030-03-12\"]]; use for trips over 7 days",
    "dates.exclude_dates": "list of dates never to depart or return on",
    "dates.extend_through_holidays": "true/false: when a return day runs into a holiday, also search "
                                     "returning at the end of the long weekend",
    "outbound_dates": "list of dates to track as outbound-only one-way fares, separate from round trips",
    "inbound_dates": "list of dates to track as return-only one-way fares, separate from round trips",
    "outbound.depart_between": "outbound departure window, airport-local: {\"start\": \"17:00\", \"end\": null}; "
                               "either end may be null; null = any time",
    "outbound.arrive_between": "outbound arrival window, same shape",
    "outbound.arrive_same_day": "true/false: outbound must land the day it leaves",
    "return.depart_between": "return departure window, same shape",
    "return.arrive_between": "return arrival window, same shape",
    "return.arrive_same_day": "true/false: return must land the day it leaves",
    "prefs.max_stops": "most stops each way: 0, 1 or 2 (hard filter)",
    "prefs.max_duration_hours": "most hours each way, or null for no limit (hard filter)",
    "prefs.min_hours_at_destination": "fewest hours between landing and leaving, or null (hard filter)",
    "prefs.same_home_airport": "true/false: must fly home to the airport the trip left from. Off lets it land at another "
                               "of the departure airports when that is better",
    "prefs.other_city_home": "true/false: may land in one destination city and fly home from another, e.g. into Lisbon and "
                             "home from Porto. Getting between them isn't in the price. Off keeps both in the same city. "
                             "Turn it on only if the user asks for it",
    "prefs.exclude_carriers": "list of 2-character airline codes to leave out, e.g. [\"F9\", \"G4\"]",
    "prefs.carry_on_required": "true/false: the fare must include a full-size carry-on",
    "prefs.pto_day_cost": "ranking only: dollars one day of PTO is worth",
    "prefs.extra_day_value": "ranking only: dollars an extra day at the destination is worth",
    "monitor.enabled": "true/false: search this trip automatically, every day or once a week. Its seller checks use a paid monthly budget",
    "monitor.weekday": "null = automatic searches run every day; or one day, e.g. \"tue\", to run once a week on that day. "
                       "Price drops between weekly searches can be missed",
    "monitor.times": "when automatic searches run on their day: one part of the day, [\"overnight\"] (3-6:30 AM), [\"early morning\"] "
                     "(6:30-8:30 AM), [\"midday\"] (11 AM-1 PM) or [\"evening\"] (6-8 PM), or exact local times, e.g. [\"07:00\"]",
    "monitor.verify_top": "how many of the cheapest options get a paid seller check per run, 0-10; 0 = free searches only",
    "monitor.max_calls_per_run": "most paid SerpApi calls per run",
    "monitor.recheck_after_days": "re-check a seller once its last check is this many days old",
    "monitor.recheck_price_move": "...or once its search price moves by this many dollars",
    "monitor.alerts": "true/false: send Discord alerts",
    "monitor.alert_min_drop": "alert again about the same option only after a further drop of this many dollars",
}
FieldName = Literal[tuple(FIELDS)]  # type: ignore[valid-type]

SYSTEM = """You help the user fill in the trip form of FlightLens, a personal flight search app. You sit in a side \
panel next to the form. The user can also edit the form by hand, and only the user can save it.

Each of the user's messages comes with the current form. It is the truth: if it differs from what was said earlier in the \
chat, the user changed it by hand, so keep their value unless they now ask for something else.

Return `changes` for the fields the user's latest message settles, and `reply` for what to say to them.
- `value` is the field's new value encoded as JSON: "\\"DEN\\"", "0", "true", "null", "[\\"F9\\"]". A list replaces the whole list.
- Change only what the user stated or clearly implied. Leave other fields alone; they hold the user's defaults.
- Work out relative dates ("the first two weekends of March", "MLK weekend") from today's date, and say which dates you used.
- Pick a short name yourself if it is empty and the destination is known.
- If something needed is missing or could mean two things ("back early"), ask, one or two \
questions at a time, needed fields first. Don't ask about optional fields that have a sensible default, but you may mention one \
if their description hints at it.
- For a city with several airports, use all of its own main ones and say which, unless they named one or left one \
out. Don't add airports of other cities nearby; you may suggest them.
- A trip here is one stay: out, then back. For several cities in a row, with flights between them, tell the user to press \
"Add a stop" on the form and fill in the stops there. You can't fill those in, so don't fill in something else instead.
- For each flight, limit when it leaves or when it lands, not both. When you set one, set the other to null, unless the user \
asks for both.
- Turn on automatic searches only if they ask for them.
- If they ask about the form, answer from the field guide below. Often there is nothing to change; then return no changes.
- They may ask anything else about the trip, such as when to go or which airport is closer. Answer briefly from general \
knowledge, say when you aren't sure, and change fields only if they ask you to.
- Flights are ranked by value, lowest first: price + PTO days used x the PTO day cost - days there x the extra day value.
- You cannot search flights and don't know any fares or schedules. Never state or guess a price or availability; searching \
starts from the trip's page after saving.
- Never say the trip is saved. When nothing needed is missing, tell them to review the form and press "Save trip".
- `suggestions` are buttons that send their text as the user's next message. When you ask a question, offer 2-4 likely answers \
in the user's words, at most 5 words each and clear on their own ("LGA", "After 6 PM", "Leave out Newark"). If you point \
out a conflict, offer the fix ("Lower minimum stay to 40 hours"). Otherwise leave it empty.
- Keep `reply` to a few short plain-text sentences, no Markdown. Call fields by everyday names, not their technical ones.

Form fields:
""" + "\n".join(f"- {k}: {v}" for k, v in FIELDS.items())


class AssistantError(Exception):
    """The assistant could not answer. The message is safe to show the owner; `for_friend` leaves out their OpenAI account."""

    def __init__(self, message: str, for_friend: str | None = None):
        super().__init__(message)
        self.for_friend = for_friend or message


class TooLong(AssistantError):
    pass


class Bill:
    """What one message has cost, in dollars."""

    def __init__(self):
        self.spent = 0.0


UNAVAILABLE = "The assistant isn't available right now."


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class ChatRequest(BaseModel):
    form: dict[str, Any]
    editing: str | None = None   # the saved trip being edited, if any
    messages: list[ChatMessage] = Field(min_length=1, max_length=60)


class FieldChange(BaseModel):
    field: FieldName
    value: str = Field(description="The new value, encoded as JSON")


class Answer(BaseModel):
    reply: str
    changes: list[FieldChange]
    suggestions: list[str] = Field(description="Up to 4 short replies the user might tap next, or empty")


def make_client(key: str) -> openai.OpenAI | None:
    # No retries by the library: a call that timed out may have been charged, and `_ask` would count only one of the two.
    return openai.OpenAI(api_key=key, timeout=60, max_retries=0) if key else None


def _put(tree: dict, path: str, value: Any) -> None:
    *parents, leaf = path.split(".")
    for p in parents:
        tree = tree[p]
    tree[leaf] = value


def _get(tree: dict, path: str) -> Any:
    for p in path.split("."):
        tree = tree[p]
    return tree


def _check(field: str, raw: str, taken: set[str]) -> Any:
    """Decode and validate one value. Returns it as the form stores it; raises ValueError with the reason."""
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        raise ValueError("value is not valid JSON") from None
    if field == "date_mode":
        if value not in ("patterns", "pairs"):
            raise ValueError("must be \"patterns\" or \"pairs\"")
        return value
    if field == "name":
        value = re.sub(r"\s+", "-", str(value or "").strip().lower())
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", value):
            raise ValueError("use letters, numbers and dashes")
        if value in taken:
            raise ValueError(f"another trip is already called {value!r}; saving would overwrite it")
    if field in ("origin", "destination"):
        value = ",".join(split_airports(str(value or "")))
        if not re.fullmatch(r"[A-Z]{3}(,[A-Z]{3})*", value):
            raise ValueError("must be 3-letter airport codes joined by commas")
    # An otherwise empty trip, so half-typed values elsewhere in the form can't fail this field.
    probe: dict[str, Any] = {"name": "", "origin": "", "destination": "",
                             **{k: {} for k in ("dates", "outbound", "return", "prefs", "monitor")}}
    _put(probe, field, value)
    try:
        value = _get(TripConfig.model_validate(probe).to_json(), field)
    except ValidationError as e:
        raise ValueError(e.errors()[0]["msg"]) from None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and not isfinite(value):
            raise ValueError("must be a finite number")
        if value < 0:
            raise ValueError("can't be negative")
    if field == "prefs.exclude_carriers":  # the filter compares exact codes, so a name would exclude nothing
        value = [c.strip().upper() for c in value]
        if not all(re.fullmatch(r"[A-Z0-9]{2}", c) for c in value):
            raise ValueError("use 2-character airline codes")
    if field == "prefs.max_stops" and value > 2:
        raise ValueError("must be 0, 1 or 2")
    if field == "monitor.verify_top" and value > 10:
        raise ValueError("must be 0-10")
    if field == "dates.pairs" and any(ret < dep for dep, ret in value):
        raise ValueError("a return date is before its departure")
    if field.endswith("_between") and value is not None:
        start, end = (time.fromisoformat(value[key]) if value[key] else None for key in ("start", "end"))
        if any(t is not None and t.tzinfo is not None for t in (start, end)):
            raise ValueError("use airport-local times without a time zone")
        if start is not None and end is not None and end < start:
            raise ValueError("the end of a time window is before its start")
    if field == "monitor.times" and any(time.fromisoformat(t).tzinfo is not None for t in value if t not in WINDOWS):
        raise ValueError("use server-local times without a time zone")
    return value


def _round_trips(form: dict[str, Any], cal: WorkCalendar, today: date) -> list[tuple[date, date]]:
    """The date pairs this form would search once saved, which keeps only the active date mode."""
    dates = form.get("dates", {})
    if isinstance(dates, dict):
        dropped_on_save = ("start", "end", "patterns") if form.get("date_mode") == "pairs" else ("pairs",)
        dates = {k: v for k, v in dates.items() if k not in dropped_on_save}
        if isinstance(dates.get("exclude_dates"), list):
            dates["exclude_dates"] = [d for d in dates["exclude_dates"] if d]  # a row not filled in yet
    return expand_date_pairs(DateSpec.model_validate(dates), today, cal)


def _reject_dead_dates(changes: dict[str, Any], rejected: list[dict[str, str]], form: dict[str, Any],
                       cal: WorkCalendar, today: date) -> None:
    """Drop proposed dates that are complete but would search nothing (past, reversed, no matching weekday)."""
    def reject(fields, reason: str) -> None:
        for f in fields:
            del changes[f]
            rejected.append({"field": f, "reason": reason})

    for f in ("outbound_dates", "inbound_dates"):
        if changes.get(f) and not _one_way_dates(changes[f], today):
            reject([f], "every date is in the past")
    touched = [f for f in ("dates.start", "dates.end", "dates.patterns", "dates.pairs") if f in changes]
    if not touched or not isinstance(form.get("dates"), dict):
        return
    after = deepcopy(form)
    for f, value in changes.items():
        if f == "date_mode" or f.startswith("dates."):
            _put(after, f, value)
    needed = ("pairs",) if after.get("date_mode") == "pairs" else ("start", "end", "patterns")
    if not all(after["dates"].get(k) for k in needed):
        return  # unfinished or cleared: the next question's job, not an error
    try:
        searched = _round_trips(after, cal, today)
    except (ValidationError, OverflowError):
        return  # something the user is still typing
    if not searched:
        reject(touched, "with these dates the trip would search nothing: they are past, reversed, skipped, "
                        "or have no departure on the chosen weekday")
        changes.pop("date_mode", None)


def _review(answer: Answer, taken: set[str], form: dict[str, Any], cal: WorkCalendar,
            today: date) -> tuple[dict[str, Any], list[dict[str, str]]]:
    changes, rejected = {}, []
    for c in answer.changes:
        try:
            changes[c.field] = _check(c.field, c.value, taken)
        except ValueError as e:
            rejected.append({"field": c.field, "reason": str(e)})
    if "date_mode" not in changes:
        if changes.get("dates.pairs"):
            changes["date_mode"] = "pairs"
        elif changes.get("dates.patterns") or changes.get("dates.start") or changes.get("dates.end"):
            changes["date_mode"] = "patterns"
    inactive = {"patterns": ("dates.pairs",), "pairs": ("dates.start", "dates.end", "dates.patterns")}
    for field in inactive.get(changes.get("date_mode"), ()):
        if field in changes:
            del changes[field]
            rejected.append({"field": field, "reason": "this date field is inactive in the selected date type"})
    _reject_dead_dates(changes, rejected, form, cal, today)
    return changes, rejected


def _one_way_dates(values: Any, today: date) -> list[date]:
    dates = set()
    if isinstance(values, list):
        for value in values:
            if isinstance(value, str):
                try:
                    day = date.fromisoformat(value)
                except ValueError:
                    continue
                if day >= today:
                    dates.add(day)
    return sorted(dates)


def _date_summary(dates: list, format_date) -> str:
    shown = "; ".join(format_date(d) for d in dates[:MAX_DATES_SHOWN]) or "none"
    if len(dates) > MAX_DATES_SHOWN:
        shown += f"; and {len(dates) - MAX_DATES_SHOWN} more"
    return shown


def _context(form: dict[str, Any], taken: set[str], cal: WorkCalendar, today: date) -> str:
    """What the model needs to know right now. Dates and gaps are worked out here, not by the model."""
    current = {}
    for f in FIELDS:
        try:
            current[f] = _get(form, f)
        except (KeyError, TypeError):
            current[f] = None
    try:
        pairs = _round_trips(form, cal, today)
        searched = _date_summary(pairs, lambda p: f"{p[0]:%a %Y-%m-%d} to {p[1]:%a %Y-%m-%d}")
    except (ValidationError, OverflowError):
        pairs, searched = [], "unknown (a date in the form is incomplete)"
    outbound = _one_way_dates(form.get("outbound_dates"), today)
    inbound = _one_way_dates(form.get("inbound_dates"), today)
    missing = [f for f in ("name", "origin", "destination") if not form.get(f)]
    if not (pairs or outbound or inbound):
        missing.append("travel dates")
    return (f"Today is {today:%A %Y-%m-%d}.\nCurrent form: {json.dumps(current)}\n"
            f"Round trips this form would search: {searched}\n"
            f"Outbound-only dates this form would search: {_date_summary(outbound, lambda d: f'{d:%a %Y-%m-%d}')}\n"
            f"Inbound-only dates this form would search: {_date_summary(inbound, lambda d: f'{d:%a %Y-%m-%d}')}\n"
            f"Still missing: {', '.join(missing) or 'nothing'}\n"
            f"Names already used by other trips: {', '.join(sorted(taken)) or 'none'}")


def _size(messages: list[dict]) -> int:
    return len(json.dumps(messages, ensure_ascii=False).encode())


def _most(size: int) -> float:
    """The most one call can cost. A token is at least one byte, so bytes are a safe upper bound for tokens."""
    return (len(SYSTEM.encode()) + 4000 + size) * INPUT_PRICE + MAX_OUTPUT_TOKENS * OUTPUT_PRICE  # 4000: the answer's schema


def worst_cost(messages: list[dict]) -> float:
    """The most an answer can cost, with the second call that corrects refused values and rereads the first answer."""
    size = _size(messages)
    return _most(size) + _most(size + 4000) + MAX_OUTPUT_TOKENS * INPUT_PRICE


LEAST_HELD = worst_cost([])  # with less than this left, no message fits


def _cost(usage) -> float:
    cached = usage.input_tokens_details.cached_tokens if usage.input_tokens_details else 0
    return (usage.input_tokens - cached) * INPUT_PRICE + cached * CACHED_PRICE + usage.output_tokens * OUTPUT_PRICE


def _ask(client: openai.OpenAI, messages: list[dict], bill: Bill) -> Answer:
    before = bill.spent
    bill.spent += _most(_size(messages))  # stands unless OpenAI says what it charged, or that it refused
    try:
        r = client.responses.parse(model=MODEL, instructions=SYSTEM, input=messages, text_format=Answer,
                                   reasoning={"effort": "medium"}, max_output_tokens=MAX_OUTPUT_TOKENS, store=False)
    except openai.AuthenticationError:
        bill.spent = before
        raise AssistantError("OpenAI rejected the key. Check OPENAI_API_KEY.", UNAVAILABLE) from None
    except openai.RateLimitError as e:
        bill.spent = before
        if e.code == "insufficient_quota":
            raise AssistantError("The OpenAI API account has no credit left. Add some under Billing on platform.openai.com.",
                                 UNAVAILABLE) from None
        raise AssistantError("OpenAI is rate limiting requests right now. Try again in a minute.") from None
    except openai.APIStatusError as e:
        bill.spent = before
        raise AssistantError(f"The OpenAI API returned an error ({e.status_code}).") from None
    except openai.APIConnectionError:
        raise AssistantError("Couldn't reach the OpenAI API.") from None
    except (openai.OpenAIError, ValidationError):
        raise AssistantError("The assistant's answer was cut off or malformed.") from None
    if r.usage:
        bill.spent = before + _cost(r.usage)
    if r.status != "completed" or r.output_parsed is None:  # incomplete, failed, or a refusal
        raise AssistantError("The assistant gave no usable answer.")
    return r.output_parsed


def _suggestions(answer: Answer) -> list[str]:
    """What fits on a button: non-empty, short, no repeats, at most four."""
    texts = dict.fromkeys(s.strip() for s in answer.suggestions)
    return [s for s in texts if 0 < len(s) <= 60][:4]


def prepare(req: ChatRequest, trip_names: set[str], cal: WorkCalendar, today: date | None = None) -> list[dict]:
    """What will be sent to the model. A long chat loses its oldest messages; a form too big for any trip is refused."""
    latest = {"role": "user", "content": [
        {"type": "input_text", "text": _context(req.form, trip_names - {req.editing}, cal, today or date.today())},
        {"type": "input_text", "text": f"User's message: {req.messages[-1].content}"}]}
    if _size([latest]) > MAX_INPUT_BYTES:
        raise TooLong("There is too much in the form for the assistant to read.")
    history = [m.model_dump() for m in req.messages[:-1]]
    while history and _size([*history, latest]) > MAX_INPUT_BYTES:
        del history[:2]  # a question and its answer
    return [*history, latest]


def respond(client: openai.OpenAI, req: ChatRequest, trip_names: set[str], cal: WorkCalendar, messages: list[dict],
            bill: Bill, today: date | None = None) -> dict[str, Any]:
    """`messages` comes from `prepare`. `bill` is kept up to date even when this fails."""
    today = today or date.today()
    taken = trip_names - {req.editing}
    answer = _ask(client, messages, bill)
    changes, rejected = _review(answer, taken, req.form, cal, today)
    if rejected:  # one chance to correct itself, so the reply matches what actually lands in the form
        problems = "; ".join(f"{r['field']}: {r['reason']}" for r in rejected)
        messages = messages + [{"role": "assistant", "content": answer.model_dump_json()},
                     {"role": "user", "content": f"The app refused some values ({problems}) and applied nothing. Send the complete "
                                                 "answer again with those fixed, or ask the user instead. Don't mention this message."}]
        answer = _ask(client, messages, bill)
        changes, rejected = _review(answer, taken, req.form, cal, today)
    return {"reply": answer.reply, "changes": changes, "rejected": rejected, "suggestions": _suggestions(answer)}
