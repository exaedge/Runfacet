"""App-owned collection IPC. No implicit source discovery and no v1 store writes.

The native owner must hold each security scope while invoking this command.
This module validates paths; it does not acquire or manufacture OS grants.
"""
from __future__ import annotations

from dataclasses import replace
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sqlite3
import sys
import uuid

# Isolated bundled Python (-I) has no ambient project/package search path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_usage_insights.adapter import session_and_health_from_jsonl, source_key
from agent_usage_insights.pricing import (BUNDLED_PRICING_PROFILE, MAX_PROFILE_BYTES,
                                         PricingProfileStore, profile_document, validate_profile)
from agent_usage_insights.service import UsageService, _safe_project, _safe_title
from agent_usage_insights.store import UsageStore
from agent_usage_insights.recent import RecentUsageStore

CONFIG_KEYS = {'version', 'app_store_root', 'sessions_root', 'metadata_json_sources', 'pricing_import'}
MAX_METADATA_BYTES = 16 * 1024 * 1024


def path_checked(value: object) -> Path:
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise ValueError('invalid path')
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('invalid path')
    for component in (path, *path.parents):
        if component.is_symlink():
            raise ValueError('symbolic link')
    return path


def read_file(path: Path, limit: int) -> bytes:
    path_checked(str(path))
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError('invalid input file')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError('oversized input')
        return data
    finally:
        os.close(fd)


def exclusive_json(path: Path, value: object) -> None:
    # Interrupted writes remain uniquely named private artifacts, never the
    # canonical marker/profile. link() publishes completely written bytes with
    # no replacement of an existing destination (including dangling symlinks).
    temporary = path.with_name(f'.publish-{path.name}-{uuid.uuid4().hex}.tmp')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(value, stream, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
        written = os.fstat(stream.fileno())
    os.link(temporary, path, follow_symlinks=False)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    # Remove only this invocation's still-identical temporary link after
    # successful publication. Prior interrupted artifacts are never removed.
    current = temporary.lstat()
    if (current.st_dev, current.st_ino) == (written.st_dev, written.st_ino):
        temporary.unlink()


def validate_owned_outputs(root: Path) -> None:
    allowed = {'owner.json', 'writer.lock', 'usage.sqlite3', 'usage.sqlite3-wal',
               'usage.sqlite3-shm', 'recent-72h.sqlite3', 'recent-72h.sqlite3-wal',
               'recent-72h.sqlite3-shm', 'pricing-profile.json'}
    records = {path.name: path.lstat() for path in root.iterdir()}
    publications: dict[str, list[object]] = {}
    for name, info in records.items():
        temporary = re.fullmatch(r'\.publish-(owner\.json|pricing-profile\.json)-[0-9a-f]{32}\.tmp', name)
        if (name not in allowed and temporary is None) or not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError('invalid owned output')
        if temporary:
            if stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > MAX_PROFILE_BYTES:
                raise ValueError('invalid publication artifact')
            publications.setdefault(temporary.group(1), []).append(info)
            target = records.get(temporary.group(1))
            if info.st_nlink != 1 and not (info.st_nlink == 2 and target is not None
                    and (info.st_dev, info.st_ino) == (target.st_dev, target.st_ino)):
                raise ValueError('invalid publication links')
    for name, info in records.items():
        if name not in allowed or info.st_nlink == 1:
            continue
        # A kill after link() but before temporary.unlink() leaves exactly two
        # links within this private root. Reject every external hardlink shape.
        matches = [candidate for candidate in publications.get(name, [])
                   if (candidate.st_dev, candidate.st_ino) == (info.st_dev, info.st_ino)]
        if info.st_nlink != 2 or len(matches) != 1:
            raise ValueError('invalid owned output links')


class ExplicitService(UsageService):
    def __init__(self, store, source, pricing, metadata):
        super().__init__(store, source, pricing)
        self.metadata = metadata
        self.scanned = self.changed = 0

    def _metadata_index(self):
        result = {}
        for path in self.metadata:
            document = json.loads(read_file(path, MAX_METADATA_BYTES))
            entries = document.get('threads', document) if isinstance(document, dict) else document
            if isinstance(entries, dict):
                values = entries.items()
            elif isinstance(entries, list):
                values = ((v.get('thread_id') or v.get('id'), v) for v in entries if isinstance(v, dict))
            else:
                raise ValueError('invalid metadata')
            for identifier, entry in values:
                if not isinstance(identifier, str) or not isinstance(entry, dict):
                    continue
                item = {}
                if (title := _safe_title(entry.get('name'))) is not None:
                    item['title'] = title
                # Only explicit Project assignments, never a path fallback.
                if (project := _safe_project(entry.get('project'))) is not None:
                    item.update(project=project, _project_origin='explicit')
                result[identifier] = item
        return result

    def _refresh_full(self, profile):
        metadata = self._metadata_index()
        changed, health_changed, active = [], [], set()
        root_info = path_checked(str(self.source_root)).stat()
        def traversal_error(error):
            raise error
        # Strict discovery: a revoked/unreadable subtree cannot become empty zero.
        for directory, dirs, names in os.walk(self.source_root, followlinks=False, onerror=traversal_error):
            for name in dirs:
                path_checked(str(Path(directory) / name))
            for name in names:
                if not name.endswith('.jsonl'):
                    continue
                path = path_checked(str(Path(directory) / name))
                key = source_key(path, source_root=self.source_root)
                if key is None:
                    raise ValueError('invalid source')
                info = path.stat()
                self.scanned += 1
                active.add(key)
                if self.store.source_is_current(key, info):
                    continue
                usage, health = session_and_health_from_jsonl(path, source_root=self.source_root, include_empty=True)
                if usage is None and health is None:
                    raise ValueError('source read failed')
                after = path.stat()
                if (info.st_ino, info.st_size, info.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
                    raise ValueError('source changed during read')
                self.changed += 1
                if health is not None:
                    health_changed.append((health, info, str(path)))
                if usage is not None:
                    entry = metadata.get(usage.thread_id or '', {})
                    changed.append((replace(usage, title=entry.get('title', ''), project=entry.get('project', 'unknown')), info))
        final_root = path_checked(str(self.source_root)).stat()
        if (root_info.st_dev, root_info.st_ino) != (final_root.st_dev, final_root.st_ino):
            raise ValueError('source root changed during scan')
        def build(conn, rows):
            identity = {}
            for row in rows:
                thread = row.get('thread_id')
                if not thread:
                    continue
                entry = metadata.get(thread, {})
                identity[thread] = {'title': entry.get('title', ''),
                                    'project': entry.get('project', 'unknown'),
                                    '_project_origin': entry.get('_project_origin', 'unassigned')}
            return self._build_from_rows(conn, rows, profile, identity)
        # Existing store transactions publish derived rows and snapshot atomically.
        return self.store.commit_refresh(changed, active,
            build,
            profile.profile_version, health_changed=health_changed, collection_reasons=set())


def collect(config_path: Path) -> dict:
    config = json.loads(read_file(config_path, 16 * 1024))
    if not isinstance(config, dict) or set(config) != CONFIG_KEYS or type(config['version']) is not int or config['version'] != 1:
        raise ValueError('invalid collection config')
    root = path_checked(config['app_store_root'])
    source = path_checked(config['sessions_root']) if config['sessions_root'] is not None else None
    raw_metadata = config['metadata_json_sources']
    if not isinstance(raw_metadata, list) or len(raw_metadata) > 16:
        raise ValueError('invalid metadata sources')
    metadata = [path_checked(value) for value in raw_metadata]
    pricing = path_checked(config['pricing_import']) if config['pricing_import'] is not None else None
    inputs = [config_path, *metadata, *([source] if source else []), *([pricing] if pricing else [])]
    if any(p == root or root in p.parents or (source is not None and source in root.parents) for p in inputs):
        raise ValueError('source/store overlap')
    identity = hashlib.sha256(json.dumps([str(source), [str(p) for p in metadata], str(pricing)]).encode()).hexdigest()
    marker = {'version': 1, 'owner': 'agent-usage-insights-native', 'uid': os.getuid(), 'sources': identity}
    if not root.exists():
        root.mkdir(mode=0o700)  # Parent must already exist; never adopt an existing DB directory.
        exclusive_json(root / 'owner.json', marker)
    info = root.stat()
    if not root.is_dir() or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError('store ownership')
    saved = json.loads(read_file(root / 'owner.json', 4096))
    if (not isinstance(saved, dict) or set(saved) != set(marker)
            or any(saved.get(k) != marker[k] for k in ('version', 'owner', 'uid'))
            or not isinstance(saved.get('sources'), str) or len(saved['sources']) != 64):
        raise ValueError('store ownership')
    validate_owned_outputs(root)
    lock_fd = os.open(root / 'writer.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {'status': 'busy', 'reason': 'writer_active', 'retryable': True}
        database = root / 'recent-72h.sqlite3'
        profile_path = root / 'pricing-profile.json'
        # Never initialize an already-existing unmarked database.
        store = RecentUsageStore(database)
        prior = store.latest_snapshot()
        def unavailable(reason):
            return {'status': 'unavailable', 'reason': reason, 'retryable': True,
                    'snapshot_id': prior.get('snapshot_id') if prior else None,
                    'generated_at': prior.get('generated_at') if prior else None}
        if saved['sources'] != identity:
            return unavailable('source_configuration_changed')
        if source is None or not source.is_dir():
            return unavailable('source_unavailable')
        try:
            if not profile_path.exists():
                payload = (json.loads(read_file(pricing, MAX_PROFILE_BYTES)) if pricing is not None
                           else profile_document(BUNDLED_PRICING_PROFILE))
                validate_profile(payload)
                exclusive_json(profile_path, payload)
            if profile_path.exists():
                validate_profile(json.loads(read_file(profile_path, MAX_PROFILE_BYTES)))
            service = ExplicitService(store, source, PricingProfileStore(profile_path), metadata)
            snapshot = service.refresh(mode='full')
        except (OSError, ValueError, sqlite3.Error):
            return unavailable('collection_failed')
        return {'status': 'partial',
                'reason': 'supplemental_metadata_json_only' if metadata else 'supplemental_metadata_not_granted',
                'retryable': False, 'snapshot_id': snapshot['snapshot_id'],
                'generated_at': snapshot['generated_at'], 'scanned_files': service.scanned,
                'changed_files': service.changed, 'database': str(database),
                'pricing_profile': str(profile_path),
                'pricing_source': 'imported' if pricing is not None else 'bundled'}
    finally:
        os.close(lock_fd)  # Kernel releases ownership on crash/exit as well.


if __name__ == '__main__':
    try:
        if len(sys.argv) != 3 or sys.argv[1] != 'collect':
            raise ValueError('invalid command')
        print(json.dumps(collect(path_checked(sys.argv[2])), allow_nan=False, separators=(',', ':')))
    except Exception:
        print('collection-helper: unavailable', file=sys.stderr)
        raise SystemExit(2) from None
