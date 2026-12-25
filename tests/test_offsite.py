"""Nightly encrypted backups. The storage service is played by a dictionary; every address and key here is invented."""
import hashlib
import sqlite3
from datetime import UTC, datetime, timedelta
from xml.sax.saxutils import escape

import httpx
import pytest
from pyrage import x25519

from flightlens import accounts, offsite, services
from flightlens.services import Paths

NOW = datetime(2026, 12, 25, 2, 30)
KEY = x25519.Identity.generate()


class Bucket:
    def __init__(self):
        self.files: dict[str, tuple[bytes, datetime]] = {}
        self.clock, self.status, self.requests = NOW, 200, 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        assert request.headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=key-id/")
        assert "secret-key" not in str(request.headers) + str(request.url)
        if self.status != 200:
            return httpx.Response(self.status, text="<Error><Code>AccessDenied</Code></Error>")
        name = request.url.path.removeprefix("/friends-backups").removeprefix("/")
        if request.method == "PUT":
            body = request.read()
            assert request.headers["content-length"] == str(len(body))
            assert request.headers["x-amz-content-sha256"] == hashlib.sha256(body).hexdigest()
            assert name not in self.files  # stored copies are locked, so a name is never used twice
            self.files[name] = (body, self.clock)
            return httpx.Response(200)
        if not name:
            rows = "".join(f"<Contents><Key>{escape(k)}</Key><Size>{len(b)}</Size>"
                           f"<LastModified>{t.isoformat()}.000Z</LastModified></Contents>" for k, (b, t) in self.files.items())
            return httpx.Response(200, text=f'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">{rows}</ListBucketResult>')
        return httpx.Response(200, content=self.files[name][0]) if name in self.files else httpx.Response(404)


class Discord:
    def __init__(self):
        self.sent = []

    def send(self, alert):
        self.sent.append(alert)
        return True


@pytest.fixture
def bucket(monkeypatch):
    b = Bucket()
    for name, value in {"BACKUP_S3_URL": "https://storage.example/friends-backups", "BACKUP_ACCESS_KEY_ID": "key-id",
                        "BACKUP_SECRET_ACCESS_KEY": "secret-key", "BACKUP_AGE_RECIPIENT": str(KEY.to_public())}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(offsite, "new_http", lambda: httpx.Client(transport=httpx.MockTransport(b)))
    monkeypatch.setattr(offsite, "RETRY_WAIT_S", 0)
    return b


@pytest.fixture
def discord(monkeypatch):
    d = Discord()
    monkeypatch.setattr(services, "notifier_for", lambda paths: d)
    return d


@pytest.fixture
def paths(tmp_path):
    """The owner and one friend, each with something saved."""
    owner = Paths(tmp_path / "live")
    services.open_store(owner).put_setting("who", "owner")
    accounts.invite(owner, "friend@example.com")
    services.open_store(accounts.find(owner, "friend@example.com")).put_setting("who", "friend")
    return owner


@pytest.fixture
def key_file(tmp_path):
    f = tmp_path / "backups.txt"
    f.write_text(f"# created: today\n{KEY}\n")
    return f


def daily(bucket):
    return sorted(n for n in bucket.files if n.startswith("daily/"))


def weekly(bucket):
    return sorted(n for n in bucket.files if n.startswith("weekly/"))


def test_requests_are_signed_the_way_s3_documents():
    """The "GET Bucket (List Objects)" example in AWS's Signature Version 4 documentation."""
    url = httpx.URL("https://examplebucket.s3.amazonaws.com/?max-keys=2&prefix=J")
    headers = offsite.sign("GET", url, hashlib.sha256(b"").hexdigest(), "AKIAIOSFODNN7EXAMPLE",
                           "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", datetime(2013, 5, 24, tzinfo=UTC), "us-east-1")
    assert headers["authorization"].split("Signature=")[1].startswith("34b48302e7b5fa45bde8084f4b7868a8")


def test_a_backup_restores_everyones_data(paths, bucket, discord, key_file, tmp_path):
    offsite.back_up(paths, NOW)
    assert len(daily(bucket)) == 1 and not discord.sent
    out = tmp_path / "restored"
    name, found = offsite.restore(key_file, out)
    assert name == daily(bucket)[0]
    friend = accounts.find(paths, "friend@example.com").person
    assert set(found) == {"flightlens.db", "accounts.db", f"people/{friend}.db"}
    assert found["flightlens.db"]["settings"] == 1
    for file, who in (("flightlens.db", '"owner"'), (f"people/{friend}.db", '"friend"')):
        assert sqlite3.connect(out / file).execute("SELECT value FROM settings WHERE key = 'who'").fetchone()[0] == who
    assert sqlite3.connect(out / "accounts.db").execute("SELECT email FROM people").fetchone()[0] == "friend@example.com"


def test_what_is_stored_is_encrypted_and_nothing_is_left_behind(paths, bucket, discord):
    before = {p.relative_to(paths.root) for p in paths.root.rglob("*") if not p.name.endswith(("-wal", "-shm"))}
    offsite.back_up(paths, NOW)
    body = bucket.files[daily(bucket)[0]][0]
    assert body.startswith(b"age-encryption.org/v1") and b"friend@example.com" not in body and b"SQLite" not in body
    assert {p.relative_to(paths.root) for p in paths.root.rglob("*") if not p.name.endswith(("-wal", "-shm"))} == before


def test_a_backup_that_was_cut_off_is_cleared_by_the_next(paths, bucket, discord):
    left = paths.root / "data" / ".backup-old"
    left.mkdir()
    (left / "flightlens.db").write_text("half a copy")
    offsite.back_up(paths, NOW)
    assert not left.exists()


def test_another_key_cannot_open_a_backup(paths, bucket, discord, tmp_path):
    offsite.back_up(paths, NOW)
    other = tmp_path / "other.txt"
    other.write_text(str(x25519.Identity.generate()))
    with pytest.raises(offsite.BackupError, match="key"):
        offsite.restore(other, tmp_path / "restored")
    assert not (tmp_path / "restored").exists()


def test_a_removed_friends_kept_data_is_backed_up_too(paths, bucket, discord, key_file, tmp_path):
    friend = accounts.find(paths, "friend@example.com").person
    accounts.remove(paths, friend)
    offsite.back_up(paths, NOW)
    assert f"people/{friend}.db" in offsite.restore(key_file, tmp_path / "restored")[1]


def test_changes_not_yet_written_to_the_main_file_are_included(paths, bucket, discord, key_file, tmp_path):
    store = services.open_store(paths)
    store.db.execute("PRAGMA wal_autocheckpoint=0")
    store.put_setting("late", 1)
    offsite.back_up(paths, NOW)
    assert offsite.restore(key_file, tmp_path / "restored")[1]["flightlens.db"]["settings"] == 2


def test_one_weekly_copy_a_week(paths, bucket, discord):
    for day in range(15):
        bucket.clock = NOW + timedelta(days=day)
        offsite.back_up(paths, bucket.clock)
    assert len(daily(bucket)) == 15 and len(weekly(bucket)) == 3


def test_restore_never_writes_over_existing_files(paths, bucket, discord, key_file):
    offsite.back_up(paths, NOW)
    with pytest.raises(offsite.BackupError, match="empty"):
        offsite.restore(key_file, paths.root / "data")


def test_a_failed_backup_is_reported_once_a_day_without_secrets(paths, bucket, discord):
    offsite.back_up(paths, NOW)
    bucket.status = 403
    for hours in (24, 25, 48):
        offsite.back_up(paths, NOW + timedelta(hours=hours))
    assert len(discord.sent) == 2
    text = str(discord.sent[0])
    assert "403" in text and "AccessDenied" in text
    assert "secret-key" not in text and "key-id" not in text and "storage.example" not in text
    status = offsite.status(paths)
    assert status["last_ok"] == NOW.isoformat() and "403" in status["problem"]
    bucket.status = 200
    offsite.back_up(paths, NOW + timedelta(hours=72))
    assert offsite.status(paths)["problem"] is None


def test_a_short_outage_is_tried_again(paths, bucket, discord, monkeypatch):
    answers = [503, 503]
    real = Bucket.__call__

    def flaky(self, request):
        return httpx.Response(answers.pop()) if answers else real(self, request)
    monkeypatch.setattr(Bucket, "__call__", flaky)
    offsite.back_up(paths, NOW)
    assert daily(bucket) and not discord.sent


def test_one_unreadable_file_does_not_stop_the_others(paths, bucket, discord, key_file, tmp_path):
    friend = accounts.find(paths, "friend@example.com").person
    for f in (paths.root / "data" / "people").glob(f"{friend}.db*"):
        f.unlink()
    (paths.root / "data" / "people" / f"{friend}.db").write_bytes(b"not a database" * 500)
    offsite.back_up(paths, NOW)
    [name] = bucket.files  # a copy with something missing never becomes the week's copy
    assert name.startswith("daily/") and "partial" in name
    assert set(offsite.restore(key_file, tmp_path / "restored", name)[1]) == {"flightlens.db", "accounts.db"}
    assert len(discord.sent) == 1 and offsite.status(paths)["problem"]


def test_restore_picks_the_newest_complete_copy(paths, bucket, discord, key_file, tmp_path, monkeypatch):
    offsite.back_up(paths, NOW)
    complete, friend = daily(bucket)[0], accounts.find(paths, "friend@example.com").person
    real = offsite._snapshot

    def unreadable(source, copy):
        if source.stem == friend:
            raise sqlite3.DatabaseError("damaged")
        return real(source, copy)
    monkeypatch.setattr(offsite, "_snapshot", unreadable)
    offsite.back_up(paths, NOW + timedelta(days=1))
    assert len(daily(bucket)) == 2 and offsite.restore(key_file, tmp_path / "restored")[0] == complete
    bucket.files = {n: f for n, f in bucket.files.items() if "partial" in n}
    with pytest.raises(offsite.BackupError, match="complete"):
        offsite.restore(key_file, tmp_path / "second")


def test_an_upload_whose_answer_was_lost_counts_as_stored(paths, bucket, discord, monkeypatch):
    """The first try is stored, so the lock refuses the second."""
    real, lost = Bucket.__call__, []

    def flaky(self, request):
        name = request.url.path.removeprefix("/friends-backups/")
        if request.method == "PUT" and name in self.files:
            return httpx.Response(409, text="<Error><Code>ObjectLockedByBucketPolicy</Code></Error>")
        answer = real(self, request)
        if request.method == "PUT" and not lost:
            lost.append(name)
            raise httpx.ReadTimeout("lost")
        return answer
    monkeypatch.setattr(Bucket, "__call__", flaky)
    assert offsite.back_up(paths, NOW) and lost and not discord.sent


def test_backups_that_stop_running_show_as_overdue(paths, bucket, discord, monkeypatch):
    offsite.back_up(paths, datetime.now() - timedelta(hours=25))
    assert offsite.status(paths)["overdue"] is False
    offsite.back_up(paths, datetime.now() - timedelta(hours=27))
    assert offsite.status(paths)["overdue"] is True
    for name in offsite.SETTINGS:
        monkeypatch.delenv(name)
    assert offsite.status(paths)["overdue"] is False


def test_a_refused_upload_is_a_failure_when_something_else_is_stored(paths, bucket, discord, monkeypatch):
    real = Bucket.__call__

    def taken(self, request):
        if request.method != "PUT":
            return real(self, request)
        name = request.url.path.removeprefix("/friends-backups/")
        first = name not in self.files
        self.files[name] = (b"an older copy", self.clock)
        return httpx.Response(503 if first else 409)
    monkeypatch.setattr(Bucket, "__call__", taken)
    assert not offsite.back_up(paths, NOW)
    assert len(discord.sent) == 1 and offsite.status(paths)["last_ok"] is None


def test_a_night_is_missed_once_its_time_has_passed(paths, bucket, discord):
    offsite.back_up(paths, NOW)
    assert not offsite.is_due(paths, NOW + timedelta(hours=23, minutes=59))
    assert offsite.is_due(paths, NOW + timedelta(hours=24, minutes=10))


def test_a_warning_when_storage_nears_the_free_limit(paths, bucket, discord, monkeypatch):
    monkeypatch.setattr(offsite, "WARN_BYTES", 10)
    for day in range(2):
        bucket.clock = NOW + timedelta(days=day)
        offsite.back_up(paths, bucket.clock)
    assert len(discord.sent) == 1 and "free" in str(discord.sent[0])
    assert offsite.status(paths)["problem"] is None


def test_off_when_not_set_up_and_a_failure_when_half_set_up(paths, bucket, discord, monkeypatch):
    monkeypatch.delenv("BACKUP_SECRET_ACCESS_KEY")
    offsite.back_up(paths, NOW)
    assert "BACKUP_SECRET_ACCESS_KEY" in str(discord.sent[0]) and not bucket.requests
    for name in offsite.SETTINGS:
        monkeypatch.delenv(name, raising=False)
    discord.sent.clear()
    offsite.back_up(paths, NOW + timedelta(days=1))
    assert not discord.sent and offsite.status(paths)["on"] is False


def test_scheduled_nightly_and_caught_up_after_a_missed_night(paths, bucket, discord, monkeypatch):
    from flightlens.scheduler import Scheduler

    def jobs():
        s = Scheduler(paths)
        monkeypatch.setattr(s.sched, "start", lambda: None)
        s.start()
        assert s.upcoming(paths) == []  # not one of the owner's searches
        return {j.id: j for j in s.sched.get_jobs()}

    first = jobs()
    assert str(first["/backup"].trigger) == "cron[hour='2', minute='30']" and "/backup@catch-up" in first
    offsite.back_up(paths, datetime.now())
    assert "/backup@catch-up" not in jobs()
    offsite.back_up(paths, datetime.now() - timedelta(hours=49))
    assert "/backup@catch-up" in jobs()
    for name in offsite.SETTINGS:
        monkeypatch.delenv(name)
    assert not [i for i in jobs() if i.startswith("/backup")]
