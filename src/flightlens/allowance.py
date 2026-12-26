"""How much of the owner's OpenAI budget each friend may use on the trip assistant in a month.

Kept in data/accounts.db, not in the friend's own file, so nothing they can import or change reaches it. Only amounts are
stored, never messages. The most a message could cost is set aside before it is sent and corrected to the real cost after,
so messages sent together can't pass the limit, and one cut off by a crash still counts.

Money is kept in whole nanodollars, because one message costs a small fraction of a cent.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import TYPE_CHECKING

from flightlens import accounts

if TYPE_CHECKING:
    from flightlens.services import Paths

DEFAULT_LIMIT = 1.0  # dollars a month
MAX_LIMIT = 10.0     # the owner's whole OpenAI budget
NANO = 1_000_000_000


def month() -> str:
    return f"{datetime.now():%Y-%m}"


@contextmanager
def _db(paths: Paths) -> Iterator[sqlite3.Connection]:
    with accounts._db(paths) as db:
        db.execute("CREATE TABLE IF NOT EXISTS assistant_limits (person TEXT PRIMARY KEY, nanos INTEGER NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS assistant_spend (person TEXT NOT NULL, month TEXT NOT NULL, "
                   "nanos INTEGER NOT NULL, PRIMARY KEY (person, month))")
        yield db


def _limit(db: sqlite3.Connection, person: str) -> int:
    row = db.execute("SELECT nanos FROM assistant_limits WHERE person = ?", (person,)).fetchone()
    return row["nanos"] if row else round(DEFAULT_LIMIT * NANO)


def set_limit(paths: Paths, dollars: float) -> None:
    with _db(paths) as db:
        db.execute("INSERT INTO assistant_limits VALUES (?, ?) ON CONFLICT(person) DO UPDATE SET nanos = excluded.nanos",
                   (paths.person, round(dollars * NANO)))


def status(paths: Paths) -> dict:
    """This month's use and the limit, in dollars."""
    with _db(paths) as db:
        row = db.execute("SELECT nanos FROM assistant_spend WHERE person = ? AND month = ?", (paths.person, month())).fetchone()
        return {"used": (row["nanos"] if row else 0) / NANO, "limit": _limit(db, paths.person) / NANO}


def reserve(paths: Paths, dollars: float) -> tuple[str, int] | None:
    """Set this much aside, or None if it doesn't fit in what is left this month. Pass the result to `settle`."""
    now, nanos = month(), round(dollars * NANO)
    with _db(paths) as db:
        db.execute("INSERT OR IGNORE INTO assistant_spend VALUES (?, ?, 0)", (paths.person, now))
        fits = db.execute("UPDATE assistant_spend SET nanos = nanos + ? WHERE person = ? AND month = ? AND nanos + ? <= ?",
                          (nanos, paths.person, now, nanos, _limit(db, paths.person))).rowcount == 1
    return (now, nanos) if fits else None


def settle(paths: Paths, held: tuple[str, int], dollars: float) -> None:
    """Replace what was set aside with what was really spent, in the month it was set aside."""
    when, nanos = held
    with _db(paths) as db:
        db.execute("UPDATE assistant_spend SET nanos = nanos + ? WHERE person = ? AND month = ?",
                   (round(dollars * NANO) - nanos, paths.person, when))
