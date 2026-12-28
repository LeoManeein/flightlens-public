"""Which rule hides the flights a search found, and the smallest change to one rule that would show some. Works on stored
results only, so it never searches or spends."""
from __future__ import annotations

import math

from flightlens.carry_on import CarryOnRules
from flightlens.config import LegPrefs, TripPrefs
from flightlens.filters import Evaluation, evaluate_offer
from flightlens.models import hours_there

# Every rule by its field in the trip, with the value that turns it off.
LEG_RULES = {"depart_between": None, "arrive_between": None, "arrive_same_day": False}
PREF_RULES = {"max_stops": 99, "max_duration_hours": None, "min_hours_at_destination": None, "same_home_airport": False,
              "other_city_home": True, "exclude_carriers": [], "only_carriers": [],
              "carry_on_required": False}
OFF = {**{f"{leg}.{rule}": off for leg in ("outbound", "return") for rule, off in LEG_RULES.items()},
       **{f"prefs.{rule}": off for rule, off in PREF_RULES.items()}}


def _with(field: str, value, legs: list[LegPrefs], prefs: TripPrefs) -> tuple[list[LegPrefs], TripPrefs]:
    part, rule = field.split(".")
    if part == "prefs":
        return legs, prefs.model_copy(update={rule: value})
    i = 0 if part == "outbound" else 1
    return [leg.model_copy(update={rule: value}) if j == i else leg for j, leg in enumerate(legs)], prefs


def variants(legs: list[LegPrefs], prefs: TripPrefs) -> list[tuple[list[LegPrefs], TripPrefs]]:
    """The rules as they are, then for each rule that is on: all the others, and that one alone. A search with no match saves
    a few flights for each, so what `ruled_out` says is true of everything found, not only of the cheapest flights."""
    def value(field):
        part, rule = field.split(".")
        return getattr(prefs if part == "prefs" else legs[part == "return"], rule)

    def off(fields):
        rules = legs, prefs
        for f in fields:
            rules = _with(f, OFF[f], *rules)
        return rules

    on = [f for f in OFF if value(f) != OFF[f]]
    return [(legs, prefs)] + [off(fields) for f in on for fields in ([f], [g for g in on if g != f])]


def _stay_hours(e: Evaluation) -> float:
    return hours_there(e.offer.itineraries[0], e.offer.itineraries[-1])


def _loosened(field: str, e: Evaluation, prefs: TripPrefs):
    """The strictest easy-to-read value that still lets this option in, or the value that turns the rule off."""
    its = e.offer.itineraries
    if field == "prefs.min_hours_at_destination":
        hours = _stay_hours(e)
        return (math.floor(hours / 12) * 12 or math.floor(hours) or None) if hours > 0 else None
    if field == "prefs.max_stops":
        return max(i.stops for i in its)
    if field == "prefs.max_duration_hours":
        return math.ceil(max(i.duration_min for i in its) / 60)
    if field == "prefs.exclude_carriers":
        return [c for c in prefs.exclude_carriers if c not in e.offer.carriers]
    if field == "prefs.only_carriers":
        return prefs.only_carriers + prefs.other_airlines(list(dict.fromkeys(c for i in its for c in i.sellers)))
    return OFF[field]


def ruled_out(evals: list[Evaluation], legs: list[LegPrefs], prefs: TripPrefs, rules: CarryOnRules) -> dict | None:
    """For flights that all break a rule: how many each rule hides, and the one change that lets in the most. A flight that
    then only needs a pricier fare for its carry-on counts as let in: the page shows those, and says so. Flights home that
    leave before landing are no rule's doing. When nothing else was found, `rules` is empty."""
    if not evals:
        return None
    evals = [e for e in evals if e.offer.flyable] or evals
    if not evals[0].offer.flyable:
        return {"total": len(evals), "rules": [], "fix": None}

    def loosen(field, value):
        return [evaluate_offer(e.offer, *_with(field, value, legs, prefs), rules) for e in evals]

    def lets_in(after: Evaluation) -> bool:
        return len(after.reasons) == (1 if after.carry_on_blocked else 0)

    counts, choices = [], []
    for field, off in OFF.items():
        part, rule = field.split(".")
        if getattr(prefs if part == "prefs" else legs[part == "return"], rule) == off:
            continue
        after = loosen(field, off)
        broken = sum(len(a.reasons) < len(e.reasons) for a, e in zip(after, evals, strict=True))
        if not broken:
            continue
        counts.append({"field": field, "n": broken})
        shown = [e for a, e in zip(after, evals, strict=True) if lets_in(a)]
        if shown and field != "prefs.carry_on_required":
            best = min(shown, key=lambda e: e.offer.price)
            value = _loosened(field, best, prefs)
            choices.append({"field": field, "value": value, "fits": sum(map(lets_in, loosen(field, value))),
                            "offer": best.offer, "needs_fare": best.carry_on_blocked, "stay_hours": round(_stay_hours(best), 1)})
    return {"total": len(evals), "rules": sorted(counts, key=lambda c: -c["n"]),
            "fix": max(choices, key=lambda c: (c["fits"], -c["offer"].price), default=None)}
