"""Single-host SQLite receipts. A claim is permission to start, not proof of execution."""

import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import tempfile
from contextlib import closing, contextmanager
from datetime import datetime, timezone


_APP_ID = 0x484F4646
_VERSION = 2
_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SCHEMA = (
    f"PRAGMA application_id={_APP_ID}",
    f"PRAGMA user_version={_VERSION}",
    """CREATE TABLE jobs (
    key TEXT PRIMARY KEY NOT NULL, manifest TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('QUEUED','CLAIMED','SUCCEEDED','FAILED','TIMED_OUT')),
    created_at TEXT NOT NULL, claimed_at TEXT, finished_at TEXT, claim_digest BLOB,
    exit_code INTEGER, evidence TEXT
)""",
    """CREATE TABLE observations (
    id INTEGER PRIMARY KEY, key TEXT NOT NULL REFERENCES jobs(key),
    observed_at TEXT NOT NULL, recorded_state TEXT NOT NULL
)""",
    "CREATE INDEX observations_by_job ON observations(key, id DESC)",
    """CREATE TABLE worker_observations (
    key TEXT NOT NULL REFERENCES jobs(key), elapsed_seconds REAL NOT NULL CHECK(elapsed_seconds >= 0),
    observed_at TEXT NOT NULL, recorded_at TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state='RUNNING_AT_OBSERVATION'),
    PRIMARY KEY (key, elapsed_seconds)
)""",
)


class LedgerError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _begin_write(db):
    """Set the sync level before BEGIN; check the journal mode under the writer lock."""
    db.execute("PRAGMA synchronous=EXTRA")
    db.execute("BEGIN IMMEDIATE")
    journal = db.execute("PRAGMA journal_mode").fetchone()
    synchronous = db.execute("PRAGMA synchronous").fetchone()
    if journal is None or journal[0] != "delete" or synchronous is None or synchronous[0] != 3:
        raise LedgerError("STORE_ERROR", "ledger writes require SQLite journal_mode=delete and synchronous=EXTRA")


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _utc_timestamp(value):
    if isinstance(value, str) and len(value) <= 64:
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is not None:
                return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")
        except (ValueError, OverflowError):
            pass
    raise LedgerError("INVALID", "expected a timestamp with a UTC offset")


def _elapsed(value):
    if type(value) in (float, int):
        try:
            seconds = float(value)
            if math.isfinite(seconds) and seconds >= 0:
                return seconds
        except OverflowError:
            pass
    raise LedgerError("INVALID", "elapsed_seconds must be a finite nonnegative number")


def _claim_digest(token):
    if not isinstance(token, str) or not token.isascii() or len(token) > 256:
        raise LedgerError("INVALID", "invalid claim receipt")
    return hashlib.sha256(token.encode("ascii")).digest()


def _check_claim(row, digest):
    if row["claim_digest"] is None or not hmac.compare_digest(digest, row["claim_digest"]):
        raise LedgerError("CONFLICT", "job does not match this claim receipt")


def _key(value):
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise LedgerError("INVALID", "key must match [A-Za-z0-9][A-Za-z0-9._-]{0,127}")
    return value


def _document(value):
    if not isinstance(value, dict):
        raise LedgerError("INVALID", "expected a JSON object")
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                             allow_nan=False)
        if len(encoded.encode("utf-8")) > 1_048_576:
            raise LedgerError("INVALID", "JSON object exceeds 1 MiB")
        if json.loads(encoded) != value:
            raise ValueError("not lossless JSON")
    except (TypeError, ValueError, RecursionError) as error:
        raise LedgerError("INVALID", "expected a losslessly encodable JSON object") from error
    return encoded


def _check_owner(info):
    if os.name == "posix" and info.st_uid != os.geteuid():
        raise LedgerError("STORE_ERROR", "state path must be owned by the current user")


def _safe_parent(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise LedgerError("STORE_ERROR", "state parent must be a real directory")
    _check_owner(info)
    if os.name == "posix" and info.st_mode & 0o022:
        raise LedgerError("STORE_ERROR", "state parent must not be writable by other users")


def _make_parent(path):
    missing = []
    ancestor = path
    while not ancestor.exists():
        missing.append(ancestor)
        ancestor = ancestor.parent
    for folder in reversed(missing):
        folder.mkdir(mode=0o700, exist_ok=True)
        _safe_parent(folder)
    _safe_parent(path)


class Store:
    def __init__(self, path: Path):
        self.path = Path(path).absolute()

    def _publish_empty_store(self):
        _make_parent(self.path.parent)
        try:
            self.path.lstat()
            return
        except FileNotFoundError:
            pass
        # Publish a complete schema exactly once, never adopt/truncate an existing file.
        with tempfile.TemporaryDirectory(prefix=".handoff-init-", dir=self.path.parent) as tmp:
            staged = Path(tmp) / "ledger"
            staged.touch(mode=0o600, exist_ok=False)
            with closing(sqlite3.connect(staged, isolation_level=None)) as db:
                _begin_write(db)
                for statement in _SCHEMA:
                    db.execute(statement)
                db.commit()
            try:
                os.link(staged, self.path)
            except FileExistsError:
                return
            if os.name == "posix":
                parent_fd = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(parent_fd)
                finally:
                    os.close(parent_fd)

    @contextmanager
    def _transaction(self, *, write=False, create=False, timeout=10):
        try:
            if create:
                self._publish_empty_store()
            try:
                info = self.path.lstat()
            except FileNotFoundError:
                raise LedgerError("NOT_FOUND", "no ledger exists at this path") from None
            _safe_parent(self.path.parent)
            if not stat.S_ISREG(info.st_mode) or (os.name == "posix" and info.st_mode & 0o077):
                raise LedgerError("STORE_ERROR", "state file must be a private regular file")
            _check_owner(info)
            uri = self.path.as_uri() + ("?mode=rw" if write else "?mode=ro")
            with closing(sqlite3.connect(uri, timeout=timeout, uri=True, isolation_level=None)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA foreign_keys=ON")
                if write:
                    _begin_write(db)
                else:
                    db.execute("BEGIN")
                if (db.execute("PRAGMA application_id").fetchone()[0] != _APP_ID
                        or db.execute("PRAGMA user_version").fetchone()[0] != _VERSION):
                    raise LedgerError("STORE_ERROR", "unrecognized or unsupported ledger format")
                yield db
                db.commit()
        except (sqlite3.Error, OSError) as error:
            raise LedgerError("STORE_ERROR", f"ledger unavailable: {error}") from error

    @staticmethod
    def _job(db, key):
        row = db.execute("SELECT * FROM jobs WHERE key=?", (key,)).fetchone()
        if row is None:
            raise LedgerError("NOT_FOUND", "unknown job key")
        return row

    @staticmethod
    def _observations(db, key, limit):
        rows = db.execute("SELECT observed_at, recorded_state FROM observations "
                          "WHERE key=? ORDER BY id DESC LIMIT ?", (key, limit))
        return [dict(row, worker_liveness="UNKNOWN") for row in rows]

    def _snapshot(self, db, key):
        row = self._job(db, key)
        last = self._observations(db, key, 1)
        poll = db.execute("SELECT state, observed_at, recorded_at, elapsed_seconds "
                          "FROM worker_observations WHERE key=? ORDER BY elapsed_seconds DESC LIMIT 1",
                          (key,)).fetchone()
        return {
            "key": key, "manifest": json.loads(row["manifest"]), "state": row["state"],
            "created_at": row["created_at"], "claimed_at": row["claimed_at"],
            "finished_at": row["finished_at"], "exit_code": row["exit_code"],
            "evidence": json.loads(row["evidence"]) if row["evidence"] is not None else None,
            "claim_count": int(row["claimed_at"] is not None),
            "observation_count": db.execute("SELECT count(*) FROM observations WHERE key=?",
                                            (key,)).fetchone()[0],
            "last_observation": last[0] if last else None,
            "last_worker_observation": dict(poll) if poll else None,
        }

    def submit(self, key: str, manifest: dict) -> dict:
        key = _key(key)
        content = _document(manifest)
        with self._transaction(write=True, create=True) as db:
            prior = db.execute("SELECT manifest FROM jobs WHERE key=?", (key,)).fetchone()
            if prior is None:
                db.execute("INSERT INTO jobs (key, manifest, state, created_at) "
                           "VALUES (?,?,'QUEUED',?)", (key, content, _now()))
            elif prior["manifest"] != content:
                raise LedgerError("CONFLICT", "this key already names different inputs")
            return dict(self._snapshot(db, key), created=prior is None)

    def lookup(self, key: str) -> dict:
        key = _key(key)
        with self._transaction() as db:
            return self._snapshot(db, key)

    def claim(self, key: str, *, prepared_token: str | None = None) -> dict:
        key = _key(key)
        if prepared_token is not None and (not isinstance(prepared_token, str)
                                          or not re.fullmatch(r"[A-Za-z0-9_-]{43}", prepared_token)):
            raise LedgerError("INVALID", "invalid privately prepared claim receipt")
        with self._transaction(write=True) as db:
            if self._job(db, key)["state"] != "QUEUED":
                return dict(self._snapshot(db, key), acquired=False)
            token = prepared_token if prepared_token is not None else secrets.token_urlsafe(32)
            db.execute("UPDATE jobs SET state='CLAIMED', claimed_at=?, claim_digest=? WHERE key=?",
                       (_now(), _claim_digest(token), key))
            return dict(self._snapshot(db, key), acquired=True, claim_token=token)

    def finish(self, key: str, exit_code: int, evidence: dict, *, token: str,
               timed_out: bool = False) -> dict:
        key = _key(key)
        if type(exit_code) is not int or not -(2**31) <= exit_code < 2**31:
            raise LedgerError("INVALID", "expected an integer process exit code")
        if type(timed_out) is not bool or (timed_out and exit_code != 124):
            raise LedgerError("INVALID", "an enforced timeout requires timed_out=true and exit code 124")
        state = "SUCCEEDED" if exit_code == 0 else "FAILED"
        if timed_out:
            state = "TIMED_OUT"
        digest = _claim_digest(token)
        content = _document(evidence)
        with self._transaction(write=True) as db:
            row = self._job(db, key)
            _check_claim(row, digest)
            if row["state"] == "CLAIMED":
                db.execute("UPDATE jobs SET state=?, finished_at=?, exit_code=?, evidence=? "
                           "WHERE key=?", (state, _now(), exit_code, content, key))
            elif (row["state"] != state or row["exit_code"] != exit_code or row["evidence"] != content):
                raise LedgerError("CONFLICT", "terminal receipt differs from the earlier result")
            return self._snapshot(db, key)

    def record_running(self, key: str, *, token: str, observed_at: str,
                       elapsed_seconds: int | float) -> dict:
        """Persist a live sample without waiting for SQLite locks in the supervisor."""
        key = _key(key)
        digest = _claim_digest(token)
        stamp = _utc_timestamp(observed_at)
        elapsed = _elapsed(elapsed_seconds)
        with self._transaction(write=True, timeout=0) as db:
            row = self._job(db, key)
            _check_claim(row, digest)
            if row["state"] != "CLAIMED":
                raise LedgerError("CONFLICT", "worker observations require an active claim")
            recorded = _now()
            prior = db.execute("SELECT observed_at FROM worker_observations WHERE key=? AND elapsed_seconds=?",
                               (key, elapsed)).fetchone()
            if prior is None:
                db.execute("INSERT INTO worker_observations (key, elapsed_seconds, observed_at, recorded_at, state) "
                           "VALUES (?,?,?,?,'RUNNING_AT_OBSERVATION')", (key, elapsed, stamp, recorded))
            elif prior["observed_at"] != stamp:
                raise LedgerError("CONFLICT", "this elapsed time already identifies a different sample")
            return self._snapshot(db, key)

    def observe(self, key: str) -> dict:
        key = _key(key)
        with self._transaction(write=True) as db:
            state = self._job(db, key)["state"]
            db.execute("INSERT INTO observations (key, observed_at, recorded_state) VALUES (?,?,?)",
                       (key, _now(), state))
            return self._snapshot(db, key)

    def observations(self, key: str, *, limit: int = 100) -> list[dict]:
        key = _key(key)
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise LedgerError("INVALID", "observation limit must be between 1 and 1000")
        with self._transaction() as db:
            self._job(db, key)
            return self._observations(db, key, limit)
