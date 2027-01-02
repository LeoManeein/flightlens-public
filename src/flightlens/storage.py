"""SQLite: trips, search history (including failures), seller checks, SerpApi cache + ledger, job runs, settings."""
from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

from flightlens.config import TOUR_ROUTE, TripConfig, load_trips
from flightlens.models import CashOffer
from flightlens.search import TripSearchResult

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, trip TEXT, started_at TEXT, finished_at TEXT);
CREATE TABLE IF NOT EXISTS searches (
  id INTEGER PRIMARY KEY, run_id INTEGER REFERENCES runs(id), provider TEXT, kind TEXT, query TEXT,
  status TEXT, error TEXT, observed_at TEXT, n_offers INTEGER);
CREATE TABLE IF NOT EXISTS pair_results (
  run_id INTEGER REFERENCES runs(id), trip TEXT, depart TEXT, ret TEXT, status TEXT,
  best_price REAL, best_ticketing TEXT, best_carriers TEXT, best_summary TEXT, errors TEXT);
CREATE TABLE IF NOT EXISTS offers (
  run_id INTEGER REFERENCES runs(id), depart TEXT, ret TEXT, price REAL, ticketing TEXT, passes INTEGER,
  carry_on TEXT, reasons TEXT, offer TEXT);
CREATE TABLE IF NOT EXISTS outbound_results (
  run_id INTEGER, depart TEXT, status TEXT, error TEXT, offers TEXT);
CREATE TABLE IF NOT EXISTS inbound_results (
  run_id INTEGER, depart TEXT, status TEXT, error TEXT, offers TEXT);
CREATE TABLE IF NOT EXISTS itineraries (key TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS leg_prices (
  run_id INTEGER REFERENCES runs(id), depart TEXT, key TEXT, price REAL, provider TEXT, freshness TEXT, observed_at TEXT);
CREATE TABLE IF NOT EXISTS oneway_verifications (
  id INTEGER PRIMARY KEY, trip TEXT, run_id INTEGER, checked_at TEXT, status TEXT, search_price REAL,
  verified_price REAL, sellers TEXT, fares TEXT, carry_on TEXT, calls INTEGER, error TEXT, offer_key TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS verifications (
  id INTEGER PRIMARY KEY, trip TEXT, run_id INTEGER, checked_at TEXT, status TEXT, search_price REAL,
  verified_price REAL, sellers TEXT, fares TEXT, carry_on TEXT, calls INTEGER, error TEXT, offer_key TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS trips (name TEXT PRIMARY KEY, body TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS serp_cache (key TEXT PRIMARY KEY, fetched_at TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS serp_calls (id INTEGER PRIMARY KEY, at TEXT NOT NULL, month TEXT NOT NULL, purpose TEXT, query TEXT);
CREATE INDEX IF NOT EXISTS serp_calls_month ON serp_calls (month);
CREATE TABLE IF NOT EXISTS job_runs (
  id INTEGER PRIMARY KEY, job TEXT NOT NULL, trip TEXT, trigger TEXT NOT NULL, started_at TEXT NOT NULL,
  finished_at TEXT, status TEXT NOT NULL, detail TEXT, serp_calls INTEGER DEFAULT 0, run_id INTEGER, problem TEXT);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS alerts (
  key TEXT PRIMARY KEY, kind TEXT NOT NULL, trip TEXT, price REAL, title TEXT, sent_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS quotes (
  id INTEGER PRIMARY KEY, trip TEXT, depart TEXT, ret TEXT, price REAL, seller TEXT, note TEXT,
  freshness TEXT, created_at TEXT, flights TEXT);
CREATE TABLE IF NOT EXISTS estimates (trip TEXT PRIMARY KEY, at TEXT NOT NULL, asked TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS one_way_prices (run_id INTEGER PRIMARY KEY, price REAL, failed INTEGER, missed INTEGER);
CREATE TABLE IF NOT EXISTS tour_totals (
  id INTEGER PRIMARY KEY, trip TEXT, at TEXT, needs TEXT, depart TEXT, ret TEXT, price REAL, flights TEXT);
CREATE TABLE IF NOT EXISTS watched_plans (trip TEXT PRIMARY KEY, at TEXT NOT NULL, tickets TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS offers_run ON offers (run_id, depart, ret);
CREATE INDEX IF NOT EXISTS pair_results_run ON pair_results (run_id);
CREATE INDEX IF NOT EXISTS searches_run ON searches (run_id);
CREATE INDEX IF NOT EXISTS outbound_results_run ON outbound_results (run_id);
CREATE INDEX IF NOT EXISTS inbound_results_run ON inbound_results (run_id);
CREATE INDEX IF NOT EXISTS leg_prices_run ON leg_prices (run_id, depart);
CREATE INDEX IF NOT EXISTS verifications_trip ON verifications (trip, checked_at);
CREATE INDEX IF NOT EXISTS oneway_verifications_trip ON oneway_verifications (trip, checked_at);
"""

_RUNNING: dict[Path, set[int]] = {}  # paid calls still waiting for SerpApi's answer, by database file
_RUNNING_GUARD = threading.Lock()
_OPENING = threading.Lock()  # setting up a new file from two threads at once fails

INTERRUPTED = "interrupted (process stopped)"  # what a run left behind by a stopped process says


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        # One Store per thread/request; autocommit-style `with self.db` blocks for writes.
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        with _OPENING:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript(SCHEMA)
            self._migrate()

    def _migrate(self) -> None:
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(quotes)")}
        if "flights" not in cols:
            with self.db:
                self.db.execute("ALTER TABLE quotes ADD COLUMN flights TEXT")
        if "problem" not in {r[1] for r in self.db.execute("PRAGMA table_info(job_runs)")}:
            with self.db:
                self.db.execute("ALTER TABLE job_runs ADD COLUMN problem TEXT")

    def save_run(self, res: TripSearchResult) -> int:
        with self.db:
            run_id = self.db.execute("INSERT INTO runs (trip, started_at, finished_at) VALUES (?,?,?)",
                                     (res.trip.name, res.started_at.isoformat(), res.finished_at.isoformat())).lastrowid
            self.db.executemany(
                "INSERT INTO searches (run_id, provider, kind, query, status, error, observed_at, n_offers) VALUES (?,?,?,?,?,?,?,?)",
                [(run_id, o.provider, o.kind, json.dumps(o.query), o.status, o.error, o.observed_at.isoformat(), len(o.offers))
                 for o in res.outcomes])
            self._save_legs(run_id, res)
            if res.trip.tour:  # its round trips belong to no pair of dates. Whether they fit is decided when they are read
                self.db.executemany("INSERT INTO offers VALUES (?,?,?,?,?,0,NULL,'[]',?)",
                                    [(run_id, o.query["date"], o.query["ret"], x.price, x.ticketing, x.model_dump_json())
                                     for o in res.outcomes if o.kind == "round_trip" for x in o.offers])
            for day, outcome in res.outbound_only:
                self.db.execute("INSERT INTO outbound_results VALUES (?,?,?,?,?)",
                                (run_id, day.isoformat(), outcome.status, outcome.error,
                                 json.dumps([o.model_dump(mode="json") for o in outcome.offers])))
            for day, outcome in res.inbound_only:
                self.db.execute("INSERT INTO inbound_results VALUES (?,?,?,?,?)",
                                (run_id, day.isoformat(), outcome.status, outcome.error,
                                 json.dumps([o.model_dump(mode="json") for o in outcome.offers])))
            if res.trip.one_way:
                bad = sum(o.status == "source_error" for _, o in res.outbound_only)
                self.db.execute("INSERT INTO one_way_prices VALUES (?,?,?,?)",
                                (run_id, res.one_way_price, int(bool(bad) and bad == len(res.outbound_only)), bad))
            for p in res.pairs:
                b = p.best
                self.db.execute(
                    "INSERT INTO pair_results VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (run_id, res.trip.name, p.dates[0].isoformat(), p.dates[1].isoformat(), p.status,
                     b.offer.price if b else None, b.offer.ticketing if b else None,
                     ",".join(b.offer.carriers) if b else None,
                     " / ".join(i.summary() for i in b.offer.itineraries) if b else None, json.dumps(p.errors)))
                self.db.executemany(
                    "INSERT INTO offers VALUES (?,?,?,?,?,?,?,?,?)",
                    [(run_id, p.dates[0].isoformat(), p.dates[1].isoformat(), e.offer.price, e.offer.ticketing,
                      int(e.passes), e.carry_on, json.dumps(e.reasons), e.offer.model_dump_json())
                     for e in p.passing + p.rejected])
        return run_id

    def _save_legs(self, run_id: int, res: TripSearchResult) -> None:
        """Every one-way price found. `offers` keeps only the best combinations, so a flight that got dearer would drop out of
        its own price history. What is flown is saved once, as the newest search lists it: airlines move arrival times."""
        lowest: dict[str, CashOffer] = {}
        for o in (o for outcome in res.outcomes if outcome.kind == "one_way" for o in outcome.offers):
            if o.key not in lowest or o.price < lowest[o.key].price:
                lowest[o.key] = o
        self.db.executemany("INSERT INTO itineraries VALUES (?,?) ON CONFLICT(key) DO UPDATE SET body = excluded.body",
                            [(k, o.itineraries[0].model_dump_json()) for k, o in lowest.items()])
        self.db.executemany("INSERT INTO leg_prices VALUES (?,?,?,?,?,?,?)",
                            [(run_id, o.itineraries[0].depart.date().isoformat(), k, o.price, o.provider, o.freshness,
                              o.observed_at.isoformat()) for k, o in lowest.items()])

    def best_price_history(self, trip: str) -> list[dict]:
        rows = self.db.execute(
            """SELECT pr.depart, pr.ret, r.started_at AS run_at, pr.status, pr.best_price, pr.best_carriers
               FROM pair_results pr JOIN runs r ON r.id = pr.run_id WHERE pr.trip = ?
               ORDER BY pr.depart, pr.ret, r.started_at""", (trip,)).fetchall()
        return [dict(r) for r in rows]

    def add_quote(self, trip: str, depart: date, ret: date, price: float, seller: str, note: str | None = None,
                  flights: str | None = None) -> None:
        with self.db:
            self.db.execute("INSERT INTO quotes (trip, depart, ret, price, seller, note, freshness, created_at, flights) "
                            "VALUES (?,?,?,?,?,?,?,?,?)",
                            (trip, depart.isoformat(), ret.isoformat(), price, seller, note, "user_reported",
                             datetime.now().isoformat(timespec="seconds"), flights))

    def delete_quote(self, quote_id: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM quotes WHERE id = ?", (quote_id,))

    def quotes(self, trip: str) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM quotes WHERE trip = ? ORDER BY depart, created_at", (trip,))]

    def run_routes(self, trip: str) -> dict[int, tuple[str, str] | None]:
        """The (from, to) each saved search was for, oldest first. None when the search didn't record it."""
        out: dict[int, tuple[str, str] | None] = {}
        for r in self.db.execute(
                "SELECT r.id, json_extract(s.query, '$.origin') AS origin, json_extract(s.query, '$.dest') AS dest, "
                "json_extract(s.query, '$.tour') AS tour, "
                # Ways out are saved before ways back, so the first search is a way back only when the run had nothing else.
                "NOT EXISTS (SELECT 1 FROM pair_results WHERE run_id = r.id) "
                "AND NOT EXISTS (SELECT 1 FROM outbound_results WHERE run_id = r.id) AS only_back "
                "FROM runs r LEFT JOIN searches s ON s.run_id = r.id WHERE r.trip = ? "
                "ORDER BY r.id, s.id", (trip,)):
            route = ("", TOUR_ROUTE) if r["tour"] else (r["dest"], r["origin"]) if r["only_back"] else (r["origin"], r["dest"])
            out.setdefault(r["id"], route if r["origin"] else None)
        return out

    def runs_for(self, trip: TripConfig) -> list[int]:
        """Saved searches of the trip's current route, oldest first. A trip can be pointed at another airport, and prices
        for the old one say nothing about the new one."""
        return [i for i, r in self.run_routes(trip.name).items() if r is None or r == trip.route]

    def latest_run(self, trip: str, among: list[int] | None = None) -> tuple[int, str, list[CashOffer]] | None:
        """(run_id, started_at, unique offers) of the most recent saved search for a trip, or of those `among` its searches."""
        row = self.db.execute("SELECT id, started_at FROM runs WHERE trip = ? AND (? IS NULL OR id = ?) ORDER BY id DESC LIMIT 1",
                              (trip, None if among is None else 1, max(among, default=0) if among is not None else None)).fetchone()
        if not row:
            return None
        seen, offers = set(), []
        for (blob,) in self.db.execute("SELECT offer FROM offers WHERE run_id = ? ORDER BY price", (row["id"],)):
            o = CashOffer.model_validate_json(blob)
            if (o.key, o.ticketing) not in seen:
                seen.add((o.key, o.ticketing))
                offers.append(o)
        return row["id"], row["started_at"], offers

    def save_verification(self, trip: str, run_id: int | None, v, *, oneway: bool = False) -> None:
        table = "oneway_verifications" if oneway else "verifications"
        with self.db:
            self.db.execute(
                f"""INSERT INTO {table} (trip, run_id, checked_at, status, search_price, verified_price, sellers, fares,
                    carry_on, calls, error, offer_key, detail) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (trip, run_id, v.checked_at.isoformat(timespec="seconds"), v.status, v.offer.price, v.price,
                 v.verified_offer.seller_name if v.verified_offer else None, v.fares, v.carry_on, v.calls, v.error,
                 v.offer.key, v.model_dump_json()))

    def verifications(self, trip: str) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT checked_at, status, search_price, verified_price, sellers, fares, carry_on, offer_key FROM verifications "
            "WHERE trip = ? ORDER BY checked_at", (trip,))]

    # ---- trips -------------------------------------------------------------------------------
    def trips(self, seed: Path | None = None) -> dict[str, TripConfig]:
        """All trips. On a fresh database, trips are imported once from `seed` (config/trips.yaml) if that file exists."""
        if seed and seed.exists() and not self.db.execute("SELECT 1 FROM trips LIMIT 1").fetchone():
            for t in load_trips(seed).values():
                self.save_trip(t)
        rows = self.db.execute("SELECT body FROM trips ORDER BY name").fetchall()
        return {t.name: t for t in (TripConfig.model_validate_json(r[0]) for r in rows)}

    def save_trip(self, trip: TripConfig, *, create_only: bool = False) -> bool:
        conflict = "DO NOTHING" if create_only else "DO UPDATE SET body = excluded.body, updated_at = excluded.updated_at"
        with self.db:
            row = self.db.execute(f"INSERT INTO trips (name, body, updated_at) VALUES (?,?,?) "
                                  f"ON CONFLICT(name) {conflict}",  # noqa: S608 — fixed SQL clauses
                                  (trip.name, json.dumps(trip.to_json()), datetime.now().isoformat(timespec="seconds")))
        return row.rowcount == 1

    def trips_saved(self) -> dict[str, datetime]:
        """When each trip was last saved."""
        return {r[0]: datetime.fromisoformat(r[1]) for r in self.db.execute("SELECT name, updated_at FROM trips")}

    def rename_trip(self, old: str, new: str) -> None:
        """Rename a trip and carry its history (runs, checks, jobs, quotes, alerts) over to the new name."""
        if old == new:
            return
        if self.db.execute("SELECT 1 FROM trips WHERE name = ?", (new,)).fetchone():
            raise ValueError(f"a trip named {new!r} already exists")
        row = self.db.execute("SELECT body FROM trips WHERE name = ?", (old,)).fetchone()
        if not row:
            raise KeyError(old)
        body = json.loads(row[0]) | {"name": new}
        with self.db:
            self.db.execute("UPDATE trips SET name = ?, body = ?, updated_at = ? WHERE name = ?",
                            (new, json.dumps(body), datetime.now().isoformat(timespec="seconds"), old))
            for table in ("runs", "pair_results", "verifications", "oneway_verifications", "job_runs", "quotes", "alerts",
                          "tour_totals", "estimates", "watched_plans"):
                self.db.execute(f"UPDATE {table} SET trip = ? WHERE trip = ?", (new, old))  # noqa: S608 — fixed table names
            # Alert keys (alerts.py) hold the trip's name too. Left as they were, the same deal would alert again.
            self.db.execute("UPDATE OR REPLACE alerts SET key = kind || ':' || :new || substr(key, length(kind || ':' || :old) + 1) "
                            "WHERE trip = :new AND substr(key, 1, length(kind || ':' || :old || ':')) = kind || ':' || :old || ':'",
                            {"new": new, "old": old})

    def delete_trip(self, name: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM trips WHERE name = ?", (name,))
            self.db.execute("DELETE FROM estimates WHERE trip = ?", (name,))
            self.db.execute("DELETE FROM watched_plans WHERE trip = ?", (name,))

    # ---- SerpApi cache + ledger --------------------------------------------------------------
    def serp_cache(self, ttl: timedelta) -> _SerpCache:
        return _SerpCache(self, ttl)

    def serp_ledger(self, purpose: str):
        """For SerpApiClient's on_call: records a paid call as it starts, and returns what to call when it has ended."""
        def started(params: dict) -> Callable[[], None]:
            with _RUNNING_GUARD:
                call = self.record_serp_call(purpose, params, datetime.now())
                _RUNNING.setdefault(self.path, set()).add(call)
            return lambda: self._ended(call)
        return started

    def _ended(self, call: int) -> None:
        with _RUNNING_GUARD:
            _RUNNING[self.path].discard(call)

    def record_serp_call(self, purpose: str, params: dict, at: datetime) -> int:
        safe = {k: v for k, v in params.items() if k != "api_key" and not k.endswith("_token")}
        with self.db:
            return self.db.execute("INSERT INTO serp_calls (at, month, purpose, query) VALUES (?,?,?,?)",
                                   (at.isoformat(timespec="seconds"), at.strftime("%Y-%m"), purpose, json.dumps(safe))).lastrowid

    def serp_usage(self, month: str, after: int = 0) -> int:
        """Paid calls we made in a month. `after`: only those recorded after this one (`serp_checkpoint`)."""
        return self.db.execute("SELECT COUNT(*) FROM serp_calls WHERE month = ? AND id > ?", (month, after)).fetchone()[0]

    def serp_checkpoint(self) -> int:
        """The last paid call that SerpApi's count surely includes if it is asked now: the one before any still running."""
        with _RUNNING_GUARD:
            if running := _RUNNING.get(self.path):
                return min(running) - 1
            return self.db.execute("SELECT COALESCE(MAX(id), 0) FROM serp_calls").fetchone()[0]

    def serp_daily_usage(self, month: str) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT substr(at, 1, 10) AS day, COUNT(*) AS calls FROM serp_calls WHERE month = ? GROUP BY day ORDER BY day",
            (month,))]

    # ---- job runs ----------------------------------------------------------------------------
    def start_job(self, job: str, trip: str | None, trigger: str) -> int:
        with self.db:
            return self.db.execute(
                "INSERT INTO job_runs (job, trip, trigger, started_at, status) VALUES (?,?,?,?, 'running')",
                (job, trip, trigger, datetime.now().isoformat(timespec="seconds"))).lastrowid

    def finish_job(self, job_id: int, status: str, detail: str, serp_calls: int = 0, run_id: int | None = None,
                   problem: str | None = None) -> None:
        """problem: what went wrong, without anything about the trip, so the owner can help a friend."""
        with self.db:
            self.db.execute("UPDATE job_runs SET finished_at = ?, status = ?, detail = ?, serp_calls = ?, run_id = ?, "
                            "problem = ? WHERE id = ?", (datetime.now().isoformat(timespec="seconds"), status, detail[:4000],
                                             serp_calls, run_id, problem, job_id))

    def job_runs(self, limit: int = 50, trip: str | None = None, alerted: bool = False) -> list[dict]:
        """Newest first. `alerted`: only runs that sent an alert."""
        q, args = "SELECT * FROM job_runs WHERE 1", []
        if trip:
            q, args = q + " AND trip = ?", [trip]
        if alerted:
            q += " AND detail LIKE '%alert sent: %'"
        return [dict(r) for r in self.db.execute(q + " ORDER BY id DESC LIMIT ?", (*args, limit))]

    def job_run(self, job_id: int) -> dict | None:
        r = self.db.execute("SELECT * FROM job_runs WHERE id = ?", (job_id,)).fetchone()
        return dict(r) if r else None

    def last_started(self) -> dict[str, datetime]:
        """When each trip's last automatic run started, whether it finished or not."""
        return {r[0]: datetime.fromisoformat(r[1]) for r in self.db.execute(
            "SELECT trip, MAX(started_at) FROM job_runs WHERE trigger = 'schedule' GROUP BY trip")}

    def last_scheduled(self) -> dict[str, datetime]:
        """When each trip's last finished automatic run started. One cut off by a restart doesn't count, so it is repeated,
        unless the one before it was cut off too: a run that crashes the server must not start again and again."""
        runs: dict[str, list[tuple[datetime, bool]]] = {}
        for r in self.db.execute("SELECT trip, started_at, detail FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY trip ORDER BY id DESC) "
                                 "AS n FROM job_runs WHERE trigger = 'schedule' AND status != 'running') WHERE n <= 2 ORDER BY id DESC"):
            runs.setdefault(r["trip"], []).append((datetime.fromisoformat(r["started_at"]), r["detail"] == INTERRUPTED))
        last = {}
        for trip, ((at, cut), *before) in runs.items():
            if cut and not (before and before[0][1] and at - before[0][0] < timedelta(days=1)):
                if before:
                    last[trip] = before[0][0]
            else:
                last[trip] = at
        return last

    def mark_interrupted_jobs(self) -> list[int]:
        """Jobs left 'running' by a previous process (crash, Mac shutdown) are closed out. Returns their ids."""
        with self.db:
            return [r[0] for r in self.db.execute(
                "UPDATE job_runs SET status = 'failed', detail = :why, problem = :why, finished_at = started_at "
                "WHERE status = 'running' RETURNING id", {"why": INTERRUPTED}).fetchall()]

    # ---- alerts ------------------------------------------------------------------------------
    def alert_state(self, key: str) -> float | None:
        """Price at the last alert for this key (0.0 for price-less alerts), or None if never sent."""
        r = self.db.execute("SELECT price FROM alerts WHERE key = ?", (key,)).fetchone()
        return None if r is None else (r[0] if r[0] is not None else 0.0)

    def record_alert(self, key: str, kind: str, trip: str, price: float | None, title: str, at: datetime) -> None:
        with self.db:
            self.db.execute("INSERT INTO alerts (key, kind, trip, price, title, sent_at) VALUES (?,?,?,?,?,?) "
                            "ON CONFLICT(key) DO UPDATE SET price = excluded.price, title = excluded.title, sent_at = excluded.sent_at",
                            (key, kind, trip, price, title, at.isoformat(timespec="seconds")))

    def save_tour_total(self, trip: str, at: datetime, total: dict) -> None:
        """What a trip with several stops cost in all when the airlines had confirmed every ticket."""
        with self.db:
            self.db.execute("INSERT INTO tour_totals (trip, at, needs, depart, ret, price, flights) VALUES (?,?,?,?,?,?,?)",
                            (trip, at.isoformat(timespec="seconds"), total["needs"], total["depart"], total["ret"], total["price"],
                             total["key"]))

    def tour_totals(self, trip: str) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM tour_totals WHERE trip = ? ORDER BY id", (trip,))]

    def watch_plan(self, trip: str, at: datetime, tickets: list[CashOffer]) -> None:
        """Watch these flights of a trip with several stops, instead of any it watched before. None: stop watching."""
        with self.db:
            self.db.execute("DELETE FROM watched_plans WHERE trip = ?", (trip,))
            if tickets:
                self.db.execute("INSERT INTO watched_plans VALUES (?,?,?)", (
                    trip, at.isoformat(timespec="seconds"), json.dumps([o.model_dump(mode="json") for o in tickets])))

    def watched_plan(self, trip: str) -> tuple[str, list[CashOffer]] | None:
        """Since when, and the tickets."""
        r = self.db.execute("SELECT at, tickets FROM watched_plans WHERE trip = ?", (trip,)).fetchone()
        return (r["at"], [CashOffer.model_validate(o) for o in json.loads(r["tickets"])]) if r else None

    def save_estimates(self, trip: str, at: str, asked: str, body: dict) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO estimates VALUES (?,?,?,?)", (trip, at, asked, json.dumps(body)))

    def estimates(self, trip: str, asked: str) -> dict | None:
        """The trip's latest price estimates, unless they were for other dates, airports or rules."""
        r = self.db.execute("SELECT at, body FROM estimates WHERE trip = ? AND asked = ?", (trip, asked)).fetchone()
        return {"at": r["at"], **json.loads(r["body"])} if r else None

    def recent_alerts(self, limit: int = 30) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM alerts ORDER BY sent_at DESC LIMIT ?", (limit,))]

    def last_checks(self, trip: str, *, oneway: bool = False) -> dict:
        """Latest seller check per option (offer key + ticketing) for a trip."""
        from flightlens.recheck import LastCheck
        out = {}
        table = "oneway_verifications" if oneway else "verifications"
        for r in self.db.execute("SELECT offer_key, detail, checked_at, search_price, status, verified_price "
                                 f"FROM {table} WHERE trip = ? ORDER BY id", (trip,)):
            ticketing = json.loads(r["detail"])["offer"]["ticketing"]
            out[(r["offer_key"], ticketing)] = LastCheck(checked_at=datetime.fromisoformat(r["checked_at"]), search_price=r["search_price"],
                                                         status=r["status"], verified_price=r["verified_price"])
        return out

    # ---- settings ----------------------------------------------------------------------------
    def get_setting(self, key: str, default=None):
        r = self.db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return json.loads(r[0]) if r else default

    def put_setting(self, key: str, value) -> None:
        with self.db:
            self.db.execute("INSERT INTO settings (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                            (key, json.dumps(value)))


class _SerpCache:
    def __init__(self, store: Store, ttl: timedelta):
        self.store, self.ttl = store, ttl

    def get(self, key: str) -> dict | None:
        r = self.store.db.execute("SELECT fetched_at, body FROM serp_cache WHERE key = ?", (key,)).fetchone()
        if not r or datetime.fromisoformat(r[0]) < datetime.now() - self.ttl:
            return None
        return json.loads(r[1])

    def put(self, key: str, data: dict) -> None:
        if not data or not any(data.get(k) for k in ("best_flights", "other_flights", "booking_options", "prices")):
            return  # never cache empty answers: they are usually transient
        with self.store.db:  # an answer can be half a megabyte, and an old one is never read again
            self.store.db.execute("DELETE FROM serp_cache WHERE fetched_at < ?",
                                  ((datetime.now() - self.ttl).isoformat(timespec="seconds"),))
            self.store.db.execute("INSERT INTO serp_cache (key, fetched_at, body) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE "
                                  "SET fetched_at = excluded.fetched_at, body = excluded.body",
                                  (key, datetime.now().isoformat(timespec="seconds"), json.dumps(data)))
