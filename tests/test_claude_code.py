import json

from agent_usage_insights import adapter
from agent_usage_insights.claude_code import read_claude


def _row(mid="private-message", request="private-request", **overrides):
    usage = dict(input_tokens=3, cache_read_input_tokens=4, cache_creation_input_tokens=5,
                 output_tokens=7, output_tokens_details={"thinking_tokens": 2})
    usage.update(overrides)
    return dict(type="assistant", timestamp="2026-01-02T12:00:00Z", requestId=request,
                message=dict(id=mid, model="claude-sonnet-4", usage=usage, content="private-text"))


def _write(path, *records):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in records))


def test_claude_labels_are_session_scoped_and_never_derived_from_content(tmp_path):
    project = tmp_path / "-private-root-Demo"
    event = dict(_row(), cwd="/private/root/Demo", lastPrompt="private-text")
    auto = dict(type="ai-title", sessionId="a", aiTitle="Generated")
    manual = dict(type="custom-title", sessionId="a", customTitle="Chosen")
    _write(project / "a.jsonl", event, manual, dict(manual, customTitle="Renamed"), auto,
           dict(manual, sessionId="b", customTitle="private-other"))
    _write(project / "b.jsonl", dict(_row("b"), cwd="/private/other/secret"),
           dict(auto, sessionId="b"), dict(manual, sessionId="b", customTitle="bad\nlabel"))
    _write(project / "c.jsonl", _row("c"), dict(type="user", lastPrompt="private-prompt"),
           dict(auto, sessionId="c", aiTitle="x" * 161))
    sessions, _ = read_claude(tmp_path)
    a, b, c = [s for s, _ in sessions]
    assert a.title == "Renamed" and a.project == "Demo"
    assert b.title == "Generated" and b.project.startswith("project-")
    assert c.title == f"Session {c.id[-12:]}"
    assert "private" not in repr(sessions)


def test_usage_and_global_dedup(tmp_path):
    project = tmp_path / "private-project"
    original = project / "private-session.jsonl"
    early = _row("earlier", None, output_tokens_details={})
    early["timestamp"] = "2026-01-01T00:00:00Z"
    early["message"]["model"] = "claude-haiku"
    _write(original, _row(output_tokens=3), _row(), early, early)
    _write(project / "z-copy.jsonl", _row(), dict(type="user", message=_row()["message"]))
    _write(project / "private-session/subagents/agent-one.jsonl", _row(), _row("agent"))
    results, counts = read_claude(tmp_path)
    assert "private-" not in repr((results, counts))
    assert counts["duplicates"] == 4
    assert counts["missing_thinking"] == 1
    (primary, info), (agent, _) = results
    assert info.st_ino == original.stat().st_ino
    assert [p.model for p in primary.points] == ["claude-haiku", "claude-sonnet-4"]
    assert primary.totals == dict(input_tokens=24, cached_input_tokens=8, cache_write_tokens=10,
                                  output_tokens=14, reasoning_tokens=2)
    assert primary.total_tokens == 38
    assert agent.agent_kind == "subagent" and agent.parent_thread_id == primary.id


def test_invalid_and_missing(tmp_path):
    _write(tmp_path / "direct.jsonl", _row(None), _row(input_tokens=True),
           _row(output_tokens=-1), _row(cache_read_input_tokens="2"),
           _row(output_tokens_details={"thinking_tokens": 8}),
           _row("second", output_tokens_details={"thinking_tokens": False}))
    results, counts = read_claude(tmp_path)
    assert counts["missing_identity"] == 1
    assert counts["malformed"] == 3
    assert counts["invalid_thinking"] == 2
    assert results[0][0].totals["reasoning_tokens"] == 0
    assert results[0][0].total_tokens == 38


def test_bounded_read_and_layout(tmp_path, monkeypatch):
    monkeypatch.setattr(adapter, "MAX_JSONL_LINE_CHARS", 1024)
    root = tmp_path / "root"
    _write(root / "direct.jsonl", "x" * 2000, _row())
    _write(root / "direct/subagents/agent-one.jsonl", _row("agent"))
    _write(root / "ignored/nested/ignore.jsonl", _row("nested"))
    _write(tmp_path / "other/file.jsonl", _row("outside"))
    (root / "linked.jsonl").symlink_to(tmp_path / "other/file.jsonl")
    (root / "folder").symlink_to(tmp_path / "other")
    results, counts = read_claude(root)
    assert counts["oversized_record"] == 1
    assert counts["files"] == len(results) == 2
    assert counts["duplicates"] == 0
    assert read_claude(root / "folder")[0] == []


def test_synthetic_status_is_not_a_model_response(tmp_path):
    status = _row(input_tokens=0, output_tokens=0)
    status["message"]["model"] = "<synthetic>"
    _write(tmp_path / "status.jsonl", status)
    sessions, counts = read_claude(tmp_path)
    assert not sessions
    assert counts["synthetic"] == 1


def test_claude_dashboard_isolation_and_coverage(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta
    import runpy
    from fastapi.testclient import TestClient
    from agent_usage_insights.app import create_app

    projects = tmp_path / "projects"
    row = _row(output_tokens_details={})
    row["timestamp"] = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    _write(projects / "-private-Demo/private-session.jsonl", dict(row, cwd="/private/Demo"), row,
           dict(type="custom-title", sessionId="private-session", customTitle="Example"))
    app = create_app(database=tmp_path / "isolated.db", source_root=tmp_path / "empty",
                     usage_source="session-jsonl", claude_projects=projects)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/v1/data-sources").json()["default"] == "session-jsonl"
        result = client.get("/api/v1/snapshot?usage_source=claude-code&period=24h")
        assert result.status_code == 200
        assert "private-" not in result.text
        data = result.json()
        assert data["conversations"][0]["title"] == "Example"
        assert data["conversations"][0]["project"] == "Demo"
        assert data["stats"]["total_tokens"] == 19
        assert data["stats"]["estimated_cost"] is None
        assert data["claude_coverage"] == {"responses": 1, "responses_with_reasoning": 0}
        assert client.get("/api/v1/snapshot?period=24h").json()["stats"]["total_tokens"] == 0

    monkeypatch.setenv("RUNFACET_CLAUDE_PROJECTS", str(projects))
    helper = runpy.run_path("native-mac/full_read_only_helper.py")
    query = runpy.run_path("tests/test_full_read_only_helper.py")["query"](period="24h")
    snapshot = helper["full"](tmp_path / "unused", query, claude=True)
    assert snapshot["tasks"][0]["title"] == "Example"
    assert snapshot["tasks"][0]["project"] == "Demo"
    assert snapshot["stats"]["total_tokens"] == data["stats"]["total_tokens"]
    assert snapshot["claude_coverage"] == data["claude_coverage"]


def test_saved_claude_does_not_scan_on_request(tmp_path, monkeypatch):
    import time
    import pytest
    from datetime import UTC, datetime
    from fastapi.testclient import TestClient
    from agent_usage_insights.app import create_app

    projects = tmp_path / "projects"
    row = _row(output_tokens_details={})
    row["timestamp"] = datetime.now(UTC).isoformat()
    _write(projects / "private-project/private-session.jsonl", row)
    url = "/api/v1/snapshot?usage_source=claude-code&saved_only=true&period=3d"
    options = dict(database=tmp_path / "isolated.db", source_root=tmp_path / "empty",
                   usage_source="session-jsonl", claude_projects=projects)
    with TestClient(create_app(**options), base_url="http://127.0.0.1") as client:
        assert client.get(url).status_code == 503
    with TestClient(create_app(**options, collection_interval=60), base_url="http://127.0.0.1") as client:
        for _ in range(100):
            status = client.get("/api/v1/snapshot-status?usage_source=claude-code")
            if status.status_code == 200:
                break
            time.sleep(.02)
        assert status.json()["snapshot_id"]
        monkeypatch.setattr("agent_usage_insights.claude_dashboard.read_claude",
                            lambda *_: pytest.fail("unexpected scan"))
        response = client.get(url)
        assert "private-" not in response.text
        assert response.json()["stats"]["total_tokens"] == 19
        assert response.json()["snapshot_id"] == status.json()["snapshot_id"]


def test_log_health_and_activity_are_separate_from_codex(tmp_path):
    from datetime import UTC, datetime, timedelta
    from fastapi.testclient import TestClient
    from agent_usage_insights.app import create_app

    projects = tmp_path / "projects"
    stamp = datetime.now(UTC) - timedelta(minutes=3)
    first, second = _row(), _row("second", "second-request", output_tokens=11)
    first["timestamp"] = stamp.isoformat()
    second["timestamp"] = (stamp + timedelta(minutes=2)).isoformat()
    boundary = dict(type="system", subtype="compact_boundary", timestamp=(stamp + timedelta(minutes=1)).isoformat())
    _write(projects / "project/root.jsonl", first, first, boundary, second)
    _write(projects / "project/root/subagents/agent-a.jsonl", _row("sub", "sub-request", output_tokens_details={}) | {"timestamp": stamp.isoformat()}, boundary)
    app = create_app(database=tmp_path / "db", source_root=tmp_path / "empty",
                     usage_source="session-jsonl", claude_projects=projects)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        health = client.get("/api/v1/snapshot?usage_source=claude-code").json()["conversations"][0]["health"]
        assert health["recent_calls"]["median_total_tokens"] == 21
        assert health["recent_calls"]["trend"] == "up"
        assert health["compaction"]["count"] == health["descendants_compaction"]["count"] == 1
        grid = client.get("/api/v1/activity?usage_source=claude-code").json()["grids"]["1h"]
        assert sum(c["tokens"] or 0 for c in grid["cells"]) == 61
        assert next(c for c in grid["cells"] if c["tokens"])["reasoning_tokens"] is None


def test_claude_effort_and_cache_lifetimes(tmp_path):
    from datetime import UTC, datetime, timedelta
    from agent_usage_insights.claude_dashboard import claude_snapshot

    rows = []
    for index, effort in enumerate(("medium", "high", "invalid")):
        row = _row(str(index), str(index))
        row["timestamp"] = (datetime.now(UTC) - timedelta(minutes=10-index)).isoformat()
        row["effort"] = effort
        row["message"]["model"] = "claude-sonnet-5-6"
        if index < 2:
            row["message"]["usage"]["cache_creation"] = {
                "ephemeral_5m_input_tokens": 5 if index == 0 else 0,
                "ephemeral_1h_input_tokens": 5 if index == 1 else 0,
            }
        rows.append(row)
    _write(tmp_path / "-private-Demo/private-session.jsonl", *rows)
    _, _, result = claude_snapshot(tmp_path, period="24h")
    assert result["conversations"][0]["reasoning"] == "mixed"
    assert result["stats"]["pricing_coverage"] < 1
    assert result["stats"]["estimated_cost"] == round((2*(3*2 + 4*.1 + 7*10) + 5*2.5 + 5*4) / 1e6, 8)
    _, _, high = claude_snapshot(tmp_path, period="24h", reasoning=["high"])
    assert high["conversations"][0]["reasoning"] == "high"
    assert high["stats"]["estimated_cost"] == 0.0000964
    assert len(high["claude_rates"]) == 5
    from agent_usage_insights import claude_dashboard as dashboard
    from agent_usage_insights.pricing import profile_document
    from unittest.mock import patch
    folder = tmp_path / "Library/Application Support/Runfacet/Managed Codex"
    folder.mkdir(parents=True)
    doc = profile_document(dashboard.CLAUDE_PRICES)
    rate = doc["model_rates"][rows[1]["message"]["model"]]
    rate["input"] *= 2
    with patch.object(dashboard, "_local_home", return_value=tmp_path):
        catalog = folder / "pricing.json"
        catalog.write_text(json.dumps(doc))
        _, _, updated = claude_snapshot(tmp_path, period="24h", reasoning=["high"])
        assert updated["stats"]["estimated_cost"] == 0.0001224
        catalog.write_text("{}")
        assert dashboard.local_claude_prices(tmp_path) == dashboard.CLAUDE_PRICES



def test_accounts_and_workspaces_are_isolated(tmp_path, monkeypatch):
    from datetime import UTC, datetime
    from uuid import UUID
    import runpy
    from fastapi.testclient import TestClient
    from agent_usage_insights.app import create_app
    from agent_usage_insights.claude_code import account_pair
    from agent_usage_insights.claude_signals import write, signal_path, status_rows

    projects = tmp_path / "projects"
    now = datetime.now(UTC)
    def owner(session, account, workspace):
        return dict(type="session-owner", sessionId=session, accountUuid=str(UUID(int=account)),
                    organizationUuid=str(UUID(int=9)), workspaceUuid=str(UUID(int=workspace)))

    expected = {}
    for i, (account, workspace) in enumerate([(1, 2), (1, 3), (2, 2)], 1):
        session = f"sample-{i}"
        claim = owner(session, account, workspace)
        _write(projects / f"{session}.jsonl", dict(_row(), timestamp=now.isoformat(), sessionId=session), claim)
        expected[account_pair(claim)] = i
    _write(projects / "unknown.jsonl", dict(_row("unknown"), timestamp=now.isoformat()))
    _write(projects / "conflict.jsonl", owner("conflict", 1, 2), owner("conflict", 2, 2),
           dict(_row("conflict"), timestamp=now.isoformat()))
    assert len(expected) == 3
    db = signal_path(projects)
    db.parent.mkdir()
    db.touch(mode=0o600)
    for i in range(4):
        data = {"rate_limits": {"five_hour": {"used_percentage": i, "resets_at": int(now.timestamp()) + 400}}}
        write(db, readings=status_rows(data, int(now.timestamp())), session_id=f"sample-{i}" if i else None)
    app = create_app(database=tmp_path / "local.db", source_root=tmp_path / "empty",
                     usage_source="session-jsonl", claude_projects=projects)
    monkeypatch.setenv("RUNFACET_CLAUDE_PROJECTS", str(projects))
    helper = runpy.run_path("native-mac/full_read_only_helper.py")
    query = runpy.run_path("tests/test_full_read_only_helper.py")["query"](period="24h")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        url = "/api/v1/snapshot?usage_source=claude-code&period=24h"
        initial = client.get(url).json()
        assert initial["claude_accounts"]["selected"] == "unassigned"
        assert initial["stats"]["total_tokens"] == 38
        assert len(initial["claude_accounts"]["choices"]) == 4
        assert client.get(url + "&claude_account=missing").status_code >= 400
        for pair, index in {**expected, "unassigned": 0}.items():
            result = client.get(url + "&claude_account=" + pair).json()
            assert result["claude_accounts"]["selected"] == pair
            assert result["stats"]["total_tokens"] == (19 if index else 38)
            scope = "?usage_source=claude-code&claude_account=" + pair
            limits = client.get("/api/v1/usage-limits" + scope).json()
            assert limits["windows"][0]["remaining"] == 100 - index
            assert client.get("/api/v1/activity" + scope).json()["claude_limits"]["windows"][0]["remaining"] == 100 - index
            monkeypatch.setenv("RUNFACET_CLAUDE_ACCOUNT", pair)
            native = helper["full"](tmp_path / "unused", query, claude=True)
            assert native["claude_accounts"] == result["claude_accounts"]
            assert native["stats"]["total_tokens"] == result["stats"]["total_tokens"]


def test_active_pair_uses_local_profile_even_in_private_helper(tmp_path, monkeypatch):
    import pwd
    from types import SimpleNamespace
    from agent_usage_insights.claude_code import account_pair
    from agent_usage_insights.claude_dashboard import active_pair
    monkeypatch.setenv("HOME", str(tmp_path / "bundle"))
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(tmp_path)))
    config = tmp_path / ".claude.json"
    profile = dict(accountUuid="11111111-1111-1111-1111-111111111111",
                   organizationUuid="22222222-2222-2222-2222-222222222222")
    config.write_text(json.dumps(dict(oauthAccount=profile)))
    projects = tmp_path / ".claude/projects"
    from agent_usage_insights.claude_dashboard import _label, _local_identity
    assert active_pair(projects) == account_pair(profile)
    profile.update(emailAddress="dev@example.com", organizationName="Studio")
    config.write_text(json.dumps(dict(oauthAccount=profile)))
    pair, identity = _local_identity(projects)
    assert _label(pair, pair, identity, False) == "dev@example.com · Studio"
    assert _label(pair, pair, identity, True) == "dev@example.com · Studio · " + pair[25:31]
    assert "@" not in _label("a" * 49, pair, identity, True)
    assert _label("unassigned", pair, identity, True) == "Unassigned"
    assert active_pair(tmp_path / "elsewhere") == "unassigned"
    config.rename(tmp_path / "old")
    config.symlink_to(tmp_path / "old")
    assert active_pair(projects) == "unassigned"
