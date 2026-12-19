from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys

from agent_usage_insights.hook_capture import append_hook, normalize_hook_input
from agent_usage_insights.hook_usage import HookUsageService
from agent_usage_insights.pricing import BUNDLED_PRICING_PROFILE, PricingProfileStore, estimate_cost
from agent_usage_insights.service import UsageService
from agent_usage_insights.store import UsageStore


ROOT = Path(__file__).resolve().parents[1]
MANAGED = ROOT / "native-mac" / "managed_hook.py"


def test_session_model_switch_routes_tokens_and_cost_by_point(tmp_path):
    start = datetime.now(UTC) - timedelta(hours=2)
    first, second = "gpt-5.6-sol", "gpt-6.1-terra"
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    events = [
        ("session_meta", {"id": "synthetic-thread", "cwd": "/synthetic/Atlas"}),
        ("turn_context", {"model": first, "effort": "high"}),
        ("event_msg", {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 100}}}),
        ("turn_context", {"model": second, "effort": "medium"}),
        ("event_msg", {"type": "token_count", "info": {
            "last_token_usage": {"input_tokens": 20}, "total_token_usage": {"input_tokens": 120},
        }}),
    ]
    (sessions / "switch.jsonl").write_text("".join(json.dumps({
        "timestamp": (start + timedelta(minutes=index)).isoformat(),
        "type": kind,
        "payload": payload,
    }) + "\n" for index, (kind, payload) in enumerate(events)))
    service = UsageService(UsageStore(tmp_path / "usage.sqlite3"), sessions)
    service.refresh()
    all_usage = service.snapshot(period="3h", breakdown="model_reasoning", series_breakdown="model_reasoning")
    assert all_usage["stats"]["total_tokens"] == 120
    row = all_usage["conversations"][0]
    assert (row["model"], row["reasoning"], row["quality"]) == ("Multiple models", "mixed", "complete")
    expected = {f"{first} · high": 100, f"{second} · medium": 20}
    for key in ("breakdown", "series_groups"):
        assert {group["label"]: group["tokens"] for group in all_usage[key]} == expected
    for model, effort, n, start_minute, end_minute in (
        (first, "high", 100, 0, 3), (second, "medium", 20, 3, 5)
    ):
        cost = estimate_cost(model, input_tokens=n, cached_input_tokens=0,
                             cache_write_tokens=0, output_tokens=0, profile=BUNDLED_PRICING_PROFILE)
        assert cost is not None
        for selected in (
            service.snapshot(period="3h", model=[model], reasoning=[effort]),
            service.snapshot(start=(start + timedelta(minutes=start_minute)).isoformat(),
                             end=(start + timedelta(minutes=end_minute)).isoformat()),
        ):
            assert selected["stats"]["total_tokens"] == n
            assert selected["stats"]["estimated_cost"] == cost
            assert selected["conversations"][0]["reasoning"] == effort
    assert service.snapshot(period="3h", model=first, reasoning="medium")["total_conversations"] == 0

    # An older saved timeline had the final model on every point. A refresh
    # recovers attribution from source rather than pricing it as that model.
    with service.store.connect() as conn:
        raw_timeline = json.loads(conn.execute("SELECT timeline FROM snapshots").fetchone()[0])
        for point in raw_timeline:
            point.pop("reasoning")
            point["model"] = second
        conn.execute("UPDATE snapshots SET timeline=?", (json.dumps(raw_timeline),))
        conn.execute("ALTER TABLE token_snapshots DROP COLUMN model")
        conn.execute("ALTER TABLE token_snapshots DROP COLUMN reasoning")
        conn.commit()
    service = UsageService(UsageStore(service.store.database), sessions)
    saved = service.snapshot(period="3h")
    assert saved["stats"]["total_tokens"] == 120 and saved["stats"]["priced_tokens"] == 0
    assert saved["filter_options"]["models"] == ["unknown"]
    service.refresh()
    assert service.snapshot(period="3h", model=first)["stats"]["total_tokens"] == 100


def test_disconnected_managed_capture_keeps_history_and_blocks_effort(tmp_path):
    home = tmp_path.resolve() / "codex"
    home.mkdir(mode=0o700)
    managed = tmp_path.resolve() / "managed"
    manager_type = runpy.run_path(str(MANAGED))["ManagedHook"]
    manager = manager_type(managed, home)
    assert manager.run("connect")["state"] == "waiting"
    event = json.loads((ROOT / "tests/fixtures/usage-source-preview/hook.ndjson").read_text().splitlines()[0])["event"]
    append_hook(manager.spool, normalize_hook_input(json.dumps(event).encode()))
    assert manager.run("refresh")["first"]["tokens"] == 120
    assert manager.run("disconnect")["state"] == "disconnected"
    restarted = manager_type(managed, home)
    saved = restarted.run("refresh")
    assert saved == {"state": "disconnected", "config": str(restarted.config), "hasUsage": True}
    payload = {"resourceLogs": [{"scopeLogs": [{"logRecords": [{"attributes": [
        {"key": key, "value": {"stringValue": value}}
        for key, value in {
            "event.name": "codex.sse_event", "event.kind": "response.completed",
            "event.timestamp": datetime.now(UTC).isoformat(),
            "conversation.id": "synthetic-thread", "model": "gpt-5.6-sol",
            "model_reasoning_effort": "high",
            "input_token_count": "100", "cached_token_count": "0", "cache_write_token_count": "0",
            "output_token_count": "20", "reasoning_token_count": "0",
        }.items()
    ]}]}]}]}

    def record_effort():
        subprocess.run([sys.executable, str(MANAGED), "record-effort", str(managed)],
                       input=json.dumps(payload), text=True, check=True)

    record_effort()
    assert not manager.effort.exists()
    assert restarted.run("connect")["state"] == "waiting"
    waiting = restarted.run("refresh")
    assert waiting == {**saved, "state": "waiting"}
    record_effort()
    assert not manager.effort.exists()
    attributes = payload["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]["attributes"]
    next(field for field in attributes if field["key"] == "event.timestamp")["value"]["stringValue"] = datetime.now(UTC).isoformat()
    record_effort()
    with sqlite3.connect(manager.effort) as conn:
        assert conn.execute("SELECT effort FROM effort_samples").fetchall() == [("high",)]
    append_hook(manager.spool, normalize_hook_input(json.dumps({**event, "request_id": "after-reconnect"}).encode()))
    ready = restarted.run("refresh")
    assert ready["state"] == "ready" and ready["first"]["tokens"] == 120
    assert "first" not in restarted.run("refresh")
    append_hook(manager.spool, normalize_hook_input(json.dumps({
        **event, "thread_id": "second-thread", "request_id": "second-thread-request",
    }).encode()))
    restarted.run("refresh")
    snapshot = HookUsageService(UsageStore(manager.database), manager.spool,
                                PricingProfileStore(manager.pricing)).snapshot(period="3h")
    assert snapshot["stats"]["sessions"] == 1
    assert snapshot["total_conversations"] == 2
    assert snapshot["stats"]["incomplete_conversations"] == 0
    assert restarted.run("uninstall-delete")["cleared"]
    record_effort()
    assert not manager.effort.exists()


def test_unreconciled_counters_keep_reported_requests_and_mark_partial(tmp_path):
    source = tmp_path / "sessions"
    source.mkdir()
    start = datetime.now(UTC) - timedelta(minutes=5)
    points = [
        {"total_token_usage": {"input_tokens": 100}},
        {"last_token_usage": {"input_tokens": 20}, "total_token_usage": {"input_tokens": 200}},
        {"total_token_usage": {"input_tokens": 205}},
    ]
    records = [{"type": "turn_context", "timestamp": start.isoformat(),
                "payload": {"model": "gpt-5.6-sol", "effort": "high"}}, *(
        {"type": "event_msg", "timestamp": (start + timedelta(seconds=index)).isoformat(),
         "payload": {"type": "token_count", "info": point}} for index, point in enumerate(points, 1)
    )]
    (source / "partial.jsonl").write_text("".join(json.dumps(record) + "\n" for record in records))
    service = UsageService(UsageStore(tmp_path / "usage.sqlite3"), source)
    service.refresh()
    result = service.snapshot(period="3h")
    assert result["stats"]["total_tokens"] == 125
    assert result["stats"]["incomplete_conversations"] == 1
    assert result["conversations"][0]["quality_reasons"] == ["token_counter_discontinuity"]
