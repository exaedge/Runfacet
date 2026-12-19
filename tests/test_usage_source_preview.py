from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import subprocess
import sys

import pytest

from agent_usage_insights.usage_source_preview import preview


FIXTURES = Path(__file__).parent / "fixtures" / "usage-source-preview"
START = "2026-11-30T12:00:00Z"
END = "2026-11-30T13:00:00Z"


def hook_records() -> list[dict]:
    return [json.loads(line) for line in (FIXTURES / "hook.ndjson").read_text().splitlines()]


def write_hook(path: Path, records: list[dict]) -> Path:
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    return path


def test_source_switch_reuses_runfacet_period_totals_costs_and_breakdowns(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "preview.jsonl").write_bytes((FIXTURES / "session.ndjson").read_bytes())
    legacy = preview("session-jsonl", sessions, START, END)
    hook = preview("codex-hook", FIXTURES / "hook.ndjson", START, END)
    assert legacy["source"] == "session-jsonl"
    assert hook["source"] == "codex-hook"
    assert legacy["stats"]["total_tokens"] == hook["stats"]["total_tokens"] == 220
    assert legacy["stats"]["cache_hit_rate"] == hook["stats"]["cache_hit_rate"] == 50 / 140
    assert legacy["stats"]["estimated_cost"] == hook["stats"]["estimated_cost"] > 0
    assert legacy["token_counters"] == hook["token_counters"] == {
        "input_tokens": 140, "cached_input_tokens": 50, "cache_write_tokens": 10,
        "output_tokens": 80, "reasoning_tokens": 7,
    }
    assert legacy["series"] == hook["series"]
    assert legacy["breakdown"]["project"] == hook["breakdown"]["project"]
    assert legacy["breakdown"]["model"] == hook["breakdown"]["model"]
    assert hook["breakdown"]["project"][0]["key"] == "Atlas"
    assert hook["breakdown"]["model_reasoning"][0]["key"] == "gpt-5.6-sol · unknown"
    assert hook["hook_coverage"]["attempts_without_usage"] == 1
    assert hook["hook_coverage"]["population_coverage"] == "unknown"
    assert hook["stats"]["incomplete_sessions"] is None
    serialized = json.dumps(hook)
    for private in ("synthetic-thread", "synthetic-session", "/synthetic/", "synthetic-content-must-not-leak"):
        assert private not in serialized


def test_attempt_identity_retry_model_switch_compaction_and_subagent(tmp_path: Path) -> None:
    records = hook_records()
    replay = deepcopy(records[0])
    replay["observed_at"] = "2026-11-30T12:30:00Z"
    records.insert(0, replay)
    compaction = deepcopy(records[-1])
    compaction["event"].update(kind="background_compaction", request_id="compaction",
                               model="unknown-provider-model", status="failed", attempt_number=1)
    records.append(compaction)
    child = deepcopy(records[-2])
    child["event"].update(thread_id="synthetic-child", agent_type="explorer",
                          request_id="child-request", cwd="/synthetic/private/Cedar")
    records.append(child)
    path = write_hook(tmp_path / "events.ndjson", records)
    original = path.read_bytes()
    result = preview("codex-hook", path, START, END)
    assert path.read_bytes() == original
    assert result["stats"]["total_tokens"] == 420
    assert result["stats"]["priced_tokens"] == 320
    assert result["stats"]["sessions"] == 1
    assert result["hook_coverage"] == {
        "observed_attempts": 5, "attempts_with_usage": 4, "attempts_without_usage": 1,
        "threads_with_usage": 2, "observed_statuses": {"completed": 3, "failed": 2},
        "tokens_by_request_kind": {"sampling": 320, "background_compaction": 100},
        "population_coverage": "unknown",
    }
    assert {row["key"]: row["tokens"] for row in result["breakdown"]["project"]} == {
        "Atlas": 320, "Cedar": 100,
    }
    assert {row["key"]: row["tokens"] for row in result["breakdown"]["model"]} == {
        "gpt-5.6-sol": 320, "unknown-provider-model": 100,
    }
    assert preview("codex-hook", path, START, "2026-11-30T12:05:00Z")["stats"]["total_tokens"] == 120


def test_inconsistent_replay_and_counter_mismatch_fail_closed(tmp_path: Path) -> None:
    records = hook_records()
    conflict = deepcopy(records[0])
    conflict["event"]["model"] = "different-model"
    path = write_hook(tmp_path / "events.ndjson", [*records, conflict])
    with pytest.raises(ValueError, match="conflicting records"):
        preview("codex-hook", path, START, END)
    records[0]["event"]["token_usage"]["total_tokens"] += 1
    write_hook(path, records)
    with pytest.raises(ValueError, match="total differs"):
        preview("codex-hook", path, START, END)


def test_record_hook_cli_outputs_replayable_allowlist_only(tmp_path: Path) -> None:
    event = hook_records()[0]["event"]
    event.update(error="private-error", response_id="private-response-id", prompt="private-prompt")
    now = datetime.now(UTC)
    capture = subprocess.run(
        [sys.executable, "-m", "agent_usage_insights.usage_source_preview", "record-hook"],
        input=json.dumps(event), capture_output=True, check=True, text=True,
    )
    for private in ("private-", "synthetic-turn", "synthetic-session", "synthetic-thread",
                    "synthetic-request-a", "/synthetic/"):
        assert private not in capture.stdout
    assert json.loads(capture.stdout)["event"]["cwd"] == "Atlas"
    path = tmp_path / "captured.ndjson"
    path.write_text(capture.stdout)
    report = preview("codex-hook", path, (now - timedelta(seconds=5)).isoformat(), datetime.now(UTC).isoformat())
    assert report["stats"]["total_tokens"] == 120
