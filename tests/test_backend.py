from __future__ import annotations

import io
import json
import math
import os
import sqlite3
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import agent_usage_insights.service as service_module
import agent_usage_insights.pricing as pricing_module
import agent_usage_insights.adapter as adapter_module
from agent_usage_insights.adapter import MAX_JSONL_LINE_CHARS, MAX_TOKEN_VALUE, safe_schema_inventory, session_from_jsonl
from agent_usage_insights.conversation_health import HealthCall, HealthCompaction, HealthSource, usage_call_rollup
from agent_usage_insights.app import (SECURITY_HEADERS, configured_port, create_app,
                                      default_pricing_profile_path, default_static_dir,
                                      third_party_notices_path)
from agent_usage_insights.pricing import (BUNDLED_PRICING_PROFILE, MAX_MODEL_RATES, MAX_PROFILE_BYTES,
                                          MAX_RATE_PER_MILLION_TOKENS, PricingProfileStore,
                                          estimate_cost, validate_profile)
from agent_usage_insights.service import UsageService
from agent_usage_insights.store import UsageStore, conversation


def usage(input_tokens: int, output_tokens: int, *, cached: int = 0, written: int = 0, reasoning: int = 0) -> dict[str, int]:
    return {"input_tokens": input_tokens, "cached_input_tokens": cached, "cache_write_tokens": written, "output_tokens": output_tokens, "reasoning_tokens": reasoning}


def write_session(root: Path, name: str, records: list[dict[str, object]]) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(record) for record in records) + "\n", encoding="utf-8")
    return path


def records(*, thread: str = "thread-123", model: str = "gpt-5.6-sol", totals: list[dict[str, int]] | None = None) -> list[dict[str, object]]:
    totals = totals or [usage(100, 20, cached=30, written=10, reasoning=5), usage(140, 80, cached=50, written=10, reasoning=7)]
    result: list[dict[str, object]] = [
        {"timestamp": "2026-09-12T00:00:00Z", "type": "session_meta", "payload": {"id": thread, "cwd": "/private/repo/demo"}},
        {"timestamp": "2026-09-12T00:01:00Z", "type": "turn_context", "payload": {"model": model, "effort": "high", "cwd": "/private/repo/demo"}},
    ]
    result.extend({"timestamp": f"2026-09-12T0{i + 2}:00:00Z", "type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": value}}, "prompt": "RAW_CANARY_PROMPT", "response": "RAW_CANARY_RESPONSE"} for i, value in enumerate(totals))
    return result


def service(tmp_path: Path) -> tuple[UsageService, Path]:
    root = tmp_path / "sessions"
    return UsageService(UsageStore(tmp_path / "usage.sqlite3"), root), root


def test_session_log_side_chat_marks_only_its_own_attachment_header(tmp_path: Path, dated_session_clock) -> None:
    app, root = service(tmp_path)
    parent = records(thread="synthetic-parent")
    attached = records(thread="synthetic-side")
    attached[0]["payload"].update(attached_thread=True, forked_from_id="synthetic-parent")
    fork = records(thread="synthetic-fork")
    fork[0]["payload"].update(forked_from_id="synthetic-side")
    # Codex can copy earlier records from the source thread into a fork.
    write_session(root, "fork.jsonl", [fork[0], attached[0], *fork[1:], fork[0]])
    side_path = write_session(root, "attachment.jsonl", [*attached, attached[0]])
    write_session(root, "parent.jsonl", parent)

    before = app.refresh()
    assert {row["id"] for row in before["conversations"] if row.get("is_side_chat")} == {"synthetic-side"}
    assert len(before["conversations"]) == 3
    assert before["stats"]["total_tokens"] == 3 * 220
    assert all(row.get("parent_thread_id") is None for row in before["conversations"])
    path_bytes = side_path.read_bytes()

    # Older cache rows miss the new column until the normal scanner refreshes them.
    with app.store.connect() as conn:
        conn.execute("ALTER TABLE source_sessions DROP COLUMN is_side_chat")
    old_store = UsageStore(app.store.database)
    parsed = session_from_jsonl(side_path, source_root=root)
    assert parsed is not None and not old_store.source_is_current(parsed.source_key, side_path.stat())
    after = UsageService(old_store, root).refresh()
    assert {row["id"] for row in after["conversations"] if row.get("is_side_chat")} == {"synthetic-side"}
    assert len(after["conversations"]) == 3 and after["stats"] == before["stats"]
    assert old_store.source_is_current(parsed.source_key, side_path.stat())
    assert side_path.read_bytes() == path_bytes


@pytest.fixture
def dated_session_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep fixed September fixtures in reach of rolling snapshot windows."""
    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 9, 13, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(service_module, "datetime", FixtureClock)

def test_envelope_cumulative_delta_cost_cache_rate_and_series(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    path = write_session(root, "active.jsonl", records())
    parsed = session_from_jsonl(path, source_root=root)
    assert parsed is not None and parsed.totals == usage(140, 80, cached=50, written=10, reasoning=7)
    snap = app.refresh()
    item = snap["conversations"][0]
    assert item["project"] == "demo" and item["total_tokens"] == 220
    assert item["quality"] == "complete" and item["quality_reasons"] == []
    assert item["estimated_cost"] == 0.0028875
    assert snap["stats"]["cache_hit_rate"] == 50 / 140
    scoped = app.snapshot(period="90d", breakdown="model", project="", model="", reasoning="",
                         sort="total_tokens", direction="desc", limit="all", metric="tokens")
    assert scoped["filter_options"]["model_last_used_at"]["gpt-5.6-sol"] == "2026-09-12T03:00:00Z"
    # Token deltas (not updated_at) are day bucketed and priced point-by-point.
    assert snap["series"] == [{"bucket": "2026-09-12", "tokens": 220, "cost": 0.0028875,
                               "priced_tokens": 220, "pricing_coverage": 1.0,
                               "cost_partial": False}]


@pytest.mark.parametrize(("provider", "expected"), [
    ("openai", "openai"), ("ollama", "ollama"),
    ("private-endpoint-secret", "unknown"), (None, "unknown"),
])
def test_provider_metadata_is_allowlisted_without_inferred_execution_location(
    tmp_path: Path, provider: str | None, expected: str,
) -> None:
    app, root = service(tmp_path)
    source = records(model="codex-auto-review")
    source[0]["payload"]["model_provider"] = provider
    write_session(root, "provider.jsonl", source)
    snapshot = app.refresh()
    item = snapshot["conversations"][0]
    assert item["model_provider"] == expected
    assert item["execution_environment"] == "unknown"
    assert "private-endpoint-secret" not in json.dumps(snapshot)


def test_readiness_checks_assets_and_database_without_refresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assets = tmp_path / "assets"
    assets.mkdir()
    database = tmp_path / "usage.sqlite3"
    app = create_app(usage_source="session-jsonl", database=database, source_root=tmp_path / "sessions", static_dir=assets)
    def unexpected_refresh(*args: object, **kwargs: object) -> None:
        raise AssertionError("readiness must not refresh sources")
    monkeypatch.setattr(app.state.usage_service, "refresh", unexpected_refresh)
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get("/api/v1/readiness").status_code == 503
        (assets / "index.html").write_text("<!doctype html><title>synthetic</title>", encoding="utf-8")
        assert client.get("/api/v1/readiness").json() == {"status": "ready"}
        with app.state.usage_service.store.connect() as conn:
            conn.execute("DROP TABLE source_sessions")
            conn.commit()
        assert client.get("/api/v1/readiness").status_code == 503


def test_period_scope_rebuilds_every_dashboard_section_from_deltas(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    now = datetime.now(UTC).replace(microsecond=0)
    source = records(totals=[usage(100, 20, cached=30, written=10, reasoning=5), usage(140, 80, cached=50, written=10, reasoning=7)])
    source[2]["timestamp"] = (now - timedelta(days=8)).isoformat().replace("+00:00", "Z")
    source[3]["timestamp"] = (now - timedelta(hours=12)).isoformat().replace("+00:00", "Z")
    write_session(root, "spans-period.jsonl", source)
    app.refresh()
    for period, expected_tokens in (("24h", 100), ("7d", 100), ("all", 220)):
        scoped = app.snapshot(period=period, breakdown="model", project="", model="", reasoning="",
                              sort="total_tokens", direction="desc", limit="all", metric="tokens")
        listed_tokens = sum(item["total_tokens"] for item in scoped["conversations"])
        series_tokens = sum(item["tokens"] for item in scoped["series"])
        listed_cost = round(sum(item["estimated_cost"] or 0 for item in scoped["conversations"]), 8)
        series_cost = round(sum(item["cost"] for item in scoped["series"]), 8)
        assert scoped["stats"]["total_tokens"] == series_tokens == listed_tokens == expected_tokens
        assert scoped["stats"]["estimated_cost"] == series_cost == listed_cost
    last_day = app.snapshot(period="24h", breakdown="model", project="", model="", reasoning="", sort="total_tokens", direction="desc", limit="all", metric="tokens")
    assert last_day["conversations"][0]["reasoning_tokens"] == 2


def test_bounded_periods_use_exact_cutoffs_and_configured_buckets(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    now = datetime.now(UTC).replace(microsecond=0)
    source = records(totals=[usage(100, 20), usage(140, 80)])
    source[2]["timestamp"] = (now - timedelta(hours=4)).isoformat().replace("+00:00", "Z")
    source[3]["timestamp"] = (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    write_session(root, "recent-hours.jsonl", source)
    app.refresh()
    common = {"breakdown": "model", "project": [], "model": [], "reasoning": [],
              "sort": "total_tokens", "direction": "desc", "limit": "all", "metric": "tokens"}
    three_hours = app.snapshot(period="3h", **common)
    twelve_hours = app.snapshot(period="12h", **common)
    twenty_four_hours = app.snapshot(period="24h", **common)
    three_days = app.snapshot(period="3d", **common)
    assert three_hours["stats"]["total_tokens"] == 100
    assert twelve_hours["stats"]["total_tokens"] == 220
    assert twenty_four_hours["stats"]["total_tokens"] == 220
    assert three_hours["series_interval_minutes"] == 5
    assert 36 <= len(three_hours["series"]) <= 38
    assert all(int(item["bucket"][14:16]) % 5 == 0 for item in three_hours["series"])
    assert twelve_hours["series_interval_minutes"] == 15
    assert 48 <= len(twelve_hours["series"]) <= 50
    assert all(int(item["bucket"][14:16]) % 15 == 0 for item in twelve_hours["series"])
    assert twenty_four_hours["series_interval_minutes"] == 30
    assert 48 <= len(twenty_four_hours["series"]) <= 50
    assert all(int(item["bucket"][14:16]) % 30 == 0 for item in twenty_four_hours["series"])
    assert three_days["series_interval_minutes"] == 120
    assert 36 <= len(three_days["series"]) <= 38


@pytest.mark.parametrize(("period", "minutes"), [("30m", 30), ("1h", 60)])
def test_short_rolling_period_keeps_latest_observation_within_bucket_limit(
    tmp_path: Path, period: str, minutes: int,
) -> None:
    app, root = service(tmp_path)
    now = datetime.now(UTC).replace(second=23, microsecond=123456)
    source = records(totals=[usage(10, 2), usage(50, 10), usage(70, 20)])
    for event, stamp in zip(source[2:], (now - timedelta(minutes=minutes), now - timedelta(minutes=1), now), strict=True):
        event["timestamp"] = stamp.isoformat()
    write_session(root, "short-overview.jsonl", source)
    app.refresh()
    for interval in (None, 1):
        result = app.snapshot(period=period, evaluation_time=now, interval_minutes=interval, series_breakdown="project")
        assert result["series_interval_minutes"] == 1
        assert len(result["series"]) == minutes
        assert result["series"][-1]["tokens"] == 30
        assert sum(point["tokens"] for point in result["series"]) == result["stats"]["total_tokens"] == 78
        assert result["series_groups"][0]["points"][-1]["tokens"] == 30
    with pytest.raises(ValueError, match="at most 60 buckets"):
        app.snapshot(period="3h", interval_minutes=1)


@pytest.mark.parametrize(("period", "interval", "maximum"), [
    ("7d", 180, 58), ("30d", 1080, 42), ("90d", 2880, 47),
])
def test_long_period_series_stays_within_sixty_points(tmp_path: Path, period: str, interval: int, maximum: int) -> None:
    app, _ = service(tmp_path)
    app.refresh()
    result = app.snapshot(period=period, breakdown="model", project=[], model=[], reasoning=[],
                          sort="total_tokens", direction="desc", limit="all", metric="tokens")
    assert result["series_interval_minutes"] == interval
    assert len(result["series"]) <= maximum


@pytest.mark.parametrize(("counters", "expected"), [([usage(10, 5), usage(17, 9), usage(30, 11)], usage(30, 11)), ([usage(100, 50), usage(140, 70), usage(10, 5)], usage(150, 75))])
def test_cumulative_reset_golden_cases(tmp_path: Path, counters: list[dict[str, int]], expected: dict[str, int]) -> None:
    app, root = service(tmp_path)
    path = write_session(root, "golden.jsonl", records(totals=counters))
    parsed = session_from_jsonl(path, source_root=root)
    assert parsed is not None and parsed.totals == expected
    snap = app.refresh()
    assert snap["stats"]["total_tokens"] == expected["input_tokens"] + expected["output_tokens"]
    with app.store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM token_snapshots").fetchone()[0] == len(counters)


def test_last_token_usage_priority_and_nested_malicious_canary(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    source = records(totals=[usage(1000, 1000), usage(2000, 2000)])
    for idx, value in enumerate((usage(3, 2, reasoning=1), usage(4, 3, cached=1))):
        source[idx + 2]["payload"]["info"]["last_token_usage"] = value  # type: ignore[index]
    # This resembles metadata/usage, but is nested in an unallowlisted prompt/tool structure.
    source[2]["payload"]["tool_payload"] = {"model": "attacker-model", "total_token_usage": usage(999999, 999999), "cwd": "/private/attacker"}  # type: ignore[index]
    source[2]["payload"]["prompt"] = {"thread_id": "attacker-thread", "reasoning": "ultra"}  # type: ignore[index]
    parsed = session_from_jsonl(write_session(root, "last.jsonl", source), source_root=root)
    assert parsed is not None and parsed.totals == usage(7, 5, cached=1, reasoning=1)
    assert parsed.model == "gpt-5.6-sol" and parsed.thread_id == "thread-123" and parsed.project == "demo"
    assert app.refresh()["stats"]["total_tokens"] == 12


def test_malformed_numeric_and_oversized_records_cannot_break_ingestion(tmp_path: Path) -> None:
    _, root = service(tmp_path)
    source = records(totals=[usage(20, 5)])
    source.insert(2, {"timestamp": "2026-09-12T00:02:00Z", "type": "event_msg",
                      "payload": {"type": "token_count", "info": {"last_token_usage": {
                          "input_tokens": float("inf"), "output_tokens": MAX_TOKEN_VALUE + 1}}}})
    path = write_session(root, "malformed.jsonl", source)
    with path.open("a", encoding="utf-8") as stream:
        stream.write("x" * (MAX_JSONL_LINE_CHARS + 1) + "\n")
        stream.write('{"timestamp":"2026-09-12T00:03:00Z","type":"event_msg","payload":{"type":"token_count","info":{"last_token_usage":{"input_tokens":' + "9" * 5000 + ',"output_tokens":1}}}}\n')
    parsed = session_from_jsonl(path, source_root=root)
    assert parsed is not None and parsed.total_tokens == 25 and parsed.quality == "partial"
    assert parsed.quality_reasons == ("malformed_record", "oversized_record")
    diagnostics = {item["reason"]: item for item in parsed.quality_diagnostics}
    assert diagnostics["oversized_record"]["configured_limit"] == MAX_JSONL_LINE_CHARS
    assert diagnostics["oversized_record"]["occurrence_count"] == 1
    assert diagnostics["oversized_record"]["provenance"]["file"] == "malformed.jsonl"
    assert diagnostics["oversized_record"]["provenance"]["line"] >= 1


def test_jsonl_line_limit_accepts_16mib_record_and_rejects_larger_malicious_record(tmp_path: Path) -> None:
    _, root = service(tmp_path)
    path = write_session(root, "line-limit.jsonl", records(totals=[usage(20, 5)]))
    prefix = '{"timestamp":"2026-09-12T00:03:00Z","type":"event_msg","payload":{"ignored":"'
    suffix = '"}}'
    accepted = prefix + ("A" * (MAX_JSONL_LINE_CHARS - 1 - len(prefix) - len(suffix))) + suffix
    assert len(accepted) + 1 == MAX_JSONL_LINE_CHARS
    with path.open("a", encoding="utf-8") as stream:
        stream.write(accepted + "\n")
        stream.write("MALICIOUS_OVERSIZED_RECORD_" + "x" * MAX_JSONL_LINE_CHARS + "\n")
    parsed = session_from_jsonl(path, source_root=root)
    assert parsed is not None and parsed.total_tokens == 25
    assert parsed.quality_reasons == ("oversized_record",)
    diagnostic = parsed.quality_diagnostics[0]
    assert diagnostic["configured_limit"] == 16 * 1024 * 1024
    assert diagnostic["occurrence_count"] == 1


def test_oversized_line_reads_are_bounded_and_recover_next_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class TrackingStream(io.StringIO):
        max_requested = 0

        def readline(self, size: int = -1) -> str:
            self.max_requested = max(self.max_requested, size)
            return super().readline(size)

    monkeypatch.setattr(adapter_module, "MAX_JSONL_LINE_CHARS", 256)
    monkeypatch.setattr(adapter_module, "MAX_SESSION_CHARS", 4096)
    valid = json.dumps(
        {
            "timestamp": "2026-09-12T00:02:00Z",
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {"total_token_usage": usage(20, 5)},
            },
        },
        separators=(",", ":"),
    ) + "\n"
    assert len(valid) <= 256
    contents = "x" * 1000 + "\n" + valid
    root = tmp_path / "sessions"
    path = write_session(root, "bounded.jsonl", [])
    fallback = "2026-09-12T00:00:00Z"

    ingestion_stream = TrackingStream(contents)
    monkeypatch.setattr(
        adapter_module,
        "_secure_stream",
        lambda _path, *, source_root: (ingestion_stream, str(path), fallback),
    )
    parsed = session_from_jsonl(path, source_root=root)
    assert parsed is not None and parsed.total_tokens == 25
    assert parsed.quality_reasons == ("oversized_record",)
    assert ingestion_stream.max_requested <= 257

    inventory_stream = TrackingStream(contents)
    monkeypatch.setattr(
        adapter_module,
        "_secure_stream",
        lambda _path, *, source_root: (inventory_stream, str(path), fallback),
    )
    inventory = safe_schema_inventory(root)
    assert inventory["records"] == 1
    assert inventory["unknown_shapes"] == {"oversized_record": 1}
    assert inventory_stream.max_requested <= 257


def test_unterminated_record_stops_at_session_limit_with_bounded_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class TrackingStream(io.StringIO):
        max_requested = 0

        def readline(self, size: int = -1) -> str:
            self.max_requested = max(self.max_requested, size)
            return super().readline(size)

    monkeypatch.setattr(adapter_module, "MAX_JSONL_LINE_CHARS", 256)
    monkeypatch.setattr(adapter_module, "MAX_SESSION_CHARS", 600)
    stream = TrackingStream("x" * 100_000)
    result = list(adapter_module._bounded_jsonl_records(stream))
    assert result == [(0, None, 601, False, True)]
    assert stream.max_requested <= 257
    assert stream.tell() == 601


def test_real_token_key_aliases_and_project_display_name(tmp_path: Path) -> None:
    _, root = service(tmp_path)
    source = records(totals=[usage(999, 999)])
    source[0]["payload"]["cwd"] = "/private/Project Alpha"  # type: ignore[index]
    source[1]["payload"]["cwd"] = "/private/Project Alpha"  # type: ignore[index]
    source[2]["payload"]["info"] = {"last_token_usage": {"input_tokens": 10, "cached_input_tokens": 3,
        "cache_creation_input_tokens": 2, "output_tokens": 4, "reasoning_output_tokens": 1}}  # type: ignore[index]
    parsed = session_from_jsonl(write_session(root, "aliases.jsonl", source), source_root=root)
    assert parsed is not None
    assert parsed.project == "Project Alpha"
    assert parsed.totals == usage(10, 4, cached=3, written=2, reasoning=1)


def test_archive_move_reconciles_stale_alias_without_double_count(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    old = write_session(root, "archive/old.jsonl", records(totals=[usage(100, 50)]))
    assert app.refresh()["stats"]["total_tokens"] == 150
    new = write_session(root, "resume/new.jsonl", records(totals=[usage(140, 80)]))
    old.unlink()
    snap = app.refresh()
    assert snap["stats"]["sessions"] == 1 and snap["stats"]["total_tokens"] == 220
    with app.store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM source_aliases").fetchone()[0] == 1
        assert conn.execute("SELECT source_path FROM source_aliases").fetchone()[0] == str(new.resolve())


@pytest.mark.parametrize(("known_model", "known_cost"), [("gpt-5.6", 0.0028875), ("gpt-6.3-astra", 0.00396)])
def test_unknown_pricing_privacy_inventory_and_wal(tmp_path: Path, known_model: str, known_cost: float) -> None:
    app, root = service(tmp_path)
    write_session(root, "known.jsonl", records(model=known_model))
    write_session(root, "unknown.jsonl", records(thread="thread-unknown", model="unknown-model"))
    snap = app.refresh()
    by_model = {item["model"]: item for item in snap["conversations"]}
    assert by_model[known_model]["estimated_cost"] == known_cost
    assert by_model["unknown-model"]["estimated_cost"] is None and snap["priced_coverage"] == 0.5
    assert snap["unpriced_models"] == ["unknown-model"]
    assert snap["findings"] == ["Priced coverage is 50%; unpriced models: unknown-model."]
    assert all(secret not in snap["findings"][0] for secret in ("demo", "thread-unknown", "/private/repo"))
    inventory = safe_schema_inventory(root)
    encoded = json.dumps(inventory)
    assert inventory["record_types"] == {"event_msg": 4, "session_meta": 2, "turn_context": 2}
    assert inventory["models"] == {known_model: 1, "unknown-model": 1} and "RAW_CANARY" not in encoded
    content = (tmp_path / "usage.sqlite3").read_bytes()
    assert b"RAW_CANARY" not in content and app.store.wal_enabled()
    assert stat.S_IMODE((tmp_path / "usage.sqlite3").stat().st_mode) == 0o600
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{tmp_path / 'usage.sqlite3'}{suffix}")
        if sidecar.exists():
            assert stat.S_IMODE(sidecar.stat().st_mode) == 0o600


def test_snapshot_retention_keeps_only_latest_response_payload(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    write_session(root, "retention.jsonl", records())
    first = app.refresh()
    second = app.refresh()
    assert first["snapshot_id"] != second["snapshot_id"]
    with app.store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 1


def test_unchanged_source_is_not_reparsed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, root = service(tmp_path)
    write_session(root, "incremental.jsonl", records())
    app.refresh()
    parsed: list[Path] = []
    original = service_module.session_and_health_from_jsonl

    def tracked(path: Path, *, source_root: Path):
        parsed.append(path)
        return original(path, source_root=source_root)

    monkeypatch.setattr(service_module, "session_and_health_from_jsonl", tracked)
    app.refresh()
    assert parsed == []


@pytest.mark.usefixtures("dated_session_clock")
def test_breakdowns_filters_and_row_limits(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    for index in range(105):
        source = records(thread=f"thread-{index:03d}", model="gpt-5.6-sol" if index % 2 else "gpt-6-astra",
                         totals=[usage(index + 1, 1, cached=index // 2)])
        source[0]["payload"]["cwd"] = f"/synthetic/Project {'Alpha' if index % 3 else 'Beta'}"  # type: ignore[index]
        source[1]["payload"]["cwd"] = source[0]["payload"]["cwd"]  # type: ignore[index]
        source[1]["payload"]["effort"] = "high" if index % 4 else "xhigh"  # type: ignore[index]
        write_session(root, f"{index:03d}.jsonl", source)
    app.refresh()
    common = {"period": "all", "project": "", "model": "", "reasoning": "",
              "sort": "total_tokens", "direction": "desc", "metric": "tokens"}
    for limit, expected in (("25", 25), ("50", 50), ("100", 100), ("all", 105)):
        snap = app.snapshot(**common, breakdown="model", limit=limit)
        assert len(snap["conversations"]) == expected
        assert snap["total_conversations"] == 105
        assert snap["conversation_page"] == 1
        last = app.snapshot(**common, breakdown="model", limit=limit, page=999)
        if limit == "all":
            assert last["conversations"] == snap["conversations"]
        else:
            assert last["conversation_page"] == last["conversation_pages"] == math.ceil(105 / expected)
            assert [item["id"] for item in last["conversations"]] == [
                f"thread-{index:03d}" for index in range(4, -1, -1)
            ]
        assert last["stats"] == snap["stats"]
        assert last["series"] == snap["series"]
        assert last["breakdown"] == snap["breakdown"]
    second = app.snapshot(**{**common, "direction": "asc"}, limit="50", page=2)
    assert [item["id"] for item in second["conversations"]] == [
        f"thread-{index:03d}" for index in range(50, 100)
    ]
    empty = app.snapshot(**{**common, "project": ["No matching project"]}, limit="25", page=2)
    assert empty["conversation_page"] == empty["conversation_pages"] == 1
    assert empty["conversations"] == []
    by_project = app.snapshot(**common, breakdown="project", limit="all")
    assert {item["key"] for item in by_project["breakdown"]} == {"Project Alpha", "Project Beta"}
    by_pair = app.snapshot(**common, breakdown="model_reasoning", limit="all")
    assert {item["key"] for item in by_pair["breakdown"]} == {
        "gpt-5.6-sol · high", "gpt-6-astra · high", "gpt-6-astra · xhigh"}
    multiple = app.snapshot(**{**common, "reasoning": ["high", "xhigh"], "model": ["gpt-6-astra"]}, breakdown="model_reasoning", limit="all")
    assert {item["reasoning"] for item in multiple["conversations"]} == {"high", "xhigh"}
    assert {item["model"] for item in multiple["conversations"]} == {"gpt-6-astra"}
    assert set(multiple["filter_options"]["models"]) == {"gpt-5.6-sol", "gpt-6-astra"}
    assert set(multiple["filter_options"]["model_last_used_at"]) == {"gpt-5.6-sol", "gpt-6-astra"}


@pytest.mark.usefixtures("dated_session_clock")
def test_top_chart_series_groups_are_ranked_scoped_and_zero_filled(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    for index in range(12):
        source = records(thread=f"series-{index:02d}", model=f"synthetic-model-{index:02d}",
                         totals=[usage(index + 1, 1)])
        source[0]["payload"]["cwd"] = f"/synthetic/Project {index:02d}"  # type: ignore[index]
        source[1]["payload"]["cwd"] = source[0]["payload"]["cwd"]  # type: ignore[index]
        source[1]["payload"]["effort"] = "high" if index % 2 else "xhigh"  # type: ignore[index]
        write_session(root, f"series-{index:02d}.jsonl", source)
    app.refresh()
    common = {"period": "90d", "breakdown": "model", "project": [], "model": [], "reasoning": [],
              "sort": "total_tokens", "direction": "desc", "limit": "all", "metric": "tokens"}
    by_model = app.snapshot(**common, series_breakdown="model")
    assert by_model["series_breakdown"] == "model" and len(by_model["series_groups"]) == 10
    assert [item["label"] for item in by_model["series_groups"]] == [
        f"synthetic-model-{index:02d}" for index in range(11, 1, -1)
    ]
    buckets = [item["bucket"] for item in by_model["series"]]
    for group in by_model["series_groups"]:
        assert [point["bucket"] for point in group["points"]] == buckets
        assert sum(point["tokens"] for point in group["points"]) == group["tokens"]
        assert sum(point["cost"] for point in group["points"]) == group["cost"] == 0

    scoped = app.snapshot(**{**common, "model": ["synthetic-model-11"]}, series_breakdown="project")
    assert scoped["series_groups"] == [{
        "key": "Project 11", "label": "Project 11", "tokens": 13, "cost": 0,
        "priced_tokens": 0, "pricing_coverage": 0.0, "cost_partial": False,
        "points": scoped["series_groups"][0]["points"],
    }]
    assert sum(point["tokens"] for point in scoped["series_groups"][0]["points"]) == 13
    by_pair = app.snapshot(**{**common, "model": ["synthetic-model-11"]}, series_breakdown="model_reasoning")
    assert by_pair["series_groups"][0]["label"] == "synthetic-model-11 · high"
    assert by_pair["series_groups"][0]["tokens"] == 13
    total = app.snapshot(**common)
    assert total["series_breakdown"] == "total" and total["series_groups"] == []
    assert "series_variants" not in total

    for metric in ("tokens", "cost"):
        filtered = {**common, "metric": metric, "reasoning": ["high"],
                    "evaluation_time": datetime(2026, 9, 12, 3, tzinfo=UTC)}
        combined = app.snapshot(**filtered, include_series_variants=True)
        assert set(combined["series_variants"]) == {"model", "model_reasoning", "project"}
        for dimension, groups in combined["series_variants"].items():
            individual = app.snapshot(**filtered, series_breakdown=dimension)
            assert groups == individual["series_groups"]
            assert combined["series"] == individual["series"]
            assert combined["breakdown"] == individual["breakdown"]


@pytest.mark.parametrize(("period", "project_count"), [("3h", 1), ("3d", 2)])
def test_snapshot_api_reads_saved_data_once_with_chart_variants(tmp_path, monkeypatch, period, project_count):
    root = tmp_path / "sessions"
    now = datetime.now(UTC)
    for project, hours, model, effort in (
        ("Atlas", 1, "gpt-5.6-sol", "high"), ("Cedar", 6, "synthetic-model", "high"),
        ("Excluded", 1, "gpt-5.6-sol", "low"),
    ):
        source = records(thread=project, model=model, totals=[usage(100, 20)])
        stamp = (now - timedelta(hours=hours)).isoformat()
        for record in source:
            record["timestamp"] = stamp
        source[0]["payload"]["cwd"] = f"/synthetic/{project}"
        source[1]["payload"].update(cwd=f"/synthetic/{project}", effort=effort)
        write_session(root, f"{project}.jsonl", source)
    application = create_app(usage_source="session-jsonl", database=tmp_path / "usage.sqlite3", source_root=root,
                             pricing_profile=tmp_path / "pricing.json", recent_only=True)
    service = application.state.usage_service
    service.refresh()
    original = service.store.latest_snapshot
    reads = []

    def read_snapshot():
        reads.append(True)
        return original()

    monkeypatch.setattr(service.store, "latest_snapshot", read_snapshot)
    args = {"period": period, "reasoning": "high", "series_breakdown": "project", "metric": "cost"}
    with TestClient(application, base_url="http://localhost") as client:
        response = client.get("/api/v1/snapshot", params={
            **args, "include_series_variants": True, "include_breakdown_variants": True,
        })
        assert response.status_code == 200
        assert reads == [True]
        combined = response.json()
        dimensions = {"model", "model_reasoning", "project"}
        assert set(combined["series_variants"]) == set(combined["breakdown_variants"]) == dimensions
        assert len(combined["breakdown_variants"]["project"]) == project_count
        assert combined["breakdown"] == combined["breakdown_variants"]["model"]
        for dimension in dimensions:
            legacy = client.get("/api/v1/snapshot", params={**args, "breakdown": dimension}).json()
            assert "breakdown_variants" not in legacy
            assert combined["breakdown_variants"][dimension] == legacy["breakdown"]
            for field in ("snapshot_id", "series", "series_groups", "stats", "filter_options", "conversations"):
                assert combined[field] == legacy[field]


def test_legacy_partial_quality_is_migrated_with_safe_reason(tmp_path: Path) -> None:
    database = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(database) as conn:
        conn.execute("""CREATE TABLE source_sessions (
            source_key TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, id TEXT NOT NULL, thread_id TEXT,
            project TEXT NOT NULL, model TEXT NOT NULL, reasoning TEXT NOT NULL, updated_at TEXT NOT NULL,
            input_tokens INTEGER NOT NULL, cached_input_tokens INTEGER NOT NULL, cache_write_tokens INTEGER NOT NULL,
            output_tokens INTEGER NOT NULL, reasoning_tokens INTEGER NOT NULL, quality TEXT NOT NULL)""")
        conn.execute("INSERT INTO source_sessions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     ("source", "thread", "id", "thread", "project", "model", "high",
                      "2026-09-12T00:00:00Z", 1, 0, 0, 1, 0, "partial"))
    store = UsageStore(database)
    row = store.rows()[0]
    assert json.loads(row["quality_reasons"]) == ["legacy_partial"]
    assert conversation(row)["quality_reasons"] == ["legacy_partial"]


@pytest.mark.parametrize("legacy_reasons", [None, ["<script>"]])
@pytest.mark.usefixtures("dated_session_clock")
def test_legacy_snapshot_quality_reasons_are_api_compatible(tmp_path: Path,
                                                            legacy_reasons: list[str] | None) -> None:
    app, root = service(tmp_path)
    path = write_session(root, "partial.jsonl", records(totals=[usage(20, 5)]))
    with path.open("a", encoding="utf-8") as stream:
        stream.write("x" * (MAX_JSONL_LINE_CHARS + 1) + "\n")
    app.refresh()
    with app.store.connect() as conn:
        row = conn.execute("SELECT snapshot_id,payload FROM snapshots").fetchone()
        payload = json.loads(row["payload"])
        if legacy_reasons is None:
            payload["conversations"][0].pop("quality_reasons")
        else:
            payload["conversations"][0]["quality_reasons"] = legacy_reasons
        conn.execute("UPDATE snapshots SET payload=? WHERE snapshot_id=?",
                     (json.dumps(payload), row["snapshot_id"]))
        conn.commit()
    result = app.snapshot(period="90d", breakdown="model", project=[], model=[], reasoning=[],
                          sort="total_tokens", direction="desc", limit="all", metric="tokens")
    assert result["conversations"][0]["quality_reasons"] == ["legacy_partial"]


def test_explicit_refresh_reparses_legacy_partial_reason_once(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    path = write_session(root, "partial.jsonl", records(totals=[usage(20, 5)]))
    with path.open("a", encoding="utf-8") as stream:
        stream.write("x" * (MAX_JSONL_LINE_CHARS + 1) + "\n")
    app.refresh()
    key = app.store.rows()[0]["source_key"]
    with app.store.connect() as conn:
        conn.execute("UPDATE source_sessions SET quality_reasons='[\"legacy_partial\"]',quality_diagnostics='[]' WHERE source_key=?", (key,))
        conn.commit()
    assert not app.store.source_is_current(str(key), path.stat())
    refreshed = app.refresh()
    assert refreshed["conversations"][0]["quality_reasons"] == ["oversized_record"]
    assert refreshed["conversations"][0]["quality_diagnostics"][0]["configured_limit"] == MAX_JSONL_LINE_CHARS
    assert app.store.source_is_current(str(key), path.stat())


def test_refresh_reparses_oversized_record_saved_under_smaller_line_limit_once(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    path = write_session(root, "smaller-line-limit.jsonl", records(totals=[usage(20, 5)]))
    oversized_under_current_limit = {"timestamp": "2026-09-12T00:03:00Z", "type": "event_msg",
                                     "payload": {"ignored": "x" * (3 * 1024 * 1024)}}
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(oversized_under_current_limit) + "\n")
    app.refresh()
    key = str(app.store.rows()[0]["source_key"])
    old_limit = 2 * 1024 * 1024
    diagnostic = json.dumps([{"reason": "oversized_record", "configured_limit": old_limit,
                              "occurrence_count": 1, "provenance": {"file": path.name}}])
    with app.store.connect() as conn:
        conn.execute("""UPDATE source_sessions SET quality='partial',quality_reasons='[\"oversized_record\"]',
                     quality_diagnostics=? WHERE source_key=?""", (diagnostic, key))
        conn.commit()
    assert not app.store.source_is_current(key, path.stat())
    refreshed = app.refresh()
    assert refreshed["conversations"][0]["quality"] == "complete"
    assert app.store.source_is_current(key, path.stat())


@pytest.mark.usefixtures("dated_session_clock")
def test_api_security_sort_none_last_static_and_invalid_inputs(tmp_path: Path) -> None:
    _, root = service(tmp_path)
    write_session(root, "priced.jsonl", records())
    write_session(root, "unknown.jsonl", records(thread="unknown", model="unknown-model"))
    static = tmp_path / "static"; static.mkdir(); (static / "index.html").write_text("local", encoding="utf-8")
    app = create_app(usage_source="session-jsonl", database=tmp_path / "api.sqlite3", source_root=root, static_dir=static)
    with TestClient(app, base_url="http://localhost") as client:
        assert client.post("/api/v1/refresh").status_code == 200
        for direction in ("asc", "desc"):
            payload = client.get(f"/api/v1/snapshot?sort=estimated_cost&direction={direction}&limit=all").json()
            assert payload["conversations"][-1]["estimated_cost"] is None
        response = client.get("/api/v1/health")
        assert all(response.headers[key] == value for key, value in SECURITY_HEADERS.items())
        assert client.get("/api/v1/snapshot?sort=nope").status_code == 422
        assert client.get("/api/v1/snapshot?period=all").status_code == 422
        assert client.get("/api/v1/snapshot?series_breakdown=nope").status_code == 422
        assert client.get("/api/v1/snapshot?page=0").status_code == 422
        bounded = client.get("/api/v1/snapshot?limit=25&page=9").json()
        assert bounded["conversation_page"] == bounded["conversation_pages"] == 1
        repeated = client.get("/api/v1/snapshot?model=gpt-5.6-sol&model=unknown-model&limit=all").json()
        assert {item["model"] for item in repeated["conversations"]} == {"gpt-5.6-sol", "unknown-model"}
        assert client.get("/api/v1/health", headers={"host": "evil.example"}).status_code == 403
        assert client.get("/api/v1/health", headers={"origin": "https://evil.example"}).status_code == 403
        assert client.post("/api/v1/refresh", headers={"origin": "http://localhost:9999"}).status_code == 403
        assert client.post("/api/v1/refresh", headers={"origin": "http://localhost"}).status_code == 200
        assert client.get("/").status_code == 200
        notices = client.get("/THIRD_PARTY_NOTICES.md")
        assert notices.status_code == 200
        assert notices.content == third_party_notices_path().read_bytes()

def test_custom_range_and_compatibility_endpoint_are_bounded(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    write_session(root, "custom.jsonl", records())
    app.refresh()
    scoped = app.snapshot(start="2026-09-11T00:00:00+09:00", end="2026-09-12T23:59:00+09:00", interval_minutes=180)
    assert scoped["series_interval_minutes"] == 180
    assert len(scoped["series"]) <= 60
    future_start = datetime.now(UTC) + timedelta(days=1)
    with pytest.raises(ValueError):
        app.snapshot(start=future_start.isoformat(), end=(future_start + timedelta(days=1)).isoformat())


def test_custom_range_auto_selects_nice_interval_and_rejects_ambiguous_time(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    write_session(root, "custom-auto.jsonl", records())
    app.refresh()
    scoped = app.snapshot(start="2026-09-10T00:00:00Z", end="2026-09-12T00:00:00Z")
    assert scoped["series_interval_minutes"] == 60
    assert len(scoped["series"]) <= 60
    with pytest.raises(ValueError, match="timezone-aware"):
        app.snapshot(start="2026-09-10T00:00:00", end="2026-09-11T00:00:00")
    with pytest.raises(ValueError, match="at most 60 buckets"):
        app.snapshot(start="2026-09-10T00:00:00Z", end="2026-09-12T00:00:00Z", interval_minutes=30)


def test_subagent_spawn_identity_is_exposed_without_prompt_content(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    source = records(thread="subagent-thread")
    source[0]["payload"]["source"] = {"subagent": {"thread_spawn": {  # type: ignore[index]
        "parent_thread_id": "parent-thread", "depth": 1,
        "agent_path": "/root/pricing_visibility", "agent_nickname": "Einstein",
    }}}
    source[0]["payload"]["prompt"] = "PRIVATE_PROMPT_TITLE"  # type: ignore[index]
    write_session(root, "subagent.jsonl", source)
    item = app.refresh()["conversations"][0]
    assert item["agent_kind"] == "subagent"
    assert item["title"] == "Einstein · Pricing visibility"
    assert item["agent_nickname"] == "Einstein"
    assert item["agent_workstream"] == "pricing_visibility"
    assert item["parent_thread_id"] == "parent-thread" and item["agent_depth"] == 1
    assert "PRIVATE_PROMPT_TITLE" not in json.dumps(item)


@pytest.mark.usefixtures("dated_session_clock")
def test_filename_session_id_selects_subagent_when_fork_history_contains_parent_metadata(
    tmp_path: Path,
) -> None:
    app, root = service(tmp_path)
    parent_id = "11111111-1111-4111-8111-111111111111"
    child_id = "22222222-2222-4222-8222-222222222222"
    parent = records(thread=parent_id, model="gpt-5.6-terra", totals=[usage(10, 5)])
    child = records(thread=child_id, model="gpt-6-astra", totals=[usage(20, 8)])
    child[0]["payload"]["source"] = {"subagent": {"thread_spawn": {  # type: ignore[index]
        "parent_thread_id": parent_id, "depth": 1, "agent_path": "/root/astra_review",
    }}}
    child.insert(1, parent[0])
    child.insert(2, parent[1])
    write_session(root, "parent.jsonl", parent)
    child_path = write_session(
        root,
        f"rollout-2026-09-25T07-04-41-{child_id}.jsonl",
        child,
    )

    parsed = session_from_jsonl(child_path, source_root=root)
    assert parsed is not None
    assert parsed.id == child_id and parsed.thread_id == child_id
    assert parsed.model == "gpt-6-astra" and parsed.agent_kind == "subagent"
    assert parsed.parent_thread_id == parent_id and parsed.agent_workstream == "astra_review"
    assert parsed.total_tokens == 28

    app.refresh()
    result = app.snapshot(
        period="90d", breakdown="model", project=[], model=[], reasoning=[],
        sort="total_tokens", direction="desc", limit="all", metric="tokens",
    )
    parent_item = next(item for item in result["conversations"] if item["id"] == parent_id)
    child_item = next(item for item in result["conversations"] if item["id"] == child_id)
    assert parent_item["group_aggregate"] is True and parent_item["group_child_count"] == 1
    assert parent_item["own_total_tokens"] == 15 and parent_item["total_tokens"] == 43
    assert child_item["total_tokens"] == 28 and child_item["parent_thread_id"] == parent_id
    assert result["stats"]["total_tokens"] == 43


@pytest.mark.usefixtures("dated_session_clock")
def test_grouped_conversations_aggregate_parent_without_double_counting(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    parent = records(thread="parent-thread", model="gpt-5.6-sol",
                     totals=[usage(10, 5, cached=2, written=1, reasoning=1)])
    child = records(thread="child-thread", model="gpt-6-astra",
                    totals=[usage(20, 8, cached=4, written=2, reasoning=3)])
    child[0]["payload"]["source"] = {"subagent": {"thread_spawn": {  # type: ignore[index]
        "parent_thread_id": "parent-thread", "depth": 1, "agent_path": "/root/child",
    }}}
    orphan = records(thread="orphan-thread", totals=[usage(25, 15)])
    orphan[0]["payload"]["source"] = {"subagent": {"thread_spawn": {  # type: ignore[index]
        "parent_thread_id": "missing-parent", "depth": 1, "agent_path": "/root/orphan",
    }}}
    standalone = records(thread="standalone-thread", totals=[usage(10, 10)])
    write_session(root, "parent.jsonl", parent)
    child_path = write_session(root, "child.jsonl", child)
    with child_path.open("a", encoding="utf-8") as stream:
        stream.write("x" * (MAX_JSONL_LINE_CHARS + 1) + "\n")
    write_session(root, "orphan.jsonl", orphan)
    write_session(root, "standalone.jsonl", standalone)
    app.refresh()

    result = app.snapshot(period="90d", breakdown="model", project=[], model=[], reasoning=[],
                          sort="total_tokens", direction="desc", limit="all", metric="tokens")
    grouped_parent = next(item for item in result["conversations"] if item["id"] == "parent-thread")
    grouped_child = next(item for item in result["conversations"] if item["id"] == "child-thread")
    displayed_ids = [str(item["id"]) for item in result["conversations"]]
    assert displayed_ids.index("parent-thread") + 1 == displayed_ids.index("child-thread")
    assert grouped_parent["group_aggregate"] is True and grouped_parent["group_child_count"] == 1
    assert grouped_parent["own_total_tokens"] == 15 and grouped_parent["total_tokens"] == 43
    assert grouped_parent["input_tokens"] == 30 and grouped_parent["output_tokens"] == 13
    assert grouped_parent["reasoning_tokens"] == 4 and grouped_parent["updated_at"] == grouped_child["updated_at"]
    assert grouped_parent["own_estimated_cost"] is not None and grouped_parent["estimated_cost"] is not None
    assert grouped_parent["quality"] == "partial" and grouped_parent["quality_reasons"] == ["oversized_record"]
    assert grouped_parent["quality_diagnostics"] == []
    assert grouped_parent["group_quality_diagnostics_scope"] == "parent_only"
    orphan_item = next(item for item in result["conversations"] if item["id"] == "orphan-thread")
    assert orphan_item["agent_kind"] == "subagent" and "group_aggregate" not in orphan_item
    assert result["total_conversations"] == 4 and result["total_groups"] == 3
    assert result["stats"]["total_tokens"] == sum(item["tokens"] for item in result["breakdown"])
    assert result["stats"]["total_tokens"] == sum(item["tokens"] for item in result["series"])
    assert result["stats"]["total_tokens"] == 103
    assert "parent-thread" not in json.dumps(result["breakdown"])

    child_only = app.snapshot(period="90d", breakdown="model", project=[], model=["gpt-6-astra"], reasoning=[],
                              sort="total_tokens", direction="desc", limit="all", metric="tokens")
    assert child_only["total_groups"] == 1 and child_only["conversations"][0]["id"] == "child-thread"
    assert "group_aggregate" not in child_only["conversations"][0]


@pytest.mark.usefixtures("dated_session_clock")
def test_snapshot_health_is_own_call_and_filter_independent(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    parent = records(thread="health-parent", totals=[usage(10, 0), usage(20, 0)])
    child = records(thread="health-child", model="gpt-6-astra", totals=[usage(100, 0), usage(300, 0)])
    child[0]["payload"]["source"] = {"subagent": {"thread_spawn": {
        "parent_thread_id": "health-parent", "depth": 1, "agent_path": "/root/child",
    }}}
    write_session(root, "parent.jsonl", parent)
    write_session(root, "child.jsonl", child)
    baseline = app.refresh()
    baseline_totals = (baseline["stats"]["total_tokens"],
                       {item["thread_id"]: item["total_tokens"] for item in baseline["conversations"]})

    for stored in app.store.health_sources_for():
        owner = stored.thread_id
        if owner == "health-parent":
            call_totals, compaction_times = [10, 20], ["2026-09-12T00:00:00Z"]
        else:
            call_totals = [100, 300]
            compaction_times = ["2026-09-12T00:01:00Z", "2026-09-12T00:02:00Z"]
        calls = tuple(HealthCall(stored.source_key, ordinal, owner, "session", f"turn-{ordinal}",
                                 "root-turn", f"response-{owner}-{ordinal}",
                                 f"2026-09-12T00:0{ordinal}:00Z", total, 0)
                      for ordinal, total in enumerate(call_totals, 1))
        compactions = tuple(HealthCompaction(stored.source_key, ordinal, owner, at)
                            for ordinal, at in enumerate(compaction_times, 1))
        synthetic = HealthSource(stored.source_key, owner, stored.parent_thread_id,
                                 calls, compactions, "complete", "complete", "complete")
        with app.store.connect() as conn:
            with conn:
                app.store._upsert_health(conn, synthetic,
                    SimpleNamespace(st_mtime_ns=1, st_size=1), f"/synthetic/{owner}.jsonl")
    app.store.rebuild_snapshot(
        lambda conn, rows: app._build_from_rows(conn, rows, app.pricing_profile),
        app.pricing_profile.profile_version,
    )

    unfiltered = app.snapshot(period="90d", breakdown="model", project=[], model=[], reasoning=[],
                              sort="total_tokens", direction="desc", limit="all", metric="tokens")
    parent_row = next(item for item in unfiltered["conversations"] if item["thread_id"] == "health-parent")
    child_row = next(item for item in unfiltered["conversations"] if item["thread_id"] == "health-child")
    assert parent_row["health"]["recent_calls"]["median_total_tokens"] == 15
    assert parent_row["health"]["recent_calls"]["trend"] == "up"
    assert parent_row["health"]["compaction"]["count"] == 1
    assert parent_row["health"]["descendants_compaction"]["count"] == 2
    assert child_row["health"]["recent_calls"]["median_total_tokens"] == 200
    assert child_row["health"]["compaction"]["count"] == 2
    assert parent_row["usage_characteristics"]["aggregate_scope"] == "inclusive_parent_and_subagents"
    assert parent_row["usage_characteristics"]["input_tokens"] == 320
    assert parent_row["usage_characteristics"]["responses"]["observed_count"] == 2
    assert parent_row["usage_characteristics"]["responses"]["average_input_tokens"] == 15
    assert child_row["usage_characteristics"]["responses"]["observed_count"] == 2
    assert child_row["usage_characteristics"]["responses"]["average_input_tokens"] == 200

    parent_only = app.snapshot(period="90d", breakdown="model", project=[], model=["gpt-5.6-sol"], reasoning=[],
                               sort="total_tokens", direction="desc", limit="all", metric="tokens")
    filtered_parent = parent_only["conversations"][0]
    assert filtered_parent["thread_id"] == "health-parent"
    assert filtered_parent["health"]["descendants_compaction"] == parent_row["health"]["descendants_compaction"]
    assert filtered_parent["usage_characteristics"]["input_tokens"] == 20
    assert filtered_parent["usage_characteristics"]["aggregate_scope"] == "conversation"
    assert filtered_parent["usage_characteristics"]["responses"]["observed_count"] == 2
    assert unfiltered["stats"]["total_tokens"] == baseline_totals[0]
    assert parent_row["own_total_tokens"] == baseline_totals[1]["health-parent"]
    assert child_row["total_tokens"] == baseline_totals[1]["health-child"]

    # Legacy snapshots can contain complete Health coverage without the new private
    # population sidecar. That absence is Unknown, not evidence of zero calls.
    legacy_raw = app.store.latest_snapshot()
    legacy_raw.pop("__health_usage_calls", None)
    legacy = app._filter(legacy_raw, app.pricing_profile, period="90d", project=[], model=[],
                         reasoning=[], sort="total_tokens", direction="desc", limit="all")
    legacy_parent = next(item for item in legacy["conversations"] if item["thread_id"] == "health-parent")
    assert legacy_parent["usage_characteristics"]["responses"]["observed_count"] is None
    assert legacy_parent["usage_characteristics"]["responses"]["coverage"] == "unknown"
    assert "usage_population_unavailable" in legacy_parent["usage_characteristics"]["responses"]["reasons"]

    # Calls outside the selected 90-day range do not change count or average.
    ranged_raw = app.store.latest_snapshot()
    ranged_raw["__health_usage_calls"]["health-parent"]["events"].append({
        "observed_at": "2026-06-12T00:00:00Z", "response_count": 1, "input_tokens": 999,
    })
    ranged = app._filter(ranged_raw, app.pricing_profile, period="90d", project=[], model=[],
                         reasoning=[], sort="total_tokens", direction="desc", limit="all")
    ranged_parent = next(item for item in ranged["conversations"] if item["thread_id"] == "health-parent")
    assert ranged_parent["usage_characteristics"]["responses"]["observed_count"] == 2
    assert ranged_parent["usage_characteristics"]["responses"]["average_input_tokens"] == 15

    # Valid observed calls stay numeric when coverage is Partial.
    partial_raw = app.store.latest_snapshot()
    partial_parent = next(item for item in partial_raw["conversations"]
                          if item["thread_id"] == "health-parent")
    partial_parent["health"]["recent_calls"]["coverage"] = "partial"
    partial_parent["health"]["recent_calls"]["reasons"] = ["source_set_incomplete"]
    partial = app._filter(partial_raw, app.pricing_profile, period="90d", project=[], model=[],
                          reasoning=[], sort="total_tokens", direction="desc", limit="all")
    partial_parent = next(item for item in partial["conversations"] if item["thread_id"] == "health-parent")
    assert partial_parent["usage_characteristics"]["responses"]["observed_count"] == 2
    assert partial_parent["usage_characteristics"]["responses"]["average_input_tokens"] == 15
    assert partial_parent["usage_characteristics"]["responses"]["coverage"] == "partial"

    # Complete coverage plus an explicit owner rollup with no calls proves zero.
    empty_raw = app.store.latest_snapshot()
    empty_raw["__health_usage_calls"]["health-parent"]["events"] = []
    empty = app._filter(empty_raw, app.pricing_profile, period="90d", project=[], model=[],
                        reasoning=[], sort="total_tokens", direction="desc", limit="all")
    empty_parent = next(item for item in empty["conversations"] if item["thread_id"] == "health-parent")
    assert empty_parent["usage_characteristics"]["responses"]["observed_count"] == 0
    assert empty_parent["usage_characteristics"]["responses"]["average_input_tokens"] is None

    conflicted_raw = app.store.latest_snapshot()
    conflicted_parent = next(item for item in conflicted_raw["conversations"]
                             if item["thread_id"] == "health-parent")
    conflicted_parent["health"]["recent_calls"]["reasons"].append("canonical_owner_unknown")
    conflicted = app._filter(conflicted_raw, app.pricing_profile, period="90d", project=[], model=[],
                             reasoning=[], sort="total_tokens", direction="desc", limit="all")
    conflicted_parent = next(item for item in conflicted["conversations"]
                             if item["thread_id"] == "health-parent")
    assert conflicted_parent["usage_characteristics"]["responses"]["observed_count"] is None
    assert conflicted_parent["usage_characteristics"]["responses"]["coverage"] == "unknown"
    assert "canonical_owner_unknown" in conflicted_parent["usage_characteristics"]["responses"]["reasons"]


def test_usage_call_rollup_deduplicates_copied_responses_and_rejects_identity_conflict() -> None:
    first = HealthCall("source-a", 1, "owner", "session", "turn", "root", "response",
                       "2026-10-10T00:00:00Z", 10, 2)
    copied = HealthCall("source-b", 3, "owner", "session", "turn", "root", "response",
                        "2026-10-10T00:00:00Z", 10, 2)
    sources = [HealthSource("source-a", "owner", None, (first,), usage_coverage="complete"),
               HealthSource("source-b", "owner", None, (copied,), usage_coverage="complete")]
    events, reasons = usage_call_rollup(sources, "owner")
    assert events == [{"observed_at": "2026-10-10T00:00:00Z", "response_count": 1, "input_tokens": 10}]
    assert reasons == []

    conflicting = HealthCall("source-b", 3, "owner", "session", "turn", "root", "response",
                             "2026-10-10T00:00:00Z", 11, 2)
    sources[1] = HealthSource("source-b", "owner", None, (conflicting,), usage_coverage="complete")
    events, reasons = usage_call_rollup(sources, "owner")
    assert events == []
    assert reasons == ["response_identity_conflict"]


@pytest.mark.usefixtures("dated_session_clock")
def test_failed_source_read_marks_descendant_population_partial_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, root = service(tmp_path)
    parent = records(thread="read-parent", totals=[usage(10, 0)])
    child = records(thread="read-child", totals=[usage(20, 0)])
    child[0]["payload"]["source"] = {"subagent": {"thread_spawn": {
        "parent_thread_id": "read-parent", "depth": 1, "agent_path": "/root/child",
    }}}
    parent_path = write_session(root, "parent.jsonl", parent)
    child_path = write_session(root, "child.jsonl", child)
    baseline = app.refresh()
    baseline_tokens = baseline["stats"]["total_tokens"]

    stat_by_owner = {
        "read-parent": parent_path.stat(),
        "read-child": child_path.stat(),
    }
    path_by_owner = {"read-parent": parent_path, "read-child": child_path}
    for stored in app.store.health_sources_for():
        owner = stored.thread_id
        complete = HealthSource(stored.source_key, owner, stored.parent_thread_id,
                                producer_coverage="complete", usage_coverage="complete",
                                compaction_coverage="complete")
        with app.store.connect() as conn:
            with conn:
                app.store._upsert_health(conn, complete, stat_by_owner[owner],
                                         str(path_by_owner[owner]))
    app.store.rebuild_snapshot(
        lambda conn, rows: app._build_from_rows(conn, rows, app.pricing_profile),
        app.pricing_profile.profile_version,
    )
    complete_snapshot = app.snapshot(period="90d", breakdown="model", project=[], model=[], reasoning=[],
                                     sort="total_tokens", direction="desc", limit="all", metric="tokens")
    complete_parent = next(item for item in complete_snapshot["conversations"]
                           if item["thread_id"] == "read-parent")
    assert complete_parent["health"]["descendants_compaction"]["count"] == 0
    assert complete_parent["health"]["descendants_compaction"]["coverage"] == "complete"

    child_path.write_text(child_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    original_parser = service_module.session_and_health_from_jsonl
    def failed_child(path: Path, *, source_root: Path):
        if path.name == "child.jsonl":
            return None, None
        return original_parser(path, source_root=source_root)
    monkeypatch.setattr(service_module, "session_and_health_from_jsonl", failed_child)
    failed_snapshot = app.refresh()
    failed_parent = next(item for item in failed_snapshot["conversations"]
                         if item["thread_id"] == "read-parent")
    assert failed_parent["health"]["descendants_compaction"]["count"] is None
    assert failed_parent["health"]["descendants_compaction"]["coverage"] == "partial"
    assert failed_snapshot["stats"]["total_tokens"] == baseline_tokens
    with app.store.connect() as conn:
        reasons = json.loads(conn.execute(
            "SELECT value FROM health_meta WHERE key='collection_reasons'"
        ).fetchone()[0])
    assert reasons == ["source_read_failure"]

    monkeypatch.setattr(service_module, "session_and_health_from_jsonl", original_parser)
    retried = app.refresh()
    assert retried["stats"]["total_tokens"] == baseline_tokens
    with app.store.connect() as conn:
        reasons = json.loads(conn.execute(
            "SELECT value FROM health_meta WHERE key='collection_reasons'"
        ).fetchone()[0])
    assert reasons == []


def test_interrupted_discovery_keeps_previous_snapshot_and_accounting_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, root = service(tmp_path)
    first_path = write_session(root, "first.jsonl", records(thread="first", totals=[usage(10, 0)]))
    write_session(root, "second.jsonl", records(thread="second", totals=[usage(20, 0)]))
    before = app.refresh()
    before["__health_usage_calls"] = app.store.latest_snapshot()["__health_usage_calls"]
    first_path.write_text("\n".join(json.dumps(row) for row in
                                     records(thread="first", totals=[usage(500, 0)])) + "\n",
                         encoding="utf-8")

    def interrupted(_source_root: Path):
        yield first_path
        raise OSError("synthetic directory traversal failure")

    monkeypatch.setattr(service_module, "iter_session_files", interrupted)
    with pytest.raises(OSError, match="synthetic directory traversal failure"):
        app.refresh()

    after = app.store.latest_snapshot()
    after.pop("__timeline", None)
    assert after == before
    with app.store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM source_sessions").fetchone()[0] == 2
    assert after["stats"]["total_tokens"] == 30


@pytest.mark.usefixtures("dated_session_clock")
def test_group_pagination_applies_limit_to_roots_and_flattens_selected_group(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    for index in range(24):
        write_session(root, f"high/{index:02d}.jsonl", records(thread=f"high-{index:02d}",
                                                                  totals=[usage(30, 10)]))
    parent = records(thread="cutoff-parent", totals=[usage(10, 5)])
    child = records(thread="cutoff-child", totals=[usage(10, 5)])
    child[0]["payload"]["source"] = {"subagent": {"thread_spawn": {  # type: ignore[index]
        "parent_thread_id": "cutoff-parent", "depth": 1, "agent_path": "/root/cutoff",
    }}}
    write_session(root, "cutoff-parent.jsonl", parent)
    write_session(root, "cutoff-child.jsonl", child)
    write_session(root, "low.jsonl", records(thread="low", totals=[usage(1, 1)]))
    app.refresh()
    result = app.snapshot(period="90d", breakdown="model", project=[], model=[], reasoning=[],
                          sort="total_tokens", direction="desc", limit="25", metric="tokens")
    ids = {str(item["id"]) for item in result["conversations"]}
    assert result["total_conversations"] == 27 and result["total_groups"] == 26
    assert len(result["conversations"]) == 26
    assert {"cutoff-parent", "cutoff-child"}.issubset(ids) and "low" not in ids
    second = app.snapshot(period="90d", sort="total_tokens", direction="desc", limit="25", page=2)
    assert second["conversation_page"] == second["conversation_pages"] == 2
    assert [item["id"] for item in second["conversations"]] == ["low"]


@pytest.mark.usefixtures("dated_session_clock")
def test_group_aggregate_preserves_priced_subtotal_and_coverage(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    parent = records(thread="priced-parent", model="gpt-5.6-sol", totals=[usage(10, 5)])
    child = records(thread="unpriced-child", model="unknown-model", totals=[usage(20, 8)])
    child[0]["payload"]["source"] = {"subagent": {"thread_spawn": {  # type: ignore[index]
        "parent_thread_id": "priced-parent", "depth": 1, "agent_path": "/root/unpriced",
    }}}
    write_session(root, "priced-parent.jsonl", parent)
    write_session(root, "unpriced-child.jsonl", child)
    app.refresh()
    result = app.snapshot(period="90d", breakdown="model", project=[], model=[], reasoning=[],
                          sort="total_tokens", direction="desc", limit="all", metric="tokens")
    grouped_parent = result["conversations"][0]
    assert grouped_parent["id"] == "priced-parent" and grouped_parent["own_estimated_cost"] is not None
    assert grouped_parent["estimated_cost"] == grouped_parent["own_estimated_cost"]
    assert grouped_parent["total_tokens"] == 43
    assert grouped_parent["priced_tokens"] == 15
    assert grouped_parent["pricing_coverage"] == 15 / 43
    assert grouped_parent["cost_partial"] is True
    assert grouped_parent["own_cost_partial"] is False
    child_row = next(item for item in result["conversations"] if item["id"] == "unpriced-child")
    assert child_row["estimated_cost"] is None and child_row["priced_tokens"] == 0
    assert result["stats"]["total_tokens"] == 43
    assert result["stats"]["estimated_cost"] == grouped_parent["estimated_cost"]
    assert result["stats"]["cost_partial"] is True
    assert result["priced_coverage"] == 15 / 43
    assert sum(point["priced_tokens"] for point in result["series"]) == 15
    assert any(point["cost_partial"] for point in result["series"])
    assert sum(point["priced_tokens"] for point in result["breakdown"]) == 15
    assert result["unpriced_models"] == ["unknown-model"]

    by_project = app.snapshot(period="90d", breakdown="project", project=[], model=[], reasoning=[],
                              sort="estimated_cost", direction="desc", limit="all", metric="cost",
                              series_breakdown="project")
    assert by_project["conversations"][0]["id"] == "priced-parent"
    assert by_project["breakdown"][0]["cost_partial"] is True
    assert by_project["breakdown"][0]["pricing_coverage"] == 15 / 43
    assert by_project["series_groups"][0]["cost_partial"] is True
    assert by_project["series_groups"][0]["priced_tokens"] == 15


@pytest.mark.usefixtures("dated_session_clock")
def test_nested_subagents_aggregate_under_primary_and_cycles_remain_orphans(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    primary = records(thread="root", totals=[usage(10, 5, reasoning=1)])
    child = records(thread="child", totals=[usage(20, 8, reasoning=2)])
    grandchild = records(thread="grandchild", totals=[usage(7, 3, reasoning=4)])
    child[0]["payload"]["source"] = {"subagent": {"thread_spawn": {  # type: ignore[index]
        "parent_thread_id": "root", "depth": 1, "agent_path": "/root/child",
    }}}
    grandchild[0]["payload"]["source"] = {"subagent": {"thread_spawn": {  # type: ignore[index]
        "parent_thread_id": "child", "depth": 2, "agent_path": "/root/child/grandchild",
    }}}
    cycle_a = records(thread="cycle-a", totals=[usage(1, 1)])
    cycle_b = records(thread="cycle-b", totals=[usage(1, 1)])
    orphan = records(thread="missing-parent", totals=[usage(1, 1)])
    for source, parent_thread_id in ((cycle_a, "cycle-b"), (cycle_b, "cycle-a"),
                                     (orphan, "not-present")):
        source[0]["payload"]["source"] = {"subagent": {"thread_spawn": {  # type: ignore[index]
            "parent_thread_id": parent_thread_id, "depth": 1, "agent_path": "/root/orphan",
        }}}
    for name, source in (("root", primary), ("child", child), ("grandchild", grandchild),
                         ("cycle-a", cycle_a), ("cycle-b", cycle_b), ("orphan", orphan)):
        write_session(root, f"{name}.jsonl", source)
    app.refresh()

    result = app.snapshot(period="90d", breakdown="model", project=[], model=[], reasoning=[],
                          sort="total_tokens", direction="desc", limit="all", metric="tokens")
    ids = [str(item["id"]) for item in result["conversations"]]
    root_item = result["conversations"][ids.index("root")]
    child_item = result["conversations"][ids.index("child")]
    grandchild_item = result["conversations"][ids.index("grandchild")]
    assert ids[ids.index("root"):ids.index("root") + 3] == ["root", "child", "grandchild"]
    assert root_item["total_tokens"] == 53 and root_item["reasoning_tokens"] == 7
    assert root_item["group_child_count"] == 2 and root_item["group_aggregate"] is True
    assert child_item["parent_thread_id"] == "root" and grandchild_item["parent_thread_id"] == "child"
    assert child_item["group_root_thread_id"] == grandchild_item["group_root_thread_id"] == "root"
    for identifier in ("cycle-a", "cycle-b", "missing-parent"):
        item = result["conversations"][ids.index(identifier)]
        assert "group_aggregate" not in item and "group_root_thread_id" not in item
    assert result["total_conversations"] == 6 and result["total_groups"] == 4


def test_compatibility_check_distinguishes_supported_and_review_needed(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    write_session(root, "known.jsonl", records())
    supported = app.compatibility_check()
    assert supported["status"] == "supported" and supported["unknown_envelope_count"] == 0
    assert supported["unknown_reasons"] == {} and supported["affected_files"] == 0
    assert supported["impact"] == "none_confirmed"
    with (root / "known.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"timestamp": "2026-09-12T04:00:00Z", "type": "inter_agent_metadata", "payload": {}}) + "\n")
        stream.write(json.dumps({"timestamp": "2026-09-12T05:00:00Z", "type": "future_envelope", "payload": {}}) + "\n")
    review = app.compatibility_check()
    assert review["status"] == "review_needed" and review["unknown_envelope_count"] == 1
    assert review["unknown_reasons"] == {"future_envelope": 1}
    assert review["affected_files"] == 1
    assert review["impact"] == "none_confirmed"
    assert set(review) == {"status", "known_envelope_count", "unknown_envelope_count", "scanned_files", "last_scan_at", "coverage", "unknown_reasons", "affected_files", "impact"}


def test_compatibility_check_counts_unreadable_records_without_returning_content(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    path = write_session(root, "malformed-schema.jsonl", records())
    with path.open("a", encoding="utf-8") as stream:
        stream.write("not-json-and-private-content\n")
    result = app.compatibility_check()
    assert result["status"] == "review_needed" and result["unknown_envelope_count"] == 1
    assert result["unknown_reasons"] == {"malformed_record": 1}
    assert result["affected_files"] == 1
    assert result["impact"] == "possible_token_loss"
    assert "private-content" not in json.dumps(result)


def test_compatibility_check_counts_only_affected_files_without_returning_paths(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    write_session(root, "known.jsonl", records())
    first = write_session(root, "first-private-file.jsonl", records())
    second = write_session(root, "second-private-file.jsonl", records())
    with first.open("a", encoding="utf-8") as stream:
        stream.write("not-json\n")
    with second.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"timestamp": "2026-09-12T05:00:00Z", "type": "future_envelope", "payload": {}}) + "\n")
    result = app.compatibility_check()
    assert result["unknown_reasons"] == {"future_envelope": 1, "malformed_record": 1}
    assert result["affected_files"] == 2
    assert result["impact"] == "possible_token_loss"
    encoded = json.dumps(result)
    assert "first-private-file" not in encoded and "second-private-file" not in encoded


def test_compatibility_check_marks_unrecognized_only_logs_as_unsupported(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    write_session(root, "future-only.jsonl", [{"timestamp": "2026-09-12T05:00:00Z", "type": "future_envelope", "payload": {}}])
    result = app.compatibility_check()
    assert result["status"] == "unsupported"
    assert result["impact"] == "unsupported"


@pytest.mark.usefixtures("dated_session_clock")
def test_current_codex_metadata_overlays_title_and_project_without_reparsing(tmp_path: Path,
                                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    app, root = service(tmp_path)
    write_session(root, "identity.jsonl", records(thread="thread-identity"))
    metadata_db = tmp_path / "state.sqlite"
    with sqlite3.connect(metadata_db) as conn:
        conn.executescript("""
          CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL);
          CREATE TABLE threads (id TEXT PRIMARY KEY, title TEXT, name TEXT, project_id TEXT, cwd TEXT);
        """)
        conn.execute("INSERT INTO projects VALUES(?,?)", ("project-1", "current-project"))
        conn.execute("INSERT INTO threads VALUES(?,?,?,?,?)",
                     ("thread-identity", "prompt-derived title is ignored", "利用状況を確認", "project-1", "/private/repo/demo"))
    monkeypatch.setenv("CODEX_METADATA_DB", str(metadata_db))
    app.refresh()
    first = app.snapshot(period="90d", limit="all")["conversations"][0]
    assert first["title"] == "利用状況を確認" and first["project"] == "current-project"
    with sqlite3.connect(metadata_db) as conn:
        conn.execute("UPDATE projects SET name=? WHERE id=?", ("renamed-project", "project-1"))
        conn.execute("UPDATE threads SET name=? WHERE id=?", ("更新後のタスク名", "thread-identity"))
    second = app.snapshot(period="90d", limit="all")["conversations"][0]
    assert second["title"] == "更新後のタスク名" and second["project"] == "renamed-project"


def test_explicit_desktop_project_assignment_overrides_rollout_cwd(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    codex_home = tmp_path / ".codex"
    root = codex_home / "sessions"
    write_session(root, "identity.jsonl", records(thread="thread-assigned"))
    with sqlite3.connect(codex_home / "state_5.sqlite") as conn:
        conn.executescript("""
          CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL);
          CREATE TABLE threads (id TEXT PRIMARY KEY, name TEXT, project_id TEXT, cwd TEXT);
        """)
        conn.execute("INSERT INTO threads VALUES(?,?,?,?)",
                     ("thread-assigned", "Assigned task", None, "/private/repo/demo"))
    (codex_home / ".codex-global-state.json").write_text(json.dumps({
        "thread-project-assignments": {"thread-assigned": {"projectId": "project-1"}},
        "local-projects": {"project-1": {"id": "project-1", "name": "assigned-project"}},
    }), encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    app = UsageService(UsageStore(tmp_path / "usage.sqlite3"), root)
    row = app.refresh()["conversations"][0]
    assert row["title"] == "Assigned task" and row["project"] == "assigned-project"


def test_pricing_nonregular_target_returns_controlled_error(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    root.mkdir()
    profile_path = tmp_path / "profile-target"
    profile_path.mkdir()
    application = create_app(usage_source="session-jsonl", database=tmp_path / "api.sqlite3", source_root=root,
                             pricing_profile=profile_path)
    with TestClient(application, base_url="http://localhost") as client:
        assert client.put("/api/v1/pricing-profile", json=local_profile()).status_code == 422
        assert client.delete("/api/v1/pricing-profile").status_code == 422
        assert client.get("/api/v1/pricing-profile").json()["pricing"]["source"] == "bundled"


def test_coalesced_refresh_and_no_implicit_static_dir_in_test_source() -> None:
    # The helper is deterministic and may return None in an unbuilt checkout.
    assets = default_static_dir()
    assert assets is None or assets.is_dir()
    assert configured_port("9876") == 9876
    assert configured_port("80") == configured_port("invalid") == 8765


def test_default_pricing_profile_path_is_database_specific_and_overridable(tmp_path: Path,
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    first_db, second_db = tmp_path / "first.sqlite3", tmp_path / "second.sqlite3"
    assert default_pricing_profile_path(first_db) == tmp_path / "first.pricing-profile.json"
    assert default_pricing_profile_path(first_db) != default_pricing_profile_path(second_db)
    first = create_app(usage_source="session-jsonl", database=first_db, source_root=tmp_path / "sessions")
    second = create_app(usage_source="session-jsonl", database=second_db, source_root=tmp_path / "sessions")
    assert first.state.usage_service.pricing_profiles.path != second.state.usage_service.pricing_profiles.path
    configured = tmp_path / "explicit-profile.json"
    monkeypatch.setenv("AGENT_USAGE_PRICING_PROFILE", str(configured))
    from_environment = create_app(usage_source="session-jsonl", database=first_db, source_root=tmp_path / "sessions")
    from_argument = create_app(usage_source="session-jsonl", database=first_db, source_root=tmp_path / "sessions",
                               pricing_profile=tmp_path / "argument-profile.json")
    assert from_environment.state.usage_service.pricing_profiles.path == configured
    assert from_argument.state.usage_service.pricing_profiles.path == tmp_path / "argument-profile.json"


def test_database_symlink_is_rejected(tmp_path: Path) -> None:
    target = tmp_path / "target.sqlite3"
    target.touch()
    linked = tmp_path / "linked.sqlite3"
    linked.symlink_to(target)
    with pytest.raises(ValueError, match="symbolic link"):
        UsageStore(linked)


def test_overlapping_refresh_is_coalesced(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    write_session(root, "coalesce.jsonl", records())
    entered = threading.Event(); original = app.store.commit_refresh
    def delayed(*args: object, **kwargs: object) -> dict[str, object]:
        entered.set(); time.sleep(0.05)
        return original(*args, **kwargs)  # type: ignore[arg-type]
    app.store.commit_refresh = delayed  # type: ignore[method-assign]
    results: list[dict[str, object]] = []
    worker = threading.Thread(target=lambda: results.append(app.refresh())); worker.start()
    assert entered.wait(timeout=1)
    second = app.refresh(mode="active"); worker.join(timeout=1)
    assert not worker.is_alive() and results[0]["snapshot_id"] == second["snapshot_id"]


def test_full_refresh_waiting_on_active_runs_one_discovery_pass(tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    app, root = service(tmp_path)
    known = write_session(root, "known.jsonl", records(totals=[usage(100, 20)]))
    app.refresh()
    known.write_text("\n".join(json.dumps(record) for record in records(totals=[usage(100, 20), usage(3000, 100)])) + "\n",
                     encoding="utf-8")
    entered, release = threading.Event(), threading.Event()
    original_parse = service_module.session_and_health_from_jsonl
    original_scan = service_module.iter_session_files
    full_scan_calls = 0

    def blocked_parse(path: Path, *, source_root: Path):
        entered.set()
        assert release.wait(timeout=2)
        return original_parse(path, source_root=source_root)

    def counted_full_scan(source_root: Path):
        nonlocal full_scan_calls
        full_scan_calls += 1
        yield from original_scan(source_root)

    monkeypatch.setattr(service_module, "session_and_health_from_jsonl", blocked_parse)
    monkeypatch.setattr(service_module, "iter_session_files", counted_full_scan)
    active_results: list[dict[str, object]] = []
    full_results: list[dict[str, object]] = []
    active_thread = threading.Thread(target=lambda: active_results.append(app.refresh(mode="active")))
    active_thread.start()
    assert entered.wait(timeout=1)
    write_session(root, "discovered-by-full.jsonl", records(thread="discovered-by-full", totals=[usage(40, 10)]))
    full_thread = threading.Thread(target=lambda: full_results.append(app.refresh(mode="full")))
    duplicate_full_thread = threading.Thread(target=lambda: full_results.append(app.refresh(mode="full")))
    full_thread.start(); duplicate_full_thread.start()
    deadline = time.monotonic() + 1
    while not app._full_refresh_pending and time.monotonic() < deadline:
        time.sleep(0.005)
    assert app._full_refresh_pending
    release.set()
    active_thread.join(timeout=2); full_thread.join(timeout=2); duplicate_full_thread.join(timeout=2)
    assert not active_thread.is_alive() and not full_thread.is_alive() and not duplicate_full_thread.is_alive()
    assert full_scan_calls == 1
    assert active_results[0]["stats"]["sessions"] == 1
    assert active_results[0]["stats"]["total_tokens"] == 3100
    assert len(full_results) == 2 and {item["snapshot_id"] for item in full_results} == {full_results[0]["snapshot_id"]}
    assert all(item["stats"]["sessions"] == 2 and item["stats"]["total_tokens"] == 3150
               for item in full_results)


def test_active_refresh_is_bounded_does_not_discover_or_reconcile_and_reuses_snapshot(tmp_path: Path,
                                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    app, root = service(tmp_path)
    for index in range(72):
        write_session(root, f"bulk/{index:03d}.jsonl", records(thread=f"thread-{index:03d}"))
    baseline = app.refresh()
    candidates = app.store.recent_source_paths(limit=10_000)
    assert len(candidates) == 64
    candidate_paths = {Path(path) for _, path in candidates}
    target = Path(candidates[0][1])
    assert target in candidate_paths
    write_session(root, "newly-discovered.jsonl", records(thread="newly-discovered"))

    original_parse = service_module.session_and_health_from_jsonl
    parsed_paths: list[Path] = []

    def tracked_parse(path: Path, *, source_root: Path):
        parsed_paths.append(path.resolve())
        return original_parse(path, source_root=source_root)

    def unexpected_full_scan(_source_root: Path):
        raise AssertionError("active refresh must not discover session files")

    monkeypatch.setattr(service_module, "session_and_health_from_jsonl", tracked_parse)
    monkeypatch.setattr(service_module, "iter_session_files", unexpected_full_scan)
    unchanged = app.refresh(mode="active")
    assert unchanged["snapshot_id"] == baseline["snapshot_id"] and not parsed_paths
    assert unchanged["stats"]["sessions"] == 72

    target_index = int(target.stem)
    target.write_text("\n".join(json.dumps(record) for record in records(
        thread=f"thread-{target_index:03d}", totals=[usage(100, 20), usage(180, 90)])) + "\n",
        encoding="utf-8")
    refreshed = app.refresh(mode="active")
    assert refreshed["snapshot_id"] != baseline["snapshot_id"]
    assert parsed_paths == [target.resolve()]
    assert refreshed["stats"]["sessions"] == 72
    assert str(root) not in json.dumps(refreshed)


def test_refresh_api_allowlists_active_mode(tmp_path: Path) -> None:
    _, root = service(tmp_path)
    write_session(root, "api-mode.jsonl", records())
    application = create_app(usage_source="session-jsonl", database=tmp_path / "api.sqlite3", source_root=root)
    with TestClient(application, base_url="http://localhost") as client:
        full = client.post("/api/v1/refresh").json()
        active = client.post("/api/v1/refresh?mode=active")
        assert active.status_code == 200 and active.json()["snapshot_id"] == full["snapshot_id"]
        assert client.post("/api/v1/refresh?mode=unknown").status_code == 422


def local_profile(*, input_rate: float = 8) -> dict[str, object]:
    return {"schema_version": 1, "profile_version": "team-budget-2026-10", "currency": "JPY",
            "effective_from": "2026-10-01", "model_rates": {"gpt-5.6-sol": {
                "input": input_rate, "cached_input": 0.8, "cache_write": 10, "output": 40}}}


@pytest.mark.parametrize(("input_tokens", "cached", "written", "output_tokens", "expected"), [
    (1_000_000, 0, 0, 0, 1.0),
    (1_000_000, 1_000_000, 0, 0, 0.05),
    (1_000_000, 0, 1_000_000, 0, 1.25),
    (0, 0, 0, 1_000_000, 5.0),
])
def test_terra_standard_token_category_prices(input_tokens, cached, written, output_tokens, expected):
    assert estimate_cost("gpt-6.1-terra", input_tokens=input_tokens, cached_input_tokens=cached,
                         cache_write_tokens=written, output_tokens=output_tokens) == expected


def test_terra_snapshot_does_not_double_count_cached_input_or_reasoning(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    write_session(root, "terra.jsonl", records(model="gpt-6.1-terra"))
    snapshot = app.refresh()
    item = snapshot["conversations"][0]
    assert item["total_tokens"] == 220 and item["reasoning_tokens"] == 7
    # 80 uncached + 50 cached + 10 written input, and 80 output (including reasoning).
    assert item["estimated_cost"] == 0.000495
    assert snapshot["stats"]["estimated_cost"] == 0.000495
    assert snapshot["priced_coverage"] == 1.0


def test_pricing_profile_validation_is_strict_and_bundled_defaults_are_immutable(tmp_path: Path) -> None:
    assert estimate_cost("gpt-5.6-sol", input_tokens=140, cached_input_tokens=50,
                         cache_write_tokens=10, output_tokens=80) == 0.0028875
    assert estimate_cost("gpt-6.1-sol", input_tokens=140, cached_input_tokens=50,
                         cache_write_tokens=10, output_tokens=80) == 0.00099
    assert estimate_cost("gpt-6-sol", input_tokens=140, cached_input_tokens=50,
                         cache_write_tokens=10, output_tokens=80) == 0.000995
    assert estimate_cost("gpt-6-luna", input_tokens=140, cached_input_tokens=50,
                         cache_write_tokens=10, output_tokens=80) == 0.00004975
    with pytest.raises(TypeError):
        BUNDLED_PRICING_PROFILE.rates["new-model"] = BUNDLED_PRICING_PROFILE.rates["gpt-5.6-sol"]  # type: ignore[index]
    for invalid in ({}, {**local_profile(), "extra": True}, {**local_profile(), "effective_from": "2026-13-01"},
                    {**local_profile(), "model_rates": {"gpt 5.6": {"input": 1, "cached_input": 1, "cache_write": 1, "output": 1}}},
                    {**local_profile(), "model_rates": {"gpt-5.6-sol": {"input": float("nan"), "cached_input": 1, "cache_write": 1, "output": 1}}}):
        with pytest.raises(ValueError, match="invalid pricing profile"):
            validate_profile(invalid)
    profiles = PricingProfileStore(tmp_path / "pricing-profile.json")
    profiles.activate(local_profile())
    active = profiles.active
    with pytest.raises(ValueError):
        profiles.activate({"schema_version": 1})
    assert profiles.active is active
    assert json.loads((tmp_path / "pricing-profile.json").read_text(encoding="utf-8"))["profile_version"] == "team-budget-2026-10"


def test_pricing_profile_limits_and_control_characters_preserve_active_profile(tmp_path: Path) -> None:
    profiles = PricingProfileStore(tmp_path / "pricing-profile.json")
    profiles.activate(local_profile(input_rate=MAX_RATE_PER_MILLION_TOKENS))
    active = profiles.active
    assert math.isfinite(estimate_cost("gpt-5.6-sol", input_tokens=MAX_TOKEN_VALUE,
                                       cached_input_tokens=0, cache_write_tokens=0,
                                       output_tokens=0, profile=active) or 0)
    too_large = local_profile(input_rate=MAX_RATE_PER_MILLION_TOKENS + 1)
    too_many_rates = {**local_profile(), "model_rates": {
        f"model-{number}": {"input": 1, "cached_input": 1, "cache_write": 1, "output": 1}
        for number in range(MAX_MODEL_RATES + 1)}}
    control_character = {**local_profile(), "profile_version": "team\nbudget"}
    for invalid in (too_large, too_many_rates, control_character):
        with pytest.raises(ValueError, match="invalid pricing profile"):
            profiles.activate(invalid)
        assert profiles.active is active
    assert validate_profile({**local_profile(), "model_rates": {
        f"model-{number}": {"input": 1, "cached_input": 1, "cache_write": 1, "output": 1}
        for number in range(MAX_MODEL_RATES)}}).rates


def test_local_pricing_profile_prefers_exact_model_rate_before_alias() -> None:
    payload = local_profile()
    payload["model_rates"]["gpt-5.6"] = {"input": 1, "cached_input": 0.1,
                                            "cache_write": 1, "output": 2}  # type: ignore[index]
    profile = validate_profile(payload)
    exact = estimate_cost("gpt-5.6", input_tokens=100, cached_input_tokens=0,
                          cache_write_tokens=0, output_tokens=10, profile=profile)
    fallback = estimate_cost("gpt-5.6-sol", input_tokens=100, cached_input_tokens=0,
                             cache_write_tokens=0, output_tokens=10, profile=profile)
    assert exact == 0.00012
    assert fallback == 0.0012


@pytest.mark.usefixtures("dated_session_clock")
def test_pricing_profile_api_reprices_existing_snapshot_and_reset_restores_bundled(tmp_path: Path) -> None:
    _, root = service(tmp_path)
    write_session(root, "priced.jsonl", records())
    profile_path = tmp_path / "profile.json"
    app = create_app(usage_source="session-jsonl", database=tmp_path / "api.sqlite3", source_root=root, pricing_profile=profile_path)
    with TestClient(app, base_url="http://localhost") as client:
        baseline = client.post("/api/v1/refresh").json()
        assert baseline["pricing"] == {"source": "bundled", "provenance": "bundled-defaults",
                                       "schema_version": 1, "profile_version": "2026-12-13-standard",
                                       "currency": "USD", "effective_from": "2026-12-13", "priced_models": 11}
        invalid = client.put("/api/v1/pricing-profile", json={"schema_version": 1})
        assert invalid.status_code == 422
        assert client.get("/api/v1/pricing-profile").json()["pricing"]["source"] == "bundled"
        bundled_profile = client.get("/api/v1/pricing-profile").json()["profile"]
        assert bundled_profile["schema_version"] == 1 and len(bundled_profile["model_rates"]) == 11
        changed = client.put("/api/v1/pricing-profile", json=local_profile()).json()
        assert changed["pricing"]["source"] == "local-profile"
        assert changed["pricing"]["provenance"] == "local-user-managed"
        assert changed["profile"] == local_profile()
        priced = client.get("/api/v1/snapshot?limit=all").json()
        assert priced["currency"] == "JPY" and priced["stats"]["estimated_cost"] == 0.00398
        assert profile_path.exists() and stat.S_IMODE(profile_path.stat().st_mode) == 0o600
        reset = client.delete("/api/v1/pricing-profile").json()
        assert reset["pricing"]["source"] == "bundled" and not profile_path.exists()
        assert reset["profile"] == bundled_profile
        assert client.get("/api/v1/snapshot?limit=all").json()["stats"]["estimated_cost"] == 0.0028875


def test_pricing_rebuild_preserves_persisted_health_collection_time(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    write_session(root, "priced-health.jsonl", records())
    snapshot = app.refresh()
    before = snapshot["conversations"][0]["health"]["collected_at"]
    assert isinstance(before, str)

    app.activate_pricing_profile(local_profile())
    after = app.store.latest_snapshot()["conversations"][0]["health"]["collected_at"]
    assert after == before

    app.reset_pricing_profile()
    reset = app.store.latest_snapshot()["conversations"][0]["health"]["collected_at"]
    assert reset == before


def test_health_collection_time_is_scoped_to_each_conversation(tmp_path: Path) -> None:
    app, root = service(tmp_path)
    write_session(root, "a.jsonl", records(thread="thread-a"))
    write_session(root, "b.jsonl", records(thread="thread-b"))
    app.refresh()
    with app.store.connect() as conn:
        conn.execute("UPDATE health_sources SET updated_at=?",
                     ("2030-01-01T00:00:00Z",))
        conn.commit()
    with app.store.connect() as conn:
        with conn:
            app.store._upsert_health(conn,
                HealthSource("synthetic-extra", "thread-a", None,
                             producer_coverage="complete", usage_coverage="complete",
                             compaction_coverage="complete"),
                SimpleNamespace(st_mtime_ns=1, st_size=1), "/synthetic/extra.jsonl")
        conn.execute("UPDATE health_sources SET updated_at=? WHERE source_key=?",
                     ("2030-01-01T00:00:00.100000Z", "synthetic-extra"))
        conn.commit()

    app.activate_pricing_profile(local_profile())
    initial = {item["thread_id"]: item["health"]["collected_at"]
               for item in app.store.latest_snapshot()["conversations"]}
    assert initial == {"thread-a": "2030-01-01T00:00:00.100000Z", "thread-b": "2030-01-01T00:00:00Z"}
    with app.store.connect() as conn:
        conn.execute("UPDATE health_sources SET updated_at=? WHERE thread_id=?",
                     ("2030-01-01T00:01:00Z", "thread-b"))
        conn.commit()
    app.reset_pricing_profile()
    updated = {item["thread_id"]: item["health"]["collected_at"]
               for item in app.store.latest_snapshot()["conversations"]}
    assert updated == {"thread-a": initial["thread-a"], "thread-b": "2030-01-01T00:01:00Z"}


def test_pricing_profile_rebuild_failure_rolls_back_file_profile_and_snapshot(tmp_path: Path,
                                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    app, root = service(tmp_path)
    write_session(root, "priced.jsonl", records())
    app.refresh()
    original_rebuild = app.store.rebuild_snapshot

    def failed_rebuild(*args: object, **kwargs: object) -> dict[str, object]:
        raise RuntimeError("injected rebuild failure")

    def assert_unchanged(snapshot: dict[str, object], profile: dict[str, object], contents: bytes | None) -> None:
        assert app.store.latest_snapshot() == snapshot
        assert app.pricing_profile.api_view() == profile
        path = app.pricing_profiles.path
        assert (path.read_bytes() if path.exists() else None) == contents

    # bundled -> local: neither an override file nor active bundled profile changes.
    bundled_snapshot = app.store.latest_snapshot(); bundled_profile = app.pricing_profile.api_view()
    monkeypatch.setattr(app.store, "rebuild_snapshot", failed_rebuild)
    with pytest.raises(RuntimeError, match="injected"):
        app.activate_pricing_profile(local_profile())
    assert_unchanged(bundled_snapshot, bundled_profile, None)

    # Establish local state, then verify local -> new local and local -> reset rollback.
    monkeypatch.setattr(app.store, "rebuild_snapshot", original_rebuild)
    app.activate_pricing_profile(local_profile())
    local_snapshot = app.store.latest_snapshot(); local_profile_view = app.pricing_profile.api_view()
    local_contents = app.pricing_profiles.path.read_bytes()
    monkeypatch.setattr(app.store, "rebuild_snapshot", failed_rebuild)
    with pytest.raises(RuntimeError, match="injected"):
        app.activate_pricing_profile(local_profile(input_rate=9))
    assert_unchanged(local_snapshot, local_profile_view, local_contents)
    with pytest.raises(RuntimeError, match="injected"):
        app.reset_pricing_profile()
    assert_unchanged(local_snapshot, local_profile_view, local_contents)


def test_pricing_profile_request_and_disk_size_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, root = service(tmp_path)
    profile_path = tmp_path / "profile.json"
    app = create_app(usage_source="session-jsonl", database=tmp_path / "api.sqlite3", source_root=root, pricing_profile=profile_path)
    with TestClient(app, base_url="http://localhost") as client:
        assert client.put("/api/v1/pricing-profile", content=b"{").status_code == 422
        assert client.put("/api/v1/pricing-profile", content=b"[]").status_code == 422
        assert client.put("/api/v1/pricing-profile", content=b"{" + b" " * MAX_PROFILE_BYTES).status_code == 413
    profile_path.write_bytes(b"{" + b" " * MAX_PROFILE_BYTES)
    assert PricingProfileStore(profile_path).active is BUNDLED_PRICING_PROFILE
    profile_path.write_text(json.dumps(local_profile()), encoding="utf-8")
    os.chmod(profile_path, 0o644)
    assert PricingProfileStore(profile_path).active.source == "local-profile"
    assert stat.S_IMODE(profile_path.stat().st_mode) == 0o600
    monkeypatch.setattr(pricing_module.os, "chmod", lambda *_args: (_ for _ in ()).throw(OSError("denied")))
    assert PricingProfileStore(profile_path).active is BUNDLED_PRICING_PROFILE


def test_refresh_and_pricing_mutation_are_serialized_with_consistent_snapshot(tmp_path: Path,
                                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    app, root = service(tmp_path)
    write_session(root, "priced.jsonl", records())
    entered, proceed, updated = threading.Event(), threading.Event(), threading.Event()
    original_parse = service_module.session_and_health_from_jsonl

    def blocked_parse(path: Path, *, source_root: Path):
        entered.set()
        assert proceed.wait(timeout=2)
        return original_parse(path, source_root=source_root)

    monkeypatch.setattr(service_module, "session_and_health_from_jsonl", blocked_parse)
    refreshed: list[dict[str, object]] = []
    changed: list[tuple[dict[str, object], object]] = []
    refresh_thread = threading.Thread(target=lambda: refreshed.append(app.refresh()))
    mutation_thread = threading.Thread(target=lambda: (changed.append(app.activate_pricing_profile(local_profile())), updated.set()))
    refresh_thread.start(); assert entered.wait(timeout=1)
    mutation_thread.start(); assert not updated.wait(timeout=0.05)
    proceed.set(); refresh_thread.join(timeout=2); mutation_thread.join(timeout=2)
    assert not refresh_thread.is_alive() and not mutation_thread.is_alive()
    assert refreshed[0]["currency"] == "USD"
    assert refreshed[0]["pricing"]["profile_version"] == "2026-12-13-standard"
    mutation_snapshot, mutation_profile = changed[0]
    assert mutation_profile.currency == mutation_snapshot["currency"] == "JPY"
    assert mutation_profile.profile_version == mutation_snapshot["pricing"]["profile_version"]
    assert mutation_snapshot["stats"]["estimated_cost"] == 0.00398


def test_first_snapshot_does_not_hold_mutation_lock_while_waiting_for_refresh(tmp_path: Path,
                                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    app, root = service(tmp_path)
    write_session(root, "first.jsonl", records())
    refresh_ready = threading.Event()
    allow_refresh_lock = threading.Event()
    original_lock = app._mutation_lock

    class DelayedFirstAcquire:
        delayed = False

        def __enter__(self):
            if not self.delayed and threading.current_thread().name == "initial-refresh":
                self.delayed = True
                refresh_ready.set()
                assert allow_refresh_lock.wait(timeout=1)
            original_lock.acquire()
            return self

        def __exit__(self, *_args: object) -> None:
            original_lock.release()

    monkeypatch.setattr(app, "_mutation_lock", DelayedFirstAcquire())
    refresh_result: list[dict[str, object]] = []
    snapshot_result: list[dict[str, object]] = []
    initial = threading.Thread(name="initial-refresh", daemon=True,
                               target=lambda: refresh_result.append(app.refresh()))
    reader = threading.Thread(name="initial-snapshot", daemon=True,
                              target=lambda: snapshot_result.append(app.snapshot(
                                  period="7d", metric="tokens", breakdown="model",
                                  project=[], model=[], reasoning=[], sort="total_tokens",
                                  direction="desc", limit="50")))
    initial.start()
    assert refresh_ready.wait(timeout=1)
    reader.start()
    allow_refresh_lock.set()
    initial.join(timeout=2)
    reader.join(timeout=2)
    assert not initial.is_alive() and not reader.is_alive()
    assert refresh_result and snapshot_result
