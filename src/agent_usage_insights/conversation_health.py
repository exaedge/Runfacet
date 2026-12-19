"""Allowlisted, additive metadata for Conversation Health.

This module is deliberately independent of dashboard rows and existing usage
totals. It accepts normalized producer envelopes, retains only numeric usage,
lineage identifiers, timestamps, source ordinals, and bounded quality codes.
"""
from __future__ import annotations

from dataclasses import dataclass
from dataclasses import replace
from datetime import UTC, datetime
import heapq
import re
from statistics import median
from typing import Iterable, Mapping

SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
MAX_TOKEN_VALUE = 2**63 - 1


def health_observation_counts(rows: Iterable[Mapping[str, object]]) -> dict[str, dict[str, int]]:
    """Summarize saved observation evidence for the matching own conversations."""
    metrics = (
        ("recent_calls", "sample_size", "sample_size"),
        ("compaction", "count", "known_count"),
        ("descendants_compaction", "count", "known_count"),
    )
    result = {metric: dict(complete=0, partial=0, unknown=0, with_evidence=0, confirmed_zero=0)
              for metric, _, _ in metrics}
    for row in rows:
        health = row.get("health")
        for metric, exact_key, observed_key in metrics:
            counts = result[metric]
            observation = health.get(metric) if isinstance(health, Mapping) else None
            if not isinstance(observation, Mapping):
                counts["unknown"] += 1
                continue
            coverage = observation.get("coverage")
            counts[coverage if coverage in ("complete", "partial") else "unknown"] += 1
            exact = observation.get(exact_key)
            if coverage == "complete" and exact is not None:
                counts["with_evidence"] += 1
                counts["confirmed_zero"] += int(exact == 0)
            elif coverage == "partial" and (observation.get(observed_key) or 0) > 0:
                counts["with_evidence"] += 1
    return result
MAX_RECENT_CALLS = 5
Coverage = str


@dataclass(frozen=True)
class HealthCall:
    source_key: str
    ordinal: int
    thread_id: str
    session_id: str | None
    turn_id: str | None
    root_turn_id: str | None
    response_id: str
    observed_at: str
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int | None = None
    cached_input_valid: bool = True

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True)
class HealthCompaction:
    source_key: str
    ordinal: int
    thread_id: str
    observed_at: str


@dataclass(frozen=True)
class HealthSource:
    source_key: str
    thread_id: str | None
    parent_thread_id: str | None
    calls: tuple[HealthCall, ...] = ()
    compactions: tuple[HealthCompaction, ...] = ()
    producer_coverage: Coverage = "unknown"
    usage_coverage: Coverage = "unknown"
    compaction_coverage: Coverage = "unknown"
    usage_reasons: tuple[str, ...] = ()
    compaction_reasons: tuple[str, ...] = ()
    present: bool = True


def _identifier(value: object) -> str | None:
    return value if isinstance(value, str) and SAFE_ID.fullmatch(value) else None


def _token(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > MAX_TOKEN_VALUE:
        return None
    return value


def _utc(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return None
        return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")
    except (ValueError, OverflowError):
        return None


def _datetime_key(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def normalize_record(source_key: str, ordinal: int, record_type: str,
                     observed_at: object, payload: Mapping[str, object]) -> tuple[HealthCall | None, HealthCompaction | None, str | None]:
    """Extract one allowlisted occurrence; discard all unrecognized payload fields."""
    at = _utc(observed_at)
    if record_type == "token_usage_record":
        thread_id = _identifier(payload.get("thread_id"))
        response_id = _identifier(payload.get("response_id"))
        session_id = _identifier(payload.get("session_id"))
        turn_id = _identifier(payload.get("turn_id"))
        root_turn_id = _identifier(payload.get("root_turn_id"))
        usage = payload.get("usage")
        if not at or not thread_id or not response_id or not isinstance(usage, Mapping):
            return None, None, "invalid_usage_record"
        input_tokens = _token(usage.get("input_tokens"))
        cached_input_tokens = _token(usage.get("cached_input_tokens")) if "cached_input_tokens" in usage else None
        cached_input_valid = not (
            "cached_input_tokens" in usage
            and (cached_input_tokens is None or cached_input_tokens > (input_tokens if input_tokens is not None else -1))
        )
        output_tokens = _token(usage.get("output_tokens"))
        if (input_tokens is None or output_tokens is None
                or input_tokens + output_tokens > MAX_TOKEN_VALUE):
            return None, None, "invalid_usage_record"
        return HealthCall(source_key, ordinal, thread_id, session_id, turn_id,
                          root_turn_id, response_id, at, input_tokens,
                          output_tokens, cached_input_tokens if cached_input_valid else None,
                          cached_input_valid), None, None
    is_compaction = record_type == "compacted" or (
        record_type == "event_msg" and payload.get("type") == "compacted"
    )
    if is_compaction:
        thread_id = _identifier(payload.get("thread_id"))
        if not at:
            return None, None, "invalid_compaction_record"
        # The event body and candidate marker identifiers are intentionally ignored.
        return None, HealthCompaction(source_key, ordinal, thread_id or "", at), None
    return None, None, None


def _coverage(sources: list[HealthSource], metric: str,
              declared_source_set_complete: bool, collection_reasons: Iterable[str]) -> tuple[Coverage, list[str]]:
    reasons = set(collection_reasons)
    has_evidence = False
    source_coverages: list[str] = []
    for source in sources:
        metric_coverage = source.usage_coverage if metric == "usage" else source.compaction_coverage
        metric_reasons = source.usage_reasons if metric == "usage" else source.compaction_reasons
        source_coverages.append(metric_coverage)
        reasons.update(metric_reasons)
        has_evidence |= bool(source.calls if metric == "usage" else source.compactions)
        if not source.present:
            reasons.add("source_missing")
    if not sources:
        return "unknown", sorted(reasons or {"no_source_evidence"})
    if not declared_source_set_complete:
        reasons.add("source_set_incomplete")
    if reasons or not declared_source_set_complete or any(value == "partial" for value in source_coverages):
        return "partial", sorted(reasons or {"coverage_incomplete"})
    if all(value == "complete" for value in source_coverages):
        return "complete", []
    if has_evidence:
        return "partial", sorted(reasons or {"producer_coverage_unknown"})
    return "unknown", sorted(reasons or {"producer_coverage_unknown"})


def _deduplicate_calls(sources: list[HealthSource], owner: str, *,
                       include_cached_input: bool = False) -> tuple[list[HealthCall], set[str], dict[str, list[HealthCall]]]:
    by_id: dict[str, list[HealthCall]] = {}
    reasons: set[str] = set()
    for source in sources:
        for call in source.calls:
            if call.thread_id != owner or source.thread_id != owner:
                reasons.add("thread_ownership_mismatch")
                continue
            by_id.setdefault(call.response_id, []).append(call)
    output: list[HealthCall] = []
    occurrences: dict[str, list[HealthCall]] = {}
    for response_id, group in by_id.items():
        if len({item.source_key for item in group}) > 1 and any(
            item.session_id is None or item.turn_id is None or item.root_turn_id is None
            for item in group
        ):
            reasons.add("response_lineage_unknown")
            continue
        signatures = {(item.thread_id, item.session_id, item.turn_id,
                       item.root_turn_id, item.observed_at,
                       item.input_tokens, item.output_tokens)
                      for item in group}
        if len(signatures) != 1:
            reasons.add("response_identity_conflict")
            continue
        cached_input_tokens = None
        cached_input_valid = True
        if include_cached_input:
            known_cache_values = {
                item.cached_input_tokens for item in group
                if item.cached_input_valid and item.cached_input_tokens is not None
            }
            if len(known_cache_values) > 1:
                reasons.add("response_identity_conflict")
                continue
            # Resolve cache evidence across every occurrence, independent of
            # source ordering: invalid evidence dominates; otherwise any
            # missing occurrence makes the deduplicated value missing.
            if any(not item.cached_input_valid for item in group):
                cached_input_valid = False
            elif all(item.cached_input_tokens is not None for item in group):
                cached_input_tokens = next(iter(known_cache_values), None)
        # Identical response IDs across sources are one copied call. Within a
        # source, ordinal remains the idempotency key; repeated ID records are
        # nevertheless not additional completed responses.
        representative = min(group, key=lambda item: (item.source_key, item.ordinal))
        if include_cached_input:
            representative = replace(
                representative,
                cached_input_tokens=cached_input_tokens,
                cached_input_valid=cached_input_valid,
            )
        output.append(representative)
        occurrences[response_id] = group
    return output, reasons, occurrences


def usage_call_rollup(sources: Iterable[HealthSource], owner: str) -> tuple[list[dict[str, object]], list[str]]:
    """Return private, ID-free timestamp rollups for valid calls owned by one thread."""
    own_sources = [source for source in sources if source.thread_id == owner]
    calls, reasons, _ = _deduplicate_calls(own_sources, owner)
    by_time: dict[str, list[int]] = {}
    for call in calls:
        aggregate = by_time.setdefault(call.observed_at, [0, 0])
        aggregate[0] += 1
        aggregate[1] += call.input_tokens
    return ([{"observed_at": at, "response_count": values[0], "input_tokens": values[1]}
             for at, values in sorted(by_time.items())], sorted(reasons))


def _ordered_calls(calls: list[HealthCall], occurrences: dict[str, list[HealthCall]]) -> tuple[list[HealthCall], bool]:
    """Merge source-ordinal chains; timestamps constrain only distinct sources."""
    if len(calls) < 2:
        return calls, False
    by_id = {call.response_id: call for call in calls}
    per_source: dict[str, list[HealthCall]] = {}
    for group in occurrences.values():
        for item in group:
            per_source.setdefault(item.source_key, []).append(item)
    chains: dict[str, list[HealthCall]] = {}
    ambiguous = False
    for chain in per_source.values():
        chain.sort(key=lambda item: item.ordinal)
        if len(per_source) > 1 and any(
            _datetime_key(right.observed_at) < _datetime_key(left.observed_at)
            for left, right in zip(chain, chain[1:])
        ):
            # Source ordinal wins; a regression means it conflicts with any
            # possible cross-source timestamp merge, so the window is uncertain.
            ambiguous = True
        seen: set[str] = set()
        unique_chain: list[HealthCall] = []
        for item in chain:
            if item.response_id in by_id and item.response_id not in seen:
                unique_chain.append(by_id[item.response_id])
                seen.add(item.response_id)
        chains[chain[0].source_key] = unique_chain

    # Adjacent source-order edges preserve each file's ordinal and make exact
    # response-ID overlap anchors constrain resumed files (A,B and B,C =>
    # A->B->C). The sparse graph has O(n) edges; a heap merges ready calls by
    # timestamp in O(n log n), without pairwise timestamp comparisons.
    outgoing: dict[str, set[str]] = {response_id: set() for response_id in by_id}
    indegree = {response_id: 0 for response_id in by_id}
    for chain in chains.values():
        for before, after in zip(chain, chain[1:]):
            if before.response_id != after.response_id and after.response_id not in outgoing[before.response_id]:
                outgoing[before.response_id].add(after.response_id)
                indegree[after.response_id] += 1

    heap: list[tuple[datetime, str, int, str]] = []
    ready_by_time: dict[str, set[str]] = {}
    def add_ready(response_id: str) -> None:
        call = by_id[response_id]
        time_key = _datetime_key(call.observed_at)
        heapq.heappush(heap, (time_key, call.source_key, call.ordinal, response_id))
        ready_by_time.setdefault(time_key, set()).add(response_id)
    for response_id, degree in indegree.items():
        if degree == 0:
            add_ready(response_id)
    ordered: list[HealthCall] = []
    tied_ready: set[str] = set()
    while heap:
        at, _, _, response_id = heapq.heappop(heap)
        tied_ready.update(ready_by_time[at] if len(ready_by_time[at]) > 1 else ())
        ready_by_time[at].remove(response_id)
        if not ready_by_time[at]:
            del ready_by_time[at]
        ordered.append(by_id[response_id])
        for after in outgoing[response_id]:
            indegree[after] -= 1
            if indegree[after] == 0:
                add_ready(after)
    if len(ordered) != len(calls):
        return sorted(calls, key=lambda item: (item.source_key, item.ordinal)), True
    if tied_ready:
        window_ids = {item.response_id for item in ordered[-MAX_RECENT_CALLS:]}
        ambiguous |= bool(tied_ready & window_ids)
    return ordered, ambiguous


def resolve_recent_health_calls(
    sources: Iterable[HealthSource], owner: str, *,
    declared_source_set_complete: bool,
    collection_reasons: Iterable[str] = (),
    include_cached_input: bool = False,
) -> tuple[list[HealthCall], Coverage, list[str], bool]:
    """Return the shared strict resolver's owner-scoped, ordered recent calls."""
    own_sources = [source for source in sources if source.thread_id == owner]
    coverage, reasons = _coverage(own_sources, "usage", declared_source_set_complete, collection_reasons)
    calls, identity_reasons, occurrences = _deduplicate_calls(
        own_sources, owner, include_cached_input=include_cached_input
    )
    reasons = sorted(set(reasons) | identity_reasons)
    if identity_reasons:
        coverage = "partial"
    calls, ambiguous = _ordered_calls(calls, occurrences)
    if ambiguous:
        reasons = sorted(set(reasons) | {"ambiguous_cross_source_order"})
        coverage = "partial"
    return calls[-MAX_RECENT_CALLS:], coverage, reasons, ambiguous


def summarize_health(sources: Iterable[HealthSource], owner: str, *,
                     declared_source_set_complete: bool,
                     collection_reasons: Iterable[str] = (),
                     collected_at: str | None = None,
                     history_scope: str = "locally_observed_history") -> dict[str, object]:
    """Return strict, data-only recent calls and compaction summaries for one owner."""
    source_list = list(sources)
    own_sources = [source for source in source_list if source.thread_id == owner]
    usage_coverage, usage_reasons = _coverage(own_sources, "usage", declared_source_set_complete, collection_reasons)
    compaction_coverage, compaction_reasons = _coverage(own_sources, "compaction", declared_source_set_complete, collection_reasons)
    selected, usage_coverage, usage_reasons, ambiguous = resolve_recent_health_calls(
        source_list, owner,
        declared_source_set_complete=declared_source_set_complete,
        collection_reasons=collection_reasons,
    )
    if ambiguous:
        usage_reasons = sorted(set(usage_reasons) | {"ambiguous_cross_source_order"})
    totals = [call.total_tokens for call in selected]
    trend = "insufficient_data"
    if len(totals) >= 2:
        trend = "up" if totals[-1] > totals[0] else "down" if totals[-1] < totals[0] else "flat"
    median_value = median(totals) if totals and usage_coverage == "complete" and not ambiguous else None

    compactions_by_source: dict[str, int] = {}
    compaction_latest: str | None = None
    compaction_latest_key: datetime | None = None
    for source in own_sources:
        for event in source.compactions:
            if event.thread_id and event.thread_id != owner:
                compaction_reasons = sorted(set(compaction_reasons) | {"thread_ownership_mismatch"})
                compaction_coverage = "partial"
                continue
            compactions_by_source[source.source_key] = compactions_by_source.get(source.source_key, 0) + 1
            event_key = _datetime_key(event.observed_at)
            if compaction_latest_key is None or event_key > compaction_latest_key:
                compaction_latest = event.observed_at
                compaction_latest_key = event_key
    known_count = max(compactions_by_source.values(), default=0)
    if len(compactions_by_source) > 1:
        # No verified stable compaction identity exists across copied files.
        compaction_coverage = "partial"
        compaction_reasons = sorted(set(compaction_reasons) | {"cross_source_compaction_identity_unknown"})
    compaction_count = known_count if compaction_coverage == "complete" else None
    crosses_compaction_boundary: bool | None = None
    if compaction_coverage == "complete" and len(selected) >= 2:
        window_start = _datetime_key(selected[0].observed_at)
        window_end = _datetime_key(selected[-1].observed_at)
        crosses_compaction_boundary = any(
            window_start < _datetime_key(event.observed_at) <= window_end
            for source in own_sources for event in source.compactions
        )
    return {
        "version": 1,
        "collected_at": collected_at,
        "history_scope": history_scope,
        "recent_calls": {
            "sample_size": len(selected),
            "median_total_tokens": median_value,
            "trend": trend if not ambiguous and usage_coverage == "complete" else "insufficient_data",
            "latest_call_at": selected[-1].observed_at if selected else None,
            "coverage": usage_coverage,
            "reasons": usage_reasons,
            "crosses_compaction_boundary": crosses_compaction_boundary,
        },
        "compaction": {
            "count": compaction_count,
            "known_count": known_count,
            "latest_at": compaction_latest if compaction_coverage == "complete" else None,
            "coverage": compaction_coverage,
            "reasons": compaction_reasons,
        },
    }


def descendant_ids(root: str, parent_by_child: Mapping[str, str | None], *,
                   population_complete: bool) -> tuple[set[str], bool]:
    """Resolve descendants once; cycles and incomplete population invalidate completeness."""
    children: dict[str, set[str]] = {}
    for child, parent in parent_by_child.items():
        if parent:
            children.setdefault(parent, set()).add(child)
    found: set[str] = set()
    state: dict[str, int] = {}
    cycle = False
    stack: list[tuple[str, bool]] = [(root, False)]
    while stack:
        node, exiting = stack.pop()
        if exiting:
            state[node] = 2
            continue
        if state.get(node) == 1:
            cycle = True
            continue
        if state.get(node) == 2:
            continue
        state[node] = 1
        stack.append((node, True))
        for child in children.get(node, set()):
            if child == root or state.get(child) == 1:
                cycle = True
                continue
            if state.get(child) == 2:
                continue
            found.add(child)
            stack.append((child, False))
    return found, population_complete and not cycle


def summarize_descendant_compactions(root: str, sources: Iterable[HealthSource],
                                     parent_by_child: Mapping[str, str | None], *,
                                     population_complete: bool,
                                     collected_at: str | None = None) -> dict[str, object]:
    source_list = list(sources)
    by_thread: dict[str, list[HealthSource]] = {}
    for source in source_list:
        if source.thread_id:
            by_thread.setdefault(source.thread_id, []).append(source)
    own = {thread: summarize_health(group, thread,
                                    declared_source_set_complete=population_complete,
                                    collected_at=collected_at)
           for thread, group in by_thread.items()}
    return summarize_all_descendant_compactions(
        source_list, parent_by_child, own, population_complete=population_complete
    ).get(root, {"count": 0 if population_complete else None,
                 "known_count": 0, "coverage": "complete" if population_complete else "partial",
                 "latest_at": None,
                 "reasons": [] if population_complete else ["descendant_coverage_incomplete"]})


def summarize_all_descendant_compactions(
    sources: Iterable[HealthSource], parent_by_child: Mapping[str, str | None],
    own_summaries: Mapping[str, Mapping[str, object]], *, population_complete: bool,
) -> dict[str, dict[str, object]]:
    """Resolve all SUB summaries in one linear graph pass, including malformed cycles."""
    source_list = list(sources)
    nodes = {str(source.thread_id) for source in source_list if source.thread_id}
    nodes.update(str(child) for child in parent_by_child)
    nodes.update(str(parent) for parent in parent_by_child.values() if parent)
    # Parent links are functional (each child has one parent), so identify each
    # cycle once, then collapse it into one component for bottom-up aggregation.
    cycle_for: dict[str, str] = {}
    state: dict[str, int] = {}
    for start in nodes:
        if state.get(start, 0) != 0:
            continue
        path: list[str] = []
        positions: dict[str, int] = {}
        node: str | None = start
        while node in nodes and state.get(node, 0) == 0 and node not in positions:
            positions[node] = len(path)
            path.append(node)
            state[node] = 1
            node = parent_by_child.get(node)
        if node in positions:
            cycle_nodes = path[positions[node]:]
            representative = min(cycle_nodes)
            for member in cycle_nodes:
                cycle_for[member] = representative
        for member in path:
            state[member] = 2

    component = {node: cycle_for.get(node, node) for node in nodes}
    members: dict[str, list[str]] = {}
    for node, comp in component.items():
        members.setdefault(comp, []).append(node)
    cyclic_component = {comp: any(member in cycle_for for member in comp_members)
                        for comp, comp_members in members.items()}
    children: dict[str, set[str]] = {comp: set() for comp in members}
    parents: dict[str, set[str]] = {comp: set() for comp in members}
    for child, parent in parent_by_child.items():
        if not parent or child not in component or parent not in component:
            continue
        child_comp, parent_comp = component[child], component[parent]
        if child_comp != parent_comp:
            children[parent_comp].add(child_comp)
            parents[child_comp].add(parent_comp)

    remaining = {comp: len(kids) for comp, kids in children.items()}
    ready = [comp for comp, count in remaining.items() if count == 0]
    subtree_known: dict[str, int] = {}
    subtree_complete: dict[str, bool] = {}
    top_latest: dict[str, list[tuple[datetime, str]]] = {}
    while ready:
        comp = ready.pop()
        comp_members = members[comp]
        own_known = sum(int(own_summaries.get(member, {}).get("compaction", {}).get("known_count", 0))
                        for member in comp_members)
        subtree_known[comp] = own_known + sum(subtree_known[kid] for kid in children[comp])
        own_complete = all(
            own_summaries.get(member, {}).get("compaction", {}).get("coverage") == "complete"
            for member in comp_members
        )
        cyclic = cyclic_component[comp]
        subtree_complete[comp] = (population_complete and own_complete and not cyclic
                                  and all(subtree_complete[kid] for kid in children[comp]))
        candidates: dict[str, datetime] = {}
        for member in comp_members:
            latest = own_summaries.get(member, {}).get("compaction", {}).get("latest_at")
            if isinstance(latest, str):
                candidates[member] = _datetime_key(latest)
        for kid in children[comp]:
            candidates.update({owner: instant for instant, owner in top_latest[kid]})
        top_latest[comp] = sorted(((instant, owner) for owner, instant in candidates.items()), reverse=True)[:2]
        for parent in parents[comp]:
            remaining[parent] -= 1
            if remaining[parent] == 0:
                ready.append(parent)

    result: dict[str, dict[str, object]] = {}
    for node in nodes:
        comp = component[node]
        descendants_complete = (population_complete
                               and all(subtree_complete.get(kid, False) for kid in children[comp])
                               and not cyclic_component[comp])
        own_known = int(own_summaries.get(node, {}).get("compaction", {}).get("known_count", 0))
        latest_at = next((instant.isoformat().replace("+00:00", "Z")
                          for instant, owner in top_latest.get(comp, []) if owner != node), None)
        known = max(0, subtree_known.get(comp, own_known) - own_known)
        result[node] = {
            "count": known if descendants_complete else None,
            "known_count": known,
            "coverage": "complete" if descendants_complete else "partial",
            "latest_at": latest_at,
            "reasons": [] if descendants_complete else ["descendant_coverage_incomplete"],
        }
    return result
