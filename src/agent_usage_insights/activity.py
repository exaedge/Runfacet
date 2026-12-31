"""Activity projection of normalized saved usage, shared by Web and Native."""
from datetime import timedelta

from .service import _observed_datetime, _resolve_project_metadata

ACTIVITY_RESOLUTIONS = {"1h": 60, "30m": 30, "15m": 15}
ACTIVITY_FILTERS = ("project", "model", "reasoning")


def project_activity(raw, scope, now):
    if (not isinstance(scope, dict) or set(scope) != set(ACTIVITY_FILTERS)
            or any(not isinstance(values, list) or len(values) > 100 or any(
                not isinstance(value, str) or not 1 <= len(value) <= 160 for value in values
            ) for values in scope.values())):
        raise ValueError('invalid Activity filters')
    observed_hook = raw.get('usage_source') == 'codex-hook'
    saved_at = _observed_datetime(raw['generated_at'])
    if saved_at is None:
        raise ValueError('invalid Activity timestamp')
    earliest = None
    events = []
    oldest = now - timedelta(hours=72)
    metadata = _resolve_project_metadata(raw.get('__conversation_metadata', raw['conversations']), {})
    owners = {str(row['id']) for row in metadata}
    selected = {key: set(values) for key, values in scope.items() if values}
    matching = {str(row['id']) for row in metadata
                if all(row[key] in values for key, values in selected.items())}
    for point in raw['__timeline']:
        when = _observed_datetime(point['observed_at'])
        owner = str(point['id'])
        if when is None or when > now or owner not in owners:
            continue
        if earliest is None or when < earliest:
            earliest = when
        if when >= oldest:
            total = int(point['input_tokens']) + int(point['output_tokens'])
            reasoning = point.get('reasoning_tokens') if point.get('thinking_known', True) else None
            events.append((when, total, reasoning, owner in matching))

    # Keep the latest saved positive evidence even when the test clock or an
    # event's clock is ahead of the time recorded on the snapshot.
    covered_until = min(now, max(saved_at, max((event[0] for event in events), default=saved_at)))
    # Every resolution subdivides the same 72 one-hour slots.
    end = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    start = end - timedelta(hours=72)
    grids = {}
    for resolution, minutes in ACTIVITY_RESOLUTIONS.items():
        increment = timedelta(minutes=minutes)
        count = (end - start) // increment
        all_tokens = [0] * count
        selected_tokens = [0] * count
        all_reasoning = [0] * count
        selected_reasoning = [0] * count
        missing_reasoning = set()
        matching_events = set()
        for when, tokens, reasoning, matches in events:
            if when >= start:
                index = (when - start) // increment
                all_tokens[index] += tokens
                if reasoning is not None:
                    all_reasoning[index] += reasoning
                if matches:
                    selected_tokens[index] += tokens
                    matching_events.add(index)
                    if reasoning is None:
                        missing_reasoning.add(index)
                    else:
                        selected_reasoning[index] += reasoning
        cells = []
        for index, tokens in enumerate(selected_tokens):
            first = start + index * increment
            last = first + increment
            if observed_hook:
                known = index in matching_events
                partial = known
            else:
                known = bool(all_tokens[index] or (earliest is not None and earliest < last and first < covered_until))
                partial = known and (earliest > first or last > covered_until)
            cells.append(dict(bucket=first.isoformat(), start=first.isoformat(), end=last.isoformat(),
                              tokens=tokens if known else None,
                              reasoning_tokens=selected_reasoning[index] if known and index not in missing_reasoning else None,
                              partial=partial))
        step = max(1, (max(all_tokens) + 3) // 4)
        reasoning_step = max(1, (max(all_reasoning) + 3) // 4)
        grids[resolution] = dict(minutes=minutes, current_bucket=cells[(now - start) // increment]['bucket'],
                                 thresholds=[step, step * 2, step * 3],
                                 reasoning_thresholds=[reasoning_step, reasoning_step * 2, reasoning_step * 3],
                                 cells=cells)
    return dict(generated_at=raw['generated_at'], collection_checked_at=raw.get('collection_checked_at'),
                scope=scope, grids=grids)



def saved_activity(database, source, scope, now):
    """Read one consistent saved snapshot without calling the collector."""
    import json
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        lengths = conn.execute("SELECT length(CAST(payload AS BLOB)), length(CAST(timeline AS BLOB)) FROM snapshots ORDER BY generated_at DESC LIMIT 1").fetchone()
        if lengths is None or any(not isinstance(size, int) or size > 64 * 1024 * 1024 for size in lengths):
            raise LookupError("Saved Activity unavailable")
        payload, timeline = conn.execute("SELECT payload,timeline FROM snapshots ORDER BY generated_at DESC LIMIT 1").fetchone()
        checked = conn.execute("SELECT value FROM health_meta WHERE key='last_collection_at'").fetchone()
    raw = json.loads(payload)
    raw["__timeline"] = json.loads(timeline)
    raw["usage_source"] = source
    if checked:
        raw["collection_checked_at"] = checked[0]
    return project_activity(raw, scope, now)
