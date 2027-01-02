"""What the dashboard shows about a trip and about a run, from stored results only: nothing here searches or spends."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta

from flightlens.airports import place
from flightlens.config import MonitorConfig
from flightlens.dates import expand_date_pairs, possible
from flightlens.models import CashOffer
from flightlens.search import NOT_SEARCHED
from flightlens.tour import path

RECENT_RUNS = 12
ALERTS_NOTE = "alert sent: "
REUSED_NOTE = re.compile(r"(\d+) option\(s\) unchanged, last seller check reused")


def _legs(offer: dict) -> list[list[str]]:
    return [[it["origin"], it["destination"]] for it in offer["itineraries"]]


def _answered(option: dict) -> bool:
    """A current seller check already says what these flights cost, or that no airline fare fits. A failed check doesn't, and
    "no fare" is out of date once the lowest fare has dropped."""
    check = option.get("check")
    if not check or check["outdated"] or check["status"] == "source_error":
        return False
    return check["price"] is not None or option["price"] >= check["search_price"]


def pick(pair: dict) -> dict | None:
    """The price to show for one choice of dates: the airline's own price when a current check has one, else the
    best-ranked search price. `rank_*` are the numbers that decided its place in the list, which may come from the other
    flights; everything else is about the flights whose price is shown. `cheaper`: flights that rank better and cost less than
    the airline's price, but that no airline has confirmed. Without it, a confirmed price would hide them."""
    option, checked = next(iter(pair["options"]), None), pair["verified"]
    if not option and not checked:
        return None
    shown = {"price": checked["price"], "confirmed": True, "at": checked["checked_at"], "provider": "seller_check",
             "carry_on": checked["carry_on"], "ticketing": checked["offer"]["ticketing"], "legs": _legs(checked["offer"]),
             "carriers": checked["offer"]["carriers"]} if checked else {
        "price": option["price"], "confirmed": False, "at": option["observed_at"], "provider": option["provider"],
        "carry_on": option["carry_on"], "ticketing": option["ticketing"], "carriers": option["carriers"],
        "legs": _legs(option)}
    ranked = min((r for r in (checked, option) if r and r["effective_cost"] is not None), key=lambda r: r["effective_cost"])
    better = next((o for o in pair["options"] if o["effective_cost"] is not None and o["effective_cost"] < checked["effective_cost"]
                   and round(o["price"]) < round(checked["price"]) and not _answered(o)), None) if checked else None
    return {**shown, "cheaper": {"price": better["price"], "carriers": better["carriers"], "legs": _legs(better)} if better else None,
            **{k: (checked or option)[k] for k in ("pto_days", "stay_hours", "days_there")},
            "rank_price": ranked["price"], "rank_cost": ranked["effective_cost"],
            "rank_pto_days": ranked["pto_days"], "rank_stay_hours": ranked["stay_hours"]}


def failed(pair: dict) -> bool:
    """No price because a search failed: unknown, not "no flights"."""
    return pair["pick"] is None and (pair["status"] == "source_error" or bool(pair["errors"]))


def one_ways(rows: list[dict]) -> dict:
    return {"total": len(rows), "failed": sum(r["status"] == "source_error" for r in rows),
            "price": min((o["fit_price"] for r in rows for o in r["options"] if o["fit_price"] is not None), default=None)}


# Checks a run wouldn't have made, chosen by hand (Verification.picked, .breaks).
PICKED, BREAKS = ("COALESCE(json_extract(detail, '$.picked'), 0)", "COALESCE(json_extract(detail, '$.breaks'), 0)")

# The lowest fare that fit the rules in each search. `pair_results.best_price` is another number: the fare of the
# best-ranked flights, which can cost more.
LOWEST = ("SELECT run_id, MIN(price) AS price FROM offers WHERE passes = 1 "
          "AND run_id IN (SELECT id FROM runs WHERE trip = :trip) GROUP BY run_id")


def _still_listed(db, run_id: int, check: dict, one_way: bool = False) -> bool:
    """The run's search listed these flights, fitting the rules, at a lowest fare no higher than the checked price (the
    Trip page's rule for a current check)."""
    if one_way:
        day = check["offer_key"].split("@", 1)[1][:10]
        rows = db.execute("SELECT offers FROM outbound_results WHERE run_id = ? AND depart = ?", (run_id, day)).fetchall()
        return any(o.key == check["offer_key"] and o.price <= check["verified_price"]
                   for r in rows for o in map(CashOffer.model_validate, json.loads(r["offers"])))
    depart, ret = (leg.split("@", 1)[1][:10] for leg in check["offer_key"].split(" || "))
    for r in db.execute("SELECT reasons, offer FROM offers WHERE run_id = ? AND depart = ? AND ret = ? AND ticketing = ? AND price <= ?",
                        (run_id, depart, ret, check["ticketing"], check["verified_price"])):
        if CashOffer.model_validate_json(r["offer"]).key == check["offer_key"]:
            return all("carry-on" in x for x in json.loads(r["reasons"]))
    return False


def airline_prices(db, trip: str, runs: list[tuple[int, str]], valid_days: float, one_way: bool = False) -> list[float | None]:
    """The lowest airline price known at each (run, time). Automatic runs don't repeat a check that is still valid, so a run's
    own checks alone can miss the best price, and comparing them would report a rise that never happened. Dear flights confirmed
    by hand count only below another price, and those that break a rule never do: they aren't what the trip costs."""
    if not runs:
        return []
    ends = [datetime.fromisoformat(at) for _, at in runs]
    window = ((min(ends) - timedelta(days=max(valid_days, 1))).isoformat(timespec="seconds"), max(ends).isoformat(timespec="seconds"))
    checks = [dict(r) for r in db.execute(
        "SELECT run_id, checked_at, verified_price, offer_key, json_extract(detail, '$.offer.ticketing') AS ticketing, "
        f"{PICKED} AS picked FROM {'oneway_verifications' if one_way else 'verifications'} WHERE trip = ? AND checked_at BETWEEN ? AND ? "  # noqa: S608
        f"AND NOT {BREAKS} ORDER BY id", (trip, *window))]
    out = []
    for run_id, at in runs:
        since = (datetime.fromisoformat(at) - timedelta(days=valid_days)).isoformat(timespec="seconds")
        latest = {(c["offer_key"], c["ticketing"]): c for c in checks if c["checked_at"] <= at}
        priced = sorted((c for c in latest.values() if c["verified_price"] is not None), key=lambda c: c["verified_price"])
        known = [c for c in priced if c["run_id"] == run_id or (c["checked_at"] >= since and _still_listed(db, run_id, c, one_way))]
        out.append(known[0]["verified_price"] if any(not c["picked"] for c in known) else None)
    return out


def run_prices(db, trip: str, valid_days: float, among: list[int], one_way: bool = False) -> list[dict]:
    """Per search in `among`, oldest first: the lowest search price, the lowest airline price known if it asked the airlines,
    whether every search failed, and how many dates weren't checked. `one_way`: of a trip that only goes there, from the searches
    made since it was one."""
    if one_way:
        rows = [dict(r) for r in db.execute(
            """SELECT r.id, r.started_at AS at, p.price, p.failed, p.missed, v.confirmed, v.checked FROM runs r
               JOIN one_way_prices p ON p.run_id = r.id
               LEFT JOIN (SELECT run_id, MIN(verified_price) AS confirmed, MAX(checked_at) AS checked
                          FROM oneway_verifications WHERE trip = :trip AND status = 'verified' GROUP BY run_id) v ON v.run_id = r.id
               WHERE r.trip = :trip AND r.id IN (SELECT value FROM json_each(:among)) ORDER BY r.id""",
            {"trip": trip, "among": json.dumps(among)})]
        return _with_airline_prices(db, trip, rows, valid_days, True)
    rows = [dict(r) for r in db.execute(
        f"""SELECT r.id, r.started_at AS at, low.price, p.failed, p.missed, v.confirmed, v.checked FROM runs r
           LEFT JOIN ({LOWEST}) low ON low.run_id = r.id
           LEFT JOIN (SELECT run_id, MIN(status = 'source_error') AS failed,
                             SUM(status = 'source_error') AS missed
                      FROM pair_results WHERE trip = :trip GROUP BY run_id) p ON p.run_id = r.id
           LEFT JOIN (SELECT run_id, MIN(verified_price) AS confirmed, MAX(checked_at) AS checked
                      FROM verifications WHERE trip = :trip AND status = 'verified' GROUP BY run_id) v ON v.run_id = r.id
           WHERE r.trip = :trip AND r.id IN (SELECT value FROM json_each(:among)) ORDER BY r.id""",
        {"trip": trip, "among": json.dumps(among)})]
    return _with_airline_prices(db, trip, rows, valid_days, False)


def _with_airline_prices(db, trip: str, rows: list[dict], valid_days: float, one_way: bool) -> list[dict]:
    asked = [r for r in rows if r["confirmed"] is not None]
    for r, price in zip(asked, airline_prices(db, trip, [(r["id"], r["checked"]) for r in asked], valid_days, one_way), strict=True):
        r["confirmed"] = price
    return rows


def _cities(trip) -> list[str]:
    return list(dict.fromkeys((at := place(p.place))["city"] or at["code"] for p in trip.tour.places))


def _tour_summary(trip, today: date) -> dict:
    return {"from": place(trip.origin), "to": place(trip.destination), "tour": _cities(trip),
            "dates_left": trip.tour.leaves[1] >= today, "one_way": one_ways([])}


def tour_overview(prices) -> dict:
    """The parts of `trip_summary` that come from the prices of a trip with several stops (tour.TourPrices)."""
    best, now, runs = prices.best(), prices.now, prices.history()
    if best and best.plan.leave < date.today():  # it has left: an old price isn't a find
        best = None
    flown = [f for f in best.flights if f] if best else []
    confirmed = bool(flown) and all(f.check and f.price == f.check["price"] for f in flown)
    checked_at = [f.check["checked_at"] if confirmed else f.offer.observed_at.isoformat() for f in flown]
    shown = best and {
        "depart": best.plan.leave.isoformat(), "ret": best.plan.back.isoformat(), "price": best.price,
        "confirmed": confirmed, "at": min(checked_at, default=now.at),
        "provider": "seller_check" if confirmed else next((f.offer.provider for f in flown), ""), "cheaper": None,
        "carriers": list(dict.fromkeys(c for f in flown for c in f.offer.carriers)),
        "legs": [[f.it.origin, f.it.destination] for f in flown]}
    n = prices.counts()
    bad = n["failed"] + n["limited"]
    return {"best": shown or None, "none_listed": not best and prices.none_listed(now), "path": path(prices.trip, best and best.plan.order),
            "dates": {"total": n["total"] - n["missing"], "failed": bad},
            "recent": [{k: r[k] for k in ("at", "price", "confirmed")} for r in runs[-RECENT_RUNS:]]}


def tour_job(db, prices, job: dict) -> dict:
    """The parts of `job_summary` that a run over several stops keeps elsewhere: each flight and day is one search. What it
    searched comes from the run itself, so an edit doesn't change it. Its price takes the trip's stops: `prices` is None when
    the trip has none any more, and `edited` says that this run didn't search what the trip needs now. `cities`: its stops,
    to name it by."""
    out = {"tour": True, "edited": False, "cities": _cities(prices.trip) if prices else None,
           "one_way_confirmed": None}  # the lowest of its tickets isn't the trip's price
    out["tickets_confirmed"] = db.execute(
        "SELECT COUNT(*) FROM oneway_verifications WHERE trip = ? AND checked_at BETWEEN ? AND ? AND verified_price IS NOT NULL",
        (job["trip"], job["started_at"], job["finished_at"] or datetime.now().isoformat(timespec="seconds"))).fetchone()[0]
    if job["job"] == "verify":
        return out
    rows = db.execute("SELECT status, error FROM searches WHERE run_id = ?", (job["run_id"],)).fetchall()
    out |= {"dates_total": len(rows), "dates_failed": sum(r["status"] == "source_error" for r in rows),
            "over_limit": sum(r["error"] == NOT_SEARCHED for r in rows), "price": None, "previous_price": None}
    run = next((r for r in prices.runs if r.id == job["run_id"]), None) if prices else None
    if not run:
        return out | {"edited": True}
    out["none_listed"] = prices.none_listed(run)
    runs = prices.history()
    at = next((i for i, r in enumerate(runs) if r["id"] == run.id), None)
    if at is not None and runs[at]["price"] is not None:
        before = next((r["price"] for r in reversed(runs[:at]) if r["price"] is not None), None)
        return out | {"price": runs[at]["price"], "previous_price": before}
    return out | {"edited": not prices.needs(date.fromisoformat(run.at[:10])) <= run.searched.keys()}


def trip_summary(db, trip, results: dict, among: list[int], cal=None, today: date | None = None) -> dict:
    """Only dates still ahead count: a saved search can be older than some of the trips in it."""
    today = today or date.today()
    pairs, rows = ([p for p in found if p["depart"] >= today.isoformat()]
                   for found in (results["pairs"], results["outbound_only"] + results["inbound_only"]))
    if trip.tour:
        return {**_tour_summary(trip, today), **results["tour"]}
    first = pairs[0] if pairs and pairs[0]["pick"] else None
    return {"from": place(trip.origin), "to": place(trip.destination),
            "best": {"depart": first["depart"], "ret": first["ret"], **first["pick"]} if first else None,
            "dates": {"total": len(pairs), "failed": sum(map(failed, pairs))},
            # Every search worked and no flight was listed at all. That isn't the rules' doing.
            "none_listed": bool(pairs or rows) and all(r["status"] == "no_results" for r in pairs + rows),
            "dates_left": any(d >= today for d in trip.outbound_dates + trip.inbound_dates)
            or bool(expand_date_pairs(trip.dates, today, cal))
            # Nothing chosen yet: the first search does.
            or bool(trip.dates.flex and trip.dates.flex.estimate and possible(trip.dates, today, cal)),
            "one_way": one_ways(rows),
            "recent": [{k: r[k] for k in ("at", "price", "confirmed")}
                       for r in run_prices(db, trip.name, trip.monitor.recheck_after_days, among, trip.one_way)[-RECENT_RUNS:]]}


def job_summary(db, job: dict, trip, routes: dict[int, tuple[str, str] | None]) -> dict:
    """What one run found, so the Activity page doesn't read it out of the log text. `routes`: the trip's searches and where
    each went, because the trip may have been pointed at another airport since."""
    route = routes.get(job["run_id"])
    to = trip and (route[1] if route and route[0] and route != trip.route else trip.destination)
    out = {"city": place(to)["city"] or to if to else None, "dates_total": 0, "dates_failed": 0,
           "one_way_total": 0, "one_way_failed": 0, "backup_searches": 0, "price": None, "previous_price": None,
           "checked": 0, "reused": 0, "checks_failed": 0, "confirmed_price": None, "one_way_confirmed": None,
           "previous_confirmed": None, "none_listed": False, "alerts": []}
    started, finished = job["started_at"], job["finished_at"] or datetime.now().isoformat(timespec="seconds")
    valid_days = (trip.monitor if trip else MonitorConfig()).recheck_after_days
    # From the run's own note (services.run_job): the alerts table keeps only the latest alert for each option.
    if ALERTS_NOTE in (job["detail"] or ""):
        out["alerts"] = re.split(r"; (?=[✈↓⚠])", job["detail"].split(ALERTS_NOTE, 1)[1])
    if job["run_id"] is None:
        return out
    run = (job["run_id"],)
    if job["job"] != "verify":  # a check of the last search didn't search these dates itself
        total, bad, empty = db.execute("SELECT COUNT(*), SUM(status = 'source_error'), SUM(status = 'no_results') FROM pair_results "
                                       "WHERE run_id = ?", run).fetchone()
        price = db.execute("SELECT MIN(price) FROM offers WHERE run_id = ? AND passes = 1", run).fetchone()[0]
        out |= {"dates_total": total, "dates_failed": bad or 0, "price": price, "none_listed": total > 0 and empty == total}
        for table in ("outbound_results", "inbound_results"):
            total, bad = db.execute(f"SELECT COUNT(*), SUM(status = 'source_error') FROM {table} WHERE run_id = ?", run).fetchone()
            out["one_way_total"] += total
            out["one_way_failed"] += bad or 0
        out["backup_searches"] = db.execute("SELECT COUNT(*) FROM searches WHERE run_id = ? AND provider = 'serpapi'", run).fetchone()[0] \
            if "SerpApi backup" in (job["detail"] or "") else 0  # a friend's searches all go to SerpApi
        same = json.dumps([i for i, r in routes.items() if i < job["run_id"] and r == route])
        before = db.execute("SELECT MIN(price) FROM offers WHERE passes = 1 AND run_id IN (SELECT value FROM json_each(?)) "
                            "GROUP BY run_id ORDER BY run_id DESC LIMIT 1", (same,)).fetchone()
        out["previous_price"] = before[0] if before else None
    by_hand = False
    # One-way prices stay apart: they can't be compared with round trips.
    for table, key in (("verifications", "confirmed_price"), ("oneway_verifications", "one_way_confirmed")):
        checks = db.execute(f"SELECT status, verified_price, {PICKED} OR {BREAKS} AS by_hand FROM {table} "  # noqa: S608
                            "WHERE trip = ? AND checked_at BETWEEN ? AND ?",
                            (job["trip"], started, finished)).fetchall()
        out["checked"] += len(checks)
        out["checks_failed"] += sum(r["status"] == "source_error" for r in checks)  # unknown, not "no airline price"
        out[key] = min((r["verified_price"] for r in checks if r["verified_price"] is not None), default=None)
        by_hand |= any(r["by_hand"] for r in checks)
    if job["job"] != "search" and (reused := REUSED_NOTE.search(job["detail"] or "")):
        out["reused"] = int(reused[1])
    if (out["confirmed_price"] is not None or out["reused"]) and not by_hand:  # one chosen by hand is told at its own price
        out["confirmed_price"] = airline_prices(db, job["trip"], [(job["run_id"], finished)], valid_days)[0]
    before = db.execute("SELECT run_id, checked_at FROM verifications WHERE trip = ? AND checked_at < ? AND verified_price IS NOT NULL "
                        f"AND NOT {PICKED} AND NOT {BREAKS} AND run_id IN (SELECT value FROM json_each(?)) ORDER BY id DESC LIMIT 1",
                        (job["trip"], started, json.dumps([i for i, r in routes.items() if r == route]))).fetchone()
    if before:
        out["previous_confirmed"] = airline_prices(db, job["trip"], [(before["run_id"], before["checked_at"])], valid_days)[0]
    return out
