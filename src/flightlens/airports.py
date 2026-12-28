"""City and location of airports with scheduled flights, bundled from OurAirports (public domain, ourairports.com/data).
City names are shortened to read well in a heading, and a suburb is replaced by the city it serves.
An airport that isn't listed has no city or location: the dashboard shows its code and leaves it off the globe.
`region` is the continent: NA, SA, EU, AS, AF or OC. NA includes Central America, the Caribbean and, unlike in OurAirports,
Hawaii and the US islands in the Pacific, because airlines treat those as US flights.
`main` marks the airport most flights use, where it isn't the first of its city by code: price estimates cover only one airport,
and a trip is drawn at its first."""
from __future__ import annotations

import csv
import re
from functools import lru_cache
from pathlib import Path

from fli.models import Airport

from flightlens.config import split_airports


@lru_cache(maxsize=1)
def _airports() -> dict[str, dict]:
    with (Path(__file__).parent / "airports.csv").open(encoding="utf-8", newline="") as f:
        return {r["code"]: {"city": r["city"], "lat": float(r["lat"]), "lon": float(r["lon"]), "region": r["region"],
                            "main": bool(r["main"])}
                for r in csv.DictReader(f)}


# Cities whose airports go by other names, or where only some of a name's airports have flights worth searching. The first
# airports listed are the main ones. Other cities are grouped by name and distance.
METROS = {
    "New York": {"JFK": "Kennedy", "LGA": "LaGuardia", "EWR": "Newark"},
    "Los Angeles": {"LAX": "Los Angeles", "BUR": "Burbank", "SNA": "Orange County", "LGB": "Long Beach", "ONT": "Ontario"},
    "Chicago": {"ORD": "O’Hare", "MDW": "Midway"},
    "San Francisco": {"SFO": "San Francisco", "OAK": "Oakland", "SJC": "San Jose"},
    "Washington": {"DCA": "Reagan", "IAD": "Dulles", "BWI": "Baltimore"},
    "Miami": {"MIA": "Miami", "FLL": "Fort Lauderdale"},
    "Dallas": {"DFW": "Dallas-Fort Worth", "DAL": "Love Field"},
    "Houston": {"IAH": "Bush", "HOU": "Hobby"},
    "Seattle": {"SEA": "Seattle-Tacoma", "PAE": "Paine Field"},
    "Orlando": {"MCO": "Orlando", "SFB": "Sanford"},
    "Boston": {"BOS": "Logan"},
    "Toronto": {"YYZ": "Pearson", "YTZ": "Billy Bishop"},
    "Montréal": {"YUL": "Trudeau", "YHU": "Saint-Hubert"},
    "London": {"LHR": "Heathrow", "LGW": "Gatwick", "STN": "Stansted", "LTN": "Luton", "LCY": "City"},
    "Paris": {"CDG": "Charles de Gaulle", "ORY": "Orly", "BVA": "Beauvais"},
    "Milan": {"MXP": "Malpensa", "LIN": "Linate", "BGY": "Bergamo"},
    "Rome": {"FCO": "Fiumicino", "CIA": "Ciampino"},
    "Stockholm": {"ARN": "Arlanda", "BMA": "Bromma"},
    "Istanbul": {"IST": "Istanbul", "SAW": "Sabiha Gökçen"},
    "Moscow": {"SVO": "Sheremetyevo", "DME": "Domodedovo", "VKO": "Vnukovo"},
    "Tokyo": {"HND": "Haneda", "NRT": "Narita"},
    "Osaka": {"KIX": "Kansai", "ITM": "Itami", "UKB": "Kobe"},
    "Seoul": {"ICN": "Incheon", "GMP": "Gimpo"},
    "Taipei": {"TPE": "Taoyuan", "TSA": "Songshan"},
    "Shanghai": {"PVG": "Pudong", "SHA": "Hongqiao"},
    "Beijing": {"PEK": "Capital", "PKX": "Daxing"},
    "Bangkok": {"BKK": "Suvarnabhumi", "DMK": "Don Mueang"},
    "Rio de Janeiro": {"GIG": "Galeão", "SDU": "Santos Dumont"},
    "São Paulo": {"GRU": "Guarulhos", "CGH": "Congonhas", "VCP": "Viracopos"},
    "Buenos Aires": {"EZE": "Ezeiza", "AEP": "Aeroparque"},
}
CITY_CODES = {"New York": "NYC", "Los Angeles": "LAX", "Chicago": "CHI", "Washington": "WAS", "Houston": "HOU", "Toronto": "YTO",
              "Montréal": "YMQ", "London": "LON", "Paris": "PAR", "Milan": "MIL", "Rome": "ROM", "Stockholm": "STO", "Moscow": "MOW",
              "Tokyo": "TYO", "Osaka": "OSA", "Seoul": "SEL", "Beijing": "BJS", "Rio de Janeiro": "RIO", "São Paulo": "SAO",
              "Buenos Aires": "BUE"}  # what airlines call the whole city; some are also an airport's own code
SAME_CITY = 1.0  # degrees apart, about 100 km: Portland in Oregon and Portland in Maine are two cities
_FILLER = re.compile(r"\b(International|Intl|Regional|Municipal|Airport|Airfield|Airpark)\b")


@lru_cache(maxsize=1)
def cities() -> list[dict]:
    """Every city with its airports, for the trip form's search. The cities above come first."""
    listed = {code for airports in METROS.values() for code in airports}
    out = [{"name": city, **({"also": CITY_CODES[city]} if city in CITY_CODES else {}),
            "airports": [{"code": c, "name": n} for c, n in airports.items()]} for city, airports in METROS.items()]
    known = {a.name.lstrip("_"): a.value for a in Airport}
    groups: list[tuple[dict, dict]] = []
    by_name: dict[str, list] = {}
    for code, a in _airports().items():
        # The free search can't look up an airport Fli doesn't know, and a heliport has nothing to find.
        if code in listed or code not in known or re.search("heliport|seaplane|skyport", known[code], re.I):
            continue
        near = next((g for g, at in by_name.get(a["city"], []) if abs(at["lat"] - a["lat"]) + abs(at["lon"] - a["lon"]) < SAME_CITY), None)
        if near is None:
            near = {"name": a["city"], "airports": []}
            by_name.setdefault(a["city"], []).append((near, a))
            groups.append((near, a))
        near["airports"].append({"code": code, "name": " ".join(_FILLER.sub("", known[code]).split()).strip(" -/") or a["city"]})
    for g, _ in groups:
        g["airports"].sort(key=lambda a: not _airports()[a["code"]]["main"])
    return out + [g for g, _ in sorted(groups, key=lambda g: g[0]["name"])]


@lru_cache(maxsize=1)
def _groups() -> dict[str, int]:
    return {a["code"]: i for i, c in enumerate(cities()) for a in c["airports"]}


def region(code: str) -> str | None:
    """None when FlightLens doesn't know the airport."""
    return _airports().get(code, {}).get("region")


def same_city(a: str, b: str) -> bool:
    """An airport in no group is only ever its own city."""
    return a == b or (a in _groups() and _groups()[a] == _groups().get(b))


def main_airport(codes: list[str]) -> str:
    """The one to ask about when only one can be: of those in the first one's city, the main one."""
    city = next((c["airports"] for c in cities() if any(a["code"] == codes[0] for a in c["airports"])), [])
    return next((a["code"] for a in city if a["code"] in codes), codes[0])


def unsearchable(codes: list[str]) -> str | None:
    """Why these airports can't be one side of a trip, if they can't. One search covers them all, so a single code the
    free search doesn't know would fail it for the others too."""
    known = Airport.__members__
    for c in codes:
        if not re.fullmatch(r"[A-Z]{3}", c):
            return f"{c} isn't a 3-letter airport code"
        if c not in known and c not in _airports():
            return f"{c} isn't an airport FlightLens knows"
        if c not in known and len(codes) > 1:
            return f"{c} can't be searched together with other airports. Give it a trip of its own"
    return None


def airport_name(code: str, codes: list[str]) -> str:
    """"LaGuardia" beside other New York airports. "Fiumicino, Rome" beside Faro, so the city is clear."""
    name, city = next(((a["name"], c["name"]) for c in cities() for a in c["airports"] if a["code"] == code), (code, None))
    known = _airports().get(code, {}).get("city")
    alone = city and sum(code in METROS.get(city, {}) for code in codes) < 2
    return f"{name}, {known}" if alone and known and known not in name else name


def _city(code: str, codes: list[str]) -> str:
    """Newark is New York's when another New York airport is there too, and Newark when it stands alone."""
    metro = next((name for name, airports in METROS.items() if code in airports), None)
    if metro and sum(c in METROS[metro] for c in codes) > 1:
        return metro
    return _airports().get(code, {}).get("city") or code


def place(airports: str) -> dict:
    """What to call one side of a trip, and where to put it on the globe: at its first airport with a known location."""
    codes = split_airports(airports)
    if len(codes) < 2:
        code = airports.strip().upper()
        at = _airports().get(code, {})
        return {"code": code, **{k: at.get(k) for k in ("city", "lat", "lon")}}
    names = list(dict.fromkeys(_city(c, codes) for c in codes))
    shown = names if len(names) < 4 else [*names[:2], f"{len(names) - 2} others"]
    at = next((_airports()[c] for c in codes if c in _airports()), {"lat": None, "lon": None})
    return {"code": ", ".join(codes), "city": " or ".join([", ".join(shown[:-1]), shown[-1]] if len(shown) > 1 else shown),
            "label": names[0] if len(names) == 1 else f"{codes[0]} +{len(codes) - 1}",  # short, for the globe
            "lat": at["lat"], "lon": at["lon"]}
