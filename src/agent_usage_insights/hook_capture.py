"""Allowlisted, owner-local capture of Codex PostModelRequest usage."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat

from .adapter import SAFE_ID, _display_project
from .recent import RETENTION_HOURS
from .service import _custom_datetime

HOOK_FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
               "output_tokens", "reasoning_output_tokens", "total_tokens")
HOOK_KINDS = {"sampling", "foreground_compaction", "background_compaction"}
HOOK_STATUSES = {"completed", "failed", "cancelled"}
MAX_RECORD_BYTES = 64 * 1024
MAX_NORMALIZED_RECORD_BYTES = 4 * 1024
MAX_RECORDS = 50_000
# Bound SQLite sums even for a fully populated capture.
MAX_COUNTER = 10**12
SPOOL_APPLICATION_ID = 0x52554648  # RUFH
SPOOL_VERSION = 1


@dataclass(frozen=True)
class HookAttempt:
    identity: tuple[str, str, str, int]
    project: str
    model: str
    kind: str
    status: str
    tokens: tuple[int, ...] | None
    observed_at: datetime = field(compare=False)
    turn_id: str | None = field(default=None, compare=False)


def parse_attempt(record: object) -> HookAttempt:
    if not isinstance(record, dict) or not isinstance(event := record.get("event"), dict):
        raise ValueError("expected an observed_at and event envelope")
    observed_at = _custom_datetime(record.get("observed_at"))
    if observed_at is None or event.get("hook_event_name") != "PostModelRequest":
        raise ValueError("expected a timestamped PostModelRequest")
    session_id, thread_id, request_id, model = (event.get(key) for key in
                                                ("session_id", "thread_id", "request_id", "model"))
    if not all(isinstance(value, str) and SAFE_ID.fullmatch(value)
               for value in (session_id, thread_id, request_id, model)):
        raise ValueError("expected Codex 0.172 attempt and model identifiers")
    attempt_number, kind, status = (event.get(key) for key in ("attempt_number", "kind", "status"))
    if (type(attempt_number) is not int or not 1 <= attempt_number < 2**32
            or not isinstance(kind, str) or kind not in HOOK_KINDS
            or not isinstance(status, str) or status not in HOOK_STATUSES):
        raise ValueError("invalid attempt number, kind, or status")
    if "token_usage" not in event:
        raise ValueError("missing token_usage")
    usage = event["token_usage"]
    tokens = None
    if usage is not None:
        if not isinstance(usage, dict):
            raise ValueError("invalid token_usage")
        tokens = tuple(usage.get(key) for key in HOOK_FIELDS)
        if any(type(value) is not int or not 0 <= value <= MAX_COUNTER for value in tokens):
            raise ValueError("invalid token counter")
        if tokens[0] + tokens[3] != tokens[5]:
            raise ValueError("official total differs from Runfacet input plus output")
    turn_id = event.get("turn_id")
    return HookAttempt((session_id, thread_id, request_id, attempt_number), _display_project(event.get("cwd")),
                       model, kind, status, tokens, observed_at,
                       turn_id if isinstance(turn_id, str) and SAFE_ID.fullmatch(turn_id) else None)


def normalize_hook_input(raw: bytes, *, capture_turn_id: bool = False) -> str:
    if len(raw) > MAX_RECORD_BYTES:
        raise ValueError("Hook input exceeds its size limit")
    try:
        event = json.loads(raw)
    except (json.JSONDecodeError, UnicodeError, RecursionError):
        raise ValueError("Hook input is not valid JSON") from None
    observed_at = datetime.now(UTC).isoformat()
    attempt = parse_attempt({"observed_at": observed_at, "event": event})
    session_id, thread_id, request_id, attempt_number = attempt.identity
    # Keep only the fields required to replay a local capture. IDs stay joinable
    # within a capture without writing the original Codex IDs or paths.
    normalized = {
        "hook_event_name": "PostModelRequest", "kind": attempt.kind, "status": attempt.status,
        "session_id": hashlib.sha256(session_id.encode()).hexdigest(),
        "thread_id": hashlib.sha256(thread_id.encode()).hexdigest(),
        "request_id": hashlib.sha256(request_id.encode()).hexdigest(),
        "attempt_number": attempt_number, "model": attempt.model, "cwd": attempt.project,
        "token_usage": dict(zip(HOOK_FIELDS, attempt.tokens)) if attempt.tokens is not None else None,
    }
    if capture_turn_id and attempt.turn_id is not None:
        normalized["turn_id"] = hashlib.sha256(attempt.turn_id.encode()).hexdigest()
    return json.dumps({"observed_at": observed_at, "event": normalized})


def _check_private_file(path: Path, *, create: bool) -> os.stat_result:
    directory = path.parent.stat()
    if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid() or directory.st_mode & 0o077:
        raise ValueError("Hook capture requires an owner-only directory")
    flags = os.O_NOFOLLOW | os.O_NONBLOCK
    flags |= (os.O_WRONLY | os.O_CREAT) if create else os.O_RDONLY
    descriptor = os.open(path, flags, 0o600)
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                or info.st_nlink != 1):
            raise ValueError("Hook capture requires an owner-only regular file")
        return info
    finally:
        os.close(descriptor)


def _check_schema(conn: sqlite3.Connection, *, initialize: bool) -> None:
    application_id = conn.execute("PRAGMA application_id").fetchone()[0]
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if (application_id, version) == (SPOOL_APPLICATION_ID, SPOOL_VERSION):
        return
    if (initialize and application_id == version == 0
            and conn.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone() is None):
        conn.execute("""CREATE TABLE attempts (
            identity TEXT PRIMARY KEY, observed_at TEXT NOT NULL, record TEXT NOT NULL
        )""")
        conn.execute("CREATE INDEX attempts_by_time ON attempts(observed_at)")
        conn.execute(f"PRAGMA application_id={SPOOL_APPLICATION_ID}")
        conn.execute(f"PRAGMA user_version={SPOOL_VERSION}")
        return
    raise ValueError("unsupported Hook capture database")


def _cutoff(now: datetime) -> str:
    return (now - timedelta(hours=RETENTION_HOURS)).isoformat(timespec="microseconds")


def append_hook(path: Path, record: str) -> None:
    """Commit one normalized attempt. A replay preserves its first receipt."""
    if len(record.encode()) > MAX_NORMALIZED_RECORD_BYTES:
        raise ValueError("normalized Hook record exceeds its size limit")
    attempt = parse_attempt(json.loads(record))
    identity = json.dumps(attempt.identity, separators=(",", ":"))
    _check_private_file(path, create=True)
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True, timeout=1)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            _check_schema(conn, initialize=True)
            conn.execute("DELETE FROM attempts WHERE observed_at < ?", (_cutoff(datetime.now(UTC)),))
            existing = conn.execute("SELECT record FROM attempts WHERE identity=?", (identity,)).fetchone()
            if existing is not None:
                if parse_attempt(json.loads(existing[0])) != attempt:
                    raise ValueError("conflicting records for the same request attempt")
                return
            if conn.execute("SELECT count(*) FROM attempts").fetchone()[0] >= MAX_RECORDS:
                raise ValueError("Hook capture is at its rolling record limit")
            conn.execute("INSERT INTO attempts VALUES (?,?,?)",
                         (identity, attempt.observed_at.isoformat(timespec="microseconds"), record))


def read_hook(path: Path, now: datetime) -> tuple[list[HookAttempt], os.stat_result]:
    """Read one SQLite snapshot without mutating the capture."""
    info = _check_private_file(path, create=False)
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("BEGIN")
        _check_schema(conn, initialize=False)
        records = conn.execute("""
            SELECT CASE WHEN length(CAST(record AS BLOB)) <= ? THEN record END
            FROM attempts WHERE observed_at >= ? ORDER BY observed_at, identity LIMIT ?
            """, (MAX_NORMALIZED_RECORD_BYTES, _cutoff(now), MAX_RECORDS + 1)).fetchall()
    if len(records) > MAX_RECORDS:
        raise ValueError("Hook capture exceeds its rolling record limit")
    if any(not isinstance(record, str) for (record,) in records):
        raise ValueError("invalid normalized Hook record")
    try:
        return [parse_attempt(json.loads(record)) for (record,) in records], info
    except RecursionError:
        raise ValueError("invalid normalized Hook record") from None
