from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import subprocess
from urllib.parse import parse_qs, urlparse

import pytest

import agent_usage_insights.watchdog as watchdog


def _config(tmp_path: Path) -> watchdog.WatchdogConfig:
    return watchdog.WatchdogConfig(tmp_path / "sessions", tmp_path / "state.json", 100, 200, 60, 0.8)


def test_synthetic_metrics_evaluate_windows_and_hysteresis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 9, 18, 12, 0, tzinfo=UTC)
    config = _config(tmp_path)
    metrics = {"spike_30m_tokens": 100, "top_session_24h_tokens": 250, "top_session_30m_tokens": 61}
    state, status, message = watchdog.evaluate(config, {"active_reasons": []}, metrics, now)
    assert status == "down" and message == "Usage high: 30m 100, top session 30m 61, top session 24h 250"
    # Once alerting, 80% recovery is required; 90 stays active but 79 recovers.
    state, status, _ = watchdog.evaluate(config, state, {"spike_30m_tokens": 90, "top_session_24h_tokens": 1, "top_session_30m_tokens": 1}, now)
    assert status == "down" and state["active_reasons"] == ["spike_30m_tokens"]
    state, status, message = watchdog.evaluate(config, state, {"spike_30m_tokens": 79, "top_session_24h_tokens": 1, "top_session_30m_tokens": 1}, now)
    assert status == "up" and state["active_reasons"] == [] and message == "Usage normal"


def test_anomaly_message_rounds_to_millions_without_threshold_or_unit(tmp_path: Path) -> None:
    now = datetime(2026, 9, 18, 12, 0, tzinfo=UTC)
    config = watchdog.WatchdogConfig(tmp_path / "sessions", tmp_path / "state.json", 12_000_000, 240_000_000, 8_000_000)
    metrics = {"spike_30m_tokens": 15_374_535, "top_session_24h_tokens": 1, "top_session_30m_tokens": 1}
    _state, status, message = watchdog.evaluate(config, {"active_reasons": []}, metrics, now)
    assert status == "down" and message == "Usage high: 30m 15M"
    assert "token" not in message.lower() and "12M" not in message
    assert watchdog._compact_count(11_089_318) == "11M"


def test_run_persists_aggregate_state_and_pushes_only_status_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config(tmp_path)
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(watchdog, "collect_metrics", lambda _root, _now, *_cache: {"spike_30m_tokens": 2, "top_session_24h_tokens": 3, "top_session_30m_tokens": 1})
    monkeypatch.setattr(watchdog, "push_status", lambda url, status, message: sent.append((url, status, message)))
    status, _ = watchdog.run(config, anomaly_push_url="https://kuma.example/api/push/anomaly", availability_push_url="https://kuma.example/api/push/availability", now=datetime(2026, 9, 18, tzinfo=UTC))
    stored = json.loads(config.state_path.read_text(encoding="utf-8"))
    assert status == "up" and len(sent) == 2
    assert sent[0][0:2] == ("https://kuma.example/api/push/anomaly", "up")
    assert sent[1] == ("https://kuma.example/api/push/availability", "up", "usage-watchdog completed")
    assert set(stored) == {"version", "last_evaluated_at", "active_reasons", "last_metrics"}
    assert oct(config.state_path.stat().st_mode & 0o777) == "0o600"


def test_web_probe_is_pushed_separately_every_run_even_while_down(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = watchdog.WatchdogConfig(tmp_path / "sessions", tmp_path / "state.json", 100, 200, 150, dashboard_port=28768)
    sent: list[tuple[str, str, str]] = []
    results = iter((False, False, False, True, True))
    monkeypatch.setattr(watchdog, "collect_metrics", lambda _root, _now, *_cache: {"spike_30m_tokens": 0, "top_session_24h_tokens": 0, "top_session_30m_tokens": 0})
    monkeypatch.setattr(watchdog, "_probe_dashboard", lambda port: {"started_at": watchdog._utc_stamp(), "finished_at": watchdog._utc_stamp(), "duration_ms": 0, "http_status": 200, "category": "ready" if next(results) else "not_ready"})
    monkeypatch.setattr(watchdog, "push_status", lambda url, status, message: sent.append((url, status, message)))
    for minute in (0, 5, 10, 15, 20):
        watchdog.run(config, anomaly_push_url="https://kuma.example/anomaly",
                     availability_push_url="https://kuma.example/availability",
                     dashboard_push_url="https://kuma.example/web",
                     now=datetime(2026, 9, 18, 12, minute, tzinfo=UTC))
    web = [item for item in sent if item[0] == "https://kuma.example/web"]
    assert [item[1] for item in web] == ["down", "down", "down", "up"]
    assert [item[2] for item in web] == ["Web unavailable"] * 3 + ["Web available"]
    assert len([item for item in sent if item[0] == "https://kuma.example/availability"]) == 5
    assert json.loads(config.state_path.read_text(encoding="utf-8"))["dashboard"]["status"] == "up"


def test_web_monitor_must_be_explicitly_configured(tmp_path: Path) -> None:
    config = watchdog.WatchdogConfig(tmp_path / "sessions", tmp_path / "state.json", 100, 200, 150, dashboard_port=28768)
    with pytest.raises(ValueError, match="dashboard port and Push URL"):
        watchdog.run(config, anomaly_push_url="https://kuma.example/anomaly", availability_push_url="https://kuma.example/availability")
    assert not config.state_path.exists()


def test_web_probe_requires_ready_json_from_fixed_loopback_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    requested: list[tuple[str, int]] = []

    class Response:
        status = 200

        def __init__(self, body: bytes) -> None:
            self.body = body

        def __enter__(self) -> "Response":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self, limit: int) -> bytes:
            assert limit == 256
            return self.body

    bodies = iter((b'{"status":"ready"}', b'{"status":"ok"}', b"not-json"))
    monkeypatch.setattr(watchdog, "urlopen", lambda url, timeout: requested.append((url, timeout)) or Response(next(bodies)))
    assert watchdog.probe_dashboard(28768) is True
    assert watchdog.probe_dashboard(28768) is False
    assert watchdog.probe_dashboard(28768) is False
    assert requested == [("http://127.0.0.1:28768/api/v1/readiness", 3)] * 3


def test_push_url_preserves_operator_token_but_limits_protocol_fields() -> None:
    url = watchdog._push_url_with_status("https://kuma.example/api/push?token=secret&status=old", "down", "short")
    query = parse_qs(urlparse(url).query)
    assert query == {"token": ["secret"], "status": ["down"], "msg": ["short"]}
    with pytest.raises(ValueError):
        watchdog._push_url_with_status("http://kuma.example/push", "up", "ok")


def test_network_failure_never_logs_push_url_or_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    config_path = tmp_path / "watchdog.json"
    config_path.write_text(json.dumps({"source_root": str(tmp_path / "sessions"), "state_path": str(tmp_path / "state.json"), "spike_30m_tokens": 100, "top_session_24h_tokens": 200, "top_session_30m_tokens": 150}), encoding="utf-8")
    secret = "PUSH_TOKEN_MUST_NOT_LEAK"
    monkeypatch.setenv("AGENT_USAGE_WATCHDOG_ANOMALY_PUSH_URL", f"https://kuma.example/push/{secret}")
    monkeypatch.setenv("AGENT_USAGE_WATCHDOG_AVAILABILITY_PUSH_URL", "https://kuma.example/push/availability")
    monkeypatch.setattr(watchdog, "urlopen", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError(f"network failed https://kuma.example/{secret}")))
    with pytest.raises(SystemExit) as exit_status:
        watchdog.main(["--config", str(config_path)])
    assert exit_status.value.code == 2
    assert secret not in capsys.readouterr().err


def test_keychain_route_uses_security_without_plaintext_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "https://kuma.example/push/token\n", "")
    monkeypatch.setattr(watchdog.subprocess, "run", fake_run)
    assert watchdog.keychain_push_url("ai.exaedge.agent-usage-watchdog", "uptime-kuma") == "https://kuma.example/push/token"
    assert calls == [["/usr/bin/security", "find-generic-password", "-s", "ai.exaedge.agent-usage-watchdog", "-a", "uptime-kuma", "-w"]]


def test_cli_fetches_separate_keychain_items_for_anomaly_and_availability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = tmp_path / "watchdog.json"
    config_path.write_text(json.dumps({"source_root": str(tmp_path / "sessions"), "state_path": str(tmp_path / "state.json"), "spike_30m_tokens": 100, "top_session_24h_tokens": 200, "top_session_30m_tokens": 150}), encoding="utf-8")
    requested: list[tuple[str, str]] = []
    monkeypatch.setattr(watchdog, "keychain_push_url", lambda service, account: requested.append((service, account)) or f"https://kuma.example/{account}")
    monkeypatch.setattr(watchdog, "run", lambda _config, **_kwargs: ("up", "Usage normal"))
    with pytest.raises(SystemExit) as exit_status:
        watchdog.main(["--config", str(config_path), "--anomaly-keychain-service", "service", "--anomaly-keychain-account", "anomaly", "--availability-keychain-service", "service", "--availability-keychain-account", "availability"])
    assert exit_status.value.code == 0
    assert requested == [("service", "anomaly"), ("service", "availability")]


def test_cli_reads_optional_dashboard_owner_only_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = tmp_path / "watchdog.json"
    config_path.write_text(json.dumps({"source_root": str(tmp_path / "sessions"), "state_path": str(tmp_path / "state.json"), "spike_30m_tokens": 100, "top_session_24h_tokens": 200, "top_session_30m_tokens": 150, "dashboard_port": 28768}), encoding="utf-8")
    secret_path = tmp_path / "web-push-url"
    secret_path.write_text("https://kuma.example/web\n", encoding="utf-8")
    secret_path.chmod(0o600)
    supplied: dict[str, object] = {}
    monkeypatch.setenv("AGENT_USAGE_WATCHDOG_ANOMALY_PUSH_URL", "https://kuma.example/anomaly")
    monkeypatch.setenv("AGENT_USAGE_WATCHDOG_AVAILABILITY_PUSH_URL", "https://kuma.example/availability")
    monkeypatch.setattr(watchdog, "run", lambda _config, **kwargs: supplied.update(kwargs) or ("up", "Usage normal"))
    with pytest.raises(SystemExit) as exit_status:
        watchdog.main(["--config", str(config_path), "--dashboard-push-url-file", str(secret_path)])
    assert exit_status.value.code == 0
    assert supplied["dashboard_push_url"] == "https://kuma.example/web"


def test_dashboard_push_url_file_rejects_public_mode_and_symlink(tmp_path: Path) -> None:
    secret_path = tmp_path / "web-push-url"
    secret_path.write_text("https://kuma.example/web", encoding="utf-8")
    secret_path.chmod(0o644)
    with pytest.raises(ValueError, match="unavailable or unsafe"):
        watchdog.dashboard_push_url_file(secret_path)
    secret_path.chmod(0o600)
    linked_path = tmp_path / "linked-push-url"
    linked_path.symlink_to(secret_path)
    with pytest.raises(ValueError, match="unavailable or unsafe"):
        watchdog.dashboard_push_url_file(linked_path)


def test_launchagent_template_uses_owner_only_umask() -> None:
    template = Path(__file__).resolve().parents[1] / "packaging/watchdog/ai.exaedge.agent-usage-watchdog.plist.tmpl"
    assert "<key>Umask</key><integer>63</integer>" in template.read_text(encoding="utf-8")


def test_example_config_matches_accepted_pilot_thresholds() -> None:
    example = Path(__file__).resolve().parents[1] / "packaging/watchdog/watchdog-config.example.json"
    data = json.loads(example.read_text(encoding="utf-8"))
    assert data["spike_30m_tokens"] == 18_000_000
    assert data["top_session_24h_tokens"] == 240_000_000
    assert data["top_session_30m_tokens"] == 8_000_000
    assert data["recovery_ratio"] == 0.8


def test_synthetic_collection_uses_rolling_windows_without_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 9, 18, 12, 0, tzinfo=UTC)
    class Point:
        def __init__(self, when: datetime, tokens: int) -> None:
            self.observed_at = when.isoformat().replace("+00:00", "Z")
            self.total_tokens = tokens
    class Usage:
        def __init__(self, points: list[Point]) -> None:
            self.points = points
    monkeypatch.setattr(watchdog, "iter_session_files", lambda _root: [Path("first.jsonl"), Path("second.jsonl")])
    records = iter((Usage([Point(now - timedelta(minutes=10), 30), Point(now - timedelta(hours=2), 50)]), Usage([Point(now - timedelta(minutes=20), 40)])))
    monkeypatch.setattr(watchdog, "session_from_jsonl", lambda _path, source_root: next(records))
    assert watchdog.collect_metrics(tmp_path, now) == {"spike_30m_tokens": 70, "top_session_30m_tokens": 40, "top_session_24h_tokens": 80}


def test_legacy_top_session_state_does_not_keep_new_window_down(tmp_path: Path) -> None:
    now = datetime(2026, 9, 18, 12, 0, tzinfo=UTC)
    config = _config(tmp_path)
    previous = {"active_reasons": ["top_session_24h_tokens"], "last_metrics": {"top_session_24h_tokens": 500}}
    metrics = {"spike_30m_tokens": 1, "top_session_30m_tokens": 1, "top_session_24h_tokens": 1}
    state, status, message = watchdog.evaluate(config, previous, metrics, now)
    assert status == "up" and message == "Usage normal"
    assert state["active_reasons"] == []


def test_config_uses_separate_single_session_30m_and_24h_thresholds(tmp_path: Path) -> None:
    path = tmp_path / "watchdog.json"
    config = {"source_root": str(tmp_path / "sessions"), "state_path": str(tmp_path / "state.json"),
              "spike_30m_tokens": 12_000_000, "top_session_24h_tokens": 240_000_000,
              "top_session_30m_tokens": 8_000_000}
    path.write_text(json.dumps(config), encoding="utf-8")
    assert watchdog.load_config(path).top_session_24h_tokens == 240_000_000
    config["top_session_30m_tokens"] = 8_000_000
    path.write_text(json.dumps(config), encoding="utf-8")
    assert watchdog.load_config(path).top_session_30m_tokens == 8_000_000


def test_aggregate_24h_config_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "watchdog.json"
    path.write_text(json.dumps({
        "source_root": str(tmp_path / "sessions"),
        "state_path": str(tmp_path / "state.json"),
        "spike_30m_tokens": 12_000_000,
        "cumulative_24h_tokens": 240_000_000,
        "top_session_30m_tokens": 8_000_000,
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported fields"):
        watchdog.load_config(path)
