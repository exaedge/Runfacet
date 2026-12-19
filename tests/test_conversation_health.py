from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import time
import pytest

from agent_usage_insights.adapter import session_and_health_from_jsonl
from agent_usage_insights.conversation_health import (
    HealthCall,
    HealthCompaction,
    HealthSource,
    _deduplicate_calls,
    _ordered_calls,
    descendant_ids,
    normalize_record,
    summarize_all_descendant_compactions,
    summarize_descendant_compactions,
    summarize_health,
)
from agent_usage_insights.service import UsageService
from agent_usage_insights.store import UsageStore
from agent_usage_insights.task_report import health_report_for_task, main as task_report_main, report_for_task

FIXTURE = Path(__file__).parent / "fixtures" / "conversation-health-unit1.json"


def _fixture_sources(case: dict[str, object]) -> list[HealthSource]:
    flags = case["collection"]
    per_owner = flags.get("per_owner", {})
    sources: list[HealthSource] = []
    for item in case["sources"]:
        owner = item["owner_thread_id"]
        calls: list[HealthCall] = []
        compactions: list[HealthCompaction] = []
        usage_reasons: set[str] = set()
        compaction_reasons: set[str] = set()
        for ordinal, record in enumerate(item["records"]):
            call, compaction, reason = normalize_record(
                item["source_key"], ordinal, record["type"],
                record.get("timestamp"), record["payload"],
            )
            if call is not None:
                calls.append(call)
            if compaction is not None:
                compactions.append(HealthCompaction(compaction.source_key,
                    compaction.ordinal, compaction.thread_id or owner,
                    compaction.observed_at))
            if reason:
                (usage_reasons if record["type"] == "token_usage_record" else compaction_reasons).add(reason)
        owner_coverage = per_owner.get(owner)
        no_limits = not flags.get("source_scan_limit_hit") and not flags.get("record_limit_hit") and not flags.get("read_errors")
        producer_complete = flags.get("producer_coverage") == "complete"
        explicitly_complete = owner_coverage == "complete" or (
            flags.get("declared_sources_complete") and producer_complete and no_limits
        )
        if calls and not explicitly_complete:
            usage_coverage = "partial"
            usage_reasons.add("producer_coverage_unknown" if flags.get("producer_coverage") == "unknown" else "source_set_incomplete")
        elif explicitly_complete and not usage_reasons:
            usage_coverage = "complete"
        elif usage_reasons or not no_limits:
            usage_coverage = "partial"
        else:
            usage_coverage = "unknown"
        if compactions and not explicitly_complete:
            compaction_coverage = "partial"
            compaction_reasons.add("producer_coverage_unknown")
        elif explicitly_complete and not compaction_reasons:
            compaction_coverage = "complete"
        elif compaction_reasons or not no_limits:
            compaction_coverage = "partial"
        else:
            compaction_coverage = "unknown"
        if flags.get("completion_without_usage"):
            usage_coverage = "partial"
            usage_reasons.add("completion_without_usage")
        sources.append(HealthSource(
            source_key=item["source_key"], thread_id=owner,
            parent_thread_id=item.get("parent_thread_id"), calls=tuple(calls),
            compactions=tuple(compactions),
            producer_coverage=flags.get("producer_coverage", "unknown"),
            usage_coverage=usage_coverage, compaction_coverage=compaction_coverage,
            usage_reasons=tuple(sorted(usage_reasons)),
            compaction_reasons=tuple(sorted(compaction_reasons)),
        ))
    return sources


def _summary(sources: list[HealthSource], owner: str,
             case: dict[str, object]) -> dict[str, object]:
    flags = case["collection"]
    complete = flags.get("declared_sources_complete", False)
    if flags.get("per_owner", {}).get(owner) == "complete":
        complete = True
    return summarize_health(sources, owner,
        declared_source_set_complete=complete,
        collection_reasons=("source_scan_limit",) if flags.get("source_scan_limit_hit") else ())


def test_all_unit1_golden_cases_are_consumed_by_shared_resolver() -> None:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert fixture["fixture_version"] == 2
    assert len(fixture["cases"]) == 14
    observed_ids: set[str] = set()
    for case in fixture["cases"]:
        sources = _fixture_sources(case)
        expected = case["expected"]
        owner = case["sources"][0]["owner_thread_id"]
        observed_ids.add(case["id"])
        result = _summary(sources, owner, case)
        recent_expected = expected.get("recent_calls")
        if isinstance(recent_expected, dict):
            recent = result["recent_calls"]
            for key in ("sample_size", "median_total_tokens", "trend", "coverage", "latest_call_at"):
                if key in recent_expected:
                    assert recent[key] == recent_expected[key], (case["id"], key, recent[key])
        if case["id"] == "latest-five-multi-call-turn":
            calls, reasons, occurrences = _deduplicate_calls(sources, owner)
            assert not reasons
            ordered, ambiguous = _ordered_calls(calls, occurrences)
            assert not ambiguous
            assert [call.response_id for call in ordered[-5:]] == expected["recent_calls"]["eligible_ids"]
        if case["id"] == "even-fractional-median":
            assert result["recent_calls"]["median_total_tokens"] == 10.5
        if case["id"] == "trend-flat-and-down":
            flat = _summary(sources, "flat-thread", case)["recent_calls"]
            down = _summary(sources, "down-thread", case)["recent_calls"]
            assert flat["trend"] == expected["recent_calls"]["flat_first_five"]
            assert down["trend"] == expected["recent_calls"]["down_last_three"]
        if case["id"] == "single-and-empty-complete":
            single = _summary(sources, "t1", case)["recent_calls"]
            empty = _summary(sources, "t2", case)["recent_calls"]
            assert single["median_total_tokens"] == expected["t1"]["recent_calls"]["median_total_tokens"]
            assert single["trend"] == expected["t1"]["recent_calls"]["trend"]
            assert empty["sample_size"] == 0 and empty["median_total_tokens"] is None
            assert empty["coverage"] == "complete"
        if case["id"] == "inflight-excluded":
            calls, _, occurrences = _deduplicate_calls(sources, owner)
            ordered, ambiguous = _ordered_calls(calls, occurrences)
            assert not ambiguous
            assert [call.response_id for call in ordered] == expected["recent_calls"]["eligible_ids"]
        if case["id"] == "resumed-dedup-b-to-f-repeat-stable":
            calls, _, occurrences = _deduplicate_calls(sources, owner)
            ordered, ambiguous = _ordered_calls(calls, occurrences)
            assert not ambiguous
            assert [call.response_id for call in ordered[-5:]] == expected["recent_calls"]["eligible_ids"]
            assert len(ordered) == len(expected["recent_calls"]["unique_ids"])
        if case["id"] == "same-time-distinct-cross-source-order-unknown":
            assert result["recent_calls"]["coverage"] == "partial"
            assert result["recent_calls"]["median_total_tokens"] is None
            assert result["recent_calls"]["trend"] == "insufficient_data"
        if case["id"] == "response-id-conflicting-usage":
            assert result["recent_calls"]["coverage"] == "partial"
            assert result["recent_calls"]["median_total_tokens"] is None
        if case["id"] == "child-owner-separated-from-parent":
            child = _summary(sources, "child", case)["recent_calls"]
            parent = _summary(sources, "parent", case)["recent_calls"]
            assert child["sample_size"] == 1
            assert parent["sample_size"] == 0
        if case["id"] == "compaction-cross-source-identity-unverified":
            compact = result["compaction"]
            assert compact["coverage"] == "partial" and compact["count"] is None
            assert compact["known_count"] == 1
            observed = sum(record["type"] == "compacted" for source in case["sources"] for record in source["records"])
            assert observed == expected["compaction"]["observed_marker_count"]
        if case["id"] == "parent-zero-child-known-two-other-unknown":
            child = summarize_descendant_compactions("parent", sources,
                {"child-a": "parent", "child-b": "parent"}, population_complete=False)
            assert result["compaction"]["coverage"] == "complete"
            assert result["compaction"]["count"] == 0
            assert child["coverage"] == "partial" and child["known_count"] == 2
        if case["id"] == "limits-no-evidence-and-known-empty":
            assert result["recent_calls"]["coverage"] == "partial"
            assert result["compaction"]["coverage"] == "partial"
        if case["id"] == "no-usage-or-compaction-evidence":
            assert result["recent_calls"]["coverage"] == "unknown"
            assert result["recent_calls"]["median_total_tokens"] is None
            assert result["compaction"]["coverage"] == "unknown"
    assert len(observed_ids) == 14


def test_partial_or_unknown_usage_never_emits_definitive_median_or_trend() -> None:
    call, _, error = normalize_record("s", 0, "token_usage_record", "2030-01-01T00:00:00Z", {
        "thread_id": "t", "response_id": "r", "session_id": "ss", "turn_id": "tu",
        "root_turn_id": "tu", "usage": {"input_tokens": 8, "output_tokens": 2},
    })
    assert call is not None and error is None
    for coverage in ("partial", "unknown"):
        source = HealthSource("s", "t", None, (call,), producer_coverage="unknown",
            usage_coverage=coverage, compaction_coverage="unknown")
        result = summarize_health([source], "t", declared_source_set_complete=True)["recent_calls"]
        assert result["median_total_tokens"] is None
        assert result["trend"] == "insufficient_data"
        assert "response_ids" not in result


def test_source_ordinal_wins_over_timestamp_regression_and_cross_file_ties_partial() -> None:
    def call(source: str, ordinal: int, response: str, at: str, total: int) -> HealthCall:
        return HealthCall(source, ordinal, "t", "ss", f"tu-{response}",
                          f"tu-{response}", response, at, total, 0)
    first = call("a", 1, "a1", "2030-01-01T00:00:02Z", 10)
    second = call("a", 2, "a2", "2030-01-01T00:00:01Z", 30)
    other = call("b", 1, "b1", "2030-01-01T00:00:01.500000Z", 20)
    sources = [
        HealthSource("a", "t", None, (first, second), usage_coverage="complete", compaction_coverage="complete"),
        HealthSource("b", "t", None, (other,), usage_coverage="complete", compaction_coverage="complete"),
    ]
    calls, _, occurrences = _deduplicate_calls(sources, "t")
    ordered, ambiguous = _ordered_calls(calls, occurrences)
    assert [item.response_id for item in ordered if item.source_key == "a"] == ["a1", "a2"]
    assert ambiguous
    summary = summarize_health(sources, "t", declared_source_set_complete=True)["recent_calls"]
    assert summary["coverage"] == "partial"
    assert summary["median_total_tokens"] is None
    assert summary["trend"] == "insufficient_data"


def test_exact_overlap_anchor_resolves_same_time_resume_order() -> None:
    at = "2030-01-01T00:00:00Z"
    a = HealthCall("a", 1, "t", "ss", "ta", "ta", "A", at, 10, 0)
    ab = HealthCall("a", 2, "t", "ss", "tb", "tb", "B", at, 20, 0)
    bb = HealthCall("b", 1, "t", "ss", "tb", "tb", "B", at, 20, 0)
    c = HealthCall("b", 2, "t", "ss", "tc", "tc", "C", at, 30, 0)
    sources = [
        HealthSource("a", "t", None, (a, ab), usage_coverage="complete", compaction_coverage="complete"),
        HealthSource("b", "t", None, (bb, c), usage_coverage="complete", compaction_coverage="complete"),
    ]
    calls, reasons, occurrences = _deduplicate_calls(sources, "t")
    assert not reasons
    ordered, ambiguous = _ordered_calls(calls, occurrences)
    assert [item.response_id for item in ordered] == ["A", "B", "C"]
    assert not ambiguous
    summary = summarize_health(sources, "t", declared_source_set_complete=True)["recent_calls"]
    assert summary["coverage"] == "complete" and summary["trend"] == "up"


def test_fractional_utc_instants_are_compared_as_datetimes() -> None:
    integer = HealthCall("a", 1, "t", "ss", "ta", "ta", "A",
                         "2030-01-01T00:00:00Z", 10, 0)
    fractional = HealthCall("b", 1, "t", "ss", "tb", "tb", "B",
                            "2030-01-01T00:00:00.100000Z", 20, 0)
    sources = [
        HealthSource("a", "t", None, (integer,), usage_coverage="complete"),
        HealthSource("b", "t", None, (fractional,), usage_coverage="complete"),
    ]
    calls, _, occurrences = _deduplicate_calls(sources, "t")
    ordered, ambiguous = _ordered_calls(calls, occurrences)
    assert [call.response_id for call in ordered] == ["A", "B"]
    assert not ambiguous


def test_batch_descendant_summary_compares_offset_timestamps_and_scales() -> None:
    sources = [
        HealthSource("a", "a", "root", compactions=(HealthCompaction(
            "a", 1, "a", "2030-01-01T00:00:00Z"),), compaction_coverage="complete"),
        HealthSource("b", "b", "root", compactions=(HealthCompaction(
            "b", 1, "b", "2030-01-01T01:00:00.100000+01:00"),), compaction_coverage="complete"),
    ]
    own = {owner: summarize_health([source], owner, declared_source_set_complete=True)
           for owner, source in (("a", sources[0]), ("b", sources[1]))}
    summary = summarize_all_descendant_compactions(
        sources, {"a": "root", "b": "root"}, own, population_complete=True)
    assert summary["root"]["count"] == 2
    assert summary["root"]["latest_at"] == "2030-01-01T00:00:00.100000Z"

    size = 1_000
    deep_sources = [HealthSource(
        f"n{i}", f"n{i}", "root" if i == 0 else f"n{i-1}",
        compactions=(HealthCompaction(f"n{i}", 1, f"n{i}", "2030-01-01T00:00:00Z"),),
        compaction_coverage="complete") for i in range(size)]
    deep_parents = {source.thread_id: source.parent_thread_id for source in deep_sources}
    deep_own = {source.thread_id: summarize_health(
        [source], source.thread_id, declared_source_set_complete=True) for source in deep_sources}
    batched = summarize_all_descendant_compactions(
        deep_sources, deep_parents, deep_own, population_complete=True)
    assert len(batched) == size + 1
    assert all(batched[f"n{i}"]["count"] == size - i - 1 for i in range(size))

    cycle_sources = [HealthSource(
        f"c{i}", f"c{i}", f"c{(i + 1) % size}",
        compactions=(HealthCompaction(f"c{i}", 1, f"c{i}", "2030-01-01T00:00:00Z"),),
        compaction_coverage="complete") for i in range(size)]
    cycle_parents = {source.thread_id: source.parent_thread_id for source in cycle_sources}
    cycle_own = {source.thread_id: summarize_health(
        [source], source.thread_id, declared_source_set_complete=True) for source in cycle_sources}
    cycle_summary = summarize_all_descendant_compactions(
        cycle_sources, cycle_parents, cycle_own, population_complete=True)
    assert len(cycle_summary) == size
    assert all(cycle_summary[f"c{i}"]["coverage"] == "partial" for i in range(size))


def test_ready_heap_equal_time_away_from_root_still_marks_window_ambiguous() -> None:
    def one(source: str, response: str, at: str) -> HealthSource:
        call = HealthCall(source, 1, "t", "ss", response, response,
                          response, at, 10, 0)
        return HealthSource(source, "t", None, (call,),
                            usage_coverage="complete", compaction_coverage="complete")
    sources = [
        one("a", "A", "2030-01-01T00:00:01Z"),
        one("b", "B", "2030-01-01T00:00:02Z"),
        one("c", "C", "2030-01-01T00:00:01Z"),
    ]
    calls, _, occurrences = _deduplicate_calls(sources, "t")
    ordered, ambiguous = _ordered_calls(calls, occurrences)
    assert len(ordered) == 3 and ambiguous
    summary = summarize_health(sources, "t", declared_source_set_complete=True)["recent_calls"]
    assert summary["coverage"] == "partial"
    assert summary["median_total_tokens"] is None
    assert summary["trend"] == "insufficient_data"


def test_descendant_cycles_and_duplicates_are_bounded_and_partial() -> None:
    descendants, complete = descendant_ids("p", {"a": "p", "b": "a", "p": "b"}, population_complete=True)
    assert descendants == {"a", "b"}
    assert not complete
    deep = {f"n{i}": ("root" if i == 0 else f"n{i - 1}") for i in range(1_500)}
    deep["n0"] = "root"
    descendants, complete = descendant_ids("root", deep, population_complete=True)
    assert len(descendants) == 1_500 and complete


def test_compaction_only_source_survives_without_legacy_token_points(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    path = root / "compaction-only.jsonl"
    records = [
        {"timestamp":"2030-01-01T00:00:00Z","type":"session_meta","payload":{"id":"thread-c"}},
        {"timestamp":"2030-01-01T00:00:01Z","type":"compacted","payload":{"private_body":"discard-me","window_id":"untrusted"}},
    ]
    path.write_text("\n".join(json.dumps(item) for item in records) + "\n", encoding="utf-8")
    usage, health = session_and_health_from_jsonl(path, source_root=root)
    assert usage is None
    assert health is not None and health.thread_id == "thread-c"
    assert len(health.compactions) == 1
    assert not hasattr(health.compactions[0], "window_id")


def test_full_active_refresh_backfill_source_update_and_delete(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    database = tmp_path / "usage.sqlite"
    store = UsageStore(database)
    service = UsageService(store, root)
    token_source = root / "token.jsonl"
    token_source.write_text("\n".join([
        json.dumps({"timestamp":"2030-01-01T00:00:00Z","type":"session_meta","payload":{"id":"thread-a"}}),
        json.dumps({"timestamp":"2030-01-01T00:00:01Z","type":"event_msg","payload":{"type":"token_count","info":{"last_token_usage":{"input_tokens":4,"output_tokens":6}}}}),
        json.dumps({"timestamp":"2030-01-01T00:00:02Z","type":"token_usage_record","payload":{"thread_id":"thread-a","session_id":"ss","turn_id":"tu","root_turn_id":"tu","response_id":"resp-a","usage":{"input_tokens":3,"output_tokens":5}}}),
    ]) + "\n", encoding="utf-8")
    compact_source = root / "compact.jsonl"
    compact_source.write_text("\n".join([
        json.dumps({"timestamp":"2030-01-01T00:00:00Z","type":"session_meta","payload":{"id":"thread-b"}}),
        json.dumps({"timestamp":"2030-01-01T00:00:01Z","type":"compacted","payload":{}}),
    ]) + "\n", encoding="utf-8")
    first = service.refresh()
    assert first["stats"]["total_tokens"] == 10
    stored_a = store.health_sources_for("thread-a")[0]
    stored_b = store.health_sources_for("thread-b")[0]
    assert len(stored_a.calls) == 1 and stored_a.usage_coverage == "partial"
    assert len(stored_b.compactions) == 1 and stored_b.thread_id == "thread-b"
    service.refresh()
    assert len(store.health_sources_for("thread-a")[0].calls) == 1
    # Simulate an old database that has no Health schema. Repeated initialization
    # must preserve legacy rows; a normal refresh then backfills Health.
    before_backfill = service.store.rows()
    with sqlite3.connect(database) as conn:
        conn.execute("DROP INDEX IF EXISTS health_calls_by_thread_response")
        conn.execute("DROP INDEX IF EXISTS health_calls_by_thread_time")
        conn.execute("DROP INDEX IF EXISTS health_compactions_by_thread_time")
        conn.execute("DROP TABLE health_call_occurrences")
        conn.execute("DROP TABLE health_compaction_occurrences")
        conn.execute("DROP TABLE health_sources")
        conn.execute("DROP TABLE health_meta")
    store = UsageStore(database)
    service = UsageService(store, root)
    store = UsageStore(database)
    service = UsageService(store, root)
    assert service.store.rows() == before_backfill
    service.refresh(mode="full")
    assert store.health_sources_for("thread-a")[0].calls
    assert service.store.rows() == before_backfill
    stored = store.health_sources_for("thread-a")[0]
    with sqlite3.connect(database) as conn:
        conn.execute("UPDATE health_sources SET parser_version=0 WHERE source_key=?", (stored.source_key,))
    assert not store.source_is_current(stored.source_key, token_source.stat())
    service.refresh(mode="full")
    assert store.source_is_current(stored.source_key, token_source.stat())
    compact_source.write_text(compact_source.read_text(encoding="utf-8") + json.dumps({
        "timestamp":"2030-01-01T00:00:02Z","type":"compacted","payload":{}
    }) + "\n", encoding="utf-8")
    active = service.refresh(mode="active")
    assert active["stats"]["total_tokens"] == 10
    assert len(store.health_sources_for("thread-b")[0].compactions) == 2
    compact_source.unlink()
    service.refresh(mode="full")
    tombstone = store.health_sources_for("thread-b")[0]
    assert not tombstone.present
    assert tombstone.compaction_coverage == "partial"
    assert len(tombstone.compactions) == 2


def test_store_additive_migration_idempotency_replacement_and_tombstone(tmp_path: Path) -> None:
    database = tmp_path / "usage.sqlite"
    store = UsageStore(database)
    with sqlite3.connect(database) as conn:
        conn.execute("INSERT INTO files VALUES('legacy-key',1,2)")
        conn.execute("INSERT INTO snapshots(snapshot_id,generated_at,payload,timeline,price_table_version) VALUES('sentinel','now','{}','[]','p')")
        assert conn.execute("SELECT value FROM health_meta WHERE key='schema_version'").fetchone()[0] == "1"
    store = UsageStore(database)
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT count(*) FROM files WHERE source_key='legacy-key'").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM snapshots WHERE snapshot_id='sentinel'").fetchone()[0] == 1
    stat = type("Stat", (), {"st_mtime_ns": 10, "st_size": 100})()
    call = HealthCall("source", 3, "t", "ss", "turn", "turn", "r", "2030-01-01T00:00:00Z", 4, 6)
    source = HealthSource("source", "t", None, (call,), producer_coverage="unknown",
                          usage_coverage="partial", compaction_coverage="unknown",
                          usage_reasons=("producer_coverage_unknown",))
    builder = lambda conn, rows: ({"rows": len(rows)}, [])
    store.commit_active_refresh([], builder, "p", health_changed=[(source, stat, "/private/synthetic/source.jsonl")])
    store.commit_active_refresh([], builder, "p", health_changed=[(source, stat, "/private/synthetic/source.jsonl")])
    loaded = store.health_sources_for("t")
    assert len(loaded) == 1 and len(loaded[0].calls) == 1
    revised = HealthSource("source", "t", None, (), producer_coverage="unknown",
                           usage_coverage="unknown", compaction_coverage="unknown")
    changed_stat = type("Stat", (), {"st_mtime_ns": 11, "st_size": 50})()
    bad_call_a = HealthCall("source", 7, "t", "ss", "tu-a", "tu-a", "r-a", "2030-01-01T00:00:01Z", 1, 1)
    bad_call_b = HealthCall("source", 7, "t", "ss", "tu-b", "tu-b", "r-b", "2030-01-01T00:00:02Z", 2, 2)
    invalid = HealthSource("source", "t", None, (bad_call_a, bad_call_b),
                           usage_coverage="partial", compaction_coverage="unknown")
    with pytest.raises(sqlite3.IntegrityError):
        store.commit_active_refresh([], builder, "p", health_changed=[(invalid, changed_stat, "/private/synthetic/source.jsonl")])
    # Failed replacement rolls back both the occurrence deletion and revision update.
    assert store.health_sources_for("t")[0].calls == loaded[0].calls
    store.commit_active_refresh([], builder, "p", health_changed=[(revised, changed_stat, "/private/synthetic/source.jsonl")])
    assert store.health_sources_for("t")[0].calls == ()
    store.commit_refresh([], set(), builder, "p")
    tombstone = store.health_sources_for("t")[0]
    assert not tombstone.present


def test_cli_health_is_opt_in_v2_shared_summary_and_v1_is_unchanged(tmp_path: Path, capsys) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    path = root / "target.jsonl"
    records = [
        {"timestamp":"2030-01-01T00:00:00Z","type":"session_meta","payload":{"id":"task-target"}},
        {"timestamp":"2030-01-01T00:00:01Z","type":"event_msg","payload":{"type":"token_count","info":{"last_token_usage":{"input_tokens":9,"output_tokens":3}}}},
        {"timestamp":"2030-01-01T00:00:02Z","type":"token_usage_record","payload":{"thread_id":"task-target","session_id":"ss","turn_id":"tu","root_turn_id":"tu","response_id":"private-response-id","usage":{"input_tokens":8,"output_tokens":2},"prompt":"must-not-leak"}},
    ]
    path.write_text("\n".join(json.dumps(item) for item in records) + "\n", encoding="utf-8")
    v1 = report_for_task(root, "task-target", observed_at="2030-01-01T00:01:00Z")
    assert v1["schema"] == "agent_usage_insights.task_report" and v1["version"] == 1
    assert v1["latest_completed_call"]["total_tokens"] == 12
    assert "health" not in v1
    v2 = health_report_for_task(root, "task-target", observed_at="2030-01-01T00:01:00Z")
    assert v2["schema"] == "agent_usage_insights.task_report.health" and v2["version"] == 2
    assert v2["health"]["recent_calls"]["coverage"] == "partial"
    assert v2["health"]["recent_calls"]["median_total_tokens"] is None
    assert v2["health"]["recent_calls"]["trend"] == "insufficient_data"
    encoded = json.dumps(v2)
    assert "private-response-id" not in encoded
    assert "must-not-leak" not in encoded and str(root) not in encoded
    _, source = session_and_health_from_jsonl(path, source_root=root)
    assert source is not None
    shared = summarize_health([source], "task-target", declared_source_set_complete=True,
                              collected_at="2030-01-01T00:01:00Z")
    assert v2["health"] == shared
    assert task_report_main(["--task-id", "task-target", "--source-root", str(root)]) == 0
    cli_v1 = json.loads(capsys.readouterr().out)
    assert cli_v1["schema"] == "agent_usage_insights.task_report" and cli_v1["version"] == 1
    assert cli_v1["latest_completed_call"]["total_tokens"] == 12
    assert task_report_main(["--health", "--task-id", "task-target", "--source-root", str(root)]) == 0
    cli_v2 = json.loads(capsys.readouterr().out)
    assert cli_v2["schema"] == "agent_usage_insights.task_report.health" and cli_v2["version"] == 2
    assert cli_v2["health"]["collected_at"] is not None
    cli_v2["health"].pop("collected_at")
    shared.pop("collected_at")
    v2["health"].pop("collected_at")
    assert cli_v2["health"] == v2["health"] == shared


def test_k_way_source_order_merge_scales_to_bounded_health_history() -> None:
    base_time = datetime(2030, 1, 1, tzinfo=timezone.utc)
    sources: list[HealthSource] = []
    for source_index in range(4):
        key = f"source-{source_index}"
        calls = tuple(HealthCall(key, ordinal, "t", f"session-{source_index}",
            f"turn-{ordinal}", f"turn-{ordinal}", f"response-{source_index}-{ordinal}",
            (base_time + timedelta(seconds=source_index * 5_000 + ordinal)).isoformat().replace("+00:00", "Z"), 1, 1)
            for ordinal in range(5_000))
        sources.append(HealthSource(key, "t", None, calls,
            usage_coverage="complete", compaction_coverage="complete"))
    calls, reasons, occurrences = _deduplicate_calls(sources, "t")
    assert not reasons and len(calls) == 20_000
    started = time.perf_counter()
    ordered, ambiguous = _ordered_calls(calls, occurrences)
    elapsed = time.perf_counter() - started
    assert len(ordered) == 20_000 and not ambiguous
    assert elapsed < 3.0
