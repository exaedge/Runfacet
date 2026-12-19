from __future__ import annotations

import builtins
import json
import os
from pathlib import Path
import sys

import pytest

from agent_usage_insights.conversation_health import HealthCall
import agent_usage_insights.task_report as task_report


def _usage(input_tokens: int, output_tokens: int, cached: int = 0) -> dict[str, int]:
    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": cached,
        "output_tokens": output_tokens,
        "reasoning_tokens": 0,
    }


def _write_session(root: Path, filename: str, task_id: str, *, partial: bool = False) -> Path:
    records: list[dict[str, object]] = [
        {"timestamp": "2026-09-22T00:00:00Z", "type": "session_meta", "payload": {"id": task_id, "cwd": "/private/synthetic"}},
        {"timestamp": "2026-09-22T00:01:00Z", "type": "turn_context", "payload": {"model": "gpt-5.6-luna", "effort": "medium", "cwd": "/private/synthetic"}},
    ]
    for index, usage in enumerate((_usage(10, 5, 2), _usage(20, 10, 3), _usage(15, 0, 1)), start=2):
        records.append({
            "timestamp": f"2026-09-22T00:{index:02d}:00Z",
            "type": "event_msg",
            "payload": {"type": "token_count", "info": {"last_token_usage": usage}},
            "prompt": "RAW_SYNTHETIC_PROMPT_MUST_NOT_APPEAR",
            "response": "RAW_SYNTHETIC_RESPONSE_MUST_NOT_APPEAR",
        })
    records.append({"timestamp": "2026-09-22T00:06:00Z", "type": "compacted", "payload": {}})
    if partial:
        records.append({"timestamp": "2026-09-22T00:07:00Z", "type": "unknown", "payload": {"raw": "RAW_SYNTHETIC_UNKNOWN"}})
    path = root / filename
    text = "\n".join(json.dumps(record) for record in records) + "\n"
    if partial:
        text += "{malformed json\n"
    path.write_text(text, encoding="utf-8")
    return path


def _set_mtime(path: Path, seconds: int) -> None:
    os.utime(path, ns=(seconds * 1_000_000_000, seconds * 1_000_000_000))


def _strict_call(task_id: str, index: int, *, cached: int | None = 2) -> dict[str, object]:
    usage: dict[str, int] = {"input_tokens": 10 * index, "output_tokens": index}
    if cached is not None:
        usage["cached_input_tokens"] = cached
    return {
        "timestamp": f"2026-09-22T00:{index + 1:02d}:00Z",
        "type": "token_usage_record",
        "payload": {
            "thread_id": task_id, "session_id": "session-a", "turn_id": f"turn-{index}",
            "root_turn_id": "turn-root", "response_id": f"response-{index}", "usage": usage,
            "prompt": "DO_NOT_RETURN_SYNTHETIC_PROMPT",
        },
    }


def _write_health_session(root: Path, filename: str, task_id: str,
                          calls: list[dict[str, object]], *, created_at: str | None = None) -> Path:
    meta: dict[str, object] = {"id": task_id, "cwd": "/synthetic/path"}
    if created_at is not None:
        meta["created_at"] = created_at
    rows: list[dict[str, object]] = [
        {"timestamp": "2026-09-22T00:00:00Z", "type": "session_meta", "payload": meta},
        {"timestamp": "2026-09-22T00:00:30Z", "type": "turn_context", "payload": {"model": "gpt-6-luna"}},
        {"timestamp": "2026-09-22T00:00:45Z", "type": "event_msg", "payload": {"type": "message"}},
        {"timestamp": "2026-09-22T00:00:50Z", "type": "response_item", "payload": {"type": "message"}},
        *calls,
        {"timestamp": "2026-09-22T00:08:00Z", "type": "compacted", "payload": {}},
    ]
    path = root / filename
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return path


def test_report_is_target_scoped_and_contains_only_fixed_metadata(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    _write_session(root, "target.jsonl", "task-target")
    _write_session(root, "other.jsonl", "task-other")

    report = task_report.report_for_task(root, "task-target", observed_at="2026-09-22T01:00:00Z")

    assert report["schema"] == "agent_usage_insights.task_report"
    assert report["version"] == 1
    assert report["task"] == {
        "id": "task-target",
        "observed_at": "2026-09-22T01:00:00Z",
        "model": "gpt-5.6-luna",
        "reasoning": "medium",
    }
    assert report["latest_completed_call"] == {
        "input_tokens": 15,
        "cached_input_tokens": 1,
        "output_tokens": 0,
        "total_tokens": 15,
    }
    assert report["recent_completed_calls"] == {
        "sample_size": 3,
        "median_total_tokens": 15,
        "max_total_tokens": 30,
        "trend": "flat",
    }
    assert report["compaction"] == {"count": 1, "latest_at": "2026-09-22T00:06:00Z"}
    encoded = json.dumps(report)
    assert "RAW_SYNTHETIC" not in encoded
    assert str(root) not in encoded


def test_partial_session_has_stable_quality_and_null_behavior(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    _write_session(root, "partial.jsonl", "task-partial", partial=True)

    report = task_report.report_for_task(root, "task-partial", observed_at="2026-09-22T01:00:00Z")

    assert report["quality"]["status"] == "partial"
    assert "malformed_record" in report["quality"]["reasons"]
    assert report["latest_completed_call"]["total_tokens"] == 15


def test_multiple_matching_sessions_are_aggregated_in_order_and_partial(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    _write_session(root, "target-old.jsonl", "task-target")
    later_records = [
        {"timestamp": "2026-09-22T00:10:00Z", "type": "session_meta", "payload": {"id": "task-target"}},
        {"timestamp": "2026-09-22T00:11:00Z", "type": "turn_context", "payload": {"model": "gpt-5.6-luna", "effort": "medium"}},
        {"timestamp": "2026-09-22T00:20:00Z", "type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": _usage(40, 0, 4)}}},
        {"timestamp": "2026-09-22T00:21:00Z", "type": "compacted", "payload": {}},
    ]
    (root / "target-new.jsonl").write_text(
        "\n".join(json.dumps(record) for record in later_records) + "\n{malformed json\n",
        encoding="utf-8",
    )
    _write_session(root, "other.jsonl", "task-other")

    report = task_report.report_for_task(root, "task-target", observed_at="2026-09-22T01:00:00Z")

    assert report["quality"]["status"] == "partial"
    assert report["quality"]["collection_limits"]["matched_sessions"] == 2
    assert report["latest_completed_call"] == {
        "input_tokens": 40,
        "cached_input_tokens": 4,
        "output_tokens": 0,
        "total_tokens": 40,
    }
    assert report["recent_completed_calls"] == {
        "sample_size": 4,
        "median_total_tokens": 22.5,
        "max_total_tokens": 40,
        "trend": "up",
    }
    assert report["compaction"] == {"count": 2, "latest_at": "2026-09-22T00:21:00Z"}
    assert "malformed_record" in report["quality"]["reasons"]


def test_recent_target_is_found_before_candidate_limit_and_remains_partial(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    target = _write_session(root, "00-target.jsonl", "task-target")
    other = root / "01-other.jsonl"
    other.write_text("{}\n", encoding="utf-8")
    unscanned = root / "02-unscanned.jsonl"
    unscanned.write_text(
        json.dumps({"type": "session_meta", "payload": {"id": "task-target"}}) + "\n",
        encoding="utf-8",
    )
    _set_mtime(target, 300)
    _set_mtime(other, 200)
    _set_mtime(unscanned, 100)
    monkeypatch.setattr(task_report, "MAX_CANDIDATE_FILES", 2)

    report = task_report.report_for_task(root, "task-target", observed_at="2026-09-22T01:00:00Z")

    assert report["quality"]["status"] == "partial"
    assert "candidate_file_limit" in report["quality"]["reasons"]
    assert report["quality"]["collection_limits"]["matched_sessions"] == 1


def test_unknown_task_is_non_content_and_returns_nonzero(tmp_path: Path, capsys) -> None:
    root = tmp_path / "sessions"
    root.mkdir()

    exit_code = task_report.main(["--task-id", "missing-task", "--source-root", str(root)])
    output = json.loads(capsys.readouterr().out)

    assert exit_code == 1
    assert output["quality"]["status"] == "not_found"
    assert output["latest_completed_call"]["total_tokens"] is None
    assert set(output) == {
        "schema", "version", "task", "latest_completed_call",
        "recent_completed_calls", "compaction", "quality",
    }


def test_cli_does_not_import_dashboard_or_pricing_paths(tmp_path: Path, monkeypatch, capsys) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    _write_session(root, "target.jsonl", "task-target")
    before = set(sys.modules)
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name in {"agent_usage_insights.app", "agent_usage_insights.service", "agent_usage_insights.pricing"}:
            raise AssertionError(f"forbidden import: {name}")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    assert task_report.main(["--task-id", "task-target", "--source-root", str(root)]) == 0
    capsys.readouterr()
    imported = set(sys.modules) - before
    assert not imported.intersection({"agent_usage_insights.app", "agent_usage_insights.service", "agent_usage_insights.pricing"})


def test_health_metadata_v3_counts_only_target_records_and_reports_elapsed_evidence(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    calls = [_strict_call("task-target", index) for index in range(1, 7)]
    _write_health_session(root, "target.jsonl", "task-target", calls,
                          created_at="2026-09-21T23:00:00Z")
    _write_health_session(root, "other.jsonl", "task-other", [_strict_call("task-other", 1)])

    report = task_report.health_metadata_report_for_task(
        root, "task-target", observed_at="2026-09-22T01:00:00Z"
    )

    assert report["schema"] == "agent_usage_insights.task_report.health_metadata"
    assert report["version"] == 3
    history = report["history_quantity"]
    assert history["record_counts"] == {
        "session_meta_records": 1, "turn_context_records": 1,
        "event_msg_records": 1, "response_item_records": 1,
        "token_usage_record_records": 6, "compacted_records": 1,
    }
    assert history["observed_token_usage_turn_id_count"] == 6
    assert history["unit"].startswith("allowlisted envelope records")
    elapsed = report["elapsed_time"]
    assert elapsed["created_at"] == "2026-09-21T23:00:00Z"
    assert elapsed["creation_source"] == "session_meta.payload.created_at"
    assert elapsed["elapsed_seconds"] == 7200
    assert elapsed["elapsed_semantics"] == "wall_clock_elapsed_not_active_runtime"
    call_usage = report["call_usage"]
    assert call_usage["latest_completed_call"] == {
        "observed_at": "2026-09-22T00:07:00Z", "input_tokens": 60,
        "cached_input_tokens": 2, "output_tokens": 6, "total_tokens": 66,
    }
    recent = call_usage["recent_completed_calls"]
    assert recent["call_sample_size"] == 5
    assert recent["metrics"]["input_tokens"]["max_sampled"] == 60
    assert recent["metrics"]["input_tokens"]["median"] is None
    assert recent["metrics"]["input_tokens"]["trend"] == "insufficient_data"
    assert recent["metrics"]["cached_input_tokens"]["sample_size"] == 5
    assert call_usage["coverage"] == "partial"
    assert report["health"]["compaction"]["known_count"] == 1
    assert report["availability"]["compaction"]["coverage"] == "partial"
    encoded = json.dumps(report)
    assert "DO_NOT_RETURN_SYNTHETIC_PROMPT" not in encoded
    assert "/synthetic/path" not in encoded


def test_health_metadata_nulls_unknown_creation_and_marks_partial_limit(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    _write_health_session(root, "target.jsonl", "task-target", [_strict_call("task-target", 1)])
    monkeypatch.setattr(task_report, "MAX_SESSION_RECORDS", 2)

    report = task_report.health_metadata_report_for_task(
        root, "task-target", observed_at="2026-09-22T01:00:00Z"
    )

    assert report["elapsed_time"]["created_at"] is None
    assert report["elapsed_time"]["elapsed_seconds"] is None
    assert "task_creation_time_not_observed" in report["elapsed_time"]["reasons"]
    assert "record_limit" in report["history_quantity"]["reasons"]
    assert report["history_quantity"]["coverage"] == "partial"
    assert report["call_usage"]["latest_completed_call"]["input_tokens"] == 10
    assert report["call_usage"]["coverage"] == "partial"
    assert report["availability"]["history_quantity"]["coverage"] == "partial"


def test_health_metadata_not_found_is_not_zero_and_v2_shape_stays_separate(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    missing = task_report.health_metadata_report_for_task(root, "missing-task", observed_at="2026-09-22T01:00:00Z")
    assert missing["quality"]["status"] == "not_found"
    assert missing["history_quantity"]["record_counts"] is None
    assert missing["elapsed_time"]["elapsed_seconds"] is None
    assert missing["call_usage"]["latest_completed_call"]["total_tokens"] is None
    assert missing["health"]["compaction"]["count"] is None

    path = _write_session(root, "legacy.jsonl", "task-v2")
    del path
    v2 = task_report.health_report_for_task(root, "task-v2", observed_at="2026-09-22T01:00:00Z")
    assert v2["schema"] == "agent_usage_insights.task_report.health"
    assert v2["version"] == 2
    assert set(v2) == {"schema", "version", "task", "health", "quality"}


def test_health_metadata_cli_is_explicit_and_mutually_exclusive_with_health(tmp_path: Path, capsys) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    _write_health_session(root, "target.jsonl", "task-target", [_strict_call("task-target", 1)])

    assert task_report.main([
        "--health-metadata", "--task-id", "task-target", "--source-root", str(root)
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["version"] == 3
    assert result["schema"] == "agent_usage_insights.task_report.health_metadata"

    with pytest.raises(SystemExit) as error:
        task_report.main([
            "--health", "--health-metadata", "--task-id", "task-target", "--source-root", str(root)
        ])
    assert error.value.code == 2


def test_health_metadata_future_creation_is_null_with_reason(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    _write_health_session(root, "target.jsonl", "task-target", [_strict_call("task-target", 1)],
                          created_at="2030-01-01T02:00:00Z")
    result = task_report.health_metadata_report_for_task(
        root, "task-target", observed_at="2030-01-01T01:00:00Z"
    )
    elapsed = result["elapsed_time"]
    assert elapsed["created_at"] is None
    assert elapsed["elapsed_seconds"] is None
    assert "creation_after_observation_or_invalid_observation" in elapsed["reasons"]


def test_health_metadata_discovery_record_limit_does_not_claim_not_found(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    noise = [{"timestamp": "2026-09-22T00:00:00Z", "type": "event_msg", "payload": {"type": "noise"}} for _ in range(4)]
    (root / "bounded.jsonl").write_text("\n".join(json.dumps(row) for row in noise) + "\n")
    monkeypatch.setattr(task_report, "MAX_DISCOVERY_RECORDS", 2)
    result = task_report.health_metadata_report_for_task(
        root, "task-not-seen", observed_at="2026-09-22T01:00:00Z"
    )
    assert result["quality"]["status"] == "partial"
    assert result["history_quantity"]["record_counts"] is None
    assert "discovery_record_limit" in result["history_quantity"]["reasons"]


def test_health_metadata_discovery_limit_invalidates_compaction_certainty_but_not_v2(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    _write_health_session(root, "matched.jsonl", "task-limited", [_strict_call("task-limited", 1)])
    noise = [{"timestamp": "2026-09-22T00:00:00Z", "type": "event_msg", "payload": {"type": "noise"}} for _ in range(4)]
    (root / "unmatched.jsonl").write_text("\n".join(json.dumps(row) for row in noise) + "\n")
    monkeypatch.setattr(task_report, "MAX_DISCOVERY_RECORDS", 2)
    original_loader = task_report.session_and_health_from_jsonl

    def complete_loader(path: Path, *, source_root: Path):
        from dataclasses import replace
        session, source = original_loader(path, source_root=source_root)
        if source is not None:
            source = replace(
                source, producer_coverage="complete", usage_coverage="complete",
                compaction_coverage="complete", usage_reasons=(), compaction_reasons=(),
            )
        return session, source

    monkeypatch.setattr(task_report, "session_and_health_from_jsonl", complete_loader)

    v2 = task_report.health_report_for_task(root, "task-limited", observed_at="2026-09-22T01:00:00Z")
    v3 = task_report.health_metadata_report_for_task(root, "task-limited", observed_at="2026-09-22T01:00:00Z")

    assert v2["health"]["compaction"]["coverage"] == "complete"
    assert v2["health"]["compaction"]["count"] == 1
    assert v3["health"]["compaction"]["coverage"] == "partial"
    assert v3["health"]["compaction"]["count"] is None
    assert v3["health"]["compaction"]["known_count"] == 1
    assert "discovery_record_limit" in v3["health"]["compaction"]["reasons"]
    assert v3["availability"]["compaction"]["coverage"] == "partial"


def test_history_counting_respects_active_session_owner(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    rows = [
        {"timestamp": "2026-09-22T00:00:00Z", "type": "session_meta", "payload": {"id": "synthetic-task"}},
        {"timestamp": "2026-09-22T00:01:00Z", "type": "session_meta", "payload": {"id": "foreign-task", "created_at": "2026-09-21T00:00:00Z"}},
        {"timestamp": "2026-09-22T00:02:00Z", "type": "response_item", "payload": {"type": "message"}},
    ]
    (root / "mixed.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n")

    report = task_report.health_metadata_report_for_task(
        root, "synthetic-task", observed_at="2026-09-22T01:00:00Z"
    )

    history = report["history_quantity"]
    assert history["record_counts"]["session_meta_records"] == 1
    assert history["record_counts"]["response_item_records"] == 0
    assert "thread_ownership_mismatch" in history["reasons"]
    assert report["elapsed_time"]["created_at"] is None
    assert report["elapsed_time"]["elapsed_seconds"] is None


def test_health_metadata_ambiguous_latest_and_invalid_cache_remain_unverified(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    first = _strict_call("task-target", 1)
    second = _strict_call("task-target", 1)
    first["payload"]["response_id"] = "response-a"
    second["payload"]["response_id"] = "response-b"
    # Separate files provide no ordinal link; identical timestamps make latest ambiguous.
    first["timestamp"] = second["timestamp"] = "2026-09-22T00:02:00Z"
    _write_health_session(root, "a.jsonl", "task-target", [first])
    _write_health_session(root, "b.jsonl", "task-target", [second])

    report = task_report.health_metadata_report_for_task(
        root, "task-target", observed_at="2026-09-22T01:00:00Z"
    )
    assert report["call_usage"]["latest_completed_call"]["observed_at"] is None
    assert report["call_usage"]["latest_completed_call"]["input_tokens"] is None
    assert report["call_usage"]["recent_completed_calls"]["metrics"]["input_tokens"]["max_sampled"] is None
    assert "ambiguous_cross_source_order" in report["call_usage"]["reasons"]

    invalid = _strict_call("task-invalid-cache", 1)
    invalid["payload"]["usage"]["cached_input_tokens"] = "invalid"
    _write_health_session(root, "invalid.jsonl", "task-invalid-cache", [invalid])
    invalid_report = task_report.health_metadata_report_for_task(
        root, "task-invalid-cache", observed_at="2026-09-22T01:00:00Z"
    )
    invalid_call = invalid_report["call_usage"]
    assert invalid_call["latest_completed_call"]["input_tokens"] == 10
    assert invalid_call["latest_completed_call"]["cached_input_tokens"] is None
    cached = invalid_call["recent_completed_calls"]["metrics"]["cached_input_tokens"]
    assert cached["coverage"] == "partial"
    assert "cached_input_value_invalid" in cached["reasons"]


def test_cache_conflict_is_local_to_v3_call_usage_without_changing_v2(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    first = _strict_call("task-cache-conflict", 1, cached=2)
    second = _strict_call("task-cache-conflict", 1, cached=3)
    for row in (first, second):
        row["timestamp"] = "2026-09-22T00:02:00Z"
        row["payload"]["response_id"] = "response-shared"
    _write_health_session(root, "a.jsonl", "task-cache-conflict", [first])
    _write_health_session(root, "b.jsonl", "task-cache-conflict", [second])

    v2 = task_report.health_report_for_task(
        root, "task-cache-conflict", observed_at="2026-09-22T01:00:00Z"
    )
    v3 = task_report.health_metadata_report_for_task(
        root, "task-cache-conflict", observed_at="2026-09-22T01:00:00Z"
    )

    assert v2["health"]["recent_calls"]["sample_size"] == 1
    assert v3["call_usage"]["recent_completed_calls"]["call_sample_size"] == 0
    assert v3["call_usage"]["latest_completed_call"]["total_tokens"] is None
    assert "response_identity_conflict" in v3["call_usage"]["reasons"]


@pytest.mark.parametrize(
    ("first_name", "second_name", "second_cache", "expected_reason"),
    [
        ("a.jsonl", "z.jsonl", "missing", "cached_input_value_missing"),
        ("z.jsonl", "a.jsonl", "missing", "cached_input_value_missing"),
        ("a.jsonl", "z.jsonl", "invalid", "cached_input_value_invalid"),
        ("z.jsonl", "a.jsonl", "invalid", "cached_input_value_invalid"),
    ],
)
def test_duplicate_cache_evidence_is_source_order_independent(
    tmp_path: Path, first_name: str, second_name: str, second_cache: str, expected_reason: str
) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    known = _strict_call("task-cache-duplicate", 1, cached=3)
    other = _strict_call("task-cache-duplicate", 1, cached=3)
    for row in (known, other):
        row["timestamp"] = "2026-09-22T00:02:00Z"
        row["payload"]["response_id"] = "response-duplicate"
    if second_cache == "missing":
        del other["payload"]["usage"]["cached_input_tokens"]
    else:
        other["payload"]["usage"]["cached_input_tokens"] = "invalid"
    _write_health_session(root, first_name, "task-cache-duplicate", [known])
    _write_health_session(root, second_name, "task-cache-duplicate", [other])

    report = task_report.health_metadata_report_for_task(
        root, "task-cache-duplicate", observed_at="2026-09-22T01:00:00Z"
    )

    call_usage = report["call_usage"]
    assert call_usage["recent_completed_calls"]["call_sample_size"] == 1
    metric = call_usage["recent_completed_calls"]["metrics"]["cached_input_tokens"]
    assert metric["sample_size"] == 0
    assert metric["coverage"] == "partial"
    assert expected_reason in metric["reasons"]
    assert call_usage["latest_completed_call"]["cached_input_tokens"] is None


def test_complete_health_metric_statistics_are_independent_by_token_field() -> None:
    calls = [
        HealthCall("source", index, "task", "session", f"turn-{index}", "root",
                   f"response-{index}", f"2030-01-01T00:0{index}:00Z",
                   input_tokens, output_tokens, cached)
        for index, (input_tokens, output_tokens, cached) in enumerate(
            ((10, 1, 2), (20, 3, 4), (30, 5, 6)), start=1
        )
    ]
    expected = {
        "input_tokens": (20, 30),
        "cached_input_tokens": (4, 6),
        "output_tokens": (3, 5),
        "total_tokens": (23, 35),
    }
    for field, (median_value, maximum) in expected.items():
        summary = task_report._field_call_stats(calls, field, "complete", [], window_resolved=True)
        assert summary["sample_size"] == 3
        assert summary["median"] == median_value
        assert summary["max_sampled"] == maximum
        assert summary["trend"] == "up"
