"""Refresh coordination and immutable, contract-shaped snapshot views."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat as stat_module
import threading
from typing import Any

from .adapter import (QUALITY_REASONS, TOKEN_FIELDS, SessionUsage, checked_session_files, iter_session_files,
                      safe_schema_inventory, session_and_health_from_jsonl, source_key)
from .conversation_health import (HealthSource, health_observation_counts, summarize_all_descendant_compactions,
                                  summarize_health, usage_call_rollup)
from .pricing import PricingProfile, PricingProfileStore, estimate_cost
from .store import MAX_ACTIVE_SOURCE_CANDIDATES, UsageStore, conversation

SORT_COLUMNS = {"id", "thread_id", "title", "project", "model", "reasoning", "updated_at", "input_tokens", "cached_input_tokens", "cache_write_tokens", "output_tokens", "reasoning_tokens", "total_tokens", "estimated_cost", "quality"}
PERIOD_WINDOWS: dict[str, tuple[timedelta, int]] = {
    "30m": (timedelta(minutes=30), 1),
    "1h": (timedelta(hours=1), 1),
    "3h": (timedelta(hours=3), 5),
    "12h": (timedelta(hours=12), 15),
    "24h": (timedelta(hours=24), 30),
    "3d": (timedelta(days=3), 120),
    "7d": (timedelta(days=7), 180),
    "30d": (timedelta(days=30), 1080),
    "90d": (timedelta(days=90), 2880),
}
SERIES_DIMENSIONS = ("model", "model_reasoning", "project")
HOOK_TURN_SPEEDS = ("standard", "fast", "ultrafast")
NICE_CUSTOM_INTERVALS = (1, 5, 10, 15, 30, 60, 120, 180, 360, 720, 1080, 1440, 2880, 4320)
MAX_SERIES_BUCKETS = 60
TOKEN_LOSS_POSSIBLE_SHAPES = {
    "invalid_envelope", "invalid_record", "invalid_token_envelope", "malformed_record",
    "oversized_record", "record_limit", "session_character_limit",
}


def _safe_title(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if not (1 <= len(normalized) <= 160) or any(not char.isprintable() for char in normalized):
        return None
    return normalized


def _safe_project(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if not (1 <= len(normalized) <= 160) or any(not char.isprintable() for char in normalized):
        return None
    return Path(normalized).name if "/" in normalized else normalized



def _resolve_project_metadata(items: list[dict[str, object]],
                              identity: dict[str, dict[str, str]]) -> list[dict[str, object]]:
    """Resolve explicit owners/linked SUBs before filtering; origins stay internal."""
    output = []
    origins = []
    owners: dict[str, int] = {}
    ambiguous: set[str] = set()
    for index, item in enumerate(items):
        entry = identity.get(str(item.get("thread_id") or ""), {})
        row = dict(item)
        if "title" in entry:
            row["title"] = entry["title"]
        if "project" in entry:
            row["project"] = entry["project"]
        output.append(row)
        origins.append(entry.get("_project_origin", "unknown"))
        thread = row.get("thread_id")
        if isinstance(thread, str) and thread:
            if thread in owners:
                ambiguous.add(thread)
            owners[thread] = index
    for thread in ambiguous:
        owners.pop(thread, None)
    parents = {}
    for index, row in enumerate(output):
        parent = row.get("parent_thread_id")
        if (row.get("agent_kind") == "subagent" and origins[index] in {"cwd", "unassigned"}
                and isinstance(parent, str) and parent in owners):
            parents[index] = owners[parent]
    # Iterative memoization bounds deep chains and retains each owner's own
    # fallback throughout a cycle (including tails entering that cycle).
    resolved: dict[int, tuple[str, bool]] = {}
    for index in range(len(output)):
        chain: list[int] = []
        visiting: set[int] = set()
        current = index
        while current not in resolved:
            if current in visiting:
                for member in chain:
                    resolved[member] = (str(output[member]["project"]), False)
                break
            visiting.add(current)
            chain.append(current)
            if current not in parents:
                resolved[current] = (str(output[current]["project"]), True)
                break
            current = parents[current]
        for member in reversed(chain):
            if member in resolved:
                continue
            project, valid = resolved[parents[member]]
            own = str(output[member]["project"])
            resolved[member] = (project if valid and project != "unknown" else own, valid)
    for index, row in enumerate(output):
        row["project"] = resolved[index][0]
    return output


def _collection_project_identity(identity: dict[str, dict[str, str]],
                                 changed: list[tuple[SessionUsage, object]]) -> dict[str, dict[str, str]]:
    """Freshly parsed rollout projects are known cwd; old cached strings are not."""
    result = {thread: dict(entry) for thread, entry in identity.items()}
    for usage, _ in changed:
        if usage.thread_id and "project" not in result.get(usage.thread_id, {}):
            result.setdefault(usage.thread_id, {}).update(
                project=usage.project, _project_origin="cwd" if usage.project != "unknown" else "unassigned")
    return result


def _observed_datetime(value: object) -> datetime | None:
    try:
        observed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return observed.replace(tzinfo=UTC) if observed.tzinfo is None else observed.astimezone(UTC)
    except ValueError:
        return None


def _custom_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        observed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return observed.astimezone(UTC) if observed.tzinfo is not None else None


def _bucket_count(start: datetime, end: datetime, interval_minutes: int) -> int:
    seconds = interval_minutes * 60
    first = int(start.timestamp()) // seconds
    last = int(end.timestamp()) // seconds
    return last - first + 1


def _series_bucket(value: datetime, width: timedelta, rolling_start: datetime | None) -> datetime:
    if rolling_start is not None:
        # Rolling buckets include their closing instant, including the newest observation.
        index = (value - rolling_start - timedelta.resolution) // width
        return rolling_start + width * index
    seconds = int(width.total_seconds())
    return datetime.fromtimestamp(int(value.timestamp()) // seconds * seconds, UTC)


def _series_bucket_label(bucket: datetime, bucket_minutes: int) -> str:
    return bucket.date().isoformat() if bucket_minutes >= 1440 else bucket.strftime("%Y-%m-%dT%H:%M:00Z")


def _point_cost(point, profile: PricingProfile) -> float | None:
    model = str(point["model"])
    written = int(point["cache_write_tokens"])
    hourly = 0
    if profile.provenance == "anthropic-standard":
        hourly = point.get("cache_write_1h")
        if hourly is None and written:
            return None
    cost = estimate_cost(model, input_tokens=int(point["input_tokens"]),
                         cached_input_tokens=int(point["cached_input_tokens"]),
                         cache_write_tokens=written, output_tokens=int(point["output_tokens"]),
                         profile=profile)
    if cost is not None and hourly:
        rate = profile.rates[model]
        cost += hourly * (2 * rate.input - rate.cache_write) / 1_000_000
    return cost


class UsageService:
    def __init__(self, store: UsageStore, source_root: Path,
                 pricing_profiles: PricingProfileStore | None = None, *, strict_discovery: bool = False) -> None:
        self.store, self.source_root = store, source_root
        self._strict_discovery = strict_discovery
        self.pricing_profiles = pricing_profiles or PricingProfileStore(
            store.database.with_name(f"{store.database.stem}.pricing-profile.json"))
        # Covers profile mutations, source scans/commits, and snapshot re-pricing.
        self._mutation_lock = threading.RLock()
        self._condition = threading.Condition()
        self._refreshing = False
        self._refresh_mode: str | None = None
        self._refresh_generation = 0
        self._full_refresh_pending = False
        self._compatibility: dict[str, object] = {"status": "unchecked"}

    def _metadata_index(self) -> dict[str, dict[str, str]]:
        """Read optional local metadata indexes, never prompt-bearing records."""
        codex_home = Path(os.getenv("CODEX_HOME", str(Path.home() / ".codex")))
        configured = os.getenv("CODEX_METADATA_DB")
        candidates = [Path(configured)] if configured else []
        try:
            uses_codex_sessions = self.source_root.resolve() == (codex_home / "sessions").resolve()
        except OSError:
            uses_codex_sessions = False
        if not configured and uses_codex_sessions:
            candidates.append(codex_home / "state_5.sqlite")
        candidates.extend((self.source_root.parent / "metadata.json",
                           self.source_root.parent / "metadata" / "threads.json"))
        project_assignments: dict[str, str] = {}
        if uses_codex_sessions:
            try:
                global_state_path = codex_home / ".codex-global-state.json"
                if global_state_path.is_file() and not global_state_path.is_symlink() and global_state_path.stat().st_size <= 16 * 1024 * 1024:
                    global_state = json.loads(global_state_path.read_text(encoding="utf-8"))
                    assignments = global_state.get("thread-project-assignments", {}) if isinstance(global_state, dict) else {}
                    projects_state = global_state.get("local-projects", {}) if isinstance(global_state, dict) else {}
                    if isinstance(assignments, dict) and isinstance(projects_state, dict):
                        for identifier, assignment in assignments.items():
                            if not isinstance(identifier, str) or not isinstance(assignment, dict):
                                continue
                            project_id = assignment.get("projectId")
                            project_record = projects_state.get(project_id) if isinstance(project_id, str) else None
                            project_name = _safe_project(project_record.get("name")) if isinstance(project_record, dict) else None
                            if project_name is not None:
                                project_assignments[identifier] = project_name
            except (OSError, UnicodeError, ValueError, TypeError):
                pass
        for path in candidates:
            if path.suffix in {".sqlite", ".sqlite3", ".db"}:
                try:
                    uri = f"file:{path.resolve()}?mode=ro"
                    with sqlite3.connect(uri, uri=True, timeout=0.2) as conn:
                        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                        if "threads" not in tables: continue
                        projects = {str(row[0]): str(row[1]) for row in conn.execute("SELECT id,name FROM projects") } if "projects" in tables else {}
                        result = {key: {"project": value, "_project_origin": "explicit"}
                                  for key, value in project_assignments.items()}
                        for row in conn.execute("SELECT id,name,project_id,cwd FROM threads"):
                            identifier, name, project_id, cwd = row
                            if not isinstance(identifier, str): continue
                            item = {}
                            if (safe_title := _safe_title(name)) is not None: item["title"] = safe_title
                            project = (project_assignments.get(identifier)
                                       or _safe_project(projects.get(str(project_id)))
                                       or _safe_project(cwd))
                            if project is not None: item["project"] = project
                            item["_project_origin"] = ("explicit" if project_assignments.get(identifier)
                                or _safe_project(projects.get(str(project_id))) else "cwd" if project else "unassigned")
                            if item: result[identifier] = item
                        return result
                except (OSError, sqlite3.Error):
                    continue
        for path in candidates:
            if path.suffix in {".sqlite", ".sqlite3", ".db"}: continue
            try:
                document = json.loads(path.read_text(encoding="utf-8"))
                entries = document.get("threads", document) if isinstance(document, dict) else document
                if not isinstance(entries, (dict, list)):
                    continue
                result: dict[str, dict[str, str]] = {
                    key: {"project": value, "_project_origin": "explicit"}
                    for key, value in project_assignments.items()}
                values = entries.items() if isinstance(entries, dict) else ((entry.get("thread_id") or entry.get("id"), entry) for entry in entries if isinstance(entry, dict))
                for identifier, entry in values:
                    if not isinstance(identifier, str) or not isinstance(entry, dict):
                        continue
                    item: dict[str, str] = {}
                    title = entry.get("name")
                    if (safe_title := _safe_title(title)) is not None: item["title"] = safe_title
                    explicit = project_assignments.get(identifier) or _safe_project(entry.get("project"))
                    project = explicit or _safe_project(entry.get("cwd") or entry.get("rollout_cwd"))
                    if project is not None: item["project"] = project
                    item["_project_origin"] = "explicit" if explicit else "cwd" if project else "unassigned"
                    if item: result[identifier] = item
                return result
            except (OSError, UnicodeError, ValueError, TypeError):
                continue
        return {key: {"project": value, "_project_origin": "explicit"}
                for key, value in project_assignments.items()}

    def active_pricing_profile(self) -> PricingProfile:
        with self._mutation_lock:
            return self.pricing_profiles.active

    def compatibility_check(self) -> dict[str, object]:
        inventory = safe_schema_inventory(self.source_root)
        known = int(inventory.get("known_envelope_count", 0))
        unknown = int(inventory.get("unknown_envelope_count", 0))
        unknown_shapes = inventory.get("unknown_shapes", {})
        safe_reason_counts = (dict(unknown_shapes) if isinstance(unknown_shapes, dict) else {})
        status = "unsupported" if unknown and not known else "review_needed" if unknown else "supported"
        impact = ("unsupported" if status == "unsupported" else "possible_token_loss"
                  if any(reason in TOKEN_LOSS_POSSIBLE_SHAPES for reason in safe_reason_counts)
                  else "none_confirmed")
        self._compatibility = {
            "status": status,
            "known_envelope_count": known,
            "unknown_envelope_count": unknown,
            "scanned_files": int(inventory.get("scanned_files", 0)),
            "last_scan_at": inventory.get("last_scan_at"),
            "coverage": float(inventory.get("coverage", 0)),
            "unknown_reasons": safe_reason_counts,
            "affected_files": int(inventory.get("unknown_affected_file_count", 0)),
            "impact": impact,
        }
        return self._compatibility

    @property
    def pricing_profile(self) -> PricingProfile:
        return self.active_pricing_profile()

    def refresh(self, *, mode: str = "full", scheduled: bool = False) -> dict[str, object]:
        if mode not in {"full", "active"}:
            raise ValueError("invalid refresh mode")
        with self._condition:
            required_full_generation: int | None = None
            coalesced = False
            if self._refreshing:
                if mode == "full" and self._refresh_mode == "active":
                    # Reserve one strong refresh after the active pass completes.
                    # Other full callers will coalesce with that reserved pass.
                    self._full_refresh_pending = True
                    required_full_generation = self._refresh_generation + 1
                else:
                    coalesced = True
                self._condition.wait_for(lambda: not self._refreshing)
            if required_full_generation is not None and self._refresh_generation >= required_full_generation:
                with self._mutation_lock:
                    prior = self.store.latest_snapshot()
                    if prior is not None:
                        return self.store.public_snapshot(prior)
            elif coalesced:
                with self._mutation_lock:
                    prior = self.store.latest_snapshot()
                    if prior is not None:
                        return self.store.public_snapshot(prior)
            if mode == "active" and self._full_refresh_pending:
                # Do not start a new weaker pass in the interval before a
                # waiting full caller can claim its reserved refresh.
                self._condition.wait_for(
                    lambda: not self._refreshing and not self._full_refresh_pending)
                with self._mutation_lock:
                    prior = self.store.latest_snapshot()
                    if prior is not None:
                        return self.store.public_snapshot(prior)
            if mode == "full":
                self._full_refresh_pending = False
            self._refreshing = True
            self._refresh_mode = mode
            self._refresh_generation += 1
        try:
            with self._mutation_lock:
                profile = self.pricing_profiles.active
                if mode == "active":
                    return self._refresh_active(profile)
                if scheduled:
                    return self._refresh_full(profile, scheduled=True)
                return self._refresh_full(profile)
        finally:
            with self._condition:
                self._refreshing = False
                self._refresh_mode = None
                self._condition.notify_all()

    def _refresh_full(self, profile: PricingProfile, *, scheduled: bool = False) -> dict[str, object]:
        changed: list[tuple[SessionUsage, object]] = []
        health_changed: list[tuple[HealthSource, object, str]] = []
        collection_reasons: set[str] = set()
        active: set[str] = set()
        metadata_index = self._metadata_index()
        discover = checked_session_files if self._strict_discovery else iter_session_files
        try:
            for path in discover(self.source_root):
                try:
                    key = source_key(path, source_root=self.source_root)
                    if key is None:
                        collection_reasons.add("source_read_failure")
                        continue
                    active.add(key)
                    stat = path.stat()
                except OSError:
                    collection_reasons.add("source_read_failure")
                    continue
                if self.store.source_is_current(key, stat):
                    continue
                parse_options = {"include_empty": True} if getattr(self.store, "retention_hours", None) == 72 else {}
                usage, health = session_and_health_from_jsonl(path, source_root=self.source_root, **parse_options)
                if usage is None and health is None:
                    collection_reasons.add("source_read_failure")
                if health is not None:
                    if not health.thread_id:
                        collection_reasons.add("canonical_owner_unknown")
                    health_changed.append((health, stat, str(path.resolve())))
                if usage is not None:
                    if not usage.thread_id:
                        collection_reasons.add("canonical_owner_unknown")
                    metadata = metadata_index.get(usage.thread_id or "", {})
                    usage = replace(usage, title=metadata.get("title", usage.title), project=metadata.get("project", usage.project))
                    changed.append((usage, stat))
        except OSError:
            # An interrupted discovery cannot safely reconcile the files that
            # were not yet enumerated. Keep the prior snapshot/database intact.
            raise
        metadata_fingerprint = None
        if scheduled and getattr(self.store, "retention_hours", None) is None:
            metadata_fingerprint = sha256(json.dumps(
                metadata_index, sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest()
        return self.store.commit_refresh(
            changed, active,
            lambda conn, rows: self._build_from_rows(
                conn, rows, profile, _collection_project_identity(metadata_index, changed)),
            profile.profile_version,
            health_changed=health_changed,
            collection_reasons=collection_reasons,
            scheduled=scheduled,
            metadata_fingerprint=metadata_fingerprint,
        )

    def _refresh_active(self, profile: PricingProfile) -> dict[str, object]:
        """Refresh only a small, revalidated subset of already-known sources."""
        changed: list[tuple[SessionUsage, object]] = []
        health_changed: list[tuple[HealthSource, object, str]] = []
        collection_reasons: set[str] = set()
        metadata_index: dict[str, dict[str, str]] | None = None
        for expected_key, stored_path in self.store.recent_source_paths(limit=MAX_ACTIVE_SOURCE_CANDIDATES):
            path = Path(stored_path)
            try:
                key = source_key(path, source_root=self.source_root)
                if key != expected_key:
                    collection_reasons.add("source_read_failure")
                    continue
                stat = path.stat(follow_symlinks=False)
                if not stat_module.S_ISREG(stat.st_mode) or self.store.source_is_current(key, stat):
                    continue
            except OSError:
                collection_reasons.add("source_read_failure")
                continue
            parse_options = {"include_empty": True} if getattr(self.store, "retention_hours", None) == 72 else {}
            usage, health = session_and_health_from_jsonl(path, source_root=self.source_root, **parse_options)
            if usage is None and health is None:
                collection_reasons.add("source_read_failure")
            if health is not None:
                if not health.thread_id:
                    collection_reasons.add("canonical_owner_unknown")
                health_changed.append((health, stat, str(path.resolve())))
            if usage is not None:
                if not usage.thread_id:
                    collection_reasons.add("canonical_owner_unknown")
                if metadata_index is None:
                    metadata_index = self._metadata_index()
                metadata = metadata_index.get(usage.thread_id or "", {})
                usage = replace(usage, title=metadata.get("title", usage.title), project=metadata.get("project", usage.project))
                changed.append((usage, stat))
        if changed or health_changed or collection_reasons or getattr(self.store, "retention_hours", None) == 72:
            return self.store.commit_active_refresh(
                changed,
                lambda conn, rows: self._build_from_rows(
                    conn, rows, profile, _collection_project_identity(metadata_index or {}, changed)),
                profile.profile_version,
                health_changed=health_changed,
                collection_reasons=collection_reasons,
            )
        prior = self.store.latest_snapshot()
        if prior is not None:
            return self.store.public_snapshot(prior)
        # An initial active request has no prior immutable response to reuse.
        return self.store.rebuild_snapshot(
            lambda conn, rows: self._build_from_rows(conn, rows, profile),
            profile.profile_version,
        )

    def snapshot(self, **filters: Any) -> dict[str, object]:
        with self._mutation_lock:
            raw = self.store.latest_snapshot()
            if raw is not None:
                return self._filter(raw, self.pricing_profiles.active, **filters)
        # A concurrent first refresh may need this lock before it can publish.
        self.refresh()
        with self._mutation_lock:
            profile = self.pricing_profiles.active
            raw = self.store.latest_snapshot()
            assert raw is not None
            return self._filter(raw, profile, **filters)

    def activate_pricing_profile(self, payload: object, *, expected_digest: str | None = None) -> tuple[dict[str, object], PricingProfile]:
        with self._mutation_lock:
            from .pricing import PricingProfileConflict, profile_digest
            if expected_digest is not None and expected_digest != profile_digest(self.pricing_profiles.active):
                raise PricingProfileConflict("active pricing changed; prepare the update again")
            checkpoint = self.pricing_profiles.checkpoint()
            try:
                profile = self.pricing_profiles.activate(payload)
                snapshot = self.store.rebuild_snapshot(
                    lambda conn, rows: self._build_from_rows(conn, rows, profile),
                    profile.profile_version,
                )
            except Exception:
                self.pricing_profiles.restore(checkpoint)
                raise
            return snapshot, profile

    def reset_pricing_profile(self) -> tuple[dict[str, object], PricingProfile]:
        with self._mutation_lock:
            checkpoint = self.pricing_profiles.checkpoint()
            try:
                profile = self.pricing_profiles.reset()
                snapshot = self.store.rebuild_snapshot(
                    lambda conn, rows: self._build_from_rows(conn, rows, profile),
                    profile.profile_version,
                )
            except Exception:
                self.pricing_profiles.restore(checkpoint)
                raise
            return snapshot, profile

    def _build_from_rows(self, conn: Any, rows: list[dict[str, object]],
                         profile: PricingProfile, identity: dict[str, dict[str, str]] | None = None,
                         *, partition_attribution: bool = False
                         ) -> tuple[dict[str, object], list[dict[str, object]]]:
        timeline = self.store.timeline_from(conn, rows)
        if partition_attribution:
            partitions = {str(row["id"]): (row["model"], row["reasoning"]) for row in rows}
            for point in timeline:
                point["model"], point["reasoning"] = partitions[str(point["id"])]
        items = [conversation(row, profile=profile) for row in rows]
        if identity is not None:
            items = _resolve_project_metadata(items, identity)
        for item in items:
            priced = item["estimated_cost"] is not None
            item["priced_tokens"] = int(item["total_tokens"]) if priced else 0
            item["pricing_coverage"] = 1.0 if priced else 0.0
            item["cost_partial"] = False
        health_sources, parent_by_child, owner_complete, population_complete, population_reasons, collected_at_by_thread = self.store.health_snapshot_data(conn)
        sources_by_thread: dict[str, list[HealthSource]] = defaultdict(list)
        for source in health_sources:
            if source.thread_id:
                sources_by_thread[source.thread_id].append(source)
        own_health = {
            thread_id: summarize_health(
                sources, thread_id,
                declared_source_set_complete=population_complete and owner_complete.get(thread_id, False),
                collection_reasons=population_reasons if not population_complete else (),
                collected_at=collected_at_by_thread.get(thread_id),
            )
            for thread_id, sources in sources_by_thread.items()
        }
        health_usage_calls = {
            thread_id: {"events": events, "identity_reasons": reasons}
            for thread_id, sources in sources_by_thread.items()
            for events, reasons in [usage_call_rollup(sources, thread_id)]
        }
        descendants_health = summarize_all_descendant_compactions(
            health_sources, parent_by_child, own_health,
            population_complete=population_complete,
        )
        for item in items:
            thread_id = item.get("thread_id")
            if not isinstance(thread_id, str) or not thread_id:
                continue
            health = own_health.get(thread_id) or summarize_health(
                [], thread_id, declared_source_set_complete=False,
                collection_reasons=population_reasons or ("health_source_missing",),
                collected_at=collected_at_by_thread.get(thread_id),
            )
            if item.get("agent_kind") == "primary":
                health["descendants_compaction"] = descendants_health.get(thread_id, {
                    "count": None, "known_count": 0, "latest_at": None,
                    "coverage": "partial", "reasons": ["descendant_coverage_incomplete"],
                })
            item["health"] = health
        if getattr(self.store, "retention_hours", None) == 72:
            current = datetime.now(UTC)
            visible = [point for point in timeline if (when := _observed_datetime(point["observed_at"])) is not None and when <= current]
            metadata = items
            items = self._scoped_conversations(items, visible, profile)
            attributed = self._scoped_conversations(metadata, visible, profile, split_attribution=True)
            payload = self._payload(items, visible, profile, attribution_items=attributed)
            # Keep normalized source metadata for future-dated events that may
            # become visible without another source-file change.
            payload["__conversation_metadata"] = metadata
        else:
            items = self._scoped_conversations(items, timeline, profile)
            attributed = self._scoped_conversations(items, timeline, profile, split_attribution=True)
            payload = self._payload(items, timeline, profile, attribution_items=attributed)
        payload["__health_usage_calls"] = health_usage_calls
        return payload, timeline

    @staticmethod
    def _pricing_coverage(total_tokens: int, priced_tokens: int) -> float:
        return priced_tokens / total_tokens if total_tokens else 1.0

    @staticmethod
    def _series(timeline: list[dict[str, object]], profile: PricingProfile, *,
                bucket_minutes: int = 1440, window_start: datetime | None = None,
                window_end: datetime | None = None, rolling_start: datetime | None = None) -> list[dict[str, object]]:
        buckets: dict[str, list[float]] = defaultdict(lambda: [0, 0.0, 0])
        width = timedelta(minutes=bucket_minutes)

        if window_start is not None and window_end is not None:
            cursor = rolling_start if rolling_start is not None else _series_bucket(window_start, width, None)
            end = _series_bucket(window_end, width, rolling_start)
            while cursor <= end:
                buckets[_series_bucket_label(cursor, bucket_minutes)]
                cursor += width
        for point in timeline:
            observed = _observed_datetime(point["observed_at"])
            if observed is None:
                continue
            bucket = _series_bucket_label(_series_bucket(observed, width, rolling_start), bucket_minutes)
            input_tokens, output_tokens = int(point["input_tokens"]), int(point["output_tokens"])
            buckets[bucket][0] += input_tokens + output_tokens
            cost = _point_cost(point, profile)
            buckets[bucket][1] += float(cost or 0)
            if cost is not None:
                buckets[bucket][2] += input_tokens + output_tokens
        return [{"bucket": date, "tokens": int(value[0]), "cost": round(value[1], 8),
                 "priced_tokens": int(value[2]),
                 "pricing_coverage": UsageService._pricing_coverage(int(value[0]), int(value[2])),
                 "cost_partial": 0 < value[2] < value[0]}
                for date, value in sorted(buckets.items())]

    @staticmethod
    def _series_group_label(item: dict[str, object], key: str) -> str:
        if key == "model_reasoning":
            return f"{item['model']} · {item['reasoning']}"
        return str(item[key])

    @classmethod
    def _series_groups(cls, timeline: list[dict[str, object]], items: list[dict[str, object]],
                       profile: PricingProfile, *, dimensions: tuple[str, ...], metric: str,
                       bucket_minutes: int,
                       bucket_names: list[str], rolling_start: datetime | None = None) -> dict[str, list[dict[str, object]]]:
        """Rank the requested dimensions using the same bucket, token and cost calculations."""
        items_by_id = {str(item["id"]): item for item in items}
        groups: dict[str, dict[str, tuple[list[float], dict[str, list[float]]]]] = {
            key: {} for key in dimensions
        }
        width = timedelta(minutes=bucket_minutes)
        bucket_labels: dict[datetime, str] = {}
        for point in timeline:
            item = items_by_id.get(str(point["id"]))
            observed = _observed_datetime(point["observed_at"])
            if item is None or observed is None:
                continue
            attribution = {"project": item["project"], "model": point["model"],
                           "reasoning": point.get("reasoning", item["reasoning"])}
            bucket = _series_bucket(observed, width, rolling_start)
            bucket_name = bucket_labels.get(bucket)
            if bucket_name is None:
                bucket_name = _series_bucket_label(bucket, bucket_minutes)
                bucket_labels[bucket] = bucket_name
            input_tokens, output_tokens = int(point["input_tokens"]), int(point["output_tokens"])
            tokens = input_tokens + output_tokens
            cost = _point_cost(point, profile)
            priced_tokens = tokens if cost is not None else 0
            amount = float(cost or 0)
            for dimension in dimensions:
                label = cls._series_group_label(attribution, dimension)
                totals, values_by_bucket = groups[dimension].setdefault(label, ([0, 0.0, 0], {}))
                values = values_by_bucket.setdefault(bucket_name, [0, 0.0, 0])
                for counts in (totals, values):
                    counts[0] += tokens
                    counts[1] += amount
                    counts[2] += priced_tokens

        def summary(values: list[float] | tuple[int, float, int]) -> dict[str, object]:
            tokens, cost, priced_tokens = values
            return {"tokens": int(tokens), "cost": round(cost, 8), "priced_tokens": int(priced_tokens),
                    "pricing_coverage": cls._pricing_coverage(int(tokens), int(priced_tokens)),
                    "cost_partial": 0 < priced_tokens < tokens}

        output: dict[str, list[dict[str, object]]] = {}
        for dimension, by_label in groups.items():
            ranked = sorted(by_label, key=lambda label: (
                -float(by_label[label][0][0] if metric == "tokens" else round(by_label[label][0][1], 8)), label))
            output[dimension] = [
                {"key": label, "label": label, **summary(by_label[label][0]),
                 "points": [{"bucket": bucket, **summary(by_label[label][1].get(bucket, (0, 0.0, 0)))}
                            for bucket in bucket_names]}
                for label in ranked[:10]
            ]
        return output

    @staticmethod
    def _breakdown(items: list[dict[str, object]], key: str) -> list[dict[str, object]]:
        groups: dict[str, list[float]] = defaultdict(lambda: [0, 0.0, 0])
        for item in items:
            group = (f"{item['model']} · {item['reasoning']}" if key == "model_reasoning" else str(item[key]))
            groups[group][0] += int(item["total_tokens"])
            groups[group][1] += float(item["estimated_cost"] or 0)
            groups[group][2] += int(item["priced_tokens"])
        return [{"key": name, "label": name, "tokens": int(value[0]), "cost": round(value[1], 8),
                 "priced_tokens": int(value[2]),
                 "pricing_coverage": UsageService._pricing_coverage(int(value[0]), int(value[2])),
                 "cost_partial": 0 < value[2] < value[0]}
                for name, value in sorted(groups.items())]

    @staticmethod
    def _pricing_findings(items: list[dict[str, object]], priced_coverage: float) -> list[str]:
        unpriced_models = sorted({str(item["model"]) for item in items if item["estimated_cost"] is None})
        return [] if not unpriced_models else [f"Priced coverage is {round(priced_coverage * 100)}%; unpriced models: {', '.join(unpriced_models)}."]

    def _payload(self, items: list[dict[str, object]], timeline: list[dict[str, object]],
                 profile: PricingProfile, *, attribution_items: list[dict[str, object]] | None = None) -> dict[str, object]:
        attributed = items if attribution_items is None else attribution_items
        total = sum(int(item["total_tokens"]) for item in items)
        today = datetime.now(UTC).date().isoformat()
        priced_tokens = sum(int(item["priced_tokens"]) for item in items)
        unpriced_models = sorted({str(item["model"]) for item in attributed
                                  if item["estimated_cost"] is None})
        inputs, cached = sum(int(item["input_tokens"]) for item in items), sum(int(item["cached_input_tokens"]) for item in items)
        coverage = self._pricing_coverage(total, priced_tokens)
        return {"source_status": "supported", "currency": profile.currency, "pricing": profile.api_view(),
                "compatibility": self._compatibility,
                "priced_coverage": coverage, "series": self._series(timeline, profile),
                "cost_partial": 0 < priced_tokens < total,
                "unpriced_models": unpriced_models,
                "series_interval_minutes": 1440,
                "breakdown": self._breakdown(attributed, "model"),
                "stats": {"sessions": len(items), "total_tokens": total,
                          "today_tokens": sum(int(point["input_tokens"]) + int(point["output_tokens"]) for point in timeline if str(point["observed_at"]).startswith(today)),
                          "estimated_cost": round(sum(float(item["estimated_cost"] or 0) for item in items), 8),
                          "priced_tokens": priced_tokens, "pricing_coverage": coverage,
                          "cost_partial": 0 < priced_tokens < total,
                          "cache_hit_rate": cached / inputs if inputs else None,
                          "incomplete_sessions": sum(item["quality"] == "partial" for item in items)},
                "filter_options": {"projects": sorted({str(item["project"]) for item in items}),
                                   "models": sorted({str(item["model"]) for item in attributed}),
                                   "reasoning": sorted({str(item["reasoning"]) for item in attributed})},
                "conversations": items, "total_conversations": len(items),
                "findings": self._pricing_findings(attributed, coverage)}

    @staticmethod
    def _observed_hook_view(result: dict[str, Any], items: list[dict[str, object]]) -> None:
        result["usage_source"] = "codex-hook"
        legacy_snapshot = bool(items) and not any(str(item["id"]).count(":") == 2 for item in items)
        effort_matched = any(item["reasoning"] != "unknown" for item in items)
        result["source_coverage"] = {
            "population": "unknown", "project": "directory_basename",
            "reasoning": "turn_metadata" if effort_matched else "unavailable",
            "conversations": "unavailable" if legacy_snapshot else "observed",
        }
        result["stats"]["sessions"] = len({str(item["id"]).partition(":")[0] for item in items})
        result["findings"].append(
            "Saved Codex Hook data needs a refresh to show usage by thread." if legacy_snapshot else
            "Codex Hook shows captured usage by thread. Titles may come from the local Codex name index. "
            "Effort uses matched turn metadata when available. Parent relationships are unavailable."
        )

    @staticmethod
    def _hook_turn_telemetry(observations: dict, timeline: list[dict[str, object]]) -> dict[str, dict[str, object]]:
        if not observations:
            return {}
        threads: dict[str, dict[int, tuple[set[bool], set[str]]]] = defaultdict(dict)
        seen_points = set()
        for point in timeline:
            identifier, when = str(point["id"]), str(point["observed_at"])
            evidence = observations.get(identifier, {}).get(when)
            if not evidence or (identifier, when) in seen_points:
                continue
            seen_points.add((identifier, when))
            thread = identifier.split(":")[1]
            for turn, interruption, speed in evidence:
                statuses, speeds = threads[thread].setdefault(turn, (set(), set()))
                statuses.update(interruption)
                speeds.update(speed)
        result = {}
        for thread, turns in threads.items():
            summary: dict[str, object] = {}
            known = [status for status, _ in turns.values() if len(status) == 1]
            if known:
                summary["interrupted_turns"] = sum(True in status for status in known)
                summary["turns_with_status"] = len(known)
            speed_counts: dict[str, int] = defaultdict(int)
            for _, speeds in turns.values():
                if len(speeds) == 1:
                    speed_counts[next(iter(speeds))] += 1
            if speed_counts:
                summary["turns_by_speed"] = dict(speed_counts)
            if summary:
                result[thread] = summary
        return result

    @staticmethod
    def _hook_conversations(items: list[dict[str, object]],
                            telemetry: dict[str, dict[str, object]],
                            timeline: list[dict[str, object]],
                            parents: dict[str, str]) -> list[dict[str, object]]:
        observations_by_partition = Counter(str(point["id"]) for point in timeline)
        threads: dict[str, list[dict[str, object]]] = defaultdict(list)
        for item in items:
            parts = str(item["id"]).split(":")
            # Earlier snapshots have only session and partition hashes.
            if len(parts) == 3:
                threads[parts[1]].append(item)
        conversations = []
        for thread, partitions in threads.items():
            newest = max(partitions, key=lambda row: str(row["updated_at"]))
            title = newest.get("title")
            if not title or title == f"Session {str(newest['id'])[-12:]}":
                title = newest.get("agent_nickname") or f"Thread {thread[:12]}"
            counters = {field: sum(int(row[field]) for row in partitions) for field in TOKEN_FIELDS}
            total = counters["input_tokens"] + counters["output_tokens"]
            priced = sum(int(row["priced_tokens"]) for row in partitions)
            costs = [float(row["estimated_cost"]) for row in partitions if row["estimated_cost"] is not None]
            models = {row["model"] for row in partitions}
            projects = {row["project"] for row in partitions}
            known_efforts = {row["reasoning"] for row in partitions if row["reasoning"] != "unknown"}
            known = sum(observations_by_partition[str(row["id"])] for row in partitions
                        if row["reasoning"] != "unknown")
            observed = sum(observations_by_partition[str(row["id"])] for row in partitions)
            row = {
                **newest, **counters, "id": f"hook:{thread}", "thread_id": None,
                "title": title,
                "model": newest["model"] if len(models) == 1 else "Multiple models",
                "project": newest["project"] if len(projects) == 1 else "Multiple projects",
                "reasoning": next(iter(known_efforts)) if len(known_efforts) == 1 else (
                    "mixed" if known_efforts else "unknown"
                ),
                "hook_effort_coverage": {"known_count": known, "observed_count": observed},
                "total_tokens": total, "priced_tokens": priced,
                "estimated_cost": round(sum(costs), 8) if costs else None,
                "pricing_coverage": UsageService._pricing_coverage(total, priced),
                "cost_partial": 0 < priced < total,
                "quality": "partial" if any(partition["quality"] == "partial" for partition in partitions) else "complete",
            }
            if (parent := parents.get(thread)) is not None:
                row.update(agent_kind="subagent", parent_thread_id=f"hook:{parent}")
            elif row.get("agent_nickname"):
                row["agent_kind"] = "subagent"
            if thread in telemetry:
                row["hook_turn_telemetry"] = telemetry[thread]
            conversations.append(row)
        return conversations

    @staticmethod
    def _scoped_conversations(metadata: list[dict[str, object]], timeline: list[dict[str, object]],
                              profile: PricingProfile, *, split_attribution: bool = False) -> list[dict[str, object]]:
        normalized_metadata = []
        for item in metadata:
            reasons = item.get("quality_reasons")
            reasons = ([reason for reason in reasons if isinstance(reason, str) and reason in QUALITY_REASONS]
                       if isinstance(reasons, list) else [])
            if not reasons and item.get("quality") == "partial":
                reasons = ["legacy_partial"]
            normalized_metadata.append({**item, "quality_reasons": reasons})
        by_id = {str(item["id"]): item for item in normalized_metadata}
        totals: dict[tuple[str, ...], dict[str, Any]] = {}
        for point in timeline:
            identifier = str(point["id"]); source = by_id.get(identifier)
            if source is None:
                continue
            model, effort = str(point["model"]), str(point.get("reasoning", source["reasoning"]))
            key = (identifier, model, effort) if split_attribution else (identifier,)
            target = totals.get(key)
            if target is None:
                target = totals[key] = {
                    **source, **dict.fromkeys(TOKEN_FIELDS, 0), "updated_at": "",
                    "estimated_cost": 0.0, "priced_tokens": 0, "_models": set(), "_efforts": set(),
                }
            target["_models"].add(model)
            target["_efforts"].add(effort)
            for field in TOKEN_FIELDS:
                target[field] = int(target[field]) + int(point[field])
            cost = _point_cost(point, profile)
            if cost is not None:
                target["estimated_cost"] = float(target["estimated_cost"]) + cost
                target["priced_tokens"] = int(target["priced_tokens"]) + int(point["input_tokens"]) + int(point["output_tokens"])
            target["updated_at"] = max(str(target["updated_at"]), str(point["observed_at"]))
        output: list[dict[str, object]] = []
        for item in totals.values():
            models = item.pop("_models")
            efforts = item.pop("_efforts")
            if not split_attribution and len(efforts) > 1:
                efforts.discard("unknown")
            item["model"] = next(iter(models)) if len(models) == 1 else "Multiple models"
            item["reasoning"] = next(iter(efforts)) if len(efforts) == 1 else "mixed"
            input_tokens, cached, written, output_tokens = (int(item[field]) for field in ("input_tokens", "cached_input_tokens", "cache_write_tokens", "output_tokens"))
            item["total_tokens"] = input_tokens + output_tokens
            item["estimated_cost"] = (round(float(item["estimated_cost"]), 8)
                                      if int(item["priced_tokens"]) else None)
            item["pricing_coverage"] = UsageService._pricing_coverage(int(item["total_tokens"]), int(item["priced_tokens"]))
            item["cost_partial"] = 0 < int(item["priced_tokens"]) < int(item["total_tokens"])
            output.append(item)
        return output

    @staticmethod
    def _conversation_groups(items: list[dict[str, object]], *, hook: bool = False) -> list[list[dict[str, object]]]:
        """Keep a primary thread with all reachable filtered subagent descendants.

        Hook groups use opaque row IDs and can start at a visible subagent whose
        parent is outside the selected scope. The Session logs view starts at
        primary threads. Cyclic ancestry stays ungrouped.
        """
        identity = "id" if hook else "thread_id"
        visible_ids = {item[identity] for item in items} if hook else set()
        children: dict[str, list[dict[str, object]]] = defaultdict(list)
        for item in items:
            parent_thread_id = item.get("parent_thread_id")
            if item.get("agent_kind") == "subagent" and isinstance(parent_thread_id, str):
                children[parent_thread_id].append(item)

        groups: list[list[dict[str, object]]] = []
        attached_ids: set[str] = set()

        def descendants(parent_thread_id: str, ancestors: set[str]) -> list[dict[str, object]]:
            output: list[dict[str, object]] = []
            for child in sorted(children.get(parent_thread_id, []), key=lambda item: str(item["id"])):
                child_id = str(child["id"])
                child_thread_id = child.get(identity)
                if child_id in attached_ids or (isinstance(child_thread_id, str) and child_thread_id in ancestors):
                    continue
                attached_ids.add(child_id)
                output.append(child)
                if isinstance(child_thread_id, str) and (not hook or len(ancestors) < 32):
                    output.extend(descendants(child_thread_id, ancestors | {child_thread_id}))
            return output

        for item in items:
            if item.get("agent_kind") != "primary" and (not hook or item.get("parent_thread_id") in visible_ids):
                continue
            thread_id = item.get(identity)
            descendants_for_root = descendants(thread_id, {thread_id}) if isinstance(thread_id, str) else []
            groups.append([item, *descendants_for_root])
            attached_ids.add(str(item["id"]))
        for item in items:
            if item.get("agent_kind") == "subagent" and str(item["id"]) not in attached_ids:
                groups.append([item])
        return groups

    @staticmethod
    def _display_group(root: dict[str, object], group: list[dict[str, object]], *, hook: bool) -> list[dict[str, object]]:
        root_id = root["id" if hook else "thread_id"]
        return [root, *[{**child, "group_root_thread_id": root_id} for child in group[1:]]]

    @staticmethod
    def _group_root(group: list[dict[str, object]]) -> dict[str, object]:
        """Return a display-only inclusive parent aggregate for a multi-row group."""
        parent = group[0]
        if len(group) == 1:
            return parent
        result = {
            **parent,
            "own_total_tokens": int(parent["total_tokens"]),
            "own_estimated_cost": parent["estimated_cost"],
            "own_priced_tokens": int(parent["priced_tokens"]),
            "own_pricing_coverage": parent["pricing_coverage"],
            "own_cost_partial": parent["cost_partial"],
            "group_child_count": len(group) - 1,
            "group_aggregate": True,
            # Diagnostic provenance remains attached only to the parent record.
            "group_quality_diagnostics_scope": "parent_only",
        }
        for field in TOKEN_FIELDS:
            result[field] = sum(int(item[field]) for item in group)
        result["total_tokens"] = int(result["input_tokens"]) + int(result["output_tokens"])
        result["updated_at"] = max(str(item["updated_at"]) for item in group)
        result["priced_tokens"] = sum(int(item["priced_tokens"]) for item in group)
        result["pricing_coverage"] = UsageService._pricing_coverage(int(result["total_tokens"]), int(result["priced_tokens"]))
        result["cost_partial"] = 0 < int(result["priced_tokens"]) < int(result["total_tokens"])
        result["estimated_cost"] = (round(sum(float(item["estimated_cost"] or 0) for item in group), 8)
                                    if any(item["estimated_cost"] is not None for item in group) else None)
        reasons = sorted({reason for item in group for reason in item.get("quality_reasons", [])
                          if isinstance(reason, str) and reason in QUALITY_REASONS})
        result["quality"] = "partial" if any(item.get("quality") == "partial" for item in group) else "complete"
        result["quality_reasons"] = reasons
        return result

    def _filter(self, raw: dict[str, object], profile: PricingProfile, *,
                evaluation_time: datetime | None = None, **filters: Any) -> dict[str, object]:
        now = evaluation_time if evaluation_time is not None else datetime.now(UTC)
        observed_hook = raw.get("usage_source") == "codex-hook"
        if raw.get("retention_hours") == 72:
            from .recent import validate_range
            validate_range(filters.get("period", "3d"), filters.get("start"), filters.get("end"), now)
        metadata = list(raw.get("__conversation_metadata", raw["conversations"]))
        identity = self._metadata_index()
        metadata = _resolve_project_metadata(metadata, identity)
        all_metadata = metadata
        period = str(filters.get("period", "3d" if raw.get("retention_hours") == 72 else "90d")); window, bucket_minutes = PERIOD_WINDOWS.get(period, PERIOD_WINDOWS["90d"])
        custom_start, custom_end = filters.get("start"), filters.get("end")
        supplied_interval = filters.get("interval_minutes")
        rolling_start = None
        if custom_start or custom_end:
            start, end = _custom_datetime(custom_start), _custom_datetime(custom_end)
            if start is None or end is None or end <= start or end - start > timedelta(days=90) or start > now:
                raise ValueError("custom date range must be timezone-aware, ordered, and at most 90 days")
            if supplied_interval is None:
                requested_interval = next((value for value in NICE_CUSTOM_INTERVALS
                                           if _bucket_count(start, end, value) <= MAX_SERIES_BUCKETS), 0)
            else:
                requested_interval = int(supplied_interval)
            if requested_interval not in NICE_CUSTOM_INTERVALS or _bucket_count(start, end, requested_interval) > MAX_SERIES_BUCKETS:
                raise ValueError(f"custom aggregation must be at most {MAX_SERIES_BUCKETS} buckets")
            window, bucket_minutes = end - start, requested_interval
        elif period in {"30m", "1h"} or supplied_interval is not None:
            if supplied_interval is not None:
                bucket_minutes = int(supplied_interval)
                if bucket_minutes not in NICE_CUSTOM_INTERVALS or window > timedelta(minutes=bucket_minutes * MAX_SERIES_BUCKETS):
                    raise ValueError(f"aggregation must be at most {MAX_SERIES_BUCKETS} buckets")
            rolling_start = now - window
        selected_values = {}
        for name in ("project", "model", "reasoning"):
            values = filters.get(name, [])
            selected = ({values} if values else set()) if isinstance(values, str) else {str(value) for value in values}
            if selected:
                if name == "project" or observed_hook:
                    metadata = [item for item in metadata if item[name] in selected]
                else:
                    selected_values[name] = selected
        allowed_ids = {str(item["id"]) for item in metadata}
        all_timeline = raw.get("__timeline", [])
        legacy_attribution = not observed_hook and any("reasoning" not in point for point in all_timeline)
        if legacy_attribution:
            # Legacy saved timelines assigned the last model to every point.
            # An explicit refresh re-ingests those files with point attribution.
            all_timeline = [point if "reasoning" in point else
                            {**point, "model": "unknown", "reasoning": "unknown"} for point in all_timeline]
        timeline = [point for point in all_timeline if str(point["id"]) in allowed_ids
                    and all(point[name] in selected for name, selected in selected_values.items())]
        cutoff_time = (start if custom_start or custom_end else now - window)
        range_end = end if custom_start or custom_end else now
        timeline = [point for point in timeline
                    if (observed := _observed_datetime(point["observed_at"])) is not None
                    and cutoff_time <= observed <= range_end and observed != rolling_start]
        items = self._scoped_conversations(metadata, timeline, profile)
        health_usage_calls = raw.get("__health_usage_calls", {})
        for item in (() if observed_hook else items):
            thread_id = item.get("thread_id")
            health_data = health_usage_calls.get(thread_id, {}) if isinstance(health_usage_calls, dict) and isinstance(thread_id, str) else {}
            events = health_data.get("events", []) if isinstance(health_data, dict) else []
            identity_reasons = health_data.get("identity_reasons", []) if isinstance(health_data, dict) else []
            selected_events = [event for event in events if isinstance(event, dict)
                               and (observed := _observed_datetime(event.get("observed_at"))) is not None
                               and cutoff_time <= observed <= range_end]
            known_count = sum(int(event["response_count"]) for event in selected_events)
            input_sum = sum(int(event["input_tokens"]) for event in selected_events)
            health = item.get("health")
            recent = health.get("recent_calls", {}) if isinstance(health, dict) else {}
            coverage = recent.get("coverage", "unknown") if isinstance(recent, dict) else "unknown"
            reasons = set(identity_reasons if isinstance(identity_reasons, list) else [])
            if isinstance(recent, dict):
                reasons.update(reason for reason in recent.get("reasons", [])
                               if isinstance(reason, str))
            reasons = sorted(reasons)
            hard_conflicts = {"response_lineage_unknown", "response_identity_conflict",
                              "thread_ownership_mismatch", "canonical_owner_unknown"}
            rollup_present = isinstance(health_usage_calls, dict) and isinstance(thread_id, str) and thread_id in health_usage_calls
            if not rollup_present:
                reasons = sorted(set(reasons) | {"usage_population_unavailable"})
                observed_count: int | None = None
                average_input: float | None = None
                coverage = "unknown"
            elif hard_conflicts.intersection(reasons):
                observed_count: int | None = None
                average_input: float | None = None
                coverage = "unknown"
            elif known_count:
                observed_count = known_count
                average_input = input_sum / known_count
            elif coverage == "complete" and rollup_present:
                observed_count = 0
                average_input = None
            else:
                observed_count = None
                average_input = None
            item["usage_characteristics"] = {
                "scope": "owner_selected_period",
                "aggregate_scope": "inclusive_parent_and_subagents" if item.get("group_aggregate") else "conversation",
                "input_tokens": int(item["input_tokens"]),
                "output_tokens": int(item["output_tokens"]),
                "cached_input_tokens": int(item["cached_input_tokens"]),
                "cache_write_tokens": int(item["cache_write_tokens"]),
                "non_cached_input_tokens": max(0, int(item["input_tokens"]) - int(item["cached_input_tokens"])),
                "ordinary_input_tokens": max(0, int(item["input_tokens"]) - int(item["cached_input_tokens"]) - int(item["cache_write_tokens"])),
                "responses": {
                    "scope": "owner_selected_period",
                    "observed_count": observed_count,
                    "known_count": known_count,
                    "average_input_tokens": average_input,
                    "coverage": coverage if coverage in {"complete", "partial", "unknown"} else "unknown",
                    "reasons": reasons,
                    "model_reasoning_attribution": "unavailable",
                },
            }
        breakdown = filters.get("breakdown", "model"); breakdown = breakdown if breakdown in {"model", "model_reasoning", "project"} else "model"
        attributed = items if observed_hook else self._scoped_conversations(metadata, timeline, profile, split_attribution=True)
        result = self._payload(items, timeline, profile, attribution_items=attributed)
        result["series"] = self._series(timeline, profile, bucket_minutes=bucket_minutes,
                                         window_start=cutoff_time, window_end=range_end, rolling_start=rolling_start)
        result["series_interval_minutes"] = bucket_minutes
        series_breakdown = filters.get("series_breakdown", "total")
        series_breakdown = (series_breakdown if series_breakdown in {
            "total", "model", "model_reasoning", "project"
        } else "total")
        metric = filters.get("metric", "tokens")
        metric = metric if metric in {"tokens", "cost"} else "tokens"
        result["series_breakdown"] = series_breakdown
        include_series_variants = filters.get("include_series_variants", False)
        dimensions = SERIES_DIMENSIONS if include_series_variants else (
            () if series_breakdown == "total" else (series_breakdown,))
        series_variants = self._series_groups(
            timeline, items, profile, dimensions=dimensions, metric=metric,
            bucket_minutes=bucket_minutes, bucket_names=[str(point["bucket"]) for point in result["series"]],
            rolling_start=rolling_start,
        ) if dimensions else {}
        result["series_groups"] = series_variants.get(series_breakdown, [])
        if include_series_variants:
            result["series_variants"] = series_variants
        models = (sorted({str(point["model"]) for point in all_timeline}) if legacy_attribution
                  else list(raw["filter_options"]["models"]))
        result["filter_options"] = {
            "projects": sorted({str(item["project"]) for item in all_metadata}),
            "models": models,
            "model_last_used_at": self._model_last_used_at(models, all_timeline),
            "reasoning": (sorted({str(point["reasoning"]) for point in all_timeline}) if legacy_attribution
                          else list(raw["filter_options"]["reasoning"])),
        }
        if filters.get("include_breakdown_variants", False):
            variants = {dimension: self._breakdown(items if dimension == "project" else attributed, dimension)
                        for dimension in SERIES_DIMENSIONS}
            result["breakdown_variants"] = variants
            result["breakdown"] = variants[breakdown]
        else:
            result["breakdown"] = self._breakdown(items if breakdown == "project" else attributed, breakdown)
        result["snapshot_id"], result["generated_at"] = raw["snapshot_id"], raw["generated_at"]
        if raw.get("usage_source") == "claude-code":
            result["usage_source"] = "claude-code"
            result["claude_coverage"] = {
                "responses": len(timeline),
                "responses_with_reasoning": sum(bool(point.get("thinking_known")) for point in timeline),
            }
            result["claude_diagnostics"] = raw["claude_diagnostics"]
            result["claude_accounts"] = raw.get("claude_accounts")
            result["claude_rates"] = raw.get("claude_rates", [])
            if not result["stats"]["priced_tokens"]:
                result["stats"]["estimated_cost"] = None
        if observed_hook:
            self._observed_hook_view(result, items)
            result["compatibility"] = raw["compatibility"]
            telemetry = self._hook_turn_telemetry(raw.get("__hook_turn_telemetry", {}), timeline)
            items = self._hook_conversations(items, telemetry, timeline, raw.get("__hook_parent_threads", {}))
        else:
            result["saved_compatibility"] = raw.get("compatibility", {"status": "unchecked"})
            result["health_observations"] = health_observation_counts(items)
        groups = self._conversation_groups(items, hook=observed_hook)
        roots = [(self._group_root(group), group) for group in groups]
        sort = filters.get("sort", "total_tokens"); sort = sort if sort in SORT_COLUMNS else "total_tokens"
        valued = [item for item in roots if item[0][sort] is not None]
        missing = [item for item in roots if item[0][sort] is None]
        valued.sort(key=lambda item: item[0][sort], reverse=filters.get("direction", "desc") == "desc")
        ordered = valued + missing
        limit = filters.get("limit", "50")
        page_size = (len(ordered) or 1) if limit == "all" else {"25": 25, "50": 50, "100": 100}.get(limit, 50)
        page_count = max(1, (len(ordered) + page_size - 1) // page_size)
        page = max(1, min(filters.get("page", 1), page_count))
        first = (page - 1) * page_size
        selected = ordered[first:first + page_size]
        inclusive_parent_threads = {
            str(root.get("thread_id")) for root, group in selected
            if root.get("thread_id") and any(child.get("agent_kind") == "subagent" for child in group[1:])
        }
        displayed = [item for root, group in selected for item in self._display_group(root, group, hook=observed_hook)]
        for item in displayed:
            item.pop("__health_usage_calls", None)
            characteristics = item.get("usage_characteristics")
            if isinstance(characteristics, dict):
                characteristics["aggregate_scope"] = (
                    "inclusive_parent_and_subagents"
                    if item.get("group_aggregate") and str(item.get("thread_id")) in inclusive_parent_threads
                    else "conversation"
                )
                characteristics["input_tokens"] = int(item["input_tokens"])
                characteristics["output_tokens"] = int(item["output_tokens"])
                characteristics["cached_input_tokens"] = int(item["cached_input_tokens"])
                characteristics["cache_write_tokens"] = int(item["cache_write_tokens"])
                characteristics["non_cached_input_tokens"] = max(
                    0, int(item["input_tokens"]) - int(item["cached_input_tokens"])
                )
                characteristics["ordinary_input_tokens"] = max(
                    0, int(item["input_tokens"]) - int(item["cached_input_tokens"])
                    - int(item["cache_write_tokens"])
                )
        result["total_conversations"] = len(items)
        result["stats"]["incomplete_conversations"] = sum(item["quality"] == "partial" for item in items)
        result["total_groups"] = len(groups)
        result["conversation_page"] = page
        result["conversation_pages"] = page_count
        result["conversations"] = displayed
        return result

    @staticmethod
    def _model_last_used_at(models: list[object], timeline: list[dict[str, object]]) -> dict[str, str | None]:
        latest: dict[str, datetime | None] = {}
        for value in models:
            model = str(value or "").strip().lower()
            if model:
                latest[model] = None
        for point in timeline:
            model = str(point.get("model") or "").strip().lower()
            if not model:
                continue
            observed = _observed_datetime(point.get("observed_at"))
            if model not in latest or (observed is not None and (latest[model] is None or observed > latest[model])):
                latest[model] = observed
        return {model: observed.isoformat().replace("+00:00", "Z") if observed else None
                for model, observed in sorted(latest.items())}
