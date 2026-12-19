"""Emit a bounded metadata-only report for one Codex task session."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import argparse
from collections import Counter
import heapq
import json
from pathlib import Path
from statistics import median
from typing import Iterable

from .adapter import (
    MAX_JSONL_LINE_CHARS,
    MAX_SESSION_CHARS,
    MAX_SESSION_RECORDS,
    SAFE_ID,
    TokenPoint,
    SessionUsage,
    session_from_jsonl,
    session_and_health_from_jsonl,
)
from .conversation_health import (
    HealthCall,
    HealthSource,
    resolve_recent_health_calls,
    summarize_health,
)

SCHEMA = "agent_usage_insights.task_report"
VERSION = 1
MAX_CANDIDATE_FILES = 4096
MAX_DISCOVERY_RECORDS = 64
MAX_RECENT_CALLS = 5
HISTORY_RECORD_TYPES = (
    "session_meta", "turn_context", "event_msg", "response_item",
    "token_usage_record", "compacted",
)


@dataclass(frozen=True)
class Discovery:
    paths: tuple[Path, ...]
    scanned_files: int
    reasons: tuple[str, ...]
    discovery_limited_files: int = 0


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _safe_task_id(value: str) -> str:
    if not SAFE_ID.fullmatch(value):
        raise ValueError("task identifier must contain only bounded identifier characters")
    return value


def _metadata_task_id(record: object) -> str | None:
    if not isinstance(record, dict) or record.get("type") != "session_meta":
        return None
    payload = record.get("payload")
    if not isinstance(payload, dict) or not isinstance(payload.get("id"), str):
        return None
    value = payload["id"]
    return value if SAFE_ID.fullmatch(value) else None


def _iter_jsonl(root: Path) -> Iterable[Path]:
    if not root.is_dir() or root.is_symlink():
        return
    for path in root.rglob("*.jsonl"):
        try:
            if path.is_file() and not path.is_symlink():
                yield path
        except OSError:
            continue


def _recent_jsonl(root: Path, limit: int) -> list[Path]:
    """Select newest candidates using filesystem metadata, not session content."""
    def sort_key(path: Path) -> tuple[int, str]:
        try:
            return path.stat().st_mtime_ns, path.as_posix()
        except OSError:
            return -1, ""

    return heapq.nlargest(limit, _iter_jsonl(root), key=sort_key)


def _contains_task_metadata(path: Path, task_id: str) -> tuple[bool, bool]:
    """Read only bounded session metadata while locating the requested file."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            for _ in range(MAX_DISCOVERY_RECORDS):
                line = stream.readline(MAX_JSONL_LINE_CHARS + 1)
                if not line:
                    return False, False
                if len(line) > MAX_JSONL_LINE_CHARS:
                    continue
                try:
                    record = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if _metadata_task_id(record) == task_id:
                    return True, False
            # Reaching the metadata cap without a match cannot prove absence.
            return False, bool(stream.readline(1))
    except (OSError, UnicodeError):
        return False, False
    return False, False


def discover_task(source_root: Path, task_id: str) -> Discovery:
    scanned = 0
    matches: list[Path] = []
    candidates = _recent_jsonl(source_root, MAX_CANDIDATE_FILES + 1)
    limited = len(candidates) > MAX_CANDIDATE_FILES
    discovery_limited_files = 0
    for path in candidates[:MAX_CANDIDATE_FILES]:
        scanned += 1
        matched, discovery_limited = _contains_task_metadata(path, task_id)
        discovery_limited_files += int(discovery_limited)
        if matched:
            matches.append(path)
    reasons = ("candidate_file_limit",) if limited else (() if matches else ("task_not_found",))
    return Discovery(tuple(matches), scanned, reasons, discovery_limited_files)


def _compaction_info(path: Path) -> tuple[int, str | None, tuple[str, ...]]:
    count = 0
    latest: str | None = None
    reasons: set[str] = set()
    consumed = 0
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            for number in range(MAX_SESSION_RECORDS):
                line = stream.readline(MAX_JSONL_LINE_CHARS + 1)
                if not line:
                    break
                consumed += len(line)
                if consumed > MAX_SESSION_CHARS:
                    reasons.add("session_character_limit")
                    break
                if len(line) > MAX_JSONL_LINE_CHARS:
                    reasons.add("oversized_record")
                    continue
                try:
                    record = json.loads(line)
                except (ValueError, RecursionError):
                    reasons.add("malformed_record")
                    continue
                if not isinstance(record, dict):
                    continue
                record_type = record.get("type")
                payload = record.get("payload")
                is_compaction = record_type == "compacted" or (
                    record_type == "event_msg"
                    and isinstance(payload, dict)
                    and payload.get("type") == "compacted"
                )
                if not is_compaction:
                    continue
                timestamp = record.get("timestamp")
                if not isinstance(timestamp, str):
                    continue
                try:
                    latest = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).astimezone(UTC).isoformat().replace("+00:00", "Z")
                except ValueError:
                    continue
                count += 1
            else:
                reasons.add("record_limit")
    except (OSError, UnicodeError):
        reasons.add("target_read_error")
    return count, latest, tuple(sorted(reasons))


def _utc_datetime(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def _iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _task_history(paths: tuple[Path, ...], task_id: str, observed_at: str,
                  discovery_reasons: tuple[str, ...]) -> tuple[dict[str, object], dict[str, object]]:
    """Count only bounded allowlisted envelopes in already matched task files."""
    counts: Counter[str] = Counter()
    turn_ids: set[str] = set()
    timestamps: list[datetime] = []
    creations: set[datetime] = set()
    reasons: set[str] = set(discovery_reasons)
    scanned_records = 0
    for path in paths:
        consumed = 0
        active_owner: str | None = None
        try:
            with path.open("r", encoding="utf-8", errors="replace") as stream:
                for number in range(MAX_SESSION_RECORDS):
                    line = stream.readline(MAX_JSONL_LINE_CHARS + 1)
                    if not line:
                        break
                    scanned_records += 1
                    consumed += len(line)
                    if consumed > MAX_SESSION_CHARS:
                        reasons.add("session_character_limit")
                        break
                    if len(line) > MAX_JSONL_LINE_CHARS:
                        reasons.add("oversized_record")
                        continue
                    try:
                        record = json.loads(line)
                    except (ValueError, RecursionError):
                        reasons.add("malformed_record")
                        continue
                    if not isinstance(record, dict):
                        reasons.add("invalid_record")
                        continue
                    record_type = record.get("type")
                    payload = record.get("payload")
                    if not isinstance(record_type, str) or not isinstance(payload, dict):
                        reasons.add("invalid_envelope")
                        continue
                    if record_type not in HISTORY_RECORD_TYPES:
                        reasons.add("unsupported_envelope")
                        continue
                    if record_type == "session_meta":
                        candidate_owner = payload.get("id")
                        active_owner = candidate_owner if isinstance(candidate_owner, str) and SAFE_ID.fullmatch(candidate_owner) else None
                        if active_owner != task_id:
                            continue
                    else:
                        explicit_owner = payload.get("thread_id")
                        if explicit_owner is not None and not isinstance(explicit_owner, str):
                            reasons.add("record_owner_ambiguous")
                            continue
                        if explicit_owner is not None and active_owner is not None and explicit_owner != active_owner:
                            reasons.add("thread_ownership_mismatch")
                            continue
                        owner = explicit_owner if isinstance(explicit_owner, str) else active_owner
                        if owner is not None and owner != task_id:
                            reasons.add("thread_ownership_mismatch")
                            continue
                        if owner != task_id:
                            reasons.add("record_owner_ambiguous" if owner is None else "thread_ownership_mismatch")
                            continue
                    counts[record_type] += 1
                    timestamp = _utc_datetime(record.get("timestamp"))
                    if timestamp is not None:
                        timestamps.append(timestamp)
                    elif "timestamp" in record:
                        reasons.add("invalid_timestamp")
                    else:
                        reasons.add("record_timestamp_unavailable")
                    if record_type == "session_meta" and payload.get("id") == task_id:
                        created = _utc_datetime(payload.get("created_at"))
                        if created is not None:
                            creations.add(created)
                        elif "created_at" in payload:
                            reasons.add("invalid_creation_timestamp")
                    if record_type == "token_usage_record" and owner == task_id:
                        turn_id = payload.get("turn_id")
                        if isinstance(turn_id, str) and SAFE_ID.fullmatch(turn_id):
                            turn_ids.add(turn_id)
                        else:
                            reasons.add("token_usage_turn_id_unavailable")
                else:
                    reasons.add("record_limit")
        except (OSError, UnicodeError):
            reasons.add("target_read_error")

    observation = _utc_datetime(observed_at)
    first = min(timestamps) if timestamps else None
    last = max(timestamps) if timestamps else None
    span = int((last - first).total_seconds()) if first and last else None
    if not timestamps and paths:
        reasons.add("record_timestamps_unavailable")
    record_coverage = "complete" if not reasons else "partial"
    if not paths and set(discovery_reasons) == {"task_not_found"}:
        record_coverage = "unknown"
    history = {
        "source": "matched local JSONL session envelopes for the exact task id",
        "observed_at": observed_at,
        "unit": "allowlisted envelope records per matched file; resumed-file duplicates count as occurrences",
        "record_counts": {f"{kind}_records": counts[kind] for kind in HISTORY_RECORD_TYPES} if paths else None,
        "observed_token_usage_turn_id_count": len(turn_ids) if paths else None,
        "scanned_record_count": scanned_records if paths else None,
        "coverage": record_coverage,
        "reasons": sorted(reasons or ({"task_not_found"} if not paths else set())),
        "limits": {
            "candidate_files": MAX_CANDIDATE_FILES,
            "matched_files": len(paths),
            "records_per_file": MAX_SESSION_RECORDS,
            "characters_per_file": MAX_SESSION_CHARS,
            "line_characters": MAX_JSONL_LINE_CHARS,
        },
    }

    elapsed_reasons: set[str] = set(reasons)
    created_at: str | None = None
    elapsed_seconds: int | None = None
    creation_source: str | None = None
    if len(creations) == 1:
        created = next(iter(creations))
        if observation is not None and created <= observation:
            created_at = _iso(created)
            elapsed_seconds = int((observation - created).total_seconds())
            creation_source = "session_meta.payload.created_at"
        else:
            elapsed_reasons.add("creation_after_observation_or_invalid_observation")
    elif len(creations) > 1:
        elapsed_reasons.add("conflicting_creation_time_evidence")
    else:
        elapsed_reasons.add("task_creation_time_not_observed")
    elapsed = {
        "created_at": created_at,
        "creation_source": creation_source,
        "source": "explicit matched session metadata plus collection observation clock",
        "observed_at": observed_at,
        "elapsed_seconds": elapsed_seconds,
        "unit": "seconds",
        "elapsed_semantics": "wall_clock_elapsed_not_active_runtime",
        "observable_range": {
            "first_record_at": _iso(first) if first else None,
            "last_record_at": _iso(last) if last else None,
            "span_seconds": span,
            "unit": "seconds between earliest and latest valid timestamps in scanned task records",
        },
        "coverage": (
            "complete" if elapsed_seconds is not None and not elapsed_reasons
            else "unknown" if not paths and set(discovery_reasons) == {"task_not_found"}
            else "partial"
        ),
        "reasons": sorted(elapsed_reasons),
        "limits": history["limits"],
    }
    return history, elapsed


def _call(point: TokenPoint) -> dict[str, int]:
    return {
        "input_tokens": point.input_tokens,
        "cached_input_tokens": point.cached_input_tokens,
        "output_tokens": point.output_tokens,
        "total_tokens": point.total_tokens,
    }


def _recent_summary(points: list[TokenPoint]) -> dict[str, int | float | str | None]:
    points = points[-MAX_RECENT_CALLS:]
    totals = [point.total_tokens for point in points]
    if not totals:
        return {
            "sample_size": 0,
            "median_total_tokens": None,
            "max_total_tokens": None,
            "trend": "insufficient_data",
        }
    trend = "insufficient_data"
    if len(totals) >= 2:
        trend = "up" if totals[-1] > totals[0] else "down" if totals[-1] < totals[0] else "flat"
    return {
        "sample_size": len(totals),
        "median_total_tokens": median(totals),
        "max_total_tokens": max(totals),
        "trend": trend,
    }


def report_for_task(source_root: Path, task_id: str, *, observed_at: str | None = None) -> dict[str, object]:
    task_id = _safe_task_id(task_id)
    observation = observed_at or _now()
    discovery = discover_task(source_root, task_id)
    limits = {
        "candidate_files": MAX_CANDIDATE_FILES,
        "discovery_records_per_file": MAX_DISCOVERY_RECORDS,
        "session_records": MAX_SESSION_RECORDS,
        "session_chars": MAX_SESSION_CHARS,
        "recent_calls": MAX_RECENT_CALLS,
        "candidate_files_scanned": discovery.scanned_files,
    }


    if not discovery.paths:
        return {
            "schema": SCHEMA,
            "version": VERSION,
            "task": {"id": task_id, "observed_at": observation, "model": None, "reasoning": None},
            "latest_completed_call": {"input_tokens": None, "cached_input_tokens": None, "output_tokens": None, "total_tokens": None},
            "recent_completed_calls": {"sample_size": 0, "median_total_tokens": None, "max_total_tokens": None, "trend": "insufficient_data"},
            "compaction": {"count": 0, "latest_at": None},
            "quality": {"status": "not_found", "reasons": list(discovery.reasons), "collection_limits": limits},
        }

    usages = [session_from_jsonl(path, source_root=source_root) for path in discovery.paths]
    usable = [usage for usage in usages if usage is not None]
    all_points = sorted((point for usage in usable for point in usage.points), key=lambda point: point.observed_at)
    compacted = 0
    latest_compaction: str | None = None
    scan_reasons: set[str] = set()
    for path in discovery.paths:
        count, latest, reasons_for_path = _compaction_info(path)
        compacted += count
        if latest is not None and (latest_compaction is None or latest > latest_compaction):
            latest_compaction = latest
        scan_reasons.update(reasons_for_path)
    session_reasons = {reason for usage in usable for reason in usage.quality_reasons}
    if not usable:
        session_reasons.add("no_token_usage")
    reasons = sorted(session_reasons | scan_reasons | set(discovery.reasons))
    status = "missing" if not usable else "partial" if len(usable) != len(discovery.paths) or reasons else "complete"
    recent = _recent_summary(all_points)
    latest_point = all_points[-1] if all_points else None
    latest_model = next((usage.model for usage in sorted(usable, key=lambda item: item.updated_at, reverse=True) if usage.model != "unknown"), None)
    latest_reasoning = next((usage.reasoning for usage in sorted(usable, key=lambda item: item.updated_at, reverse=True) if usage.reasoning != "unknown"), None)
    limits["matched_sessions"] = len(discovery.paths)
    return {
        "schema": SCHEMA,
        "version": VERSION,
        "task": {
            "id": task_id,
            "observed_at": observation,
            "model": latest_model,
            "reasoning": latest_reasoning,
        },
        "latest_completed_call": _call(latest_point) if latest_point is not None else {"input_tokens": None, "cached_input_tokens": None, "output_tokens": None, "total_tokens": None},
        "recent_completed_calls": recent,
        "compaction": {"count": compacted, "latest_at": latest_compaction},
        "quality": {"status": status, "reasons": reasons, "collection_limits": limits},
    }


def _health_collection(source_root: Path, task_id: str, observation: str):
    discovery = discover_task(source_root, task_id)
    sources: list[HealthSource] = []
    collection_reasons = list(discovery.reasons)
    for path in discovery.paths:
        _, source = session_and_health_from_jsonl(path, source_root=source_root)
        if source is not None:
            sources.append(source)
        else:
            collection_reasons.append("target_read_error")
    summary = summarize_health(
        sources, task_id,
        declared_source_set_complete=not discovery.reasons,
        collection_reasons=collection_reasons,
        collected_at=observation,
    )
    limits = {
        "candidate_files": MAX_CANDIDATE_FILES,
        "discovery_records_per_file": MAX_DISCOVERY_RECORDS,
        "session_records": MAX_SESSION_RECORDS,
        "session_chars": MAX_SESSION_CHARS,
        "recent_calls": MAX_RECENT_CALLS,
        "candidate_files_scanned": discovery.scanned_files,
        "matched_sessions": len(discovery.paths),
    }
    return discovery, sources, collection_reasons, summary, limits


def health_report_for_task(source_root: Path, task_id: str, *, observed_at: str | None = None) -> dict[str, object]:
    """Opt-in schema v2 report using the shared strict Health resolver."""
    task_id = _safe_task_id(task_id)
    observation = observed_at or _now()
    discovery, sources, collection_reasons, summary, limits = _health_collection(
        source_root, task_id, observation
    )
    metric_coverages = {summary["recent_calls"]["coverage"], summary["compaction"]["coverage"]}
    quality_status = "complete" if metric_coverages == {"complete"} else "partial" if "partial" in metric_coverages else "unknown"
    return {
        "schema": "agent_usage_insights.task_report.health",
        "version": 2,
        "task": {"id": task_id, "observed_at": observation},
        "health": summary,
        "quality": {
            "status": quality_status,
            "collection_limits": limits,
        },
    }


def _field_call_stats(calls: list[HealthCall], field: str, coverage: str,
                      reasons: list[str], *, window_resolved: bool) -> dict[str, object]:
    values = [getattr(call, field) for call in calls]
    known = [value for value in values if isinstance(value, int)]
    return {
        "sample_size": len(known),
        "median": median(known) if known and coverage == "complete" else None,
        "max_sampled": max(known) if known and window_resolved else None,
        "trend": ("up" if known[-1] > known[0] else "down" if known[-1] < known[0] else "flat")
        if len(known) >= 2 and coverage == "complete" else "insufficient_data",
        "coverage": coverage,
        "reasons": reasons,
    }


def health_metadata_report_for_task(
    source_root: Path, task_id: str, *, observed_at: str | None = None
) -> dict[str, object]:
    """Opt-in v3 task metadata with shared strict Health call resolution."""
    task_id = _safe_task_id(task_id)
    observation = observed_at or _now()
    discovery, sources, collection_reasons, summary, limits = _health_collection(
        source_root, task_id, observation
    )
    v3_reasons = sorted(set(discovery.reasons) | set(collection_reasons))
    if discovery.discovery_limited_files:
        v3_reasons.append("discovery_record_limit")
    if not discovery.paths and discovery.discovery_limited_files:
        v3_reasons = [reason for reason in v3_reasons if reason != "task_not_found"]
    # v2 remains on its established collection result. In v3, summary and
    # compaction certainty must reflect the same incomplete discovery evidence
    # as the other metadata indicators.
    summary = summarize_health(
        sources, task_id,
        declared_source_set_complete=not v3_reasons,
        collection_reasons=v3_reasons,
        collected_at=observation,
    )
    selected, call_coverage, call_reasons, ambiguous = resolve_recent_health_calls(
        sources, task_id,
        declared_source_set_complete=not v3_reasons,
        collection_reasons=v3_reasons,
        include_cached_input=True,
    )
    history, elapsed = _task_history(
        discovery.paths, task_id, observation, tuple(v3_reasons)
    )
    limits["discovery_record_limit_files"] = discovery.discovery_limited_files
    history["limits"]["discovery_record_limit_files"] = discovery.discovery_limited_files
    elapsed["limits"] = history["limits"]
    if ambiguous:
        summary["recent_calls"]["latest_call_at"] = None
    latest = selected[-1] if selected and not ambiguous else None
    latest_call = {
        "observed_at": latest.observed_at if latest else None,
        "input_tokens": latest.input_tokens if latest else None,
        "cached_input_tokens": latest.cached_input_tokens if latest else None,
        "output_tokens": latest.output_tokens if latest else None,
        # Preserve Health's established total definition: input + output.
        "total_tokens": latest.total_tokens if latest else None,
    }
    recent_metrics: dict[str, object] = {}
    for field in ("input_tokens", "cached_input_tokens", "output_tokens", "total_tokens"):
        field_coverage = call_coverage
        field_reasons = list(call_reasons)
        if field == "cached_input_tokens" and any(not call.cached_input_valid for call in selected):
            field_coverage = "partial" if selected else call_coverage
            field_reasons = sorted(set(field_reasons) | {"cached_input_value_invalid"})
        elif field == "cached_input_tokens" and any(
            call.cached_input_tokens is None for call in selected
        ):
            field_coverage = "partial" if selected else call_coverage
            field_reasons = sorted(set(field_reasons) | {"cached_input_value_missing"})
        recent_metrics[field] = _field_call_stats(
            selected, field, field_coverage, field_reasons,
            window_resolved=not ambiguous,
        )
    metric_coverages = [item["coverage"] for item in recent_metrics.values()]
    resolved_call_coverage = (
        "partial" if "partial" in metric_coverages or ambiguous
        else "unknown" if "unknown" in metric_coverages else "complete"
    )
    resolved_call_reasons = sorted({reason for item in recent_metrics.values() for reason in item["reasons"]})
    call_usage = {
        "source": "task-owned token_usage_record envelopes resolved by the shared strict Health resolver",
        "observed_at": observation,
        "unit": "tokens per completed call; cached_input_tokens is a subset of input_tokens",
        "latest_completed_call": latest_call,
        "recent_completed_calls": {
            "call_sample_size": len(selected),
            "window_limit": MAX_RECENT_CALLS,
            "window": "latest strictly ordered and deduplicated completed calls",
            "metrics": recent_metrics,
        },
        "coverage": resolved_call_coverage,
        "reasons": resolved_call_reasons,
        "limits": limits,
    }
    compaction = summary["compaction"]
    availability = {
        "history_quantity": {"coverage": history["coverage"], "reasons": history["reasons"]},
        "elapsed_time": {"coverage": elapsed["coverage"], "reasons": elapsed["reasons"]},
        "call_usage": {"coverage": resolved_call_coverage, "reasons": resolved_call_reasons},
        "compaction": {"coverage": compaction["coverage"], "reasons": compaction["reasons"]},
    }
    coverages = [item["coverage"] for item in availability.values()]
    quality_status = (
        "not_found" if not discovery.paths and "task_not_found" in v3_reasons
        else "complete" if all(value == "complete" for value in coverages)
        else "partial" if "partial" in coverages else "unknown"
    )
    return {
        "schema": "agent_usage_insights.task_report.health_metadata",
        "version": 3,
        "task": {"id": task_id, "observed_at": observation},
        "history_quantity": history,
        "elapsed_time": elapsed,
        "call_usage": call_usage,
        "health": summary,
        "availability": availability,
        "quality": {"status": quality_status, "collection_limits": limits},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Emit a metadata-only report for one Codex task")
    parser.add_argument("--task-id", required=True, help="named Codex task/thread identifier")
    parser.add_argument("--source-root", type=Path, default=Path.home() / ".codex" / "sessions")
    parser.add_argument("--health", action="store_true", help="emit opt-in Health schema v2; default task report remains schema v1")
    parser.add_argument("--health-metadata", action="store_true", help="emit additive task-scoped history/elapsed/per-field usage schema v3")
    args = parser.parse_args(argv)
    if args.health and args.health_metadata:
        parser.error("--health and --health-metadata are mutually exclusive")
    try:
        if args.health_metadata:
            report = health_metadata_report_for_task(args.source_root.expanduser(), args.task_id)
        elif args.health:
            report = health_report_for_task(args.source_root.expanduser(), args.task_id)
        else:
            report = report_for_task(args.source_root.expanduser(), args.task_id)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=True, separators=(",", ":"), sort_keys=True))
    return 0 if report["quality"]["status"] != "not_found" else 1  # type: ignore[index]


if __name__ == "__main__":
    raise SystemExit(main())
