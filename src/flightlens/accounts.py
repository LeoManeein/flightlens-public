"""Who may use FlightLens, and which database file is theirs.

The owner is one email set on the server (FLIGHTLENS_OWNER_EMAIL) and keeps data/flightlens.db. Friends the owner invites
are listed in data/accounts.db; each has their own data/people/<id>.db. Signing in is Cloudflare Access's job
(web/auth.py): this list only decides what a verified email may open, so there are no passwords here.

Removing someone keeps their file, so inviting them again brings their trips back.
"""
from __future__ import annotations

import re
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from flightlens.services import Paths

EXACT_EMAIL = re.compile(r"[^@\s*,;<>]+@[^@\s*,;<>]+\.[^@\s*,;<>]+")


def normal(email: str) -> str:
    return email.strip().lower()


def _has_sign_ins(db: sqlite3.Connection) -> bool:
    return any(c["name"] == "signed_in_at" for c in db.execute("PRAGMA table_info(people)"))


@contextmanager
def _db(paths: Paths) -> Iterator[sqlite3.Connection]:
    paths.accounts.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(paths.accounts, timeout=30)
    try:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE IF NOT EXISTS people (id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, "
                   "active INTEGER NOT NULL, invited_at TEXT NOT NULL, signed_in_at TEXT)")
        if not _has_sign_ins(db):  # a list made before sign-ins were recorded
            with suppress(sqlite3.OperationalError):  # another request may have just added it
                db.execute("ALTER TABLE people ADD COLUMN signed_in_at TEXT")
            if not _has_sign_ins(db):
                raise sqlite3.OperationalError("couldn't add signed_in_at to the list of people")
        with db:
            yield db
    finally:
        db.close()


def invite(paths: Paths, email: str) -> None:
    """Let this email in. Someone removed earlier gets their own file back."""
    email = normal(email)
    if not EXACT_EMAIL.fullmatch(email):
        raise ValueError("Enter one full email address, like name@example.com.")
    with _db(paths) as db:
        db.execute("INSERT INTO people (id, email, active, invited_at) VALUES (?, ?, 1, ?) "
                   "ON CONFLICT(email) DO UPDATE SET active = 1",
                   (secrets.token_hex(8), email, datetime.now().isoformat(timespec="seconds")))


def remove(paths: Paths, person: str) -> bool:
    with _db(paths) as db:
        return db.execute("UPDATE people SET active = 0, signed_in_at = NULL WHERE id = ? AND active = 1", (person,)).rowcount == 1


def people(paths: Paths) -> list[dict]:
    """Invited friends who can sign in now. `signed_in_at`: their first visit since they were invited."""
    with _db(paths) as db:
        return [dict(r) for r in db.execute("SELECT id, email, invited_at, signed_in_at FROM people "
                                             "WHERE active = 1 ORDER BY email")]


def find(paths: Paths, email: str) -> Paths | None:
    """The friend's own paths, or None if this email isn't invited."""
    with _db(paths) as db:
        row = db.execute("SELECT id FROM people WHERE email = ? AND active = 1", (normal(email),)).fetchone()
    return replace(paths, person=row["id"]) if row else None


def sign_in(paths: Paths, email: str) -> Paths | None:
    """`find`, for someone who is here now: also records their first visit."""
    person = find(paths, email)
    if person and any(p["id"] == person.person and not p["signed_in_at"] for p in people(paths)):
        with _db(paths) as db:
            db.execute("UPDATE people SET signed_in_at = ? WHERE id = ? AND signed_in_at IS NULL",
                       (datetime.now().isoformat(timespec="seconds"), person.person))
    return person


def is_active(paths: Paths) -> bool:
    """Whether the person these paths belong to may still use FlightLens. The owner always may."""
    return not paths.person or any(p["id"] == paths.person for p in people(paths))


def everyone(paths: Paths) -> list[Paths]:
    """The owner's paths, then each active friend's."""
    owner = replace(paths, person="")
    return [owner, *(replace(owner, person=p["id"]) for p in people(paths))]
