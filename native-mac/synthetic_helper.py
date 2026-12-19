"""Fixed synthetic Compact snapshot over stdout. No server or user-source inputs."""

from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory

# The bundle passes -I. Use only the adjacent copy of the existing aggregator.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent_usage_insights.service import UsageService
from agent_usage_insights.store import UsageStore


def write_fixture(root: Path, now: datetime) -> None:
    root.mkdir()
    anchor = now.replace(minute=0, second=0, microsecond=0)
    projects = (
        ("Atlas", "gpt-6.1-terra", 34_000, 6_000),
        ("Cedar", "unpriced-synthetic", 23_000, 5_000),
        ("Harbor", "gpt-6-luna", 11_000, 3_000),
        ("Pine", "gpt-6.1-sol", 1_000, 500),
    )
    for index, (project, model, inputs, outputs) in enumerate(projects, 1):
        thread = f"00000000-0000-4000-8000-{index:012d}"
        cwd = f"/synthetic/{project}"
        started = anchor - timedelta(minutes=40 + index)
        usage = {"input_tokens": inputs, "cached_input_tokens": inputs // 4,
                 "output_tokens": outputs, "reasoning_tokens": outputs // 5}
        records = (
            ("session_meta", {"id": thread, "cwd": cwd}),
            ("turn_context", {"model": model, "cwd": cwd}),
            ("event_msg", {"type": "token_count", "info": {"total_token_usage": usage}}),
        )
        with (root / f"{thread}.jsonl").open("w", encoding="utf-8") as stream:
            for offset, (kind, payload) in enumerate(records):
                stamp = started + timedelta(seconds=offset)
                print(json.dumps({"timestamp": stamp.isoformat(), "type": kind, "payload": payload}), file=stream)


def compact_snapshot() -> dict[str, object]:
    with TemporaryDirectory(prefix="aui-synthetic-helper-") as directory:
        workspace = Path(directory)
        sessions = workspace / "sessions"
        write_fixture(sessions, datetime.now(UTC))
        service = UsageService(UsageStore(workspace / "usage.sqlite3"), sessions)
        service.refresh()
        snapshot = service.snapshot(period="3h", metric="tokens", breakdown="project", series_breakdown="project")
        compact = {key: snapshot[key] for key in (
            "snapshot_id", "generated_at", "source_status", "currency", "priced_coverage",
            "breakdown", "series_breakdown", "filter_options", "stats",
        )}
        # Compact uses the group order for colors and does not render the timeline.
        compact["series_groups"] = [
            {key: group[key] for key in ("key", "label", "tokens")}
            for group in snapshot["series_groups"]
        ]
        return compact


if __name__ == "__main__":
    if sys.argv[1:] == ["crash"]:
        os.kill(os.getpid(), signal.SIGKILL)
    if sys.argv[1:] != ["snapshot"]:
        raise SystemExit(2)
    print(json.dumps(compact_snapshot(), allow_nan=False, separators=(",", ":")))
