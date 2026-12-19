"""Keep only the evidence needed to match an exported effort to a Hook attempt."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from contextlib import closing
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Iterator

from .adapter import SAFE_ID, SAFE_REASONING
from .hook_capture import MAX_COUNTER, MAX_RECORDS, HookAttempt, _check_private_file
from .recent import RETENTION_HOURS
from .service import _custom_datetime

MAX_EXPORT_BYTES = 2 * 1024 * 1024
MATCH_SECONDS = 10
OTLP_COUNTERS = ("input_token_count", "cached_token_count", "cache_write_token_count",
                 "output_token_count", "reasoning_token_count")
TEXT_FIELDS = {"event.name", "event.kind", "event.timestamp", "conversation.id",
               "model", "model_reasoning_effort"}
EffortSample = tuple[str, float, str]


def _children(parent: dict, key: str) -> Iterator[dict]:
    values = parent.get(key)
    if isinstance(values, list):
        yield from (item for item in values if isinstance(item, dict))


def _signature(thread: str, model: str, counters: tuple[int, ...]) -> str:
    return hashlib.sha256(json.dumps((thread, model, counters)).encode()).hexdigest()


def _counter(value: object) -> int | None:
    if isinstance(value, str) and len(value) <= 13 and value.isascii() and value.isdecimal():
        value = int(value)
    return value if type(value) is int and 0 <= value <= MAX_COUNTER else None


def _sample(record: dict) -> EffortSample | None:
    attributes = {
        item["key"]: item["value"]
        for item in _children(record, "attributes")
        if isinstance(item.get("key"), str) and (item["key"] in TEXT_FIELDS or item["key"] in OTLP_COUNTERS)
        and isinstance(item.get("value"), dict)
    }
    fields = {key: attributes.get(key, {}).get("stringValue") for key in TEXT_FIELDS}
    if fields["event.name"] != "codex.sse_event" or fields["event.kind"] != "response.completed":
        return None
    thread, model, effort = (fields[key] for key in ("conversation.id", "model", "model_reasoning_effort"))
    if not all(isinstance(value, str) and SAFE_ID.fullmatch(value) for value in (thread, model)):
        return None
    if not isinstance(effort, str) or effort not in SAFE_REASONING:
        return None
    # Codex 0.173 supplies event.timestamp even when the OTLP envelope timestamp is zero.
    observed = _custom_datetime(fields["event.timestamp"])
    if observed is None:
        return None
    counters = []
    for key in OTLP_COUNTERS:
        value = attributes.get(key, {})
        count = _counter(value.get("intValue", value.get("stringValue")))
        if count is None:
            return None
        counters.append(count)
    thread_hash = hashlib.sha256(thread.encode()).hexdigest()
    return _signature(thread_hash, model, tuple(counters)), observed.timestamp(), effort


def effort_samples(payload: dict) -> set[EffortSample]:
    return {sample for resource in _children(payload, "resourceLogs")
            for scope in _children(resource, "scopeLogs") for record in _children(scope, "logRecords")
            if (sample := _sample(record)) is not None}


def record_effort(path: Path, samples: set[EffortSample]) -> None:
    latest = datetime.now(UTC).timestamp()
    cutoff = latest - RETENTION_HOURS * 3600 - MATCH_SECONDS
    rows = [row for row in samples if cutoff <= row[1] <= latest + MATCH_SECONDS]
    if not rows:
        return
    _check_private_file(path, create=True)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=1)) as connection, connection:
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("""CREATE TABLE IF NOT EXISTS effort_samples (
            signature TEXT NOT NULL, observed_at REAL NOT NULL, effort TEXT NOT NULL,
            PRIMARY KEY (observed_at, signature, effort)
        ) WITHOUT ROWID""")
        connection.executemany(
            "INSERT OR IGNORE INTO effort_samples (signature, observed_at, effort) VALUES (?, ?, ?)", rows,
        )
        connection.execute("DELETE FROM effort_samples WHERE observed_at < ?", (cutoff,))
        connection.execute(
            "DELETE FROM effort_samples WHERE (observed_at, signature, effort) IN ("
            "SELECT observed_at, signature, effort FROM effort_samples "
            "ORDER BY observed_at DESC, signature DESC, effort DESC LIMIT -1 OFFSET ?)", (MAX_RECORDS,),
        )


def match_effort(path: Path | None, attempts: list[HookAttempt]) -> dict[tuple[str, str, str, int], str]:
    if path is None or not attempts:
        return {}
    threshold = min(attempt.observed_at.timestamp() for attempt in attempts) - MATCH_SECONDS
    observations = defaultdict(list)
    try:
        _check_private_file(path, create=False)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as connection:
            connection.execute("PRAGMA trusted_schema=OFF")
            for when, signature, effort in connection.execute(
                "SELECT observed_at, signature, effort FROM effort_samples WHERE observed_at >= ? "
                "ORDER BY observed_at LIMIT ?", (threshold, MAX_RECORDS),
            ):
                if effort in SAFE_REASONING:
                    observations[signature].append((when, effort))
    except (OSError, ValueError, sqlite3.Error):
        return {}

    groups = defaultdict(list)
    for attempt in attempts:
        if attempt.tokens is None or attempt.kind != "sampling" or attempt.status != "completed":
            continue
        key = _signature(attempt.identity[1], attempt.model, attempt.tokens[:5])
        if key in observations:
            groups[key].append((attempt.observed_at.timestamp(), attempt.identity))

    matched = {}
    for key, group in groups.items():
        sample_times = [when for when, _ in observations[key]]
        attempt_times = sorted(when for when, _ in group)
        for when, identity in group:
            first = bisect_left(sample_times, when - MATCH_SECONDS)
            last = bisect_right(sample_times, when + MATCH_SECONDS)
            if last - first != 1:
                continue
            sample_time, effort = observations[key][first]
            competing = (bisect_right(attempt_times, sample_time + MATCH_SECONDS)
                         - bisect_left(attempt_times, sample_time - MATCH_SECONDS))
            if competing == 1:
                matched[identity] = effort
    return matched
