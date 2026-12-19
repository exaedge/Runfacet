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
    if source not in {"session-jsonl", "codex-hook"}:
        raise ValueError("unknown preview source")
    if source == "session-jsonl" and (path.is_symlink() or not path.is_dir()):
        raise ValueError("expected a sessions directory")
    with TemporaryDirectory(prefix="runfacet-source-preview-") as directory:
        store = UsageStore(Path(directory) / "preview.sqlite3")
        service = HookPreviewService(store, path) if source == "codex-hook" else PreviewService(store, path)
        view = service.snapshot(start=start, end=end, limit="all", include_breakdown_variants=True)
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    compare = commands.add_parser("preview", help="summarize one selected source")
    compare.add_argument("--source", required=True, choices=("session-jsonl", "codex-hook"))
    compare.add_argument("--input", required=True, type=Path, help="fixture directory or Hook NDJSON file")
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
        result = preview(args.source, args.input, args.start, args.end)
    except (OSError, sqlite3.Error):
        parser.error("unable to access the selected source or capture store")
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
