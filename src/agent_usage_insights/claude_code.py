"""Read Claude Code assistant usage without returning transcript identifiers."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from .claude_signals import EFFORTS
from .adapter import (
    MAX_SESSION_RECORDS, MAX_TOKEN_POINTS, MAX_TOKEN_VALUE, SAFE_ID,
    SessionUsage, TokenPoint, _bounded_jsonl_records, _secure_stream, _timestamp,
)


@dataclass(frozen=True)
class ClaudePoint(TokenPoint):
    thinking_issue: str = ""
    cache_write_1h: int | None = None


def _digest(value: str) -> str:
    return sha256(os.fsencode(value)).hexdigest()


def _label(value: object) -> str:
    if not isinstance(value, str) or len(value) > 160 or not value.isprintable():
        return ""
    return value.strip()


def _project_name(cwd: object, folder: Path) -> str:
    # Never resolve a log-provided path or display its parent directories.
    if not isinstance(cwd, str) or not cwd.startswith("/") or len(cwd) > 4096:
        return ""
    if re.sub(r"[^a-zA-Z0-9]", "-", cwd) != folder.name:
        return ""
    leaf = _label(Path(cwd).name)
    return leaf if leaf and not leaf.startswith(".") and Path(cwd) != Path.home() else ""


def _files(root: Path):
    # Primary sessions precede agent logs so copied prefixes belong to the primary.
    folders = [root] + sorted(p for p in root.iterdir() if not p.is_symlink() and p.is_dir())
    for folder in folders:
        for path in sorted(folder.glob("*.jsonl")):
            yield path, folder, None
        for session in sorted(folder.iterdir()):
            if session.is_symlink() or not session.is_dir():
                continue
            agents = session / "subagents"
            if not agents.is_symlink() and agents.is_dir():
                for path in sorted(agents.glob("agent-*.jsonl")):
                    yield path, folder, session.name


def _count(value: object) -> bool:
    return type(value) is int and 0 <= value <= MAX_TOKEN_VALUE


def _point(record: dict, message: dict) -> ClaudePoint:
    usage = message["usage"]
    fresh = usage.get("input_tokens")
    cached = usage.get("cache_read_input_tokens", 0)
    created = usage.get("cache_creation_input_tokens", 0)
    output = usage.get("output_tokens")
    if not all(map(_count, (fresh, cached, created, output))):
        raise ValueError
    total = fresh + cached + created
    observed = record.get("timestamp")
    if not isinstance(observed, str) or len(observed) > 40 or "T" not in observed:
        raise ValueError
    if datetime.fromisoformat(observed).tzinfo is None:
        raise ValueError
    timestamp = _timestamp(observed)
    if total + output > MAX_TOKEN_VALUE or not timestamp:
        raise ValueError
    details = usage.get("output_tokens_details", {})
    issue = ""
    thinking = details.get("thinking_tokens") if isinstance(details, dict) else None
    if isinstance(details, dict) and "thinking_tokens" not in details:
        issue = "missing_thinking"
    elif not _count(thinking) or thinking > output:
        issue = "invalid_thinking"
    model = message.get("model")
    if not isinstance(model, str) or not model.startswith("claude-") or not SAFE_ID.fullmatch(model):
        model = "unknown"
    effort = record.get("effort")
    if not isinstance(effort, str) or effort not in EFFORTS:
        effort = "unknown"
    hour = 0 if created == 0 else None
    split = usage.get("cache_creation")
    if isinstance(split, dict):
        short = split.get("ephemeral_5m_input_tokens")
        long = split.get("ephemeral_1h_input_tokens")
        if _count(short) and _count(long) and short + long == created:
            hour = long
    return ClaudePoint(timestamp, total, cached, created, output, 0 if issue else thinking, model, effort, thinking_issue=issue, cache_write_1h=hour)


def account_pair(data):
    from uuid import UUID
    try:
        account = UUID(data["accountUuid"]).hex
        org = UUID(data["organizationUuid"]).hex
        workspace = UUID(data["workspaceUuid"]).hex if "workspaceUuid" in data else ""
    except (TypeError, ValueError, AttributeError, KeyError):
        return "unassigned"
    return _digest(account)[:24] + "-" + _digest(org + ":" + workspace)[:24]


def read_claude(root: Path, *, health=None, ownership=None) -> tuple[list[tuple[SessionUsage, os.stat_result]], dict]:
    """Deduplicate within each account and workspace, retaining the first owner and last valid usage."""
    counts = Counter(dict.fromkeys((
        "files", "duplicates", "malformed", "missing_thinking", "invalid_thinking",
        "synthetic", "missing_identity", "skipped_files", "oversized_record", "limits",
    ), 0))
    boundaries = defaultdict(set)
    boundary_count = 0
    owners = {}
    claims = defaultdict(set)
    pending = []
    responses = {}
    by_message = {}
    total_tokens = 0
    try:
        if root.is_symlink() or not root.is_dir():
            return [], dict(counts)
        for path, folder, parent in _files(root):
            if not stat.S_ISREG(path.lstat().st_mode):
                counts["skipped_files"] += 1
                continue
            opened = _secure_stream(path, source_root=root)
            if opened is None:
                counts["skipped_files"] += 1
                continue
            with opened[0] as stream:
                counts["files"] += 1
                key = _digest(str(path.relative_to(root)))
                labels = {"owner": _digest(parent or path.stem)}
                owners[key] = (folder, parent, os.fstat(stream.fileno()), labels)
                for index, line, _, oversized, limited in _bounded_jsonl_records(stream):
                    if limited or index >= MAX_SESSION_RECORDS or len(pending) >= MAX_TOKEN_POINTS:
                        counts["limits"] += 1
                        break
                    if oversized:
                        counts["oversized_record"] += 1
                        continue
                    try:
                        record = json.loads(line)
                        if not isinstance(record, dict):
                            raise ValueError
                        if record.get("type") == "session-owner":
                            if parent is None and record.get("sessionId") == path.stem:
                                claims[key].add(account_pair(record))
                            continue
                        if record.get("type") in ("custom-title", "ai-title"):
                            if parent is None and record.get("sessionId") == path.stem:
                                field = "customTitle" if record["type"] == "custom-title" else "aiTitle"
                                labels[field] = _label(record.get(field))
                            continue
                        if record.get("type") == "system" and record.get("subtype") == "compact_boundary":
                            stamp = record.get("timestamp")
                            if isinstance(stamp, str) and len(stamp) <= 40 and datetime.fromisoformat(stamp).tzinfo:
                                if boundary_count >= MAX_TOKEN_POINTS:
                                    counts["limits"] += 1
                                    break
                                boundaries[key].add(_timestamp(stamp))
                                boundary_count += 1
                            continue
                        if record.get("type") != "assistant":
                            continue
                        message = record.get("message")
                        if not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
                            raise ValueError
                        if message.get("model") == "<synthetic>":
                            counts["synthetic"] += 1
                            continue
                        point = _point(record, message)
                        if "project" not in labels:
                            project = _project_name(record.get("cwd"), folder)
                            if project:
                                labels["project"] = project
                    except (ValueError, RecursionError, OverflowError):
                        counts["malformed"] += 1
                        continue
                    mid, rid = message.get("id"), record.get("requestId")
                    if not isinstance(mid, str) or not mid:
                        counts["missing_identity"] += 1
                        continue
                    identity = (_digest(mid), _digest(rid) if isinstance(rid, str) and rid else "")
                    pending.append((key, identity, point))
    except OSError:
        counts["skipped_files"] += 1

    # Owner records may follow the last response. Deduplicate copied prefixes
    # only after resolving the primary session for every project and subagent.
    scopes = {}
    for key, (folder, parent, _, _) in owners.items():
        primary = _digest(str((folder / (parent + ".jsonl")).relative_to(root))) if parent else key
        pairs = claims[primary]
        scopes[key] = next(iter(pairs)) if len(pairs) == 1 else "unassigned"

    for key, (message_id, request_id), point in pending:
        scope = (scopes[key], message_id)
        identity = (scope, request_id)
        previous = by_message.get(scope)
        if previous and not request_id:
            identity = previous
        elif previous and not previous[1]:
            responses[identity] = responses.pop(previous)
        by_message[scope] = identity
        owner = key
        if identity in responses:
            counts["duplicates"] += 1
            owner, old = responses[identity]
            total_tokens -= old.total_tokens
        total_tokens += point.total_tokens
        if total_tokens > MAX_TOKEN_VALUE:
            raise ValueError("Claude Code token sum exceeds the supported range")
        responses[identity] = (owner, point)
    del pending, by_message
    grouped = defaultdict(list)
    for owner, point in responses.values():
        grouped[owner].append(point)
        if point.thinking_issue:
            counts[point.thinking_issue] += 1
    results = []
    for key, points in grouped.items():
        folder, parent, info, labels = owners[key]
        points.sort(key=lambda point: point.observed_at)
        parent_id = None
        if parent:
            parent_id = "claude-" + _digest(str((folder / (parent + ".jsonl")).relative_to(root)))
        session = SessionUsage(
            source_key=key, source_path="", id="claude-" + key, thread_id=None,
            title=labels.get("customTitle") or labels.get("aiTitle") or f"Session {key[-12:]}",
            project=labels.get("project") or "project-" + _digest(folder.name), model=points[-1].model,
            reasoning=points[-1].reasoning, updated_at=points[-1].observed_at, points=tuple(points),
            agent_kind="subagent" if parent else "primary", parent_thread_id=parent_id,
            model_provider="anthropic",
        )
        if ownership is not None:
            ownership[session.id] = (scopes[key], labels["owner"])
        if health is not None:
            from .conversation_health import HealthCall, HealthCompaction, HealthSource
            calls = tuple(HealthCall(key, i, session.id, None, None, None, str(i),
                                     p.observed_at, p.input_tokens, p.output_tokens)
                          for i, p in enumerate(points))
            compactions = tuple(HealthCompaction(key, i, session.id, stamp)
                                for i, stamp in enumerate(sorted(boundaries[key])))
            health[session.id] = HealthSource(key, session.id, parent_id, calls, compactions,
                                               usage_coverage="complete", compaction_coverage="complete")
        results.append((session, info))
    return results, dict(counts)
