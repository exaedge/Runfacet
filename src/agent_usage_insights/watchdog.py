"""Bounded, metadata-only token watchdog for a local Uptime Kuma Push monitor.

The watchdog reads the same explicit session-envelope allowlist as the dashboard.
Its persistent state contains aggregate values and alert state only: never source
paths, session identifiers, prompts, responses, or tool content.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
import json
import os
import re
import socket
import tempfile
import time
from pathlib import Path
import stat
import subprocess
import sys
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen

from contextlib import nullcontext

from .adapter import iter_session_files, token_session_from_jsonl as session_from_jsonl
from .token_cache import token_cache
from .dashboard_monitor import DashboardMonitorState, advance as advance_dashboard, from_record as dashboard_from_record

MAX_EVIDENCE_BYTES = 64 * 1024
MAX_EVIDENCE_RUNS = 48
MAX_CONFIG_BYTES = 16 * 1024
MAX_PUSH_MESSAGE_CHARS = 180
DEFAULT_ANOMALY_PUSH_URL_ENV = "AGENT_USAGE_WATCHDOG_ANOMALY_PUSH_URL"
DEFAULT_AVAILABILITY_PUSH_URL_ENV = "AGENT_USAGE_WATCHDOG_AVAILABILITY_PUSH_URL"
DEFAULT_DASHBOARD_PUSH_URL_ENV = "AGENT_USAGE_WATCHDOG_DASHBOARD_PUSH_URL"


class PushError(RuntimeError):
    """A deliberately detail-free Push failure safe for local launchd logs."""


@dataclass(frozen=True)
class WatchdogConfig:
    source_root: Path
    state_path: Path
    spike_30m_tokens: int
    top_session_24h_tokens: int
    top_session_30m_tokens: int
    recovery_ratio: float = 0.8
    dashboard_port: int | None = None


def _positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 2**63 - 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def load_config(path: Path) -> WatchdogConfig:
    """Load a small non-secret configuration file; Push URLs come separately."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("watchdog config must be a regular file")
    if path.stat().st_size > MAX_CONFIG_BYTES:
        raise ValueError("watchdog config exceeds maximum size")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("watchdog config must be valid JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("watchdog config must be a JSON object")
    allowed = {"source_root", "state_path", "spike_30m_tokens", "top_session_30m_tokens", "top_session_24h_tokens", "recovery_ratio", "dashboard_port"}
    if set(data) - allowed:
        raise ValueError("watchdog config contains unsupported fields")
    ratio = data.get("recovery_ratio", 0.8)
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not 0 < float(ratio) < 1:
        raise ValueError("recovery_ratio must be greater than 0 and less than 1")
    source_root, state_path = data.get("source_root"), data.get("state_path")
    if not isinstance(source_root, str) or not source_root or not isinstance(state_path, str) or not state_path:
        raise ValueError("source_root and state_path must be non-empty paths")
    dashboard_port = data.get("dashboard_port")
    if dashboard_port is not None and (type(dashboard_port) is not int or not 1024 <= dashboard_port <= 65535):
        raise ValueError("dashboard_port must be a non-privileged local port")
    return WatchdogConfig(
        source_root=Path(source_root).expanduser(), state_path=Path(state_path).expanduser(),
        spike_30m_tokens=_positive_int(data.get("spike_30m_tokens"), "spike_30m_tokens"),
        top_session_24h_tokens=_positive_int(data.get("top_session_24h_tokens"), "top_session_24h_tokens"),
        top_session_30m_tokens=_positive_int(data.get("top_session_30m_tokens"), "top_session_30m_tokens"),
        recovery_ratio=float(ratio),
        dashboard_port=dashboard_port,
    )


def _parse_time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def collect_metrics(source_root: Path, now: datetime, cache_path: Path | None = None) -> dict[str, int]:
    """Return the existing rolling metrics; optionally cache normalized file points."""
    recent_cutoff, daily_cutoff = now - timedelta(minutes=30), now - timedelta(hours=24)
    recent, top_session_30m, top_session_24h = 0, 0, 0
    with token_cache(cache_path, source_root, now) if cache_path is not None else nullcontext(None) as cache:
        for path in iter_session_files(source_root):
            if cache is not None:
                points = cache.read(path, session_from_jsonl)
            else:
                parsed = session_from_jsonl(path, source_root=source_root)
                points = ((p.observed_at, p.total_tokens) for p in parsed.points) if parsed else ()
            session_recent, session_daily = 0, 0
            for when, tokens in points:
                observed = _parse_time(when)
                if observed is None or observed > now:
                    continue
                if observed >= recent_cutoff:
                    recent += tokens
                    session_recent += tokens
                if observed >= daily_cutoff:
                    session_daily += tokens
            top_session_30m = max(top_session_30m, session_recent)
            top_session_24h = max(top_session_24h, session_daily)
    return {
        "spike_30m_tokens": recent,
        "top_session_30m_tokens": top_session_30m,
        "top_session_24h_tokens": top_session_24h,
    }


def _read_state(path: Path) -> dict[str, object]:
    if not path.exists():
        return {"active_reasons": []}
    if path.is_symlink() or not path.is_file():
        raise ValueError("watchdog state must be a regular file")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("watchdog state is invalid") from exc
    if not isinstance(data, dict) or not isinstance(data.get("active_reasons", []), list):
        raise ValueError("watchdog state is invalid")
    return data


def _write_state(path: Path, state: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink() or (path.exists() and path.is_symlink()):
        raise ValueError("watchdog state path must not use symbolic links")
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(state, stream, sort_keys=True, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _compact_count(value: int) -> str:
    if value >= 1_000_000:
        return f"{(value + 500_000) // 1_000_000}M"
    if value >= 1_000:
        rounded_thousands = (value + 500) // 1_000
        return "1M" if rounded_thousands == 1_000 else f"{rounded_thousands}K"
    return str(value)


def evaluate(config: WatchdogConfig, state: dict[str, object], metrics: dict[str, int], now: datetime) -> tuple[dict[str, object], str, str]:
    """Apply per-signal hysteresis so a threshold edge cannot flap every five minutes."""
    active_before = {item for item in state.get("active_reasons", []) if item in metrics}
    active_after: set[str] = set()
    thresholds = {
        "spike_30m_tokens": config.spike_30m_tokens,
        "top_session_30m_tokens": config.top_session_30m_tokens,
        "top_session_24h_tokens": config.top_session_24h_tokens,
    }
    for reason, threshold in thresholds.items():
        boundary = threshold * (config.recovery_ratio if reason in active_before else 1)
        if metrics[reason] >= boundary:
            active_after.add(reason)
    ordered = sorted(active_after)
    status = "down" if ordered else "up"
    # Aggregate counts are safe metadata; no source/session/model identity is sent.
    labels = {
        "spike_30m_tokens": "30m",
        "top_session_30m_tokens": "top session 30m",
        "top_session_24h_tokens": "top session 24h",
    }
    if ordered:
        summary = ", ".join(f"{labels[name]} {_compact_count(metrics[name])}" for name in thresholds if name in active_after)
        message = f"Usage high: {summary}"[:MAX_PUSH_MESSAGE_CHARS]
    else:
        message = "Usage normal"
    next_state: dict[str, object] = {
        "version": 1,
        "last_evaluated_at": now.isoformat().replace("+00:00", "Z"),
        "active_reasons": ordered,
        "last_metrics": metrics,
    }
    return next_state, status, message


def _push_url_with_status(push_url: str, status: str, message: str) -> str:
    parsed = urlparse(push_url)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.fragment:
        raise ValueError("Push URL must be an HTTPS URL without embedded credentials or a fragment")
    # A Kuma token is normally in the path, but preserve an operator-provided
    # query token as well. Replace only the two protocol fields we own.
    query_values = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
                    if key not in {"status", "msg"}]
    query_values.extend((("status", status), ("msg", message)))
    query = urlencode(query_values)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, query, ""))


def push_status(push_url: str, status: str, message: str) -> None:
    try:
        request = Request(_push_url_with_status(push_url, status, message), headers={"User-Agent": "agent-usage-watchdog/0.2"})
        with urlopen(request, timeout=10) as response:  # nosec B310: explicit operator-provided Kuma endpoint
            if not 200 <= response.status < 300:
                raise OSError("Push monitor rejected the status")
    except Exception as exc:
        # urllib exceptions commonly include the full request URL. Never let an
        # operator-supplied Push URL/token reach standard error or launchd logs.
        raise PushError("Uptime Kuma Push request failed") from None


def _utc_stamp() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _duration_ms(start: float) -> int:
    return max(0, int((time.monotonic() - start) * 1000))


def _probe_dashboard(port: int, *, timeout: int = 3) -> dict[str, object]:
    """Return fixed metadata only; never retain the body, URL or exception text."""
    started_at, started = _utc_stamp(), time.monotonic()
    http_status = None
    category = "network"
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/v1/readiness", timeout=timeout) as response:  # nosec B310: fixed loopback target
            http_status = response.status
            if http_status != 200:
                category = "http_status"
            else:
                payload = json.loads(response.read(256))
                category = "ready" if isinstance(payload, dict) and payload.get("status") == "ready" else "not_ready"
    except HTTPError as exc:
        http_status, category = exc.code, "http_status"
        exc.close()
    except (OSError, ValueError) as exc:
        reason = exc.reason if isinstance(exc, URLError) else exc
        if isinstance(reason, (TimeoutError, socket.timeout)):
            category = "timeout"
        elif isinstance(reason, socket.gaierror):
            category = "dns"
        elif isinstance(reason, ConnectionRefusedError):
            category = "refused"
        elif isinstance(exc, (ValueError, UnicodeError)):
            category = "invalid_json"
    return {"started_at": started_at, "finished_at": _utc_stamp(),
            "duration_ms": _duration_ms(started), "http_status": http_status,
            "category": category}


def probe_dashboard(port: int) -> bool:
    """Compatibility wrapper for the side-effect-free loopback readiness probe."""
    return _probe_dashboard(port)["category"] == "ready"


_STAGES = {"credentials", "collection", "probe", "state", "anomaly_push", "dashboard_push", "availability_push", "completed"}
_PROBE_CATEGORIES = {"ready", "not_ready", "http_status", "invalid_json", "timeout", "dns", "refused", "network"}


def _valid_evidence(record: object) -> bool:
    """Strict allowlist before carrying a prior record into the bounded history."""
    def stamp(value: object) -> bool:
        return isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z", value) is not None

    def duration(value: object) -> bool:
        return type(value) is int and 0 <= value <= 2**63 - 1

    if not isinstance(record, dict) or set(record) != {"started_at", "finished_at", "duration_ms", "outcome", "stage", "probe", "push"}:
        return False
    if (not stamp(record["started_at"]) or (record["finished_at"] is not None and not stamp(record["finished_at"]))
            or (record["duration_ms"] is not None and not duration(record["duration_ms"]))
            or record["outcome"] not in ("running", "succeeded", "failed")
            or not isinstance(record["stage"], str) or record["stage"] not in _STAGES):
        return False
    pushes = record["push"]
    if (not isinstance(pushes, dict) or set(pushes) != {"anomaly", "dashboard", "availability"}
            or any(value not in ("not_attempted", "succeeded", "failed") for value in pushes.values())):
        return False
    probe = record["probe"]
    return probe is None or (isinstance(probe, dict)
        and set(probe) == {"started_at", "finished_at", "duration_ms", "http_status", "category"}
        and stamp(probe["started_at"]) and stamp(probe["finished_at"])
        and duration(probe["duration_ms"])
        and (probe["http_status"] is None or (type(probe["http_status"]) is int and 100 <= probe["http_status"] <= 599))
        and isinstance(probe["category"], str) and probe["category"] in _PROBE_CATEGORIES)


class _RunEvidence:
    """Best-effort snapshots; running state survives a stalled or killed process."""

    def __init__(self, state_path: Path, *, started_at: str | None = None,
                 started: float | None = None, stage: str = "collection") -> None:
        self.path = state_path.with_name(state_path.name + ".evidence.json")
        self.started = time.monotonic() if started is None else started
        self.record: dict[str, Any] = {
            "started_at": started_at if started_at is not None else _utc_stamp(), "finished_at": None, "duration_ms": None,
            "outcome": "running", "stage": stage, "probe": None,
            "push": {"anomaly": "not_attempted", "dashboard": "not_attempted", "availability": "not_attempted"},
        }
        self.history: list[dict[str, Any]] = []
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                        and not info.st_mode & 0o077 and info.st_size <= MAX_EVIDENCE_BYTES):
                    data = json.loads(stream.read(MAX_EVIDENCE_BYTES + 1))
                    if isinstance(data, dict) and isinstance(data.get("runs"), list):
                        self.history = [item for item in data["runs"][-(MAX_EVIDENCE_RUNS - 1):] if _valid_evidence(item)]
        except (OSError, ValueError):
            pass
        self.save()

    def save(self) -> None:
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.parent.is_symlink() or self.path.is_symlink():
                raise ValueError("unsafe evidence path")
            if self.path.exists():
                info = self.path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ValueError("unsafe evidence file")
            if not _valid_evidence(self.record):
                raise ValueError("invalid evidence record")
            runs = self.history + [self.record]
            encoded = json.dumps({"version": 1, "runs": runs}, separators=(",", ":")).encode() + b"\n"
            while len(encoded) > MAX_EVIDENCE_BYTES and len(runs) > 1:
                runs.pop(0)
                encoded = json.dumps({"version": 1, "runs": runs}, separators=(",", ":")).encode() + b"\n"
            if len(encoded) > MAX_EVIDENCE_BYTES:
                raise ValueError("evidence exceeds limit")
            fd, name = tempfile.mkstemp(prefix=".watchdog-evidence-", dir=self.path.parent)
            temporary = Path(name)
            with os.fdopen(fd, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except (OSError, ValueError):
            # Evidence storage must not alter Push ordering, policy or exit status.
            print("agent-usage-watchdog: evidence_write_failed", file=sys.stderr)
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def stage(self, name: str) -> None:
        self.record["stage"] = name
        self.save()

    def push(self, route: str, url: str, status: str, message: str) -> None:
        self.stage(route + "_push")
        try:
            push_status(url, status, message)
        except Exception:
            self.record["push"][route] = "failed"
            raise
        else:
            self.record["push"][route] = "succeeded"
            self.save()

    def finish(self, succeeded: bool) -> None:
        self.record.update(finished_at=_utc_stamp(), duration_ms=_duration_ms(self.started),
                           outcome="succeeded" if succeeded else "failed")
        if succeeded:
            self.record["stage"] = "completed"
        self.save()


def keychain_push_url(service: str, account: str) -> str:
    """Fetch a URL from the login Keychain without placing it in launchd files."""
    if not service or not account or len(service) > 128 or len(account) > 128:
        raise ValueError("Keychain service and account must be non-empty bounded values")
    try:
        result = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", service, "-a", account, "-w"],
            check=True, capture_output=True, text=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Keychain Push URL is unavailable") from None
    push_url = result.stdout.strip()
    if not push_url:
        raise ValueError("Keychain Push URL is unavailable")
    return push_url


def dashboard_push_url_file(path: Path) -> str:
    """Read the Web Push URL from an owner-only, non-symlink regular file."""
    descriptor: int | None = None
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        metadata = os.fstat(descriptor)
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
                or metadata.st_mode & 0o077 or metadata.st_size > 4096):
            raise ValueError("invalid dashboard Push URL file")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = None
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError("invalid dashboard Push URL file")
        push_url = raw.decode("utf-8").strip()
        _push_url_with_status(push_url, "up", "Web available")
        return push_url
    except (OSError, UnicodeError, ValueError):
        raise ValueError("dashboard Push URL file is unavailable or unsafe") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def run(config: WatchdogConfig, *, anomaly_push_url: str, availability_push_url: str,
        dashboard_push_url: str | None = None,
        now: datetime | None = None,
        _evidence: _RunEvidence | None = None) -> tuple[str, str]:
    if (config.dashboard_port is None) != (dashboard_push_url is None) or (config.dashboard_port is not None and not dashboard_push_url):
        raise ValueError("dashboard port and Push URL must be configured together")
    evidence = _evidence if _evidence is not None else _RunEvidence(config.state_path)
    if _evidence is not None:
        evidence.stage("collection")
    succeeded = False
    try:
        current = (now or datetime.now(UTC)).astimezone(UTC)
        state = _read_state(config.state_path)
        metrics = collect_metrics(config.source_root, current,
                                  config.state_path.with_name(config.state_path.stem + ".token-cache.sqlite3"))
        next_state, status, message = evaluate(config, state, metrics, current)
        dashboard_state: DashboardMonitorState | None = None
        if config.dashboard_port is not None:
            evidence.stage("probe")
            probe = _probe_dashboard(config.dashboard_port)
            evidence.record["probe"] = probe
            evidence.save()
            dashboard_state = advance_dashboard(
                dashboard_from_record(state.get("dashboard")),
                probe_succeeded=probe["category"] == "ready",
            )
            next_state["dashboard"] = {
                "status": dashboard_state.status,
                "consecutive_failures": dashboard_state.consecutive_failures,
                "consecutive_successes": dashboard_state.consecutive_successes,
            }
        evidence.stage("state")
        _write_state(config.state_path, next_state)
        evidence.push("anomaly", anomaly_push_url, status, message)
        if dashboard_state is not None and dashboard_state.status != "pending":
            evidence.push("dashboard", dashboard_push_url, dashboard_state.status,
                          "Web available" if dashboard_state.status == "up" else "Web unavailable")
        # Availability retains its existing final position and meaning.
        evidence.push("availability", availability_push_url, "up", "usage-watchdog completed")
        succeeded = True
        return status, message
    finally:
        evidence.finish(succeeded)


def main(argv: list[str] | None = None) -> None:
    started_at, started = _utc_stamp(), time.monotonic()
    parser = argparse.ArgumentParser(description="Send a metadata-only Agent Usage token status to Uptime Kuma")
    parser.add_argument("--config", required=True, type=Path, help="non-secret local JSON configuration")
    parser.add_argument("--anomaly-push-url-env", default=DEFAULT_ANOMALY_PUSH_URL_ENV, help="environment variable containing the anomaly Push URL")
    parser.add_argument("--availability-push-url-env", default=DEFAULT_AVAILABILITY_PUSH_URL_ENV, help="environment variable containing the availability Push URL")
    parser.add_argument("--anomaly-keychain-service", help="macOS Keychain service containing the anomaly Push URL")
    parser.add_argument("--anomaly-keychain-account", help="macOS Keychain account containing the anomaly Push URL")
    parser.add_argument("--availability-keychain-service", help="macOS Keychain service containing the availability Push URL")
    parser.add_argument("--availability-keychain-account", help="macOS Keychain account containing the availability Push URL")
    parser.add_argument("--disable-dashboard", action="store_true", help="migration: disable legacy combined Web probe and Push")
    parser.add_argument("--dashboard-push-url-env", default=DEFAULT_DASHBOARD_PUSH_URL_ENV, help="environment variable containing the dashboard Push URL")
    parser.add_argument("--dashboard-push-url-file", type=Path, help="owner-only file containing the dashboard Push URL")
    args = parser.parse_args(argv)
    evidence: _RunEvidence | None = None
    succeeded = False
    try:
        config = load_config(args.config)
        if args.disable_dashboard:
            config = replace(config, dashboard_port=None)
        evidence = _RunEvidence(config.state_path, started_at=started_at, started=started, stage="credentials")
        if bool(args.anomaly_keychain_service) != bool(args.anomaly_keychain_account):
            raise ValueError("anomaly Keychain service and account must be used together")
        if bool(args.availability_keychain_service) != bool(args.availability_keychain_account):
            raise ValueError("availability Keychain service and account must be used together")
        anomaly_url = (keychain_push_url(args.anomaly_keychain_service, args.anomaly_keychain_account)
                       if args.anomaly_keychain_service else os.environ.get(args.anomaly_push_url_env, ""))
        availability_url = (keychain_push_url(args.availability_keychain_service, args.availability_keychain_account)
                            if args.availability_keychain_service else os.environ.get(args.availability_push_url_env, ""))
        dashboard_url = (dashboard_push_url_file(args.dashboard_push_url_file)
                         if args.dashboard_push_url_file else os.environ.get(args.dashboard_push_url_env, "")) if config.dashboard_port is not None else None
        if not anomaly_url or not availability_url:
            raise ValueError("both anomaly and availability Push URLs must be configured")
        status, message = run(config, anomaly_push_url=anomaly_url, availability_push_url=availability_url,
                              dashboard_push_url=dashboard_url, _evidence=evidence)
        succeeded = True
    except (OSError, ValueError, PushError) as exc:
        print("agent-usage-watchdog: push_failed" if isinstance(exc, PushError)
              else "agent-usage-watchdog: operation_failed", file=sys.stderr)
        raise SystemExit(2) from exc
    finally:
        if evidence is not None and evidence.record["outcome"] == "running":
            evidence.finish(succeeded)
    print(message)
    raise SystemExit(0 if status == "up" else 1)
