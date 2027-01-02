"""Chat helper for the trip form. An OpenAI model proposes field changes and asks about gaps; the user reviews
and saves. It never saves a trip, starts a search, or supplies prices.

The browser's form is the only state: every message carries the whole current form, so hand edits are
always seen. Every proposed value goes through TripConfig before it reaches the form."""
from __future__ import annotations

import json
import re
from copy import deepcopy
from datetime import date, time, timedelta
from math import isfinite
from typing import Any, Literal

import openai
from pydantic import BaseModel, Field, ValidationError

from flightlens import flexible, tour
from flightlens.airports import place
from flightlens.config import NAME_MAX, WINDOWS, DateSpec, TourConfig, TripConfig, TripPrefs, split_airports
from flightlens.dates import expand_date_pairs, possible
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
    "tour": "only ever null: turns a trip with several stops back into one stay. Set `destination` too",
    "tour.places": "several stops: every city in order, without home, 2 to 6 of them: "
                   "[{\"place\": \"DEN\", \"nights\": 3, \"by\": \"fly\", \"overnight\": false, \"day\": null, \"day_until\": null}]. "
                   "place: the airports of that one city. nights: at least this many there, 0-60. "
                   "by: how they arrive at this stop, from the stop before it. For the first stop that is the trip from home. "
                   "\"fly\" finds a flight, \"own\" means they get there themselves (train, car, a ticket they have). "
                   "overnight: only with \"own\", true when they arrive the next day. "
                   "day: the day the flight to this stop leaves, YYYY-MM-DD, when they name one; null = any day that fits. "
                   "day_until: the last day it may leave, when `day` is the first of a range; null = exactly `day`. "
                   "Not for the first stop, whose flight leaves on tour.leave, nor with \"own\"",
    "tour.leave": "several stops: the day they leave home, or the first day they could, YYYY-MM-DD",
    "tour.leave_until": "several stops: the last day they could leave home, or null = exactly tour.leave. Send it along when you "
                        "change tour.leave and it is set",
    "tour.back": "several stops: the day they leave the last stop for home, or the first day they could, YYYY-MM-DD",
    "tour.back_until": "several stops: the last day they could leave the last stop, or null = exactly tour.back. Send it along when "
                       "you change tour.back and it is set",
    "tour.flex_days": "several stops: both of those days can be this many days earlier or later: 0, 1 or 2. "
                      "Leave it out when you set leave_until or back_until: the flight you don't mention then keeps its days",
    "tour.any_order": "several stops: true/false: the stops can be in any order, whichever is cheapest. Only while no "
                      "stop has a `day`",
    "tour.home_by": "several stops: \"fly\" finds a flight home, \"own\" means they get home themselves",
    "tour.there.depart_between": "several stops: when flights from home may leave, airport-local: {\"start\": \"17:00\", \"end\": null}; "
                                 "either end may be null; null = any time",
    "tour.there.arrive_between": "several stops: when flights from home may land, same shape",
    "tour.there.arrive_same_day": "several stops: true/false: flights from home must land the day they leave",
    "tour.between.depart_between": "several stops: when flights from one stop to the next may leave, same shape. One limit covers them all",
    "tour.between.arrive_between": "several stops: when flights from one stop to the next may land, same shape",
    "tour.between.arrive_same_day": "several stops: true/false: flights between stops must land the day they leave",
    "tour.home.depart_between": "several stops: when the flight home may leave, same shape",
    "tour.home.arrive_between": "several stops: when the flight home may land, same shape",
    "tour.home.arrive_same_day": "several stops: true/false: the flight home must land the day it leaves",
    "target_price": "target price in USD for all flights together, or null",
    "date_mode": "\"patterns\" (flexible: weekends, or a length of stay, in some months or between two days) or \"pairs\" (they know "
                 "their exact dates). Only the active mode's dates are saved",
    "dates.flex.one_way": "true/false: the trip only goes there, with no flight home",
    "dates.flex.nights": "flexible round trip: [fewest, most] nights away, 1-90, e.g. [7, 7] for a week, [14, 14], [28, 31] for about a "
                         "month, [55, 65] for about two; null = weekends, or other sets of days, in dates.patterns",
    "dates.flex.months": "flexible: the months they could leave in, at most 6, not always in a row: [\"2030-06\", \"2030-08\"]. "
                         "[] = between dates.start and dates.end",
    "dates.flex.around": "flexible with a length of stay, in place of months: a day, usually a public holiday, YYYY-MM-DD or null. Finds "
                         "trips that are away on it or fly home that day, or leave that day when it "
                         "starts a long weekend, to get the most from days off. Use wide nights, e.g. [4, 9]",
    "dates.flex.leave_on": "flexible, one way or with a length of stay: only leave on these days, e.g. [\"wed\"]. [] = any day. "
                           "Wednesday to Wednesday is [\"wed\"] with nights [7, 7]",
    "dates.flex.home_on": "flexible with a length of stay: only come home on these days. [] = any day. It must be possible with the nights",
    "dates.flex.skip_weeks": "flexible weekends: the ones to leave out, each as the date they would leave, e.g. [\"2030-03-08\"]. The form "
                             "shows the Monday of that week. This replaces the list, so keep those already in it. [] = every weekend",
    "dates.start": "flexible: first possible departure date, YYYY-MM-DD or null, when whole months are too wide",
    "dates.end": "flexible: last possible departure date (not return date), YYYY-MM-DD or null, at most 6 months after the first",
    "dates.patterns": "flexible weekends: list of {\"depart\": \"fri\", \"return\": \"sun\"}; "
                      "the return is the next such weekday, so a trip is 1-7 days. For any longer trip use dates.flex.nights",
    "dates.pairs": "exact dates: list of [departure, return] dates, e.g. [[\"2030-03-01\", \"2030-03-12\"]]",
    "dates.exclude_dates": "list of dates never to depart or return on",
    "dates.extend_through_holidays": "true/false, weekends only: when a return day runs into a holiday, also search "
                                     "returning at the end of the long weekend",
    "outbound_dates": "one way with exact dates: the days to fly. For a round trip: days to also track as one-way fares there",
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
    "prefs.min_hours_at_destination": "fewest hours between landing and leaving, or null (hard filter). Not with dates.flex.nights, "
                                      "which already says how long they stay",
    "prefs.same_home_airport": "true/false: must fly home to the airport the trip left from. Off lets it land at another "
                               "of the departure airports when that is better",
    "prefs.other_city_home": "true/false: may land in one destination city and fly home from another, e.g. into Lisbon and "
                             "home from Porto. Getting between them isn't in the price. Off keeps both in the same city. "
                             "Turn it on only if the user asks for it",
    "prefs.exclude_carriers": "list of 2-character airline codes to leave out, e.g. [\"F9\", \"G4\"]",
    "prefs.only_carriers": "list of 2-character airline codes: every flight must be sold by one of these, e.g. [\"DL\"]. Flights a partner "
                           "operates for them count. [] = any airline. On several stops it can rule out short flights between stops",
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
    "monitor.alerts": "true/false: send price alerts for this trip",
    "monitor.alert_min_drop": "alert again about the same option only after a further drop of this many dollars",
}
# What a trip with several stops doesn't use: its stops and days are in `tour`.
ONE_STAY = {f for f in FIELDS if f in ("destination", "date_mode", "outbound_dates", "inbound_dates", "prefs.min_hours_at_destination",
                                       "prefs.other_city_home", "prefs.pto_day_cost", "prefs.extra_day_value")
            or f.startswith(("dates.", "outbound.", "return."))}
NEW_TOUR = {"leave": "", "back": "", "flex_days": 0, "places": [], "any_order": False, "home_by": "fly"}
FLEXIBLE = ("dates.flex.nights", "dates.flex.months", "dates.flex.leave_on", "dates.flex.home_on", "dates.flex.skip_weeks",
            "dates.flex.around")
FieldName = Literal[tuple(FIELDS)]  # type: ignore[valid-type]

SYSTEM = """You help the user fill in the trip form of FlightLens, a personal flight search app. You sit in a side \
panel next to the form. The user can also edit the form by hand, and only the user can save it.

Each of the user's messages comes with the current form. It is the truth: if it differs from what was said earlier in the \
chat, the user changed it by hand, so keep their value unless they now ask for something else.
"Replaced earlier" lists what your answers in this chat overwrote, newest first. When they want something back ("put Seattle \
back", "go back to the three cities"), restore exactly that from it: the same order, nights, dates and times. "What it was \
before" means the newest entry with that field, not the oldest. Leave the rest of the form as it is now.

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
- A trip is either one stay (out, then back) or several stops: staying in one city after another, with a way between them. Use \
the `tour` fields only for several stops, and then not `destination`, the dates, `outbound`, `return` or the ranking, which only one stay \
has. "Lisbon or Porto" is one stay with a choice; "Lisbon, then Porto" is several stops.
- For several stops, send `tour.places` whole every time, with every stop. Nights are the fewest they want in each place. Spare \
nights go where flights are cheapest, so the stops may ask for fewer nights than the trip has, never more. As soon \
as they name the cities, fill them in, even with a question still open: without nights from them, put in a few for each that \
leave some spare, and say so. If they give the nights but not the day home, add \
them up, with a day for each overnight flight.
- If they must be somewhere on certain days, such as for a wedding, choose the nights of every stop so that they add up to the \
whole trip with none to spare and that stop falls on those days. Spare nights could move it.
- When they name the day of a flight between two stops ("Lisbon to Madrid on May 11", "between the 10th and the 12th"), put it in \
`day` and `day_until` of the stop it goes to. Keep the days already there when you send the list again. Exact days on both sides of \
a stop settle its nights.
- If what they ask for doesn't fit, such as too many nights for their days or too many searches, still fill in the closest that \
does, say what you left out, and ask which should give.
- A trip with several stops can do nothing outside its `tour` fields. If they ask for something it can't, say so and keep the \
stops; never offer one stay instead, which would lose them.
- For a stop without an airport of its own, such as Kyoto, fill in the main airports people use for it and say which. If they'd \
normally take a train or car from the stop before, use "own" there and say so.
- If they already have a round trip to some city and want to go on from there, that city is `origin`, not a stop. If they \
have only the flight out, `origin` is still home and the first stop is "own". If they have only the flight home, `tour.home_by` is "own".
- For each flight, limit when it leaves or when it lands, not both. When you set one, set the other to null, unless the user \
asks for both.
- A latest landing time is only a time of day, so a flight that lands at 6 AM the next morning passes "by 10 PM". When they \
mean the day it leaves ("home by 10 PM"), also set that flight's arrive_same_day to true. Don't for a flight that normally \
lands the next day, such as overnight to Europe. When they drop the time limits, set arrive_same_day to false too.
- "Two weeks in August" and "about two months this summer, whenever it's cheapest" are flexible: a length of stay and the months. \
When that allows more trips than can be searched in full, the form offers price estimates to choose from, and without a choice the \
best value ones are searched. So never ask them to narrow the dates down for that reason.
- Turn on automatic searches only if they ask for them.
- If they ask about the form, answer from the field guide below. Often there is nothing to change; then return no changes.
- How the days look in the form, for several stops: every flight has a button with a calendar on it, above the stop it goes to, \
and the flight home has one above home. One day picked is an exact day; two are a range, and the cheapest day in it wins. Flights \
between stops can also stay on "Any day that fits". When they ask how to set a day, describe that button, never a field or an entry.
- Whether a search costs anything depends on the person, so never call one free or paid. The button on the trip's page that \
starts it shows what it uses first. Confirming prices with the airlines always uses paid checks.
- After a search they can look at any plan on the trip's page and change its flights. There they can confirm the plan they are \
looking at, and watch one plan with the button "Watch this plan". Automatic searches then confirm the watched plan first, when price \
checks are on, and alert them when its confirmed total drops. Deal alerts still follow the cheapest plan. You can't do any of this \
for them from the form.
- They may ask anything else about the trip, such as when to go or which airport is closer. Answer briefly from general \
knowledge, say when you aren't sure, and change fields only if they ask you to.
- How flights are ranked, for the kind of trip they have: one stay goes by value, lowest first: price + PTO days used x the PTO \
day cost - days there x the extra day value. Several stops go by the total price of all flights, lowest first, and plans that \
would cut a stay short come last. The user's rules (stops, times, airlines) leave flights out before any ranking.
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
    replaced: dict[str, Any] = {}   # in an answer: the fields it changed, with their values from before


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
        tree = tree.setdefault(p, {})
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
        if len(value) > NAME_MAX:
            raise ValueError(f"use at most {NAME_MAX} characters")
        if value in taken:
            raise ValueError(f"another trip is already called {value!r}; saving would overwrite it")
    if field in ("origin", "destination"):
        value = ",".join(split_airports(str(value or "")))
        if not re.fullmatch(r"[A-Z]{3}(,[A-Z]{3})*", value):
            raise ValueError("must be 3-letter airport codes joined by commas")
    if field == "tour":
        if value is not None:
            raise ValueError("can only be null; use the separate tour fields for the stops")
        return None
    if field.startswith("tour."):
        return _check_tour(field.removeprefix("tour."), value)
    # An otherwise empty trip, so half-typed values elsewhere in the form can't fail this field.
    probe: dict[str, Any] = {"name": "", "origin": "", "destination": "",
                             **{k: {} for k in ("dates", "outbound", "return", "prefs", "monitor")}}
    _put(probe, field, value)
    try:
        t = TripConfig.model_validate(probe)
        value = t.prefs.only_carriers if field == "prefs.only_carriers" else _get(t.to_json(), field)  # left out of the JSON while empty
    except ValidationError as e:
        raise ValueError(e.errors()[0]["msg"]) from None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and not isfinite(value):
            raise ValueError("must be a finite number")
        if value < 0:
            raise ValueError("can't be negative")
    if field in ("prefs.exclude_carriers", "prefs.only_carriers"):  # the filter compares exact codes, so a name would exclude nothing
        value = [c.strip().upper() for c in value]
        if not all(re.fullmatch(r"[A-Z0-9]{2}", c) for c in value):
            raise ValueError("use 2-character airline codes")
    if field == "prefs.max_stops" and value > 2:
        raise ValueError("must be 0, 1 or 2")
    if field == "monitor.verify_top" and value > 10:
        raise ValueError("must be 0-10")
    if field == "dates.pairs" and any(ret < dep for dep, ret in value):
        raise ValueError("a return date is before its departure")
    if field.endswith("_between"):
        _check_window(value)
    if field == "monitor.times" and any(time.fromisoformat(t).tzinfo is not None for t in value if t not in WINDOWS):
        raise ValueError("use server-local times without a time zone")
    return value


def _check_window(value: dict[str, str | None] | None) -> None:
    start, end = (time.fromisoformat(value[key]) if value and value[key] else None for key in ("start", "end"))
    if any(t is not None and t.tzinfo is not None for t in (start, end)):
        raise ValueError("use airport-local times without a time zone")
    if start is not None and end is not None and end < start:
        raise ValueError("the end of a time window is before its start")


def _check_tour(part: str, value: Any) -> Any:
    stop = {"nights": 0}
    probe = {"leave": "2030-01-01", "back": "2030-01-02", "places": [{"place": "AAA", **stop}, {"place": "BBB", **stop}]}
    _put(probe, part, value)
    try:
        t = TourConfig.model_validate(probe)
        if "." in part:
            flights, rule = part.split(".")
            value = getattr(t, flights).model_dump(mode="json")[rule]
            if rule.endswith("_between"):
                _check_window(value)
            return value
        value = t.model_dump(mode="json").get(part)  # left out while it isn't set
    except ValidationError as e:
        raise ValueError(f"{'.'.join(map(str, e.errors()[0]['loc'][1:]))} {e.errors()[0]['msg']}".strip()) from None
    if part == "places" and not all(re.fullmatch(r"[A-Z]{3}(,[A-Z]{3})*", p["place"]) for p in value):
        raise ValueError("each place must be 3-letter airport codes joined by commas")
    if part == "places" and (unknown := [c for p in value for c in p["place"].split(",") if place(c)["lat"] is None]):
        raise ValueError(f"no airport has the code {', '.join(unknown)}. For a city without an airport, use the nearest main ones")
    return value


def _tour_trip(form: dict[str, Any]) -> TripConfig | None:
    """The trip with several stops in this form, or None while something in it is missing."""
    try:
        # Not checked as a whole: `tour.problem` says what is wrong with it.
        return TripConfig.model_construct(origin=form["origin"], tour=TourConfig.model_validate(form["tour"])) if form["origin"] else None
    except (KeyError, ValidationError):
        return None


def _tour_problem(form: dict[str, Any], today: date) -> str | None:
    if not (trip := _tour_trip(form)):
        return None
    if ((trip.tour.leave_until or trip.tour.leave) - today).days + trip.tour.flex_days < 0:
        return "the day they leave is in the past"
    return tour.problem(trip)


def _what_fits(form: dict[str, Any], today: date) -> str:
    """The least to give up, of moving days and any order, for stops that can't be searched as asked."""
    t = form["tour"]
    for any_order in dict.fromkeys((t["any_order"], False)):
        for flex in range(t["flex_days"], -1, -1):
            if not _tour_problem({**form, "tour": {**t, "any_order": any_order, "flex_days": flex}}, today):
                return f". It fits with tour.flex_days {flex} and tour.any_order {json.dumps(any_order)}: send that, and tell the user"
    return ""


def _times_of_one_stay(form: dict[str, Any]) -> dict[str, Any]:
    """The flight times already set, for the stops that take the place of one stay."""
    legs = (("there", form.get("outbound")), ("home", form.get("return")))
    return {part: leg for part, leg in legs if isinstance(leg, dict) and any(leg.values())}


def _flights_left_out(now: dict[str, Any] | None, after: dict[str, Any]) -> list[str]:
    """The fields that newly say the traveler gets from home, or back, without a flight. The model mixes up `by` now and then,
    and that flight would silently not be searched."""
    def own(t: dict[str, Any] | None) -> dict[str, bool]:
        return {"tour.places": bool(t and t["places"]) and t["places"][0].get("by") == "own",
                "tour.home_by": bool(t) and t.get("home_by") == "own"}
    before = own(now)
    return [f for f, is_own in own(after).items() if is_own and not before[f]]


def _days_lost(now: dict[str, Any] | None, after: dict[str, Any]) -> list[str]:
    """Stops whose flight had its own day and now has none, though it is still flown. The model drops one now and then to make
    something else fit."""
    dated = {p["place"] for p in (now or {}).get("places", []) if p.get("day")}
    return [p["place"] for p in after["places"][1:] if p["place"] in dated and not p.get("day") and p.get("by") != "own"]


def _old_last_days(now: dict[str, Any] | None, changes: dict[str, Any]) -> list[str]:
    """Flights from or to home that get a new first day and would quietly keep the last day of their old range."""
    return [] if changes.get("tour.flex_days") else [
        part for part in ("leave", "back") if (now or {}).get(f"{part}_until") and f"tour.{part}_until" not in changes
        and changes.get(f"tour.{part}", now[part]) != now[part]]


def _one_kind_of_range(after: dict[str, Any], changes: dict[str, Any]) -> list[str]:
    """Days either side and a range never add up, as in the form: a range set here keeps the days the other flight could
    leave, and days either side count from the middle of a range. Returns the fields this changes."""
    flex, ends = after.get("flex_days"), ("leave_until", "back_until")
    if not flex or not any(after.get(f) for f in ends):
        return []
    try:
        days = {p: (date.fromisoformat(after[p]), date.fromisoformat(after.get(f"{p}_until") or after[p])) for p in ("leave", "back")}
    except (KeyError, TypeError, ValueError):
        return []  # a day that isn't filled in yet
    new: dict[str, Any] = {}
    if changes.get("tour.flex_days") and not any(changes.get(f"tour.{f}") for f in ends):
        for p, (first, last) in days.items():
            new |= {p: (first + (last - first) // 2).isoformat(), f"{p}_until": None}
    else:
        new["flex_days"] = 0
        for p, (first, last) in days.items():
            if f"tour.{p}" not in changes or f"tour.{p}_until" not in changes:
                first -= timedelta(days=flex)
            if f"tour.{p}_until" not in changes:
                last += timedelta(days=flex)
            new |= {p: first.isoformat(), f"{p}_until": last.isoformat() if last != first else None}
    new = {f: v for f, v in new.items() if after.get(f) != v}
    after.update(new)
    changes.update({f"tour.{f}": v for f, v in new.items()})
    return [f"tour.{f}" for f in new]


def _review_tour(changes: dict[str, Any], rejected: list[dict[str, str]], form: dict[str, Any], today: date, final: bool) -> None:
    """Several stops start and end as one change, so undoing it never leaves half a list. Stops that can't be searched are
    refused once; after that they stay, because the form says what is wrong and can't be saved."""
    def reject(fields, reason: str) -> None:
        for f in fields:
            changes.pop(f, None)
            rejected.append({"field": f, "reason": reason})

    now, parts = form.get("tour"), [f for f in changes if f.startswith("tour.")]
    if "tour" in changes:
        if parts:
            reject(["tour"], "leave this out while the trip has several stops")
        elif not now:
            del changes["tour"]
        else:  # the flights from and to home keep their times, as when the stops are removed by hand
            for leg, part in (("outbound", "there"), ("return", "home")):
                for rule, value in (now.get(part) or {}).items():
                    if f"{leg}.{rule}" in FIELDS:
                        changes.setdefault(f"{leg}.{rule}", value)
    if not (parts or now) or "tour" in changes:
        return
    reject([f for f in changes if f in ONE_STAY], "a trip with several stops doesn't use this")
    if not now and parts and "tour.places" not in changes:
        return reject(parts, "list the stops in tour.places")
    after = deepcopy(now or {**NEW_TOUR, **_times_of_one_stay(form)})
    for f in parts:
        _put(after, f.removeprefix("tour."), changes[f])
    if not final and (gone := _flights_left_out(now, after)):
        return reject(gone, "this means they get there without a flight, so no flight from or to home would be searched. Use \"fly\" "
                            "unless they said they don't need that flight. If they did, send it again and say so in the reply")
    if after.get("any_order") and any(p.get("day") for p in after["places"]):  # as in the form, where one turns the other off
        if changes.get("tour.any_order") and not final:
            return reject(["tour.any_order"], "a flight between stops has its own day, so the order is fixed. "
                                               "Clear `day` in tour.places first")
        after["any_order"] = changes["tour.any_order"] = False
        parts = [*dict.fromkeys([*parts, "tour.any_order"])]
    stale = _old_last_days(now, changes)
    parts = [*dict.fromkeys([*parts, *_one_kind_of_range(after, changes)])]
    if (parts or "origin" in changes) and not final:
        whole = {"origin": changes.get("origin", form.get("origin")), "tour": after}
        whys = [why + _what_fits(whole, today)] if (why := _tour_problem(whole, today)) else []
        if "tour.places" in parts and not changes.get("tour.any_order") and (lost := _days_lost(now, after)):
            whys.append(f"the flight to {' and '.join(lost)} would lose its day. Keep it unless they asked for that or nothing else "
                        "fits. If so, send it again and say so in the reply")
        whys += [f"tour.{p}_until is still {now[f'{p}_until']}, from the days before. Send it too: null for exactly tour.{p}, or the "
                 "last day they can leave" for p in stale]
        if whys:
            return reject(parts or ["origin"], ". Also, ".join(whys))
    if not now:
        for f in parts:
            del changes[f]
        changes["tour"] = after


def _one_way(form: dict[str, Any]) -> bool:
    dates = form.get("dates")
    return bool(isinstance(dates, dict) and isinstance(dates.get("flex"), dict) and dates["flex"].get("one_way"))


def _dates(form: dict[str, Any]) -> DateSpec:
    """This form's dates once saved, which keeps only the active date mode."""
    dates = form.get("dates", {})
    if isinstance(dates, dict):
        dropped_on_save = ("start", "end", "patterns", "flex") if form.get("date_mode") == "pairs" else ("pairs",)
        dates = {k: v for k, v in dates.items() if k not in dropped_on_save}
        if isinstance(dates.get("exclude_dates"), list):
            dates["exclude_dates"] = [d for d in dates["exclude_dates"] if d]  # a row not filled in yet
    return DateSpec.model_validate(dates)


def _trips(form: dict[str, Any], cal: WorkCalendar, today: date) -> list[flexible.Choice]:
    """Every trip this form allows. With exact dates one way they are in `outbound_dates`, not here."""
    dates = _dates(form)
    if dates.flex:
        return [] if flexible.problem(dates) else possible(dates, today, cal)
    return [] if _one_way(form) else expand_date_pairs(dates, today, cal)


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
    touched = [f for f in changes if f in ("dates.start", "dates.end", "dates.patterns", "dates.pairs") or f.startswith("dates.flex.")]
    if not touched or not isinstance(form.get("dates"), dict):
        return
    after = deepcopy(form)
    for f, value in changes.items():
        if f == "date_mode" or f.startswith("dates."):
            _put(after, f, value)
    flex = after.get("date_mode") != "pairs" and after["dates"].get("flex")
    needed = () if flex else ("pairs",) if after.get("date_mode") == "pairs" else ("start", "end", "patterns")
    if not all(after["dates"].get(k) for k in needed) or not flex and _one_way(after):
        return  # unfinished or cleared: the next question's job, not an error
    try:
        why = flexible.problem(_dates(after)) if flex else None
        searched = _trips(after, cal, today)
    except (ValidationError, OverflowError):
        return  # something the user is still typing
    if why in flexible.UNFINISHED:
        return
    if why and why != flexible.BACKWARDS:
        reject(touched, why)
    elif not searched:
        reject(touched, "with these dates the trip would search nothing: they are past, reversed, skipped, "
                        "or have no departure on the chosen weekday")
        changes.pop("date_mode", None)


def _one_kind_of_dates(changes: dict[str, Any], rejected: list[dict[str, str]], form: dict[str, Any]) -> None:
    """Months or two days, weekends or a length of stay, one way or home again: choosing one replaces the other, as by hand."""
    dates = form.get("dates") if isinstance(form.get("dates"), dict) else {}
    flex = dates.get("flex") if isinstance(dates.get("flex"), dict) else {}
    if not flex:
        return
    if changes.get("dates.flex.around"):
        if flex.get("months") or changes.get("dates.flex.months"):
            changes["dates.flex.months"] = []
        if not changes.get("dates.flex.nights", flex.get("nights")):
            changes["dates.flex.nights"] = [4, 9]
    elif flex.get("around") and any(changes.get(f) for f in ("dates.flex.months", "dates.start", "dates.end", "dates.patterns",
                                                             "dates.flex.one_way")):
        changes["dates.flex.around"] = None
    if changes.get("dates.flex.months") or changes.get("dates.flex.around"):
        for f in ("start", "end"):
            if dates.get(f) and f"dates.{f}" not in changes:
                changes[f"dates.{f}"] = None
    elif (changes.get("dates.start") or changes.get("dates.end")) and flex.get("months"):
        changes["dates.flex.months"] = []
    if changes.get("dates.patterns") and flex.get("nights"):
        changes.setdefault("dates.flex.nights", None)
    if (changes.get("dates.flex.nights") or changes.get("dates.patterns") or changes.get("dates.pairs")) and flex.get("one_way"):
        changes.setdefault("dates.flex.one_way", False)
    hours, prefs = "prefs.min_hours_at_destination", form.get("prefs")
    if (stay := changes.get("dates.flex.nights")) and isinstance(prefs, dict):  # days off hardly decide between very long stays
        long, was = stay[1] > flexible.WEIGHED_NIGHTS, bool(flex.get("nights")) and flex["nights"][1] > flexible.WEIGHED_NIGHTS
        weighs = any(prefs.get(k) for k in ("pto_day_cost", "extra_day_value"))
        if long != was and long == weighs:
            for k in ("pto_day_cost", "extra_day_value"):
                changes.setdefault(f"prefs.{k}", 0 if long else TripPrefs.model_fields[k].default)
    if changes.get("date_mode", form.get("date_mode")) != "pairs" and changes.get("dates.flex.nights", flex.get("nights")):
        if changes.get(hours):
            del changes[hours]
            rejected.append({"field": hours, "reason": "the length of stay already says how long: set the nights in dates.flex.nights"})
        elif isinstance(prefs, dict) and prefs.get(hours.split(".")[1]):
            changes[hours] = None


def _review(answer: Answer, taken: set[str], form: dict[str, Any], cal: WorkCalendar,
            today: date, final: bool = False) -> tuple[dict[str, Any], list[dict[str, str]]]:
    changes, rejected = {}, []
    for c in answer.changes:
        try:
            changes[c.field] = _check(c.field, c.value, taken)
        except ValueError as e:
            rejected.append({"field": c.field, "reason": str(e)})
    _review_tour(changes, rejected, form, today, final)
    if "date_mode" not in changes:
        if changes.get("dates.pairs"):
            changes["date_mode"] = "pairs"
        elif any(changes.get(f) for f in ("dates.patterns", "dates.start", "dates.end", *FLEXIBLE)):
            changes["date_mode"] = "patterns"
    _one_kind_of_dates(changes, rejected, form)
    inactive = {"patterns": ("dates.pairs",), "pairs": ("dates.start", "dates.end", "dates.patterns", *FLEXIBLE)}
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
    several = bool(form.get("tour"))
    current = {}
    for f in FIELDS:
        if f in ONE_STAY if several else f.startswith("tour."):
            continue
        try:
            current[f] = _get(form, f)
        except (KeyError, TypeError):
            current[f] = None
    searched, gaps = _tour_facts(form, today) if several else _stay_facts(form, cal, today)
    if several:
        current.pop("tour")
        stay, unfinished = _stay_facts(form, cal, today)
        if not unfinished:
            searched += (f"\nIf it becomes one stay again (tour null), its earlier values are still there and come back by themselves: "
                         f"{form['destination']}. {stay.splitlines()[0]}")
    missing = [f for f in ("name", "origin") if not form.get(f)] + gaps
    return (f"Today is {today:%A %Y-%m-%d}.\nThis trip is {'several stops' if several else 'one stay'}.\n"
            f"Current form: {json.dumps(current)}\n{searched}\n"
            f"Still missing: {', '.join(missing) or 'nothing'}\n"
            f"Names already used by other trips: {', '.join(sorted(taken)) or 'none'}")


def _tour_facts(form: dict[str, Any], today: date) -> tuple[str, list[str]]:
    stops = form["tour"]
    gaps = [what for what, ok in (("a city for every stop", all(p.get("place") for p in stops.get("places", []))),
                                  ("the day they leave home", stops.get("leave")), ("the day they fly home", stops.get("back"))) if not ok]
    if not (trip := _tour_trip(form)):
        return "Flights this form would search: unknown until it is filled in", gaps
    if why := _tour_problem(form, today):
        return f"This form can't be searched or saved: {why}", gaps
    t, total = trip.tour, tour.nights_to_spend(trip)
    if t.leave_until or t.back_until or any(p.day for p in t.places):
        stays, left_out = tour.outlook(trip)
        nights = ", ".join(f"{p.place} {a if a == b else f'{a} to {b}'}" for p, (a, b) in zip(t.places, stays, strict=True))
        unused = f" Chosen days that can't fit: {', '.join(map(str, left_out))}." if left_out else ""
        return f"Nights possible at each stop: {nights}.{unused} Searches needed: {len(tour.searches(trip, today))}", gaps
    return (f"Leaves {trip.tour.leave:%a %Y-%m-%d}, starts home {trip.tour.back:%a %Y-%m-%d}: {total} nights for the stops, "
            f"{total - tour.asked_nights(trip)} of them spare. Searches needed: {len(tour.searches(trip, today))}"), gaps


def _stay_facts(form: dict[str, Any], cal: WorkCalendar, today: date) -> tuple[str, list[str]]:
    try:
        pairs = _trips(form, cal, today)
        searched = _date_summary(pairs, lambda p: f"{p[0]:%a %Y-%m-%d}" + (f" to {p[1]:%a %Y-%m-%d}" if p[1] else ""))
    except (ValidationError, OverflowError):
        pairs, searched = [], "unknown (a date in the form is incomplete)"
    outbound = _one_way_dates(form.get("outbound_dates"), today)
    inbound = _one_way_dates(form.get("inbound_dates"), today)
    gaps = ["destination"] * (not form.get("destination")) + ["travel dates"] * (not (pairs or outbound or inbound))
    if _one_way(form):
        exact = form.get("date_mode") == "pairs"
        days = _date_summary(outbound, lambda d: f"{d:%a %Y-%m-%d}") if exact else searched
        return f"One way. Days this form allows: {days}", ["destination"] * (not form.get("destination")) + \
            ["travel dates"] * (not (outbound if exact else pairs))
    return (f"Round trips this form would search: {searched}\n"
            f"Outbound-only dates this form would search: {_date_summary(outbound, lambda d: f'{d:%a %Y-%m-%d}')}\n"
            f"Inbound-only dates this form would search: {_date_summary(inbound, lambda d: f'{d:%a %Y-%m-%d}')}"), gaps


def _replaced(messages: list[ChatMessage]) -> list[str]:
    """What earlier answers overwrote, newest first, so the user can ask for it back."""
    lines = []
    for asked, answer in zip(messages, messages[1:], strict=False):
        old = {f: v for f, v in answer.replaced.items() if f in FIELDS}
        if isinstance(stops := old.get("tour"), dict):  # it can't be sent whole, so list the fields that can
            old = {f: v for f, v in old.items() if f != "tour" and f not in ONE_STAY}
            for part, value in stops.items():
                rules = {f"{part}.{r}": v for r, v in value.items() if v} if isinstance(value, dict) else {part: value}
                old |= {f"tour.{k}": v for k, v in rules.items()}
        if old:
            lines.append(f"- by the answer to {json.dumps(asked.content[:200], ensure_ascii=False)}: {json.dumps(old)}")
    return lines[::-1]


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
    context, old = _context(req.form, trip_names - {req.editing}, cal, today or date.today()), _replaced(req.messages)

    def message() -> dict:
        text = "\n".join([context, *(["Replaced earlier, newest first:", *old] if old else [])])
        return {"role": "user", "content": [{"type": "input_text", "text": text},
                                            {"type": "input_text", "text": f"User's message: {req.messages[-1].content}"}]}

    while _size([latest := message()]) > MAX_INPUT_BYTES and old:
        del old[-1]
    if _size([latest]) > MAX_INPUT_BYTES:
        raise TooLong("There is too much in the form for the assistant to read.")
    history = [m.model_dump(include={"role", "content"}) for m in req.messages[:-1]]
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
                                                 "answer again with those fixed, or ask the user instead, with "
                                                 "everything else still filled in. Don't mention this message."}]
        answer = _ask(client, messages, bill)
        changes, rejected = _review(answer, taken, req.form, cal, today, final=True)
    return {"reply": answer.reply, "changes": changes, "rejected": rejected, "suggestions": _suggestions(answer)}
