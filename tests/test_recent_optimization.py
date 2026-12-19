from datetime import UTC, datetime, timedelta
import json
import os
import sqlite3

import pytest

from agent_usage_insights import adapter, watchdog
from agent_usage_insights.app import create_app
from agent_usage_insights.recent import RecentUsageStore, recent_database
from agent_usage_insights.service import UsageService
from agent_usage_insights.store import UsageStore

NOW = datetime(2030, 1, 5, 12, tzinfo=UTC)


def write(root, name, points, *, thread="synthetic-thread", cumulative=False):
    root.mkdir(exist_ok=True)
    path = root / name
    records = [{"type": "session_meta", "payload": {"id": thread, "cwd": "/synthetic/Atlas"}},
               {"type": "turn_context", "payload": {"model": "gpt-6.2-sol", "effort": "high"}}]
    records += [{"timestamp": when.isoformat(), "type": "event_msg", "payload": {
        "type": "token_count", "info": {"total_token_usage" if cumulative else "last_token_usage": {
            "input_tokens": total, "output_tokens": 0}}}} for when, total in points]
    path.write_text("\n".join(map(json.dumps, records)) + "\n")
    return path


def test_token_reader_does_not_normalize_health(tmp_path, monkeypatch):
    path = write(tmp_path, "one.jsonl", [(NOW, 10)])
    full, health = adapter.session_and_health_from_jsonl(path, source_root=tmp_path)
    assert health is not None
    monkeypatch.setattr(adapter, "normalize_record", lambda *args: pytest.fail("unused Health normalization"))
    with path.open("a") as stream:
        stream.write(json.dumps({"type": "token_usage_record", "payload": {"thread_id": "synthetic-thread"}}) + "\n")
    assert adapter.session_from_jsonl(path, source_root=tmp_path) == full
    empty = tmp_path / "empty.jsonl"
    empty.write_text("")
    assert adapter.session_from_jsonl(empty, source_root=tmp_path) is None
    assert adapter.token_session_from_jsonl(empty, source_root=tmp_path).points == ()


def test_cached_windows_mutation_expiry_future_and_backward_clock(tmp_path, monkeypatch):
    root, cache = tmp_path / "sessions", tmp_path / "cache.sqlite3"
    a = write(root, "a.jsonl", [(NOW-timedelta(hours=80), 100), (NOW-timedelta(hours=2), 150),
        (NOW-timedelta(minutes=30), 170), (NOW+timedelta(minutes=1), 180)], cumulative=True)
    write(root, "b.jsonl", [(NOW, 7)])  # Same thread remains two watchdog files.
    empty = root / "empty.jsonl"; empty.write_text("")
    parser = watchdog.session_from_jsonl
    calls = []
    def counted(path, **kwargs):
        calls.append(path.name)
        return parser(path, **kwargs)
    monkeypatch.setattr(watchdog, "session_from_jsonl", counted)
    expected = watchdog.collect_metrics(root, NOW)
    assert watchdog.collect_metrics(root, NOW, cache) == expected
    calls.clear()
    assert watchdog.collect_metrics(root, NOW, cache) == expected
    assert calls == []
    assert watchdog.collect_metrics(root, NOW+timedelta(minutes=2), cache) == watchdog.collect_metrics(root, NOW+timedelta(minutes=2))
    for clock in (NOW+timedelta(days=4), NOW):
        assert watchdog.collect_metrics(root, clock, cache) == watchdog.collect_metrics(root, clock)
    # Same-length rewrite with restored mtime still invalidates through ctime.
    info = a.stat(); a.write_text(a.read_text().replace('170', '171'))
    os.utime(a, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert watchdog.collect_metrics(root, NOW, cache) == watchdog.collect_metrics(root, NOW)
    a.unlink()
    assert watchdog.collect_metrics(root, NOW, cache) == watchdog.collect_metrics(root, NOW)
    with sqlite3.connect(cache) as conn:
        assert not conn.execute("SELECT 1 FROM points WHERE observed_at < ?", ((NOW-timedelta(hours=72)).isoformat(),)).fetchone()
    assert cache.stat().st_mode & 0o077 == 0
    assert b"synthetic-thread" not in cache.read_bytes()


def test_changing_read_does_not_abort_other_cache_entries_and_large_totals(tmp_path, monkeypatch):
    root = tmp_path / "sessions"
    path = write(root, "a.jsonl", [(NOW, 10)])
    huge = write(root, "huge.jsonl", [])
    with huge.open("a") as stream:
        stream.write(json.dumps({"timestamp": NOW.isoformat(), "type": "event_msg", "payload": {
            "type": "token_count", "info": {"last_token_usage": {"input_tokens": 2**62, "output_tokens": 2**62}}}}) + "\n")
    parser = watchdog.session_from_jsonl
    def changing(p, **kwargs):
        parsed = parser(p, **kwargs)
        if p == path:
            with p.open("a") as stream: stream.write("{}\n")
        return parsed
    monkeypatch.setattr(watchdog, "session_from_jsonl", changing)
    result = watchdog.collect_metrics(root, NOW, tmp_path / "cache.sqlite3")
    assert result["spike_30m_tokens"] == 2**63 + 10


def test_recent_store_preserves_canonical_score_and_matches_legacy(tmp_path):
    root = tmp_path / "sessions"
    now = datetime.now(UTC)
    write(root, "largest.jsonl", [(now-timedelta(days=8), 1000), (now-timedelta(hours=1), 2)])
    write(root, "smaller.jsonl", [(now-timedelta(hours=1), 10)])
    legacy = UsageService(UsageStore(tmp_path / "legacy.sqlite3"), root)
    recent = UsageService(RecentUsageStore(tmp_path / "recent.sqlite3"), root)
    legacy.refresh(); recent.refresh()
    for period in ("3h", "12h", "24h", "3d"):
        old, new = legacy.snapshot(period=period), recent.snapshot(period=period)
        assert new["stats"] == old["stats"]
        assert new["breakdown"] == old["breakdown"]
        assert new["stats"]["total_tokens"] == 2
    with recent.store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM token_snapshots").fetchone()[0] == 2
    with pytest.raises(ValueError, match="supported periods"):
        recent.snapshot(period="7d")
    with pytest.raises(ValueError, match="last 72 hours"):
        recent.snapshot(period="3d", start=(now-timedelta(days=8)).isoformat(), end=now.isoformat())


def test_recent_application_uses_separate_database_and_legacy_pricing(tmp_path):
    legacy = tmp_path / "legacy.sqlite3"
    legacy.write_bytes(b"preserved legacy sentinel")
    app = create_app(usage_source="session-jsonl", database=legacy, source_root=tmp_path / "sessions", recent_only=True)
    service = app.state.usage_service
    assert service.store.database == recent_database(legacy)
    assert service.pricing_profiles.path == tmp_path / "legacy.pricing-profile.json"
    assert legacy.read_bytes() == b"preserved legacy sentinel"


def test_recent_expiry_without_reparse_and_future_activation(tmp_path, monkeypatch):
    from agent_usage_insights import recent as recent_module, service as service_module
    clock = [NOW]
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz) if tz else clock[0].replace(tzinfo=None)
    monkeypatch.setattr(recent_module, 'datetime', Clock)
    monkeypatch.setattr(service_module, 'datetime', Clock)
    root = tmp_path / 'sessions'
    write(root, 'past.jsonl', [(NOW-timedelta(hours=71), 3)], thread='past')
    write(root, 'future.jsonl', [(NOW+timedelta(minutes=1), 7)], thread='future')
    service = UsageService(RecentUsageStore(tmp_path / 'recent.sqlite3'), root)
    published = service.refresh()
    assert published['stats']['total_tokens'] == 3
    assert not any(key.startswith('__') for key in published)
    assert sum(row['tokens'] for row in published['series']) == 3
    clock[0] += timedelta(minutes=2)
    assert service.snapshot(period='3d')['stats']['total_tokens'] == 10
    monkeypatch.setattr(service_module, 'session_and_health_from_jsonl', lambda *a, **k: pytest.fail('unchanged sources reparsed'))
    clock[0] += timedelta(hours=2)
    service.refresh(mode='active')
    assert service.snapshot(period='3d')['stats']['total_tokens'] == 7
    with service.store.connect() as conn:
        assert conn.execute('SELECT COUNT(*) FROM token_snapshots').fetchone()[0] == 1


def test_watchdog_corrupt_cache_raises_fixed_operation_failure(tmp_path):
    root = tmp_path / 'sessions'
    write(root, 'one.jsonl', [(NOW, 1)])
    cache = tmp_path / 'cache.sqlite3'; cache.write_bytes(b'synthetic invalid database')
    with pytest.raises(OSError, match='token cache unavailable'):
        watchdog.collect_metrics(root, NOW, cache)


def test_recent_empty_rewrite_replaces_old_usage(tmp_path):
    root = tmp_path / 'sessions'
    path = write(root, 'one.jsonl', [(datetime.now(UTC), 17)])
    service = UsageService(RecentUsageStore(tmp_path / 'recent.sqlite3'), root)
    service.refresh()
    assert service.snapshot(period='3d')['stats']['total_tokens'] == 17
    path.write_text('')
    result = service.refresh(mode='active')
    assert result['stats']['total_tokens'] == 0
    assert service.snapshot(period='3d')['conversations'] == []
    assert watchdog.collect_metrics(root, datetime.now(UTC))['spike_30m_tokens'] == 0
    assert service.refresh()['stats']['total_tokens'] == 0


def test_native_recent_three_days_uses_one_clock_and_matches_web(tmp_path, monkeypatch):
    import runpy
    from pathlib import Path
    from agent_usage_insights import recent
    from agent_usage_insights.pricing import profile_document, BUNDLED_PRICING_PROFILE
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None): return NOW
    monkeypatch.setattr(recent, 'datetime', Clock)
    root = tmp_path / 'sessions'
    write(root, 'one.jsonl', [(NOW-timedelta(hours=72), 19), (NOW-timedelta(hours=1), 7)])
    service = UsageService(RecentUsageStore(tmp_path / 'recent.sqlite3'), root)
    service.refresh()
    pricing = tmp_path / 'pricing.json'; pricing.write_text(json.dumps(profile_document(BUNDLED_PRICING_PROFILE)))
    config = tmp_path / 'config.json'
    config.write_text(json.dumps(dict(database=str(service.store.database), pricing_profile=str(pricing), evaluation_time=NOW.isoformat())))
    config.chmod(0o600)
    repo = Path(__file__).parents[1]
    compact = runpy.run_path(str(repo / 'native-mac/read_only_helper.py'))
    full = runpy.run_path(str(repo / 'native-mac/full_read_only_helper.py'))
    queries = runpy.run_path(str(repo / 'tests/test_full_read_only_helper.py'))
    c = compact['compact'](config, dict(period='3d', dimension='project', revision=1))
    f = full['full'](config, queries['query'](period='3d'))
    expected = service._filter(service.store.latest_snapshot(), BUNDLED_PRICING_PROFILE, period='3d', evaluation_time=NOW)
    assert c['stats']['total_tokens'] == f['stats']['total_tokens'] == expected['stats']['total_tokens'] == 26
