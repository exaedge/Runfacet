"""Independent bounded Web readiness/Push runner; never collects usage data."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

from .dashboard_monitor import advance, from_record
from .watchdog import (MAX_CONFIG_BYTES, PushError, _RunEvidence, _probe_dashboard,
                       _push_url_with_status, _utc_stamp,
                       dashboard_push_url_file)
import time


@dataclass(frozen=True)
class WebMonitorConfig:
    dashboard_port: int
    state_path: Path
    usage_state_path: Path
    probe_timeout_seconds: int = 30


def _safe_path(path: Path) -> None:
    if not path.is_absolute() or any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("Web monitor requires absolute non-symlink paths")


def _evidence_path(path: Path) -> Path:
    return path.with_name(path.name + ".evidence.json")


def _validate(config: WebMonitorConfig, *protected: Path) -> None:
    if type(config.dashboard_port) is not int or not 1024 <= config.dashboard_port <= 65535:
        raise ValueError("Web port must be a non-privileged local port")
    if type(config.probe_timeout_seconds) is not int or not 1 <= config.probe_timeout_seconds <= 30:
        raise ValueError("Web probe timeout must be an integer between 1 and 30 seconds")
    paths = [config.state_path, _evidence_path(config.state_path),
             config.usage_state_path, _evidence_path(config.usage_state_path), *protected]
    for path in paths:
        _safe_path(path)
        if path.exists() and not path.is_file():
            raise ValueError("Web paths must name regular files")
    if len({path.resolve() for path in paths}) != len(paths):
        raise ValueError("Web state and evidence must be isolated")
    # Guard aliases of existing files as well as identical path spellings.
    existing = [p for p in paths if p.exists()]
    if len({(p.stat().st_dev, p.stat().st_ino) for p in existing}) != len(existing):
        raise ValueError("Web paths must not alias existing files")


def load_config(path: Path) -> WebMonitorConfig:
    _safe_path(path)
    if not path.is_file() or path.stat().st_size > MAX_CONFIG_BYTES:
        raise ValueError("invalid Web monitor config")
    data = json.loads(path.read_text(encoding="utf-8"))
    required = {"dashboard_port", "state_path", "usage_state_path"}
    if (not isinstance(data, dict) or not required <= set(data)
            or set(data) - required - {"probe_timeout_seconds"}):
        raise ValueError("invalid Web monitor config fields")
    if any(not isinstance(data[key], str) or not data[key] for key in ("state_path", "usage_state_path")):
        raise ValueError("invalid Web state paths")
    config = WebMonitorConfig(data["dashboard_port"], Path(data["state_path"]).expanduser(),
                              Path(data["usage_state_path"]).expanduser(), data.get("probe_timeout_seconds", 30))
    _validate(config, path)
    return config


def _read_state(path: Path) -> dict:
    if not path.exists():
        return {}
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > MAX_CONFIG_BYTES):
            raise ValueError("unsafe Web state")
        data = json.loads(stream.read(MAX_CONFIG_BYTES + 1))
    if (not isinstance(data, dict) or set(data) != {"version", "role", "dashboard"}
            or type(data["version"]) is not int or data["version"] != 1 or data["role"] != "web_monitor"
            or not isinstance(data["dashboard"], dict)
            or set(data["dashboard"]) != {"status", "consecutive_failures", "consecutive_successes"}
            or any(type(data["dashboard"][k]) is not int for k in ("consecutive_failures", "consecutive_successes"))
            or asdict(from_record(data["dashboard"])) != data["dashboard"]):
        raise ValueError("invalid Web state")
    return data


def _write_state(path: Path, data: dict) -> None:
    _safe_path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(prefix=".web-monitor-state-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def run(config: WebMonitorConfig, *, dashboard_push_url: str,
        _evidence: _RunEvidence | None = None) -> str:
    _validate(config)
    _push_url_with_status(dashboard_push_url, "up", "Web available")
    evidence = _evidence or _RunEvidence(config.state_path, stage="probe")
    succeeded = False
    try:
        state = _read_state(config.state_path)
        evidence.stage("probe")
        probe = _probe_dashboard(config.dashboard_port, timeout=config.probe_timeout_seconds)
        evidence.record["probe"] = probe
        evidence.save()
        following = advance(from_record(state.get("dashboard")), probe_succeeded=probe["category"] == "ready")
        evidence.stage("state")
        _write_state(config.state_path, {"version": 1, "role": "web_monitor", "dashboard": asdict(following)})
        if following.status != "pending":
            evidence.push("dashboard", dashboard_push_url, following.status,
                          "Web available" if following.status == "up" else "Web unavailable")
        succeeded = True
        return following.status
    finally:
        evidence.finish(succeeded)


def main(argv: list[str] | None = None) -> None:
    started_at, started = _utc_stamp(), time.monotonic()
    parser = argparse.ArgumentParser(description="Probe loopback readiness and send independent Web Push")
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--dashboard-push-url-file", required=True, type=Path)
    args = parser.parse_args(argv)
    evidence = None
    succeeded = False
    try:
        config = load_config(args.config)
        _validate(config, args.config, args.dashboard_push_url_file)
        evidence = _RunEvidence(config.state_path, started_at=started_at, started=started, stage="credentials")
        url = dashboard_push_url_file(args.dashboard_push_url_file)
        status = run(config, dashboard_push_url=url, _evidence=evidence)
        succeeded = True
    except (OSError, ValueError, PushError):
        print("agent-usage-web-monitor: operation_failed", file=sys.stderr)
        raise SystemExit(2) from None
    finally:
        if evidence is not None and evidence.record["outcome"] == "running":
            evidence.finish(succeeded)
    print("Web " + status)
    raise SystemExit(1 if status == "down" else 0)


if __name__ == "__main__":
    main()
