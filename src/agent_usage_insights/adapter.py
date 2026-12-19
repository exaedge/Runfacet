"""Read only a small, explicit Codex session envelope allowlist.

No recursive search is performed: prompt/tool payloads cannot masquerade as metadata or
usage. Prompt, response, reasoning, tool, and shell values are never emitted/persisted.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat as stat_module
from typing import Any, Iterable, TextIO

from .conversation_health import HealthCall, HealthCompaction, HealthSource, normalize_record

SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
SAFE_DISPLAY_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,127}$")
SESSION_ID_SUFFIX = re.compile(
    r"([0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})$"
)
SAFE_REASONING = {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
SAFE_MODEL_PROVIDERS = {"openai", "ollama"}
TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_tokens", "output_tokens", "reasoning_tokens")
TOKEN_ALIASES = {"input_tokens": ("input_tokens", "input"), "cached_input_tokens": ("cached_input_tokens", "cached_tokens", "cached_input"), "cache_write_tokens": ("cache_write_tokens", "cache_creation_input_tokens", "cache_creation_tokens"), "output_tokens": ("output_tokens", "output"), "reasoning_tokens": ("reasoning_tokens", "reasoning_output_tokens", "reasoning")}
MAX_TOKEN_VALUE = 2**63 - 1
MAX_JSONL_LINE_CHARS = 16 * 1024 * 1024
MAX_SESSION_CHARS = 512 * 1024 * 1024
MAX_SESSION_RECORDS = 1_000_000
MAX_TOKEN_POINTS = 250_000
QUALITY_REASONS = {
    "legacy_partial", "malformed_record", "oversized_record", "token_counter_discontinuity",
    "record_limit", "session_character_limit", "token_point_limit",
}
BENIGN_ENVELOPE_TYPES = {"session_meta", "turn_context", "event_msg", "response_item", "compacted", "realtime_item", "world_state", "inter_agent_metadata", "inter_agent_communication_metadata", "token_usage_record"}


@dataclass(frozen=True)
class TokenPoint:
    observed_at: str
    input_tokens: int
    cached_input_tokens: int
    cache_write_tokens: int
    output_tokens: int
    reasoning_tokens: int
    model: str = "unknown"
    reasoning: str = "unknown"

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True)
class SessionUsage:
    source_key: str
    source_path: str  # local SQLite only; never API output
    id: str
    thread_id: str | None
    project: str
    model: str
    reasoning: str
    updated_at: str
    points: tuple[TokenPoint, ...]
    quality: str = "complete"
    quality_reasons: tuple[str, ...] = ()
    quality_diagnostics: tuple[dict[str, object], ...] = ()
    title: str = ""
    agent_kind: str = "primary"
    agent_nickname: str = ""
    agent_workstream: str = ""
    parent_thread_id: str | None = None
    agent_depth: int | None = None
    model_provider: str = "unknown"
    is_side_chat: bool = False

    @property
    def totals(self) -> dict[str, int]:
        return {field: sum(getattr(point, field) for point in self.points) for field in TOKEN_FIELDS}

    @property
    def total_tokens(self) -> int:
        values = self.totals
        return values["input_tokens"] + values["output_tokens"]


def _safe_text(value: Any, default: str = "") -> str:
    text = str(value) if isinstance(value, (str, int, float)) else ""
    return text if SAFE_ID.fullmatch(text) else default


def _display_project(value: Any) -> str:
    if not isinstance(value, str) or not value:
        return "unknown"
    display = Path(value).name if value.startswith("/") or "/" in value else value
    return display if SAFE_DISPLAY_NAME.fullmatch(display) else "unknown"


def _display_label(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    normalized = value.strip()
    return normalized if 1 <= len(normalized) <= 128 and all(char.isprintable() for char in normalized) else ""


def _subagent_metadata(value: Any) -> dict[str, object]:
    """Extract only the explicit thread-spawn identity fields."""
    if not isinstance(value, dict) or not isinstance(value.get("subagent"), dict):
        return {}
    spawn = value["subagent"].get("thread_spawn")
    if not isinstance(spawn, dict):
        return {}
    output: dict[str, object] = {"agent_kind": "subagent"}
    nickname = _display_label(spawn.get("agent_nickname"))
    if nickname:
        output["agent_nickname"] = nickname
    path = spawn.get("agent_path")
    workstream = path.rsplit("/", 1)[-1] if isinstance(path, str) else ""
    if SAFE_ID.fullmatch(workstream):
        output["agent_workstream"] = workstream
    parent = _safe_text(spawn.get("parent_thread_id"))
    if parent:
        output["parent_thread_id"] = parent
    depth = spawn.get("depth")
    if isinstance(depth, int) and not isinstance(depth, bool) and 1 <= depth <= 32:
        output["agent_depth"] = depth
    return output


def _nonnegative(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and (not math.isfinite(value) or not value.is_integer()):
        return None
    number = int(value)
    return number if 0 <= number <= MAX_TOKEN_VALUE else None


def _timestamp(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC).isoformat().replace("+00:00", "Z")
    except ValueError:
        return None


def _tokens(value: Any) -> dict[str, int] | None:
    if not isinstance(value, dict):
        return None
    output: dict[str, int] = {}
    for field, aliases in TOKEN_ALIASES.items():
        for key in aliases:
            number = _nonnegative(value.get(key))
            if number is not None:
                output[field] = number
                break
    return {field: output.get(field, 0) for field in TOKEN_FIELDS} if {"input_tokens", "output_tokens"} & output.keys() else None


def _envelope(record: dict[str, Any]) -> tuple[str, str | None, dict[str, Any]] | None:
    """The only accepted shape: top-level timestamp/type and mapping payload."""
    record_type = record.get("type")
    payload = record.get("payload")
    if not isinstance(record_type, str) or not isinstance(payload, dict):
        return None
    return record_type, _timestamp(record.get("timestamp")), payload


def source_key(path: Path, *, source_root: Path) -> str | None:
    try:
        resolved, root = path.resolve(strict=True), source_root.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError):
        return None
    if path.suffix != ".jsonl" or path.is_symlink() or not path.is_file():
        return None
    return hashlib.sha256(str(resolved).encode()).hexdigest()


def _secure_stream(path: Path, *, source_root: Path) -> tuple[TextIO, str, str] | None:
    """Open one regular source without following its final symlink and revalidate it."""
    descriptor = -1
    try:
        flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags)
        opened = os.fstat(descriptor)
        current = os.stat(path, follow_symlinks=False)
        resolved = path.resolve(strict=True)
        resolved.relative_to(source_root.resolve(strict=True))
        if not stat_module.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino):
            os.close(descriptor)
            return None
        fallback = datetime.fromtimestamp(opened.st_mtime, UTC).isoformat().replace("+00:00", "Z")
        stream = os.fdopen(descriptor, "r", encoding="utf-8", errors="replace")
        descriptor = -1
        return stream, str(resolved), fallback
    except (OSError, ValueError):
        if descriptor >= 0:
            os.close(descriptor)
        return None


def _bounded_jsonl_records(
    stream: TextIO,
) -> Iterable[tuple[int, str | None, int, bool, bool]]:
    """Yield physical JSONL records without allocating an unbounded line.

    The tuple contains the zero-based record number, the record text when it is
    within the per-record limit, cumulative consumed characters, whether the
    record was oversized, and whether the session character limit was reached.
    Oversized record tails are discarded in bounded reads so the next physical
    record can still be parsed.
    """
    consumed_chars = 0
    record_number = 0
    while True:
        line = stream.readline(MAX_JSONL_LINE_CHARS + 1)
        if line == "":
            return
        consumed_chars += len(line)
        if consumed_chars > MAX_SESSION_CHARS:
            yield record_number, None, consumed_chars, False, True
            return

        oversized = len(line) > MAX_JSONL_LINE_CHARS
        if oversized and not line.endswith("\n"):
            while True:
                remaining = MAX_SESSION_CHARS - consumed_chars
                tail = stream.readline(min(MAX_JSONL_LINE_CHARS + 1, remaining + 1))
                if tail == "":
                    break
                consumed_chars += len(tail)
                if consumed_chars > MAX_SESSION_CHARS:
                    yield record_number, None, consumed_chars, False, True
                    return
                if tail.endswith("\n"):
                    break

        yield record_number, None if oversized else line, consumed_chars, oversized, False
        record_number += 1


def _parse_session(path: Path, *, source_root: Path, include_health: bool, include_empty: bool = False) -> tuple[SessionUsage | None, HealthSource | None]:
    key = source_key(path, source_root=source_root)
    opened = _secure_stream(path, source_root=source_root) if key is not None else None
    if key is None or opened is None:
        return None, None
    stream, source_path, fallback = opened
    metadata: dict[str, object] = {}
    filename_match = SESSION_ID_SUFFIX.search(path.stem)
    filename_session_id = filename_match.group(1) if filename_match else None
    selected_session_metadata: dict[str, object] | None = None
    fallback_session_metadata: dict[str, object] | None = None
    attached_thread_id = ""
    points: list[TokenPoint] = []
    counter: dict[str, int] | None = None
    point_context: tuple[str, str] | None = None
    pending = dict.fromkeys(TOKEN_FIELDS, 0)
    quality_reasons: set[str] = set()
    quality_events: dict[str, tuple[int, str]] = {}
    quality_counts: Counter[str] = Counter()
    health_calls: list[HealthCall] = []
    health_compactions: list[HealthCompaction] = []
    health_usage_reasons: set[str] = set()
    health_compaction_reasons: set[str] = set()
    saw_usage_candidate = False
    try:
        with stream:
            for record_number, line, consumed_chars, oversized, session_limited in _bounded_jsonl_records(stream):
                if record_number >= MAX_SESSION_RECORDS:
                    quality_reasons.add("record_limit"); quality_events.setdefault("record_limit", (record_number + 1, observed_at if 'observed_at' in locals() else fallback))
                    health_usage_reasons.add("record_limit")
                    health_compaction_reasons.add("record_limit")
                    break
                if session_limited:
                    quality_reasons.add("session_character_limit"); quality_events.setdefault("session_character_limit", (record_number + 1, fallback))
                    health_usage_reasons.add("session_character_limit")
                    health_compaction_reasons.add("session_character_limit")
                    break
                if oversized:
                    quality_reasons.add("oversized_record"); quality_counts["oversized_record"] += 1; quality_events.setdefault("oversized_record", (record_number + 1, fallback))
                    health_usage_reasons.add("oversized_record")
                    health_compaction_reasons.add("oversized_record")
                    continue
                assert line is not None
                try:
                    record = json.loads(line)
                except (ValueError, RecursionError):
                    quality_reasons.add("malformed_record"); quality_counts["malformed_record"] += 1; quality_events.setdefault("malformed_record", (record_number + 1, fallback))
                    health_usage_reasons.add("malformed_record")
                    health_compaction_reasons.add("malformed_record")
                    continue
                if not isinstance(record, dict):
                    continue
                envelope = _envelope(record)
                if envelope is None:
                    health_usage_reasons.add("invalid_envelope")
                    health_compaction_reasons.add("invalid_envelope")
                    continue
                record_type, source_timestamp, payload = envelope
                observed_at = source_timestamp
                observed_at = observed_at or fallback
                if include_health:
                    if record_type == "token_usage_record":
                        saw_usage_candidate = True
                        call, _, reason = normalize_record(key, record_number, record_type,
                                                           source_timestamp, payload)
                        if reason:
                            health_usage_reasons.add(reason)
                        elif call is not None:
                            health_calls.append(call)
                    elif record_type == "compacted" or (record_type == "event_msg" and payload.get("type") == "compacted"):
                        _, compaction, reason = normalize_record(key, record_number, record_type,
                                                                 source_timestamp, payload)
                        if reason:
                            health_compaction_reasons.add(reason)
                        elif compaction is not None:
                            health_compactions.append(compaction)
                    elif record_type not in BENIGN_ENVELOPE_TYPES:
                        health_usage_reasons.add("unsupported_envelope")
                        health_compaction_reasons.add("unsupported_envelope")
                if record_type == "session_meta":
                    session_metadata: dict[str, object] = {}
                    identifier = _safe_text(payload.get("id"))
                    # A fork can include historical metadata from other threads.
                    if (record_number == 0 and payload.get("attached_thread") is True
                            and filename_session_id in (None, identifier)):
                        attached_thread_id = identifier
                    if identifier:
                        session_metadata["thread_id"] = identifier
                    project = _display_project(payload.get("cwd"))
                    if project != "unknown":
                        session_metadata["project"] = project
                    session_metadata.update(_subagent_metadata(payload.get("source")))
                    provider = payload.get("model_provider")
                    if isinstance(provider, str) and provider in SAFE_MODEL_PROVIDERS:
                        session_metadata["model_provider"] = provider
                    fallback_session_metadata = session_metadata
                    if filename_session_id is None or identifier == filename_session_id:
                        selected_session_metadata = session_metadata
                elif record_type == "turn_context":
                    model = _safe_text(payload.get("model"))
                    metadata["model"] = model or "unknown"
                    effort = payload.get("effort")
                    metadata["reasoning"] = effort if isinstance(effort, str) and effort in SAFE_REASONING else "unknown"
                    project = _display_project(payload.get("cwd"))
                    if project != "unknown":
                        metadata["project"] = project
                elif record_type == "event_msg" and payload.get("type") == "token_count" and isinstance(payload.get("info"), dict):
                    info = payload["info"]
                    last = _tokens(info.get("last_token_usage"))
                    total = _tokens(info.get("total_token_usage"))
                    if last is None and total is None:
                        continue
                    if len(points) >= MAX_TOKEN_POINTS:
                        quality_reasons.add("token_point_limit"); quality_events.setdefault("token_point_limit", (record_number + 1, observed_at))
                        break
                    context = (str(metadata.get("model", "unknown")), str(metadata.get("reasoning", "unknown")))
                    attribution = context
                    delta = last
                    if total is None:
                        pending = {field: pending[field] + last[field] for field in TOKEN_FIELDS}
                    else:
                        previous = counter or dict.fromkeys(TOKEN_FIELDS, 0)
                        difference = {field: total[field] - previous[field] - pending[field] for field in TOKEN_FIELDS}
                        reset = counter is not None and (
                            observed_at < points[-1].observed_at or any(value < 0 for value in difference.values())
                        )
                        ambiguous = (reset and (last is not None or any(pending.values())
                                               or point_context != context)) or (
                            counter is None and any(pending.values())
                        )
                        if last is None:
                            delta = ({field: max(0, total[field] - pending[field]) for field in TOKEN_FIELDS}
                                     if reset else {field: max(0, value) for field, value in difference.items()})
                        elif counter is not None and not reset and difference != last:
                            # The reported request is reliable on its own. A
                            # conflicting aggregate is useful as the next anchor.
                            ambiguous = True
                        if last is None and (ambiguous or (point_context is not None and point_context != context)):
                            attribution = ("unknown", "unknown")
                        if ambiguous:
                            reason = "token_counter_discontinuity"
                            quality_reasons.add(reason)
                            quality_counts[reason] += 1
                            quality_events.setdefault(reason, (record_number + 1, observed_at))
                        counter, pending = total, dict.fromkeys(TOKEN_FIELDS, 0)
                    points.append(TokenPoint(observed_at, **delta, model=attribution[0], reasoning=attribution[1]))
                    point_context = context
    except (OSError, UnicodeError):
        return None, None
    metadata = {**(selected_session_metadata or fallback_session_metadata or {}), **metadata}
    thread_id = str(metadata["thread_id"]) if metadata.get("thread_id") else None
    parent_thread_id = str(metadata["parent_thread_id"]) if metadata.get("parent_thread_id") else None
    health_source = None
    if include_health:
        owned_calls: list[HealthCall] = []
        for call in health_calls:
            if thread_id is None:
                health_usage_reasons.add("canonical_owner_unknown")
            elif call.thread_id != thread_id:
                health_usage_reasons.add("thread_ownership_mismatch")
            else:
                owned_calls.append(call)
        owned_compactions: list[HealthCompaction] = []
        for event in health_compactions:
            if event.thread_id and thread_id and event.thread_id != thread_id:
                health_compaction_reasons.add("thread_ownership_mismatch")
            elif thread_id:
                owned_compactions.append(HealthCompaction(event.source_key, event.ordinal,
                                                          thread_id, event.observed_at))
            else:
                health_compaction_reasons.add("canonical_owner_unknown")
        if owned_calls and not health_usage_reasons:
            usage_coverage = "partial"  # producer records are best-effort; never infer full coverage
            health_usage_reasons.add("producer_coverage_unknown")
        elif owned_calls or health_usage_reasons or saw_usage_candidate:
            usage_coverage = "partial"
        else:
            usage_coverage = "unknown"
        if owned_compactions and not health_compaction_reasons:
            compaction_coverage = "partial"
            health_compaction_reasons.add("producer_coverage_unknown")
        elif owned_compactions or health_compaction_reasons:
            compaction_coverage = "partial"
        else:
            compaction_coverage = "unknown"
        health_source = HealthSource(
            source_key=key, thread_id=thread_id, parent_thread_id=parent_thread_id,
            calls=tuple(owned_calls), compactions=tuple(owned_compactions),
            producer_coverage="unknown", usage_coverage=usage_coverage,
            compaction_coverage=compaction_coverage,
            usage_reasons=tuple(sorted(health_usage_reasons)),
            compaction_reasons=tuple(sorted(health_compaction_reasons)),
        )
    if not points and not include_empty:
        return None, health_source
    totals = {field: sum(getattr(point, field) for point in points) for field in TOKEN_FIELDS}
    if any(value > MAX_TOKEN_VALUE for value in totals.values()):
        return None, health_source
    reasons = tuple(sorted(quality_reasons))
    diagnostics = tuple({"reason": reason, "configured_limit": {"record_limit": MAX_SESSION_RECORDS, "session_character_limit": MAX_SESSION_CHARS, "oversized_record": MAX_JSONL_LINE_CHARS, "token_point_limit": MAX_TOKEN_POINTS}.get(reason), "occurrence_count": max(1, quality_counts[reason]), "provenance": {"file": Path(source_path).name, "line": quality_events.get(reason, (None, None))[0], "timestamp": quality_events.get(reason, (None, None))[1]}} for reason in reasons)
    usage = SessionUsage(
        source_key=key, source_path=source_path, id=thread_id or key[:24], thread_id=thread_id,
        project=str(metadata.get("project", "unknown")), model=str(metadata.get("model", "unknown")),
        reasoning=str(metadata.get("reasoning", "unknown")), updated_at=points[-1].observed_at if points else fallback,
        points=tuple(points), quality="partial" if reasons else "complete", quality_reasons=reasons,
        quality_diagnostics=diagnostics, agent_kind=str(metadata.get("agent_kind", "primary")),
        agent_nickname=str(metadata.get("agent_nickname", "")),
        agent_workstream=str(metadata.get("agent_workstream", "")),
        parent_thread_id=str(metadata["parent_thread_id"]) if metadata.get("parent_thread_id") else None,
        agent_depth=int(metadata["agent_depth"]) if metadata.get("agent_depth") is not None else None,
        model_provider=str(metadata.get("model_provider", "unknown")),
        is_side_chat=bool(attached_thread_id and attached_thread_id == thread_id),
    )
    return usage, health_source


def session_and_health_from_jsonl(path: Path, *, source_root: Path, include_empty: bool = False) -> tuple[SessionUsage | None, HealthSource | None]:
    return _parse_session(path, source_root=source_root, include_health=True, include_empty=include_empty)


def session_from_jsonl(path: Path, *, source_root: Path) -> SessionUsage | None:
    """Compatibility wrapper for callers that only need legacy token points."""
    usage, _ = _parse_session(path, source_root=source_root, include_health=False)
    return usage


def token_session_from_jsonl(path: Path, *, source_root: Path) -> SessionUsage | None:
    """Token-only read; an empty successful read is distinct from an IO failure."""
    usage, _ = _parse_session(path, source_root=source_root, include_health=False, include_empty=True)
    return usage


def iter_session_files(source_root: Path) -> Iterable[Path]:
    if not source_root.is_dir() or source_root.is_symlink():
        return
    for item in source_root.rglob("*.jsonl"):
        try:
            if item.is_file() and not item.is_symlink():
                yield item
        except OSError:
            continue


class SourceDiscoveryUnavailable(RuntimeError):
    """The source directory could not be safely enumerated."""


def checked_session_files(source_root: Path) -> Iterable[Path]:
    """For unattended reconciliation, fail closed on interrupted discovery."""
    def root_identity() -> tuple[int, int]:
        metadata = source_root.lstat()
        if not stat_module.S_ISDIR(metadata.st_mode):
            raise NotADirectoryError
        return metadata.st_dev, metadata.st_ino

    def stop_walk(error: OSError) -> None:
        raise error

    try:
        original_root = root_identity()
        for directory, _, names in os.walk(source_root, onerror=stop_walk):
            for name in names:
                if not name.endswith(".jsonl"):
                    continue
                path = Path(directory) / name
                try:
                    metadata = path.lstat()
                except FileNotFoundError:
                    continue  # An individual file may legitimately disappear.
                if stat_module.S_ISREG(metadata.st_mode):
                    yield path
        if root_identity() != original_root:
            raise OSError
    except OSError as exc:
        raise SourceDiscoveryUnavailable("Usage source directory unavailable") from exc


def safe_schema_inventory(source_root: Path) -> dict[str, object]:
    """Aggregate only allowlisted envelope keys/types and safe identifiers."""
    keys: dict[str, Counter[str]] = defaultdict(Counter)
    record_types: Counter[str] = Counter()
    models: Counter[str] = Counter()
    reasoning: Counter[str] = Counter()
    records = 0
    unknown = Counter()
    unknown_affected_files = 0
    scanned = 0
    for path in iter_session_files(source_root):
        scanned += 1
        opened = _secure_stream(path, source_root=source_root)
        if opened is None:
            continue
        stream, _, _ = opened
        file_has_unknown = False
        try:
            with stream:
                for record_number, line, consumed_chars, oversized, session_limited in _bounded_jsonl_records(stream):
                    if record_number >= MAX_SESSION_RECORDS:
                        unknown["record_limit"] += 1
                        file_has_unknown = True
                        break
                    if session_limited:
                        unknown["session_character_limit"] += 1
                        file_has_unknown = True
                        break
                    if oversized:
                        unknown["oversized_record"] += 1
                        file_has_unknown = True
                        continue
                    assert line is not None
                    try:
                        record = json.loads(line)
                    except (ValueError, RecursionError):
                        unknown["malformed_record"] += 1
                        file_has_unknown = True
                        continue
                    if not isinstance(record, dict):
                        unknown["invalid_record"] += 1
                        file_has_unknown = True
                        continue
                    envelope = _envelope(record)
                    if envelope is None:
                        unknown["invalid_envelope"] += 1
                        file_has_unknown = True
                        continue
                    kind, _, payload = envelope
                    if kind not in BENIGN_ENVELOPE_TYPES:
                        unknown[kind if SAFE_ID.fullmatch(kind) else "unknown_type"] += 1
                        file_has_unknown = True
                        continue
                    if kind == "event_msg" and payload.get("type") == "token_count" and not isinstance(payload.get("info"), dict):
                        unknown["invalid_token_envelope"] += 1
                        file_has_unknown = True
                        continue
                    records += 1
                    for name in ("timestamp", "type", "payload"):
                        if name in record:
                            keys[name][type(record[name]).__name__] += 1
                    record_types[kind] += 1
                    if kind == "turn_context":
                        model = _safe_text(payload.get("model"))
                        effort = payload.get("effort")
                        if model:
                            models[model] += 1
                        if isinstance(effort, str) and effort in SAFE_REASONING:
                            reasoning[effort] += 1
                    elif kind == "event_msg" and payload.get("type") == "token_count" and isinstance(payload.get("info"), dict):
                        for name, value in payload["info"].items():
                            if name in {"last_token_usage", "total_token_usage"}:
                                keys[f"info.{name}"][type(value).__name__] += 1
        except OSError:
            continue
        if file_has_unknown:
            unknown_affected_files += 1
    known = sum(record_types.values())
    return {"records": records, "keys": {name: dict(sorted(count.items())) for name, count in sorted(keys.items())}, "record_types": dict(sorted(record_types.items())), "models": dict(sorted(models.items())), "reasoning": dict(sorted(reasoning.items())), "known_envelope_count": known, "unknown_envelope_count": sum(unknown.values()), "unknown_shapes": dict(sorted(unknown.items())), "unknown_affected_file_count": unknown_affected_files, "scanned_files": scanned, "last_scan_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"), "coverage": known / (known + sum(unknown.values())) if known + sum(unknown.values()) else 1.0}
