"""Project the official Codex Hook capture into Runfacet's saved usage view."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat

from .adapter import SAFE_ID, SAFE_REASONING, SessionUsage, TokenPoint
from .effort_telemetry import match_effort
from .hook_capture import HookAttempt, read_hook
from .pricing import PricingProfile, PricingProfileStore
from .service import HOOK_TURN_SPEEDS, UsageService, _observed_datetime, _safe_title
from .store import UsageStore

HOOK_SOURCE = "codex-hook"
METADATA_TAIL_BYTES = 4 * 1024 * 1024
TurnKey = tuple[str, str, str]
TurnObservations = dict[str, dict[str, list[tuple[int, list[bool], list[str]]]]]


@dataclass(frozen=True)
class TurnMetadata:
    effort: str
    interruption: frozenset[bool]
    speed: frozenset[str]


class HookSourceUnavailable(RuntimeError):
    """The selected capture could not be read. A previous snapshot may exist."""


def hook_database(base: Path, spool: Path) -> Path:
    # A different capture gets its own snapshot and pricing identity.
    key = hashlib.sha256(str(spool.resolve()).encode()).hexdigest()[:24]
    return base.with_name(f"{base.stem}.{HOOK_SOURCE}-{key}{base.suffix}")


def codex_sessions_root() -> Path:
    home = Path(os.getenv("CODEX_HOME", str(Path.home() / ".codex")))
    return Path(os.getenv("CODEX_SESSIONS_DIR", str(home / "sessions")))


def codex_name_index(sessions_root: Path) -> Path | None:
    home = Path(os.getenv("CODEX_HOME", str(Path.home() / ".codex")))
    try:
        if sessions_root.resolve() == (home / "sessions").resolve():
            return home / "session_index.jsonl"
    except (OSError, RuntimeError):
        pass
    return None


def _recent_metadata(path: Path, max_line_bytes: int, *, private: bool = False) -> Iterator[dict]:
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as index:
            info = os.fstat(index.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                return
            if private and info.st_mode & 0o077:
                return
            offset = max(0, info.st_size - METADATA_TAIL_BYTES)
            index.seek(max(0, offset - 1))
            data = index.read(info.st_size - index.tell())
    except OSError:
        return

    # Ignore a leading partial line and any incomplete concurrent append.
    lines = data.split(b"\n")
    for line in reversed(lines[int(offset > 0):-1]):
        if len(line) > max_line_bytes:
            continue
        try:
            entry = json.loads(line)
        except (ValueError, UnicodeError, RecursionError):
            continue
        if isinstance(entry, dict):
            yield entry


def _thread_names(path: Path | None, observed_threads: set[str]) -> dict[str, str]:
    if path is None or not observed_threads:
        return {}
    names: dict[str, str] = {}
    remaining = observed_threads.copy()
    for entry in _recent_metadata(path, 4096):
        if not isinstance(identifier := entry.get("id"), str):
            continue
        if not SAFE_ID.fullmatch(identifier) or not isinstance(name := entry.get("thread_name"), str):
            continue
        key = hashlib.sha256(identifier.encode()).hexdigest()
        if key in remaining:
            remaining.remove(key)
            if (title := _safe_title(name)) is not None:
                names[key] = title
            if not remaining:
                break
    return names


def _children(parent: dict, key: str) -> Iterator[dict]:
    values = parent.get(key)
    if isinstance(values, list):
        yield from (value for value in values if isinstance(value, dict))


def _turn_metadata(path: Path | None, attempts: list[HookAttempt]) -> dict[TurnKey, TurnMetadata]:
    observed = {(attempt.identity[1], attempt.turn_id, attempt.model) for attempt in attempts
                if attempt.tokens is not None and attempt.turn_id is not None and attempt.kind == "sampling"}
    if path is None or not path.is_absolute() or not observed:
        return {}
    text_keys = {"event.name", "conversation.id", "turn.id", "model", "reasoning_effort", "speed"}
    efforts: dict[TurnKey, set[str]] = defaultdict(set)
    statuses: dict[TurnKey, set[bool]] = defaultdict(set)
    speeds: dict[TurnKey, set[str]] = defaultdict(set)
    for entry in _recent_metadata(path, 1024 * 1024, private=True):
        for resource in _children(entry, "resourceLogs"):
            for scope in _children(resource, "scopeLogs"):
                for record in _children(scope, "logRecords"):
                    attributes = {
                        item["key"]: item["value"]["stringValue"]
                        for item in _children(record, "attributes")
                        if isinstance(item.get("key"), str) and item["key"] in text_keys
                        and isinstance(item.get("value"), dict)
                        and isinstance(item["value"].get("stringValue"), str)
                    }
                    if attributes.get("event.name") != "codex.turn_cost":
                        continue
                    thread, turn, model, effort = (attributes.get(key) for key in
                                                    ("conversation.id", "turn.id", "model", "reasoning_effort"))
                    if not all(isinstance(value, str) and SAFE_ID.fullmatch(value) for value in (thread, turn, model)):
                        continue
                    key = (hashlib.sha256(thread.encode()).hexdigest(), hashlib.sha256(turn.encode()).hexdigest(), model)
                    if key not in observed:
                        continue
                    if effort in SAFE_REASONING:
                        efforts[key].add(effort)
                    if (speed := attributes.get("speed")) in HOOK_TURN_SPEEDS:
                        speeds[key].add(speed)
                    for item in _children(record, "attributes"):
                        if item.get("key") == "turn.interrupted" and isinstance(value := item.get("value"), dict):
                            if type(interrupted := value.get("boolValue")) is bool:
                                statuses[key].add(interrupted)
    return {
        key: TurnMetadata(efforts[key].pop() if len(efforts[key]) == 1 else "unknown",
                          frozenset(statuses[key]), frozenset(speeds[key]))
        for key in efforts.keys() | statuses.keys() | speeds.keys()
    }


def hook_rows(attempts: list[HookAttempt], names: dict[str, str] | None = None,
              metadata: dict[TurnKey, TurnMetadata] | None = None, *,
              observations: TurnObservations | None = None,
              request_efforts: dict[tuple[str, str, str, int], str] | None = None) -> list[SessionUsage]:
    names = names or {}
    metadata = metadata or {}
    request_efforts = request_efforts or {}
    groups: dict[tuple[str, str, str, str, str], list[tuple[TokenPoint, int | None, TurnMetadata | None]]] = defaultdict(list)
    turn_numbers: dict[tuple[str, str], int] = {}
    for attempt in attempts:
        if attempt.tokens is None:
            continue
        session, thread, _, _ = attempt.identity
        observed_at = attempt.observed_at.isoformat().replace("+00:00", "Z")
        turn = attempt.turn_id
        matched = metadata.get((thread, turn, attempt.model)) if turn is not None and attempt.kind == "sampling" else None
        effort = request_efforts.get(attempt.identity, matched.effort if matched is not None else "unknown")
        number = (turn_numbers.setdefault((thread, turn), len(turn_numbers))
                  if observations is not None and turn is not None and matched is not None
                  and (matched.interruption or matched.speed) else None)
        groups[session, thread, attempt.project, attempt.model, effort].append(
            (TokenPoint(observed_at, *attempt.tokens[:5], model=attempt.model, reasoning=effort), number, matched))
    rows = []
    for (session_id, thread, project, model, effort), records in groups.items():
        # Partition by observed model/project to retain model switches in a thread.
        # An internal ID prefix lets the projection count unique sessions.
        session = hashlib.sha256(session_id.encode()).hexdigest()
        identity = (session_id, thread, project, model)
        if effort != "unknown":
            identity = (*identity, effort)
        partition = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        key = f"{session}:{partition}"
        # Keep the SQLite partition key stable. The capture already hashes the
        # thread ID, and it is not a usable Codex link.
        identifier = f"{session}:{thread}:{partition}"
        points = []
        for point, number, matched in records:
            points.append(point)
            if observations is not None and number is not None and matched is not None:
                evidence = observations.setdefault(identifier, {}).setdefault(point.observed_at, [])
                evidence.append((number, sorted(matched.interruption), sorted(matched.speed)))
        rows.append(SessionUsage(source_key=key, source_path="", id=identifier, thread_id=None,
                                 project=project, model=model, reasoning=effort,
                                 title=names.get(thread, ""),
                                 updated_at=max(point.observed_at for point in points),
                                 points=tuple(points)))
    return rows


class HookUsageService(UsageService):
    def __init__(self, store: UsageStore, source_root: Path, pricing_profiles: PricingProfileStore, *,
                 name_index: Path | None = None, telemetry_log: Path | None = None,
                 effort_store: Path | None = None) -> None:
        super().__init__(store, source_root, pricing_profiles)
        self._name_index = name_index
        self._telemetry_log = telemetry_log
        self._effort_store = effort_store

    def _metadata_index(self) -> dict[str, dict[str, str]]:
        return {}

    def _read_capture(self) -> tuple[list[HookAttempt], object]:
        try:
            return read_hook(self.source_root, datetime.now(UTC))
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise HookSourceUnavailable("Codex Hook capture unavailable") from exc

    def compatibility_check(self) -> dict[str, object]:
        attempts, _ = self._read_capture()
        return {
            "status": "supported", "usage_source": HOOK_SOURCE,
            "observed_attempts": len(attempts),
            "attempts_with_usage": sum(attempt.tokens is not None for attempt in attempts),
            "population_coverage": "unknown",
        }

    def refresh(self, *, mode: str = "full", scheduled: bool = False) -> dict[str, object]:
        # Both refresh modes read the same bounded capture and coalesce.
        return super().refresh(mode="full" if mode == "active" else mode, scheduled=scheduled)

    def _refresh_full(self, profile: PricingProfile, *, scheduled: bool = False) -> dict[str, object]:
        attempts, info = self._read_capture()
        threads = {attempt.identity[1] for attempt in attempts if attempt.tokens is not None}
        names = _thread_names(self._name_index, threads)
        metadata = _turn_metadata(self._telemetry_log, attempts)
        request_efforts = match_effort(self._effort_store, attempts)
        observations: TurnObservations = {}
        changed = [(usage, info) for usage in hook_rows(attempts, names, metadata, observations=observations,
                                                       request_efforts=request_efforts)]
        return self.store.commit_refresh(
            changed, {usage.source_key for usage, _ in changed},
            lambda conn, rows: self._build_from_rows(conn, rows, profile, observations=observations, parents={}),
            profile.profile_version, scheduled=scheduled,
        )

    def _build_from_rows(self, conn, rows, profile, *, observations: TurnObservations | None = None,
                         parents: dict[str, str] | None = None):
        # A Hook partition has a single known model and effort, including in
        # saved databases created before point-level attribution.
        payload, timeline = super()._build_from_rows(conn, rows, profile, partition_attribution=True)
        payload.setdefault("__conversation_metadata", payload["conversations"])
        self._observed_hook_view(payload, payload["conversations"])
        if observations is None or parents is None:
            # Pricing rebuilds reuse the evidence saved with these usage rows.
            row = conn.execute("SELECT payload FROM snapshots ORDER BY generated_at DESC LIMIT 1").fetchone()
            saved = json.loads(row["payload"]) if row else {}
            if observations is None:
                observations = saved.get("__hook_turn_telemetry", {})
            if parents is None:
                parents = saved.get("__hook_parent_threads", {})
        if parents:
            payload["__hook_parent_threads"] = parents
        visible = []
        if observations:
            payload["__hook_turn_telemetry"] = observations
            now = datetime.now(UTC)
            visible = [point for point in timeline
                       if (when := _observed_datetime(point["observed_at"])) is not None and when <= now]
        telemetry = self._hook_turn_telemetry(observations, visible)
        threads = self._hook_conversations(payload["conversations"], telemetry, timeline, parents)
        groups = self._conversation_groups(threads, hook=True)
        displayed = [row for group in groups for row in self._display_group(self._group_root(group), group, hook=True)]
        payload.update(conversations=displayed, total_conversations=len(threads), total_groups=len(groups))
        payload["compatibility"] = {"status": "supported", "usage_source": HOOK_SOURCE}
        return payload, timeline
