"""Compare explicitly selected local inputs through Runfacet's snapshot calculations."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
from tempfile import TemporaryDirectory
from typing import Any

from .adapter import TOKEN_FIELDS
from .claude_dashboard import ClaudeUsageService
from .hook_capture import (MAX_RECORD_BYTES, MAX_RECORDS, HookAttempt,
                           append_hook, normalize_hook_input, parse_attempt)
from .hook_usage import hook_rows
from .pricing import PricingProfile
from .service import UsageService, _custom_datetime
from .store import UsageStore

MAX_BATCH_BYTES = 16 * 1024 * 1024


def _read_attempts(path: Path) -> tuple[list[HookAttempt], os.stat_result]:
    attempts: dict[tuple[str, str, str, int], HookAttempt] = {}
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BATCH_BYTES:
            raise ValueError("expected a regular Hook file of at most 16 MiB")
        for line_number, line in enumerate(iter(lambda: stream.readline(MAX_RECORD_BYTES + 1), b""), 1):
            if line_number > MAX_RECORDS or len(line) > MAX_RECORD_BYTES or stream.tell() > MAX_BATCH_BYTES:
                raise ValueError("Hook file exceeds the preview bounds")
            if not line.strip():
                continue
            try:
                attempt = parse_attempt(json.loads(line))
                previous = attempts.get(attempt.identity)
                if previous is not None and previous != attempt:
                    raise ValueError("conflicting records for the same request attempt")
                if previous is None or attempt.observed_at < previous.observed_at:
                    attempts[attempt.identity] = attempt
            except (json.JSONDecodeError, UnicodeError, RecursionError):
                raise ValueError(f"Hook line {line_number} is not valid JSON") from None
            except ValueError as exc:
                raise ValueError(f"Hook line {line_number}: {exc}") from None
        end_info = os.fstat(stream.fileno())
        if (end_info.st_size, end_info.st_mtime_ns) != (info.st_size, info.st_mtime_ns):
            raise ValueError("Hook file changed during the preview")
    return list(attempts.values()), info


class PreviewService(UsageService):
    def _metadata_index(self) -> dict[str, dict[str, str]]:
        # A supplied preview input is the complete source boundary.
        return {}


class ClaudePreviewService(ClaudeUsageService):
    def report(self, first: datetime, last: datetime, view: dict[str, Any]) -> dict[str, Any]:
        selected = []
        sessions = []
        for session in self.sessions:
            points = [point for point in session.points if first <= datetime.fromisoformat(point.observed_at) <= last]
            if not points:
                continue
            selected.extend(points)
            sessions.append({
                "key": session.id, "project": session.project, "kind": session.agent_kind,
                "first_observed": points[0].observed_at, "last_observed": points[-1].observed_at,
                "models": sorted({point.model for point in points}), "responses": len(points),
                "tokens": sum(point.total_tokens for point in points),
            })
        counters = {field: sum(getattr(point, field) for point in selected) for field in TOKEN_FIELDS}
        stats = view["stats"]
        missing = sum(bool(point.thinking_issue) for point in selected)
        # Missing detail is not a measured zero. Retain the observed subtotal separately.
        observed_thinking = counters["reasoning_tokens"]
        if missing or not selected:
            counters["reasoning_tokens"] = None
        return {
            "source": "claude-code", "start": first.isoformat(), "end": last.isoformat(),
            "stats": {"sessions": stats["sessions"], "responses": len(selected),
                      "total_tokens": stats["total_tokens"], "cache_hit_rate": stats["cache_hit_rate"],
                      "estimated_cost": None},
            "token_counters": counters,
            "uncached_input_tokens": (counters["input_tokens"] - counters["cached_input_tokens"]
                                      - counters["cache_write_tokens"]),
            "series": [{"bucket": row["bucket"], "tokens": row["tokens"]} for row in view["series"]],
            "breakdown": {
                key: [{"key": row["key"], "tokens": row["tokens"]} for row in view["breakdown_variants"][key]]
                for key in ("project", "model")
            },
            "sessions": sessions,
            "source_diagnostics": self.diagnostics,
            "observed_reasoning_tokens": observed_thinking,
            "responses_with_reasoning": len(selected) - missing,
            "usage_limits": None,
        }


class HookPreviewService(PreviewService):
    def __init__(self, store: UsageStore, archive: Path) -> None:
        super().__init__(store, archive)
        self.attempts: list[HookAttempt] = []

    def _refresh_full(self, profile: PricingProfile) -> dict[str, object]:
        attempts, info = _read_attempts(self.source_root)
        changed = [(usage, info) for usage in hook_rows(attempts)]
        result = self.store.commit_refresh(changed, {usage.source_key for usage, _ in changed},
                                           lambda conn, rows: self._build_from_rows(conn, rows, profile),
                                           profile.profile_version)
        self.attempts = attempts
        return result


def preview(source: str, path: Path, start: str, end: str) -> dict[str, Any]:
    first, last = _custom_datetime(start), _custom_datetime(end)
    if first is None or last is None or not first < last <= datetime.now(UTC):
        raise ValueError("expected a historical window with timezone-aware start and end")
    if source not in {"session-jsonl", "codex-hook", "claude-code"}:
        raise ValueError("unknown preview source")
    if source != "codex-hook" and (path.is_symlink() or not path.is_dir()):
        raise ValueError("expected a sessions directory")
    with TemporaryDirectory(prefix="runfacet-source-preview-") as directory:
        store = UsageStore(Path(directory) / "preview.sqlite3")
        providers = {"codex-hook": HookPreviewService, "session-jsonl": PreviewService,
                     "claude-code": ClaudePreviewService}
        service = providers[source](store, path)
        view = service.snapshot(start=start, end=end, limit="all", include_breakdown_variants=True)
        if isinstance(service, ClaudePreviewService):
            return service.report(first, last, view)
        root_rows = [row for row in view["conversations"] if not row.get("group_root_thread_id")]
        stats = dict(view["stats"])
        counters = {key: sum(int(row[key]) for row in root_rows) for key in TOKEN_FIELDS}
        report = {"source": source, "start": first.isoformat(), "end": last.isoformat(),
                  "stats": stats, "token_counters": counters, "series": view["series"],
                  "breakdown": view["breakdown_variants"], "pricing": view["pricing"]}
        if isinstance(service, HookPreviewService):
            selected = [attempt for attempt in service.attempts if first <= attempt.observed_at <= last]
            observed = [attempt for attempt in selected if attempt.tokens is not None]
            stats["sessions"] = len({attempt.identity[0] for attempt in observed})
            # No source-completeness claim for threads where no Hook ran.
            stats["incomplete_sessions"] = None
            by_kind: Counter[str] = Counter()
            for attempt in observed:
                by_kind[attempt.kind] += attempt.tokens[5]
            report["hook_coverage"] = {
                "observed_attempts": len(selected), "attempts_with_usage": len(observed),
                "attempts_without_usage": len(selected) - len(observed),
                "threads_with_usage": len({attempt.identity[:2] for attempt in observed}),
                "observed_statuses": dict(Counter(attempt.status for attempt in selected)),
                "tokens_by_request_kind": dict(by_kind),
                "population_coverage": "unknown",
            }
        return report


def claude_summary(report: dict[str, Any]) -> str:
    stats, tokens = report["stats"], report["token_counters"]
    diagnostics = report["source_diagnostics"]
    coverage = report["responses_with_reasoning"]
    thinking = f"{report['observed_reasoning_tokens']:,}" if coverage else "unavailable"
    lines = [
        "Runfacet · Claude Code",
        f"{report['start']} — {report['end']}",
        f"{stats['sessions']:,} sessions · {stats['responses']:,} responses · {stats['total_tokens']:,} tokens",
        f"Input {tokens['input_tokens']:,} (uncached {report['uncached_input_tokens']:,}, "
        f"cache read {tokens['cached_input_tokens']:,}, cache write {tokens['cache_write_tokens']:,})",
        f"Output {tokens['output_tokens']:,} · thinking {thinking} (coverage {coverage}/{stats['responses']})",
        "Cost and usage limits unavailable",
    ]
    if stats["cache_hit_rate"] is not None:
        lines.append(f"Cache read share of input: {stats['cache_hit_rate']:.1%}")
    for model in report["breakdown"]["model"]:
        lines.append(f"  {model['key']}  {model['tokens']:,}")
    for bucket in report["series"]:
        if bucket["tokens"]:
            lines.append(f"  {bucket['bucket']}  {bucket['tokens']:,}")
    lines.append("Source scan: " + ", ".join(f"{k}={v}" for k, v in diagnostics.items() if v or k == "files"))
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    compare = commands.add_parser("preview", help="summarize one selected source")
    compare.add_argument("--source", required=True, choices=("session-jsonl", "codex-hook", "claude-code"))
    compare.add_argument("--input", required=True, type=Path, help="Codex sessions, Claude Code projects directory or Hook NDJSON file")
    compare.add_argument("--summary", action="store_true", help="show a compact Claude Code report")
    compare.add_argument("--start", required=True, help="ISO 8601 with timezone")
    compare.add_argument("--end", required=True, help="ISO 8601 with timezone")
    record = commands.add_parser("record-hook", help="normalize one PostModelRequest from stdin")
    record.add_argument("--spool", type=Path, help="owner-only capture database; default is stdout")
    record.add_argument("--capture-turn-id", action="store_true", help="retain a hashed turn ID for effort matching")
    args = parser.parse_args()
    try:
        if args.command == "record-hook":
            normalized = normalize_hook_input(sys.stdin.buffer.read(MAX_RECORD_BYTES + 1),
                                              capture_turn_id=args.capture_turn_id)
            if args.spool is None:
                print(normalized)
            else:
                append_hook(args.spool, normalized)
            return
        if args.summary and args.source != "claude-code":
            parser.error("--summary requires --source claude-code")
        result = preview(args.source, args.input, args.start, args.end)
    except (OSError, sqlite3.Error):
        parser.error("unable to access the selected source or capture store")
    except ValueError as exc:
        parser.error(str(exc))
    if args.summary:
        print(claude_summary(result))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
