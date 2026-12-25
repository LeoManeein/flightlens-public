"""Nightly encrypted copies of everyone's database files in S3-compatible storage (Cloudflare R2), and restoring them.

Each copy is one file: every database, compressed, then encrypted with age to a public key. The server never holds the
private key, so neither it nor the storage can open a copy. Names are never reused and nothing here deletes: the bucket's
own rules lock new copies and remove old ones (README, "Backups").
"""
from __future__ import annotations

import filecmp
import hashlib
import hmac
import json
import logging
import os
import shutil
import sqlite3
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from datetime import time as dt_time
from pathlib import Path
from urllib.parse import quote
from xml.etree import ElementTree

import httpx
import pyrage

from flightlens import services
from flightlens.alerts import Alert

log = logging.getLogger(__name__)
SETTINGS = ("BACKUP_S3_URL", "BACKUP_ACCESS_KEY_ID", "BACKUP_SECRET_ACCESS_KEY", "BACKUP_AGE_RECIPIENT")
AT = (2, 30)  # before the overnight searches, which start at 3:00
WEEKLY_EVERY = timedelta(days=6, hours=12)
OVERDUE = timedelta(hours=26)
WARN_BYTES = 5 * 10**9  # half of R2's free 10 GB
TRIES, RETRY_WAIT_S = 3, 20
MANIFEST = "manifest.json"
PARTIAL = "-partial"  # in the name of a copy that has a file missing
_ONE_AT_A_TIME = threading.Lock()


class BackupError(Exception):
    """Its message is shown to the owner, so it never holds a key or an address."""


def is_on() -> bool:
    """Whether backups are set up here, even if only in part: a missing setting must be reported, not skipped."""
    return any(os.environ.get(name) for name in SETTINGS)


def new_http() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(30, read=120, write=120))


# ---- storage ---------------------------------------------------------------------------------------

def sign(method: str, url: httpx.URL, body_sha256: str, key_id: str, secret: str, now: datetime, region: str = "auto") -> dict[str, str]:
    """Headers for one request, signed with AWS Signature Version 4, which R2 accepts."""
    stamp, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    headers = {"host": url.netloc.decode(), "x-amz-content-sha256": body_sha256, "x-amz-date": stamp}
    names = ";".join(sorted(headers))
    query = "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(url.params.multi_items()))
    lines = [f"{k}:{headers[k]}" for k in sorted(headers)]
    canonical = "\n".join([method, quote(url.path, safe="/-_.~"), query, *lines, "", names, body_sha256])
    scope = f"{day}/{region}/s3/aws4_request"
    text = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = f"AWS4{secret}".encode()
    for part in (day, region, "s3", "aws4_request"):
        key = hmac.digest(key, part.encode(), "sha256")
    signature = hmac.new(key, text.encode(), "sha256").hexdigest()
    return headers | {"authorization": f"AWS4-HMAC-SHA256 Credential={key_id}/{scope}, SignedHeaders={names}, Signature={signature}"}


def _tag(element: ElementTree.Element, name: str) -> str:
    return element.findtext(f"{{*}}{name}") or ""


class Storage:
    def __init__(self):
        missing = [name for name in SETTINGS if not os.environ.get(name)]
        if missing:
            raise BackupError(f"Backups aren't fully set up: {', '.join(missing)} is missing.")
        self.url = httpx.URL(os.environ["BACKUP_S3_URL"].rstrip("/"))

    def _send(self, method: str, name: str = "", *, params: dict | None = None, file: Path | None = None, to: Path | None = None) -> bytes:
        """One request, tried again after a network problem or a server-side error."""
        url = self.url.copy_with(path=f"{self.url.path}/{name}" if name else self.url.path, params=params)
        sha = hashlib.sha256(b"").hexdigest()
        if file:
            with file.open("rb") as f:
                sha = hashlib.file_digest(f, "sha256").hexdigest()
        problem = ""
        for attempt in range(TRIES):
            if attempt:
                time.sleep(RETRY_WAIT_S)
            headers = sign(method, url, sha, os.environ["BACKUP_ACCESS_KEY_ID"], os.environ["BACKUP_SECRET_ACCESS_KEY"], datetime.now(UTC))
            try:
                with new_http() as http, (file or Path(os.devnull)).open("rb") as body:
                    if file:
                        headers["content-length"] = str(file.stat().st_size)
                    with http.stream(method, url, headers=headers, content=body if file else None) as r:
                        if r.is_success:
                            if to is None:
                                return r.read()
                            with to.open("wb") as out:
                                for chunk in r.iter_bytes():
                                    out.write(chunk)
                            return b""
                        problem = f"the storage answered HTTP {r.status_code}{_error_code(r.read())}"
                        if r.status_code < 500:
                            break
            except httpx.HTTPError as e:
                problem = f"the storage couldn't be reached ({type(e).__name__})"
        raise BackupError(f"Backup storage problem: {problem}.")

    def put(self, name: str, file: Path) -> None:
        try:
            self._send("PUT", name, file=file)
        except BackupError:
            # A try may have been stored and its answer lost; the bucket's lock then refuses the next one.
            if not self._holds(name, file):
                raise

    def _holds(self, name: str, file: Path) -> bool:
        stored = file.with_name("stored")
        try:
            self.get(name, stored)
        except BackupError:
            return False
        return filecmp.cmp(stored, file, shallow=False)

    def get(self, name: str, to: Path) -> None:
        self._send("GET", name, to=to)

    def copies(self) -> list[dict]:
        """Every stored copy, oldest first."""
        found, params = [], {"list-type": "2"}
        while True:
            page = ElementTree.fromstring(self._send("GET", params=params))
            found += [{"name": _tag(c, "Key"), "size": int(_tag(c, "Size")), "at": datetime.fromisoformat(_tag(c, "LastModified"))}
                      for c in page.findall("{*}Contents")]
            if _tag(page, "IsTruncated") != "true":
                return sorted(found, key=lambda c: c["at"])
            params = params | {"continuation-token": _tag(page, "NextContinuationToken")}


def _error_code(body: bytes) -> str:
    try:
        code = _tag(ElementTree.fromstring(body), "Code")
    except ElementTree.ParseError:
        return ""
    return f" ({code})" if code.isalnum() else ""


# ---- making a copy ---------------------------------------------------------------------------------

def _count(db: sqlite3.Connection) -> dict[str, int]:
    """Rows in each table, after checking that the file is sound."""
    if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise sqlite3.DatabaseError("damaged")
    tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t: db.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}


def _snapshot(source: Path, copy: Path) -> dict[str, int]:
    """Copy a database that may be in use. SQLite's own backup includes what isn't in the main file yet."""
    copy.parent.mkdir(parents=True, exist_ok=True)
    live_uri = f"{source.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(live_uri, uri=True, timeout=30)) as live, closing(sqlite3.connect(copy)) as db:
        live.backup(db)
        db.execute("PRAGMA journal_mode=DELETE")  # one file, with nothing beside it
        return _count(db)


def _pack(paths: services.Paths, tmp: Path, now: datetime) -> tuple[Path, list[str]]:
    """The encrypted archive, and the files that couldn't be read. Removed friends' files are kept, so they're included."""
    data, manifest, unreadable = paths.root / "data", {}, []
    for source in [paths.db, paths.accounts, *sorted((data / "people").glob("*.db"))]:
        name = source.relative_to(data).as_posix()
        if source == paths.accounts and not source.exists():
            continue  # nobody has been invited yet
        try:
            manifest[name] = _snapshot(source, tmp / "files" / name)
        except sqlite3.Error:
            unreadable.append(name)
    if not manifest:
        raise BackupError("None of the data could be read, so there was nothing to back up.")
    (tmp / MANIFEST).write_text(json.dumps({"made_at": now.isoformat(timespec="seconds"), "files": manifest}))
    with tarfile.open(tmp / "copy.tar.gz", "w:gz") as tar:
        tar.add(tmp / MANIFEST, MANIFEST)
        for name in manifest:
            tar.add(tmp / "files" / name, name)
    try:
        to = pyrage.x25519.Recipient.from_str(os.environ["BACKUP_AGE_RECIPIENT"].strip())
    except pyrage.RecipientError:
        raise BackupError("BACKUP_AGE_RECIPIENT isn't an age public key.") from None
    pyrage.encrypt_file(str(tmp / "copy.tar.gz"), str(tmp / "copy.age"), [to])
    return tmp / "copy.age", unreadable


def _run(paths: services.Paths, now: datetime) -> tuple[int, list[str]]:
    """Store tonight's copy, and a weekly one when the last is a week old. Returns the bytes stored and any unreadable files."""
    storage = Storage()
    for left in (paths.root / "data").glob(".backup-*"):  # a backup that was cut off, for example by a deploy
        shutil.rmtree(left, ignore_errors=True)
    with tempfile.TemporaryDirectory(prefix=".backup-", dir=paths.root / "data") as tmp:  # /tmp on the server is memory
        file, unreadable = _pack(paths, Path(tmp), now)
        name = f"{now:%Y-%m-%d-%H%M%S}{PARTIAL if unreadable else ''}.tar.gz.age"
        storage.put(f"daily/{name}", file)
        copies = storage.copies()
        last = max((c["at"] for c in copies if c["name"].startswith("weekly/")), default=None)
        newest = max(c["at"] for c in copies)
        total = sum(c["size"] for c in copies)
        if not unreadable and (last is None or newest - last > WEEKLY_EVERY):
            storage.put(f"weekly/{name}", file)
            total += file.stat().st_size
    return total, unreadable


def back_up(paths: services.Paths, now: datetime | None = None) -> bool:
    """Back everything up. A problem goes to the owner's Discord once a day and to the Admin page. Returns whether all went well."""
    if not is_on():
        return False
    now = now or datetime.now()
    with _ONE_AT_A_TIME:
        problem, total = None, None
        try:
            total, unreadable = _run(paths, now)
            if unreadable:
                problem = f"The rest was backed up, but these files couldn't be read: {', '.join(unreadable)}."
        except BackupError as e:
            problem = str(e)
        except Exception as e:  # noqa: BLE001 — whatever goes wrong, the owner must hear about it
            problem = f"The backup crashed ({type(e).__name__})."
        if problem:
            log.error("backup: %s", problem)
            alert = Alert(kind="failure", title="⚠️ The nightly backup failed", lines=[problem])
            _tell(paths, f"backup:{now.date().isoformat()}", alert, now)
        elif total > WARN_BYTES:
            _tell(paths, f"backup-size:{now:%Y-%m}", Alert(kind="failure", title="Backups are using more storage", lines=[
                f"Stored backups add up to {total / 1e9:.1f} GB. The first 10 GB a month are free. Backups still run."]), now)
        try:
            store = services.open_store(paths)
            was = store.get_setting("backup", {})
            store.put_setting("backup", {"last_ok": was.get("last_ok") if problem else now.isoformat(), "problem": problem,
                                         "stored_bytes": was.get("stored_bytes") if total is None else total})
        except Exception as e:  # noqa: BLE001
            log.error("backup: could not save its result: %s", type(e).__name__)
    return problem is None


def _tell(paths: services.Paths, key: str, alert: Alert, now: datetime) -> None:
    """Send once per key. If the database can't say whether it was sent, send it: twice is better than never."""
    store = None
    try:
        store = services.open_store(paths)
        if store.alert_state(key) is not None:
            return
    except Exception as e:  # noqa: BLE001
        log.error("backup: could not check earlier messages: %s", type(e).__name__)
    if services.notifier_for(paths).send(alert) and store:
        store.record_alert(key, "backup", None, None, alert.title, now)


def status(paths: services.Paths) -> dict:
    saved = services.open_store(paths).get_setting("backup", {})
    last = saved.get("last_ok")
    overdue = is_on() and last is not None and datetime.now() - datetime.fromisoformat(last) > OVERDUE
    return {"on": is_on(), "last_ok": last, "overdue": overdue, "problem": saved.get("problem"), "stored_bytes": saved.get("stored_bytes")}


def is_due(paths: services.Paths, now: datetime) -> bool:
    """Whether the latest night was missed, for example because the server was off."""
    slot = datetime.combine(now.date(), dt_time(*AT))
    if slot > now:
        slot -= timedelta(days=1)
    last = status(paths)["last_ok"]
    return last is None or datetime.fromisoformat(last) < slot


# ---- restoring -------------------------------------------------------------------------------------

def restore(key_file: Path, to: Path, name: str | None = None, say: Callable[[str], None] = lambda _: None) -> tuple[str, dict]:
    """Download a copy (the newest complete one unless named), open it into an empty folder and check every row count against the ones
    taken when it was made. It never writes to the live data: putting the files back is a separate step (README)."""
    if to.exists() and any(to.iterdir()):
        raise BackupError("Choose an empty folder to restore into.")
    storage = Storage()
    if name is None:
        copies = [c for c in storage.copies() if PARTIAL not in c["name"]]
        if not copies:
            raise BackupError("There is no complete backup. List the copies with --show and choose one with --name.")
        name = max(copies, key=lambda c: c["name"].split("/")[-1])["name"]  # names start with the date
    say(f"Downloading {name}")
    with tempfile.TemporaryDirectory(prefix="flightlens-restore-") as tmp:
        locked, archive, files = Path(tmp) / "copy.age", Path(tmp) / "copy.tar.gz", Path(tmp) / "files"
        storage.get(name, locked)
        try:
            lines = [x.strip() for x in key_file.read_text().splitlines()]
            keys = [pyrage.x25519.Identity.from_str(x) for x in lines if x and not x.startswith("#")]
            pyrage.decrypt_file(str(locked), str(archive), keys)
        except (pyrage.DecryptError, pyrage.IdentityError):
            raise BackupError("This key can't open the backup.") from None
        with tarfile.open(archive) as tar:
            tar.extractall(files, filter="data")
        expected = json.loads((files / MANIFEST).read_text())["files"]
        found = {}
        for file in expected:
            with closing(sqlite3.connect(files / file)) as db:
                found[file] = _count(db)
        if found != expected:
            raise BackupError("The restored data doesn't match what was backed up.")
        to.mkdir(mode=0o700, parents=True, exist_ok=True)
        for file in expected:
            (to / file).parent.mkdir(parents=True, exist_ok=True)
            (to / file).write_bytes((files / file).read_bytes())
    return name, found
