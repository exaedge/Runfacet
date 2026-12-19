"""Typed Compact projection of an existing normalized snapshot. Never collects."""
from contextlib import closing
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import signal
import sqlite3
import stat
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_usage_insights.pricing import MAX_PROFILE_BYTES, validate_profile, profile_digest
from agent_usage_insights.service import UsageService

MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024
MAX_REPLY_BYTES = 16 * 1024
MAX_PALETTE_BYTES = 2 * MAX_SNAPSHOT_BYTES
PERIOD_HOURS = {'3h': 3, '12h': 12, '24h': 24, '3d': 72, '7d': 168, '30d': 720, '90d': 2160}
DIMENSIONS = {'project', 'model', 'model_reasoning'}


def query_record(value=None):
    if value is None:
        return {'period': '3h', 'dimension': 'project', 'revision': 0}
    if (not isinstance(value, dict) or not {'period', 'dimension', 'revision'} <= set(value) or set(value) - {'period', 'dimension', 'revision', 'color_assignments'}
            or not isinstance(value['period'], str) or value['period'] not in PERIOD_HOURS
            or not isinstance(value['dimension'], str) or value['dimension'] not in DIMENSIONS
            or type(value['revision']) is not int or not 0 <= value['revision'] <= 2**63-1):
        raise ValueError('invalid Compact query')
    groups = value.get('color_assignments', {})
    if (not isinstance(groups, dict) or len(groups) > 512
            or len(json.dumps(value).encode()) > 64 * 1024
            or any(not isinstance(m, str) or not 1 <= len(m) <= 256 or m != m.strip().lower()
                   or type(g) is not int or not 0 <= g < 7 for m, g in groups.items())):
        raise ValueError('invalid Compact query')
    return value


def regular(path: Path) -> None:
    if (not path.is_absolute() or any(p.is_symlink() for p in (path, *path.parents))
            or not path.is_file()):
        raise ValueError("unsafe input")


def read_small(path: Path, limit: int, *, private: bool = False) -> bytes:
    regular(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_size > limit
                or (private and (info.st_uid != os.getuid() or info.st_mode & 0o077))):
            raise ValueError("unsafe input")
        content = stream.read(limit + 1)
        if len(content) > limit:
            raise ValueError("oversized input")
        return content


class SnapshotProjection(UsageService):
    """Pure existing filtering logic, with source/metadata lookup explicitly absent."""
    def __init__(self):
        self._compatibility = {"status": "unchecked"}

    def _metadata_index(self):
        return {}


def read_snapshot(database: Path) -> dict:
    regular(database)
    # SQLite may create/remove WAL/SHM for normal read-lock coordination,
    # including an idle WAL-mode DB whose last connection removed sidecars.
    # Reject unsafe existing sidecars; never bypass WAL with immutable=1.
    wal = database.with_name(database.name + '-wal')
    shm = database.with_name(database.name + '-shm')
    with database.open('rb') as stream:
        header = stream.read(100)
    if header[:16] != b'SQLite format 3\x00':
        raise ValueError('invalid database')
    for sidecar in (wal, shm):
        if sidecar.exists() or sidecar.is_symlink():
            regular(sidecar)
    deadline = time.monotonic() + 2
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=1)) as conn:
        conn.execute('PRAGMA query_only=ON')
        conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        conn.execute('BEGIN')
        lengths = conn.execute('SELECT length(CAST(payload AS BLOB)),length(CAST(timeline AS BLOB)) FROM snapshots ORDER BY generated_at DESC LIMIT 1').fetchone()
        if lengths is None or any(type(n) is not int or n > MAX_SNAPSHOT_BYTES for n in lengths):
            raise ValueError('missing or oversized snapshot')
        payload, timeline = conn.execute('SELECT payload,timeline FROM snapshots ORDER BY generated_at DESC LIMIT 1').fetchone()
        has_health_meta = conn.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='health_meta'").fetchone()
        checked = conn.execute(
            "SELECT value FROM health_meta WHERE key='last_collection_at'").fetchone() if has_health_meta else None
        conn.rollback()
    raw = json.loads(payload)
    raw['__timeline'] = json.loads(timeline)
    if checked:
        raw['collection_checked_at'] = checked[0]
    if not isinstance(raw['snapshot_id'], str) or not isinstance(raw['generated_at'], str):
        raise ValueError('invalid snapshot identity')
    return raw


def palette_record(stream):
    data=stream.read(MAX_PALETTE_BYTES+1)
    if len(data)>MAX_PALETTE_BYTES:raise ValueError('invalid palette')
    groups=json.loads(data)
    if (not isinstance(groups,dict) or any(not isinstance(m,str) or not 1<=len(m)<=512 or m!=m.strip().lower()
            or not all(c.isprintable() for c in m) or type(g) is not int or not 0<=g<7 for m,g in groups.items())):
        raise ValueError('invalid palette')
    return groups


def compact(config_path: Path, query=None, palette=None) -> dict:
    query = query_record(query)
    if palette is not None:query={**query,'color_assignments':palette}
    config = json.loads(read_small(config_path, 16 * 1024, private=True))
    if (not isinstance(config, dict) or set(config) - {'database', 'pricing_profile', 'evaluation_time'}
            or any(not isinstance(config.get(k), str) or not config[k] for k in ('database', 'pricing_profile'))):
        raise ValueError('invalid config')
    database, pricing = Path(config['database']), Path(config['pricing_profile'])
    if len({database.resolve(), pricing.resolve(), config_path.resolve()}) != 3:
        raise ValueError('input aliases')
    profile_bytes = read_small(pricing, MAX_PROFILE_BYTES)
    profile = validate_profile(json.loads(profile_bytes))
    raw = read_snapshot(database)
    end = datetime.fromisoformat(config['evaluation_time'].replace('Z', '+00:00')) if 'evaluation_time' in config else datetime.now(UTC)
    if end.tzinfo is None:
        raise ValueError('evaluation time requires timezone')
    end = end.astimezone(UTC)
    start = end - timedelta(hours=PERIOD_HOURS[query['period']])
    result = SnapshotProjection()._filter(raw, profile, period=query['period'], metric='tokens', breakdown=query['dimension'],
                                         series_breakdown=query['dimension'], evaluation_time=end)
    # Fail if a concurrent profile replacement would mix an unspecified profile
    # revision into the paired comparison. Retrying is the caller's next Refresh.
    if read_small(pricing, MAX_PROFILE_BYTES) != profile_bytes:
        raise ValueError('pricing changed')
    top = sorted(result['breakdown'], key=lambda row: row['tokens'], reverse=True)[:3]
    rows = [{k: row[k] for k in ('key', 'label', 'tokens')} for row in top]
    reply = {key: result[key] for key in ('snapshot_id', 'generated_at', 'source_status', 'currency', 'priced_coverage')}
    usage_source = raw.get('usage_source', 'session-jsonl')
    if usage_source in ('session-jsonl', 'codex-hook'):
        reply['usage_source'] = usage_source
    if 'collection_checked_at' in raw:
        reply['collection_checked_at'] = raw['collection_checked_at']
    # Only models actually displayed need color metadata; no full inventory.
    models = [] if query['dimension'] == 'project' else [r['label'].split(' · ', 1)[0].strip().lower() for r in rows]
    recency = result['filter_options'].get('model_last_used_at', {})
    options = {'projects': [], 'models': models}
    if models:
        # Existing group members outside Top 3 still decide least-recent palette
        # reuse. Return only each group's latest representative, at most seven.
        latest = {}
        for model, group in query.get('color_assignments', {}).items():
            stamp = recency.get(model)
            try:
                rank = datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp() if stamp else float('-inf')
            except (ValueError, TypeError):
                rank = float('-inf')
            candidate = (rank, model)
            if group not in latest or candidate > latest[group]:latest[group] = candidate
        keys = set(models) | {member for _, member in latest.values()}
        options['model_last_used_at'] = {m: recency.get(m) for m in sorted(keys)}
    reply.update(breakdown=rows, series_breakdown=query['dimension'], series_groups=rows,
                 filter_options=options,
                 stats={k: result['stats'][k] for k in ('total_tokens', 'estimated_cost', 'pricing_coverage', 'cost_partial', 'incomplete_sessions')},
                 comparison={'profile_digest': profile_digest(profile), 'profile_version': profile.profile_version,
                             'period': query['period'], 'breakdown': query['dimension'], 'query_revision': query['revision'],
                             'start': start.isoformat(), 'end': end.isoformat()})
    encoded = json.dumps(reply, allow_nan=False, separators=(',', ':')).encode()
    if len(encoded) > MAX_REPLY_BYTES:
        raise ValueError('oversized reply')
    return reply


if __name__ == '__main__':
    try:
        if sys.argv[1:] == ['crash']:
            os.kill(os.getpid(), signal.SIGKILL)
        if len(sys.argv) not in (3,4,5) or sys.argv[1]!='snapshot' or (len(sys.argv)==5 and sys.argv[4]!='--palette-stdin'):
            raise ValueError('invalid command')
        if len(sys.argv)>=4 and len(sys.argv[3].encode())>64*1024:raise ValueError('oversized query')
        query=json.loads(sys.argv[3]) if len(sys.argv)>=4 else None
        palette=palette_record(sys.stdin.buffer) if len(sys.argv)==5 else None
        print(json.dumps(compact(Path(sys.argv[2]),query,palette),allow_nan=False,separators=(',',':')))

    except Exception:
        print('read-only-helper: unavailable', file=sys.stderr)
        raise SystemExit(2) from None
