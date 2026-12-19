from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
import time

from fastapi.testclient import TestClient
import pytest

from agent_usage_insights.app import create_app
from agent_usage_insights.hook_capture import append_hook, normalize_hook_input, read_hook
from agent_usage_insights.service import UsageService


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "usage-source-preview"
NATIVE = ROOT / "native-mac" / "full_read_only_helper.py"


def records():
    return [json.loads(line)["event"] for line in (FIXTURES / "hook.ndjson").read_text().splitlines()]


def archive(tmp_path):
    directory = tmp_path / "capture"
    directory.mkdir(mode=0o700)
    return directory / "hook.sqlite3"


def capture_at(spool, event, timestamp, *, capture_turn_id=False):
    record = json.loads(normalize_hook_input(json.dumps(event).encode(), capture_turn_id=capture_turn_id))
    record["observed_at"] = timestamp.isoformat()
    append_hook(spool, json.dumps(record))


def client(**settings):
    return TestClient(create_app(**settings), base_url="http://127.0.0.1")


def test_otlp_effort_matches_completed_attempts_and_keeps_totals(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_USAGE_CODEX_OTEL_INGEST", raising=False)
    spool = archive(tmp_path)
    first, _, _ = records()
    now = datetime.now(UTC) - timedelta(minutes=5)
    for offset in (0, 40, 43, 100):
        capture_at(spool, {**first, "request_id": f"request-{offset}"}, now + timedelta(seconds=offset))

    def log(offset, effort):
        usage = first["token_usage"]
        attributes = {
            "event.name": "codex.sse_event", "event.kind": "response.completed",
            "event.timestamp": (now + timedelta(seconds=offset)).isoformat(),
            "conversation.id": first["thread_id"], "model": first["model"],
            "model_reasoning_effort": effort, "user.email": "synthetic@example.test",
        }
        counters = {
            "input_token_count": "input_tokens", "cached_token_count": "cached_input_tokens",
            "cache_write_token_count": "cache_write_input_tokens", "output_token_count": "output_tokens",
            "reasoning_token_count": "reasoning_output_tokens",
        }
        return {"body": {"stringValue": "synthetic-prompt"}, "timeUnixNano": "0", "attributes": [
            *({"key": k, "value": {"stringValue": v}} for k, v in attributes.items()),
            *({"key": k, "value": {"intValue": str(usage[v])}} for k, v in counters.items()),
        ]}

    records_to_send = [log(0, "high"), log(40, "medium"), log(100, "low"), log(0, "high")]
    payload = {"resourceLogs": [{"scopeLogs": [{"logRecords": records_to_send}]}]}
    with client(database=tmp_path / "usage.sqlite3", usage_source="codex-hook", hook_spool=spool) as web:
        web.post("/api/v1/refresh").raise_for_status()
        before = web.get("/api/v1/snapshot?period=3h").json()
        assert web.post("/v1/logs", json=payload, headers={"Origin": "http://127.0.0.1"}).status_code == 403
        web.post("/v1/logs", json=payload).raise_for_status()
        db = spool.with_name("codex-otel-effort.sqlite3")
        written = db.read_bytes()
        for value in (b"synthetic-prompt", b"synthetic@example.test", first["thread_id"].encode()):
            assert value not in written
        web.post("/api/v1/refresh").raise_for_status()
        after = web.get("/api/v1/snapshot?period=3h&breakdown=model_reasoning").json()
        assert before["stats"]["total_tokens"] == after["stats"]["total_tokens"]
        by_effort = {row["key"].split(" · ")[-1]: row["tokens"] for row in after["breakdown"]}
        per_attempt = first["token_usage"]["total_tokens"]
        assert by_effort == {"high": per_attempt, "low": per_attempt, "unknown": 2 * per_attempt}


def test_hook_thread_names_enrich_saved_web_and_native_views(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    index = tmp_path / "session_index.jsonl"
    spool = archive(tmp_path)
    first, _, second = records()
    other = deepcopy(second)
    other["thread_id"] = "synthetic-second-thread"
    now = datetime.now(UTC) - timedelta(minutes=5)
    for event in (first, other):
        capture_at(spool, event, now)
    settings = dict(database=tmp_path / "usage.sqlite3", source_root=sessions, hook_spool=spool,
                    usage_source="codex-hook")

    with client(**settings) as web:
        assert web.post("/api/v1/refresh").status_code == 200
        before = web.get("/api/v1/snapshot?period=3h").json()
        named, unnamed = sorted(before["conversations"], key=lambda row: row["total_tokens"], reverse=True)
        assert named["title"].startswith("Thread ") and unnamed["title"].startswith("Thread ")
        entries = [
            {"id": first["thread_id"], "thread_name": "Old name"},
            {"id": "unobserved-thread", "thread_name": "Unobserved name"},
            {"id": first["thread_id"], "thread_name": "新しいスレッド名", "prompt": "synthetic-secret"},
            {"id": other["thread_id"], "thread_name": "invalid\nname"},
        ]
        index.write_bytes(b"invalid json\n" + b"".join(json.dumps(entry).encode() + b"\n" for entry in entries)
                          + b'{"id":"unfinished"')
        source_bytes = index.read_bytes()
        captured_bytes = spool.read_bytes()
        refreshed = web.post("/api/v1/refresh").json()
        assert any(row["title"] == "新しいスレッド名" for row in refreshed["conversations"])
        after = web.get("/api/v1/snapshot?period=3h").json()
        by_id = {row["id"]: row for row in after["conversations"]}
        assert by_id == {named["id"]: {**named, "title": "新しいスレッド名"}, unnamed["id"]: unnamed}
        for key in ("stats", "series", "breakdown", "filter_options"):
            assert after[key] == before[key]
        assert after["source_coverage"]["reasoning"] == "unavailable"
        assert index.read_bytes() == source_bytes and spool.read_bytes() == captured_bytes
        assert "synthetic-secret" not in json.dumps(after) and "Unobserved name" not in json.dumps(after)

        profile = web.get("/api/v1/pricing-profile").json()["profile"]
        assert web.put("/api/v1/pricing-profile", json=profile).status_code == 200
        service = web.app.state.usage_service
        config = tmp_path / "native-config.json"
        config.write_text(json.dumps({"database": str(service.store.database),
                                      "pricing_profile": str(service.pricing_profiles.path)}))
        config.chmod(0o600)
        index.unlink()  # Native projects only the saved snapshot.
        query = dict(period="3h", start=None, end=None, interval_minutes=None, metric="tokens",
                     breakdown="project", series_breakdown="project", project=[], model=[], reasoning=[],
                     search="新しい", sort="title", direction="asc", page=0, page_size=25,
                     selected_id=named["id"], expanded_ids=[], revision=0)
        projection = subprocess.run([sys.executable, str(NATIVE), "snapshot", str(config), json.dumps(query)],
                                    check=True, capture_output=True, text=True)
        frames = [json.loads(line) for line in projection.stdout.splitlines()]
        native = frames[0]["snapshot"]
        assert native["stats"] == after["stats"]
        thread, = [row for frame in frames if frame["kind"] == "tasks" for row in frame["tasks"]]
        assert native["detail"] == thread
        for key in ("id", "title", "total_tokens", "reasoning"):
            assert thread[key] == by_id[named["id"]][key]
        assert web.get("/api/v1/snapshot?period=3h").json()["conversations"] == after["conversations"]

        assert web.post("/api/v1/refresh").status_code == 200
        no_index = web.get("/api/v1/snapshot?period=3h").json()
        assert no_index["conversations"] == before["conversations"]

    index.write_text(json.dumps(entries[2]) + "\n")
    index.rename(tmp_path / "different-index")
    index.symlink_to(tmp_path / "different-index")
    with client(**settings) as web:
        assert web.post("/api/v1/refresh").status_code == 200
        assert web.get("/api/v1/snapshot?period=3h").json()["conversations"] == before["conversations"]

    index.unlink()
    (tmp_path / "different-index").rename(index)
    custom_sessions = tmp_path / "other-sessions"
    custom_sessions.mkdir()
    with client(**{**settings, "source_root": custom_sessions}) as web:
        assert web.post("/api/v1/refresh").status_code == 200
        assert web.get("/api/v1/snapshot?period=3h").json()["conversations"] == before["conversations"]


def test_hook_does_not_use_session_log_metadata_before_explicit_selection(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.delenv("AGENT_USAGE_SOURCE", raising=False)
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    spool = archive(tmp_path)
    now = datetime.now(UTC) - timedelta(minutes=5)
    first = records()[0]
    threads = {
        "root": {},
        "side": {"attached_thread": True, "forked_from_id": "root"},
        "regular-fork": {"forked_from_id": "root"},
        "child": {"source": {"subagent": {"thread_spawn": {"parent_thread_id": "root",
                                                           "agent_nickname": "Einstein"}}}},
    }
    fixture = [json.loads(line) for line in (FIXTURES / "session.ndjson").read_text().splitlines()]
    for thread, metadata in threads.items():
        capture_at(spool, {**first, "thread_id": thread, "request_id": thread}, now)
        entries = deepcopy(fixture)
        entries[0]["payload"].update(id=thread, **metadata)
        for index, entry in enumerate(entries):
            entry["timestamp"] = (now + timedelta(seconds=index)).isoformat()
        (sessions / f"{thread}.jsonl").write_text("\n".join(map(json.dumps, entries)) + "\n")
    (tmp_path / "session_index.jsonl").write_text(json.dumps({"id": "child", "thread_name": "Known title"}) + "\n")

    def reject_discovery(*args, **kwargs):
        pytest.fail("Session logs were accessed before explicit selection")

    config = dict(database=tmp_path / "usage.sqlite3", source_root=sessions, hook_spool=spool,
                  selectable_sources=True, collection_interval=0.03)
    with monkeypatch.context() as patch:
        patch.setattr("agent_usage_insights.service.iter_session_files", reject_discovery)
        patch.setattr("agent_usage_insights.service.checked_session_files", reject_discovery)
        patch.setattr("agent_usage_insights.adapter._secure_stream", reject_discovery)
        with client(**config) as web:
            # Only use saved status to await scheduled collection.
            deadline = time.monotonic() + 5
            while not web.get("/api/v1/snapshot-status").json()["collection_checked_at"]:
                assert time.monotonic() < deadline, "Hook did not publish a scheduled snapshot"
                time.sleep(0.02)
            assert web.get("/api/v1/snapshot-status?usage_source=session-jsonl").json()["snapshot_id"] is None
            refreshed = web.post("/api/v1/refresh").raise_for_status().json()
            hook = web.get("/api/v1/snapshot?period=3h").raise_for_status().json()
            assert hook["background_collection"] is True
            assert hook["usage_source"] == "codex-hook"
            assert hook["stats"]["total_tokens"] == refreshed["stats"]["total_tokens"] == 4 * 120
            assert hook["total_groups"] == hook["total_conversations"] == 4
            assert all(not row.get("is_side_chat") and not row.get("parent_thread_id")
                       for row in hook["conversations"])
            child = next(row for row in hook["conversations"] if row["title"] == "Known title")
            assert not child.get("agent_nickname")

            patch.undo()
            legacy = web.get("/api/v1/snapshot?period=3h&usage_source=session-jsonl").raise_for_status().json()
            assert legacy["usage_source"] == "session-jsonl"
            assert legacy["background_collection"] is False
            assert legacy["stats"]["total_tokens"] == 4 * 220
            rows = {row["id"]: row for row in legacy["conversations"]}
            assert {row["id"] for row in rows.values() if row.get("is_side_chat")} == {"side"}
            assert rows["child"]["parent_thread_id"] == "root"
            assert rows["child"]["agent_nickname"] == "Einstein"
            assert not rows["regular-fork"].get("parent_thread_id")
            assert web.get("/api/v1/snapshot?period=3h").json()["stats"]["total_tokens"] == 4 * 120


def test_hook_effort_uses_only_unambiguous_matching_turn_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    spool = archive(tmp_path)
    telemetry = tmp_path / "codex-otel.jsonl"
    monkeypatch.setenv("AGENT_USAGE_CODEX_OTEL_LOG", str(telemetry))
    first = records()[0]
    raw = json.dumps({**first, "turn_id": "turn-high"})
    command = [sys.executable, "-m", "agent_usage_insights.usage_source_preview", "record-hook"]
    default = subprocess.run(command, input=raw, capture_output=True, check=True, text=True)
    enabled = subprocess.run([*command, "--capture-turn-id"], input=raw, capture_output=True, check=True, text=True)
    assert "turn_id" not in json.loads(default.stdout)["event"]
    assert len(json.loads(enabled.stdout)["event"]["turn_id"]) == 64 and "turn-high" not in enabled.stdout
    now = datetime.now(UTC) - timedelta(minutes=5)
    for offset, turn in enumerate(("turn-high", "turn-xhigh", "turn-conflict", "turn-unmatched", "turn-compact", None)):
        event = {**first, "request_id": f"request-{offset}"}
        if turn is not None:
            event["turn_id"] = turn
        if turn == "turn-compact":
            event["kind"] = "background_compaction"
        capture_at(spool, event, now + timedelta(seconds=offset), capture_turn_id=True)
    assert b"turn-high" not in spool.read_bytes()

    def turn_event(turn, effort, **override):
        fields = {"event.name": "codex.turn_cost", "conversation.id": first["thread_id"], "turn.id": turn,
                  "model": first["model"], "reasoning_effort": effort, "user.email": "synthetic-private", **override}
        return {"attributes": [{"key": key, "value": {"stringValue": value}} for key, value in fields.items()]}

    logs = [turn_event("turn-high", "high"), turn_event("turn-xhigh", "xhigh"),
            turn_event("turn-conflict", "low"), turn_event("turn-conflict", "medium"),
            turn_event("turn-compact", "low"), turn_event("turn-unmatched", "max", model="different-model"),
            turn_event("turn-unmatched", "max", **{"conversation.id": "different-thread"}),
            turn_event("turn-unmatched", "max", **{"event.name": "codex.other"})]
    telemetry.write_text(json.dumps({"resourceLogs": [{"scopeLogs": [{"logRecords": logs}]}]}) + "\n")
    telemetry.chmod(0o644)

    with client(database=tmp_path / "usage.sqlite3", hook_spool=spool, usage_source="codex-hook") as web:
        assert web.post("/api/v1/refresh").status_code == 200
        before = web.get("/api/v1/snapshot?period=3h&breakdown=model_reasoning").json()
        assert before["source_coverage"]["reasoning"] == "unavailable"
        assert before["stats"]["total_tokens"] == 720
        assert before["conversations"][0]["reasoning"] == "unknown"
        assert before["conversations"][0]["hook_effort_coverage"] == {"known_count": 0, "observed_count": 6}

        telemetry.chmod(0o600)
        assert web.post("/api/v1/refresh").status_code == 200
        after = web.get("/api/v1/snapshot?period=3h&breakdown=model_reasoning").json()
        assert after["source_coverage"]["reasoning"] == "turn_metadata"
        assert after["stats"] == before["stats"]
        assert after["conversations"] == [{
            **before["conversations"][0], "reasoning": "mixed",
            "hook_effort_coverage": {"known_count": 2, "observed_count": 6},
        }]
        assert {row["key"]: row["tokens"] for row in after["breakdown"]} == {
            f"{first['model']} · high": 120,
            f"{first['model']} · xhigh": 120,
            f"{first['model']} · unknown": 480,
        }
        filtered = web.get("/api/v1/snapshot?period=3h&reasoning=xhigh").json()
        assert filtered["stats"]["total_tokens"] == 120
        assert filtered["conversations"][0]["reasoning"] == "xhigh"
        assert filtered["conversations"][0]["hook_effort_coverage"] == {"known_count": 1, "observed_count": 1}
        one_known, = web.get(
            "/api/v1/snapshot?period=3h&reasoning=high&reasoning=unknown"
        ).json()["conversations"]
        assert one_known["reasoning"] == "high"
        assert one_known["hook_effort_coverage"] == {"known_count": 1, "observed_count": 5}
        assert "synthetic-private" not in json.dumps(after)

        telemetry.unlink()
        assert web.post("/api/v1/refresh").status_code == 200
        without_telemetry = web.get("/api/v1/snapshot?period=3h&breakdown=model_reasoning").json()
        assert without_telemetry["conversations"] == before["conversations"]
        assert without_telemetry["stats"] == before["stats"]


def test_hook_turn_telemetry_is_scoped_and_saved_for_native(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    spool = archive(tmp_path)
    telemetry = tmp_path / "codex-otel.jsonl"
    monkeypatch.setenv("AGENT_USAGE_CODEX_OTEL_LOG", str(telemetry))
    first = records()[0]
    model, other_model = first["model"], "synthetic-other-model"
    now = datetime.now(UTC) - timedelta(minutes=10)
    attempts = [
        ("repeated-turn", model, now),
        ("repeated-turn", model, now),
        ("repeated-turn", other_model, now),
        ("completed-turn", model, now + timedelta(minutes=2)),
        ("conflicting-turn", model, now),
        ("unknown-turn", model, now),
        ("wrong-model-turn", model, now),
        ("old-turn", model, now - timedelta(hours=6)),
        ("compaction-turn", model, now),
    ]
    for index, (turn, used_model, when) in enumerate(attempts):
        event = {**first, "turn_id": turn, "request_id": f"request-{index}", "model": used_model}
        if turn == "compaction-turn":
            event["kind"] = "background_compaction"
        capture_at(spool, event, when, capture_turn_id=True)

    def turn_event(turn, interrupted, speed, *, used_model=model):
        fields = {"event.name": "codex.turn_cost", "conversation.id": first["thread_id"], "turn.id": turn,
                  "model": used_model, "reasoning_effort": "high", "speed": speed, "user.email": "synthetic-private"}
        value = {"boolValue": interrupted} if type(interrupted) is bool else {"stringValue": interrupted}
        return {"attributes": [
            *({"key": key, "value": {"stringValue": text}} for key, text in fields.items()),
            {"key": "turn.interrupted", "value": value},
        ]}

    logs = [turn_event("repeated-turn", True, "fast"), turn_event("repeated-turn", True, "fast"),
            turn_event("repeated-turn", True, "fast", used_model=other_model),
            turn_event("completed-turn", False, "standard"),
            turn_event("conflicting-turn", True, "standard"), turn_event("conflicting-turn", False, "fast"),
            turn_event("unknown-turn", "true", "ultrafast"), turn_event("unknown-turn", "true", "synthetic-speed"),
            turn_event("wrong-model-turn", True, "fast", used_model=other_model),
            turn_event("old-turn", True, "fast"), turn_event("compaction-turn", True, "fast")]
    original_telemetry = json.dumps({"resourceLogs": [{"scopeLogs": [{"logRecords": logs}]}]}) + "\n"

    with client(database=tmp_path / "usage.sqlite3", hook_spool=spool, usage_source="codex-hook") as web:
        assert web.post("/api/v1/refresh").status_code == 200
        baseline = web.get("/api/v1/snapshot?period=3h").json()
        assert "hook_turn_telemetry" not in baseline["conversations"][0]
        telemetry.write_text(original_telemetry)
        telemetry.chmod(0o600)

        refresh = web.post("/api/v1/refresh").json()
        assert "__hook_turn_telemetry" not in refresh
        recent = web.get("/api/v1/snapshot?period=3h").json()
        row, = recent["conversations"]
        assert row["hook_turn_telemetry"] == {"interrupted_turns": 1, "turns_with_status": 2,
                                              "turns_by_speed": {"fast": 1, "standard": 1, "ultrafast": 1}}
        assert recent["stats"] == baseline["stats"]
        assert row["estimated_cost"] == baseline["conversations"][0]["estimated_cost"]
        serialized = json.dumps(recent)
        for private in ("__hook_turn_telemetry", "synthetic-private", "repeated-turn", "synthetic-speed"):
            assert private not in serialized
        all_rows = web.get("/api/v1/snapshot?period=3d").json()["conversations"]
        assert all_rows[0]["hook_turn_telemetry"] == {"interrupted_turns": 2, "turns_with_status": 3,
                                                      "turns_by_speed": {"fast": 2, "standard": 1, "ultrafast": 1}}
        filtered = web.get("/api/v1/snapshot", params={"period": "3h", "model": other_model}).json()
        assert filtered["conversations"][0]["hook_turn_telemetry"] == {
            "interrupted_turns": 1, "turns_with_status": 1, "turns_by_speed": {"fast": 1},
        }
        custom = web.get("/api/v1/snapshot", params={"start": (now + timedelta(minutes=1)).isoformat(),
                                                    "end": (now + timedelta(minutes=3)).isoformat()}).json()
        assert custom["conversations"][0]["hook_turn_telemetry"] == {
            "interrupted_turns": 0, "turns_with_status": 1, "turns_by_speed": {"standard": 1},
        }
        assert telemetry.read_text() == original_telemetry

        telemetry.unlink()
        profile = web.get("/api/v1/pricing-profile").json()["profile"]
        assert web.put("/api/v1/pricing-profile", json=profile).status_code == 200
        repriced = web.get("/api/v1/snapshot?period=3h").json()["conversations"][0]
        assert repriced["hook_turn_telemetry"] == row["hook_turn_telemetry"]
        service = web.app.state.usage_service
        config = tmp_path / "native-config.json"
        config.write_text(json.dumps({"database": str(service.store.database),
                                      "pricing_profile": str(service.pricing_profiles.path)}))
        config.chmod(0o600)
        query = dict(period="3h", start=None, end=None, interval_minutes=None, metric="tokens",
                     breakdown="project", series_breakdown="project", project=[], model=[], reasoning=[],
                     search="", sort="title", direction="asc", page=0, page_size=25,
                     selected_id=row["id"], expanded_ids=[], revision=0)
        projection = subprocess.run([sys.executable, str(NATIVE), "snapshot", str(config), json.dumps(query)],
                                    check=True, capture_output=True, text=True)
        native = json.loads(projection.stdout.splitlines()[0])["snapshot"]
        assert native["detail"]["hook_turn_telemetry"] == row["hook_turn_telemetry"]
        assert native["detail"]["hook_effort_coverage"] == row["hook_effort_coverage"]
        assert native["stats"] == recent["stats"]
        assert web.post("/api/v1/refresh").status_code == 200
        result = web.get("/api/v1/snapshot?period=3h").json()
        assert "hook_turn_telemetry" not in result["conversations"][0]


def test_runtime_switch_isolates_sources_and_projects_the_hook_in_native(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_USAGE_SOURCE", raising=False)
    monkeypatch.delenv("AGENT_USAGE_PRICING_PROFILE", raising=False)
    now = datetime.now(UTC)
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    legacy = []
    for index, line in enumerate((FIXTURES / "session.ndjson").read_text().splitlines()):
        info = json.loads(line)
        info["timestamp"] = (now - timedelta(hours=1, minutes=15 - index)).isoformat()
        legacy.append(json.dumps(info))
    (sessions / "preview.jsonl").write_text("\n".join(legacy))
    database = tmp_path / "usage.sqlite3"
    legacy_settings = dict(database=database, source_root=sessions, recent_only=True)
    before = client(**legacy_settings, usage_source="session-jsonl").get("/api/v1/snapshot?period=3h").json()
    assert before["stats"]["total_tokens"] == 220
    assert before["conversations"][0]["reasoning"] == "high"

    spool = archive(tmp_path)
    first, unknown, second = records()
    process = subprocess.run(
        [sys.executable, "-m", "agent_usage_insights.usage_source_preview", "record-hook", "--spool", str(spool)],
        input=json.dumps(first), capture_output=True, check=True, text=True,
    )
    assert process.stdout == process.stderr == ""
    capture_at(spool, first, datetime.now(UTC))
    second["model"] = "gpt-5.6-sol-second"
    capture_at(spool, second, now - timedelta(hours=3, minutes=15))
    capture_at(spool, unknown, now - timedelta(minutes=45))
    assert spool.stat().st_mode & 0o777 == 0o600
    raw_capture = spool.read_bytes()
    for value in ("synthetic-thread", "/synthetic/private/", "synthetic-content-must-not-leak"):
        assert value.encode() not in raw_capture

    monkeypatch.setenv("AGENT_USAGE_SOURCE", "codex-hook")
    monkeypatch.setenv("AGENT_USAGE_HOOK_SPOOL", str(spool))
    monkeypatch.setenv("AGENT_USAGE_PRICING_PROFILE", str(tmp_path / "legacy.pricing-profile.json"))
    def fail_legacy_metadata(_self):
        pytest.fail("Hook mode must not read legacy metadata")
    with monkeypatch.context() as patch:
        patch.setattr(UsageService, "_metadata_index", fail_legacy_metadata)
        hook = client(**legacy_settings)
        assert hook.post("/api/v1/refresh?mode=active").status_code == 200
        check = hook.post("/api/v1/compatibility-check").json()
        assert (check["observed_attempts"], check["attempts_with_usage"]) == (3, 2)
        recent = hook.get("/api/v1/snapshot?period=3h").json()
        assert recent["stats"]["total_tokens"] == recent["conversations"][0]["total_tokens"] == 120
        overview = hook.get("/api/v1/snapshot?period=3d&include_breakdown_variants=true").json()
        assert overview["usage_source"] == "codex-hook"
        assert overview["source_coverage"]["conversations"] == "observed"
        assert overview["stats"]["sessions"] == 1
        assert overview["stats"]["total_tokens"] == 220
        thread, = overview["conversations"]
        assert thread["id"] == recent["conversations"][0]["id"]
        assert thread["total_tokens"] == 220 and thread["model"] == "Multiple models"
        assert thread["thread_id"] is None and thread["title"].startswith("Thread ")
        assert "synthetic-thread" not in json.dumps(thread)
        assert {entry["label"]: entry["tokens"] for entry in overview["breakdown_variants"]["model"]} == {
            "gpt-5.6-sol": 120, "gpt-5.6-sol-second": 100,
        }
        filtered = hook.get("/api/v1/snapshot?period=3d&model=gpt-5.6-sol-second").json()
        assert filtered["stats"]["total_tokens"] == filtered["conversations"][0]["total_tokens"] == 100
        assert hook.get("/api/v1/snapshot?period=7d").status_code == 422
        refreshed, = hook.post("/api/v1/refresh").json()["conversations"]
        assert refreshed["id"] == thread["id"] and refreshed["total_tokens"] == 220
        profile = hook.get("/api/v1/pricing-profile").json()["profile"]
        assert hook.put("/api/v1/pricing-profile", json=profile).status_code == 200
        assert hook.get("/api/v1/snapshot?period=3d").json()["stats"]["total_tokens"] == 220

        service = hook.app.state.usage_service
        assert service.pricing_profiles.path != tmp_path / "legacy.pricing-profile.json"
        assert not (tmp_path / "legacy.pricing-profile.json").exists()
        config = tmp_path / "native-config.json"
        config.write_text(json.dumps({"database": str(service.store.database),
                                      "pricing_profile": str(service.pricing_profiles.path)}))
        config.chmod(0o600)
        query = dict(period="3d", start=None, end=None, interval_minutes=None, metric="tokens",
                     breakdown="project", series_breakdown="project", project=[], model=[], reasoning=[],
                     search="", sort="total_tokens", direction="desc", page=0, page_size=25,
                     selected_id=thread["id"], expanded_ids=[], revision=0)
        projection = subprocess.run([sys.executable, str(NATIVE), "snapshot", str(config), json.dumps(query)],
                                    check=True, capture_output=True, text=True)
        frames = [json.loads(line) for line in projection.stdout.splitlines()]
        native = frames[0]["snapshot"]
        assert native["stats"] == overview["stats"]
        assert native["source_coverage"] == overview["source_coverage"]
        native_thread, = [row for frame in frames if frame["kind"] == "tasks" for row in frame["tasks"]]
        assert native["detail"] == native_thread and native_thread["id"] == thread["id"]
        assert native_thread["total_tokens"] == 220 and frames[-1]["kind"] == "complete"
        activity = runpy.run_path(str(NATIVE))["activity"]
        cells = activity(config, {"project": [], "model": [], "reasoning": []})["grids"]["15m"]["cells"]
        assert sorted(cell["tokens"] for cell in cells if cell["tokens"] is not None) == [100, 120]
        assert sum(cell["partial"] for cell in cells) == 2

    # A different capture starts empty and cannot reuse the first Hook DB.
    other = client(**legacy_settings, hook_spool=spool.with_name("missing.sqlite3"))
    assert other.get("/api/v1/snapshot?period=3d").status_code == 503
    saved_id = hook.get("/api/v1/snapshot?period=3d").json()["snapshot_id"]
    spool.rename(spool.with_name("paused.sqlite3"))
    assert hook.post("/api/v1/refresh").status_code == 503
    assert hook.get("/api/v1/snapshot?period=3d").json()["snapshot_id"] == saved_id
    restored = client(**legacy_settings, usage_source="session-jsonl").get("/api/v1/snapshot?period=3h").json()
    assert restored == before


def test_hook_is_default_even_without_an_existing_capture_and_respects_override(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_USAGE_SOURCE", raising=False)
    monkeypatch.delenv("AGENT_USAGE_HOOK_SPOOL", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    settings = dict(database=tmp_path / "usage.sqlite3", source_root=sessions,
                    recent_only=True, selectable_sources=True)
    with client(**settings) as dashboard:
        assert dashboard.get("/api/v1/data-sources").json() == {
            "default": "codex-hook", "available": ["codex-hook", "session-jsonl"],
        }
        assert dashboard.get("/api/v1/snapshot").status_code == 503
        assert dashboard.app.state.usage_service.source_root == tmp_path / ".runfacet-hook" / "hook.sqlite3"
    spool = archive(tmp_path)
    capture_at(spool, records()[0], datetime.now(UTC) - timedelta(minutes=5))
    monkeypatch.setenv("AGENT_USAGE_HOOK_SPOOL", str(spool))
    with client(**settings) as dashboard:
        assert dashboard.get("/api/v1/data-sources").json() == {
            "default": "codex-hook", "available": ["codex-hook", "session-jsonl"],
        }
        default = dashboard.get("/api/v1/snapshot?period=3h").json()
        assert (default["usage_source"], default["stats"]["total_tokens"]) == ("codex-hook", 120)
        legacy = dashboard.get("/api/v1/snapshot?period=3h&usage_source=session-jsonl").json()
        assert (legacy["usage_source"], legacy["stats"]["total_tokens"]) == ("session-jsonl", 0)
    monkeypatch.setenv("AGENT_USAGE_SOURCE", "session-jsonl")
    with client(**settings) as dashboard:
        assert dashboard.get("/api/v1/data-sources").json()["default"] == "session-jsonl"


def test_settings_switch_keeps_default_refresh_and_pricing_isolated(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_USAGE_PRICING_PROFILE", raising=False)
    spool = archive(tmp_path)
    capture_at(spool, records()[0], datetime.now(UTC) - timedelta(minutes=5))
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    settings = dict(database=tmp_path / "usage.sqlite3", source_root=sessions,
                    recent_only=True, usage_source="session-jsonl", hook_spool=spool)
    with client(**settings) as legacy:
        assert legacy.get("/api/v1/data-sources").json() == {
            "default": "session-jsonl", "available": ["session-jsonl"],
        }
        assert legacy.get("/api/v1/snapshot?usage_source=codex-hook").status_code == 409

    with client(**settings, selectable_sources=True) as dashboard:
        options = dashboard.get("/api/v1/data-sources").json()
        assert options == {"default": "session-jsonl", "available": ["session-jsonl", "codex-hook"]}
        baseline = dashboard.get("/api/v1/snapshot?period=3h").json()
        hook = dashboard.get("/api/v1/snapshot?period=3h&usage_source=codex-hook").json()
        assert (baseline["usage_source"], baseline["stats"]["total_tokens"]) == ("session-jsonl", 0)
        assert (hook["usage_source"], hook["stats"]["total_tokens"]) == ("codex-hook", 120)
        assert hook["data_sources"] == options
        assert dashboard.get("/api/v1/snapshot?usage_source=other").status_code == 422
        assert dashboard.post("/api/v1/compatibility-check?usage_source=codex-hook").json()["observed_attempts"] == 1

        profile = dashboard.get("/api/v1/pricing-profile").json()["profile"]
        profile["profile_version"] = "synthetic-hook-settings"
        response = dashboard.put("/api/v1/pricing-profile?usage_source=codex-hook", json=profile)
        assert response.status_code == 200
        assert dashboard.get("/api/v1/pricing-profile?usage_source=codex-hook").json()["profile"] == profile
        assert dashboard.get("/api/v1/pricing-profile").json()["profile"]["profile_version"] != profile["profile_version"]

        spool.unlink()
        assert dashboard.post("/api/v1/refresh?usage_source=codex-hook").status_code == 503
        assert dashboard.get("/api/v1/snapshot?period=3h").json() == baseline
        assert dashboard.get("/api/v1/snapshot?period=3h&usage_source=codex-hook").json()["stats"]["total_tokens"] == 120
        assert dashboard.post("/api/v1/refresh").status_code == 200


def test_hook_capture_rejects_conflicts_and_unrelated_storage(tmp_path):
    spool = archive(tmp_path)
    first = records()[0]
    now = datetime.now(UTC)
    capture_at(spool, first, now - timedelta(hours=73))
    capture_at(spool, first, now - timedelta(minutes=10))
    capture_at(spool, first, now)
    attempts, _ = read_hook(spool, now)
    assert [attempt.observed_at for attempt in attempts] == [now - timedelta(minutes=10)]
    conflicting = deepcopy(first)
    conflicting["token_usage"].update(input_tokens=130, total_tokens=150)
    with pytest.raises(ValueError, match="conflicting records"):
        capture_at(spool, conflicting, now)
    assert read_hook(spool, now)[0] == attempts

    unrelated = spool.with_name("other.sqlite3")
    with sqlite3.connect(unrelated) as conn:
        conn.execute("CREATE TABLE unrelated (value TEXT)")
    unrelated.chmod(0o600)
    before = unrelated.read_bytes()
    with pytest.raises(ValueError, match="unsupported Hook"):
        capture_at(unrelated, first, now)
    assert unrelated.read_bytes() == before
    alias = spool.with_name("alias.sqlite3")
    alias.hardlink_to(spool)
    with pytest.raises(ValueError, match="owner-only regular file"):
        read_hook(alias, now)
