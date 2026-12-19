"""Synthetic-only acceptance for app-owned collection and source isolation."""
import fcntl
from datetime import UTC, datetime
import importlib.util
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from agent_usage_insights.pricing import BUNDLED_PRICING_PROFILE, profile_document

SPEC = importlib.util.spec_from_file_location('collection_helper', Path(__file__).parents[1] / 'native-mac/collection_helper.py')
helper = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(helper)


def session(path, total=100):
    records = [
        {'timestamp': '2026-11-09T00:00:00Z', 'type': 'session_meta', 'payload': {'id': 'synthetic-1', 'cwd': '/private/not-a-project-grant'}},
        {'timestamp': '2026-11-09T00:01:00Z', 'type': 'turn_context', 'payload': {'model': 'gpt-5.6-sol', 'effort': 'high'}},
        {'timestamp': '2026-11-09T00:02:00Z', 'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {'total_token_usage': {'input_tokens': total, 'output_tokens': 20}}},
         'prompt': 'PRIVATE_PROMPT_CANARY', 'response': 'PRIVATE_RESPONSE_CANARY', 'reasoning': 'PRIVATE_REASONING_CANARY', 'tool': 'PRIVATE_TOOL_CANARY'},
    ]
    for record in records: record['timestamp'] = datetime.now(UTC).isoformat()
    path.write_text(''.join(json.dumps(row) + '\n' for row in records))


@pytest.fixture
def setup(tmp_path):
    source = tmp_path / 'sessions'
    source.mkdir()
    path = source / 'usage.jsonl'
    session(path)
    config = tmp_path / 'config.json'
    values = dict(version=1, app_store_root=str(tmp_path / 'owned'), sessions_root=str(source), metadata_json_sources=[], pricing_import=None)
    config.write_text(json.dumps(values))
    return config, values, path


def rewrite(config, values, **updates):
    values.update(updates)
    config.write_text(json.dumps(values))


def snapshot(values):
    return helper.UsageStore(Path(values['app_store_root']) / 'recent-72h.sqlite3').latest_snapshot()


def test_initial_differential_privacy_no_sibling_discovery(setup):
    config, values, path = setup
    sibling = path.parent.parent / 'metadata.json'
    sibling.write_text(json.dumps({'threads': {'synthetic-1': {'name': 'UNGRANTED_TITLE', 'project': 'UNGRANTED_PROJECT'}}}))
    original = path.read_bytes(), path.stat().st_mode, sibling.read_bytes()
    first = helper.collect(config)
    assert first['status'] == 'partial' and first['changed_files'] == 1
    row = snapshot(values)['conversations'][0]
    assert row['project'] == 'unknown' and row['total_tokens'] == 120
    assert 'UNGRANTED' not in json.dumps(row)
    with patch.object(helper, 'session_and_health_from_jsonl', side_effect=AssertionError('unchanged source reparsed')):
        second = helper.collect(config)
    assert second['changed_files'] == 0
    session(path, 160)
    third = helper.collect(config)
    assert third['changed_files'] == 1 and snapshot(values)['conversations'][0]['total_tokens'] == 180
    assert path.stat().st_mode == original[1] and sibling.read_bytes() == original[2]
    for file in Path(values['app_store_root']).iterdir():
        assert b'PRIVATE_' not in file.read_bytes()
    assert first['snapshot_id'] != third['snapshot_id']


def test_failure_retains_snapshot_and_retry(setup):
    config, values, path = setup
    first = helper.collect(config)
    session(path, 200)
    with patch.object(helper, 'session_and_health_from_jsonl', side_effect=OSError('synthetic revoked')):
        failed = helper.collect(config)
    assert failed['status'] == 'unavailable' and failed['retryable']
    assert failed['snapshot_id'] == first['snapshot_id']
    assert snapshot(values)['conversations'][0]['total_tokens'] == 120
    result = helper.collect(config)
    assert result['changed_files'] == 1 and snapshot(values)['conversations'][0]['total_tokens'] == 220


def test_source_revocation_and_change_preserve_previous(setup, tmp_path):
    config, values, path = setup
    first = helper.collect(config)
    root = path.parent
    moved = root.with_name('revoked')
    root.rename(moved)
    assert helper.collect(config)['reason'] == 'source_unavailable'
    assert snapshot(values)['snapshot_id'] == first['snapshot_id']
    root.mkdir()
    rewrite(config, values, sessions_root=None)
    assert helper.collect(config)['reason'] == 'source_configuration_changed'
    assert snapshot(values)['snapshot_id'] == first['snapshot_id']


def test_explicit_metadata_and_imported_pricing_original_untouched(setup, tmp_path):
    config, values, path = setup
    metadata = tmp_path / 'explicit.json'
    metadata.write_text(json.dumps({'threads': {'synthetic-1': {'name': 'Allowed title', 'project': 'Allowed project', 'prompt': 'PRIVATE_METADATA_CANARY'}}}))
    pricing = tmp_path / 'original-profile.json'
    pricing.write_text(json.dumps(profile_document(BUNDLED_PRICING_PROFILE)))
    original_db = tmp_path / 'web.sqlite3'
    original_db.write_bytes(b'synthetic original database remains opaque')
    before = {p: (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns) for p in (pricing, metadata, original_db, path)}
    rewrite(config, values, metadata_json_sources=[str(metadata)], pricing_import=str(pricing))
    result = helper.collect(config)
    assert result['changed_files'] == 1 and result['pricing_source'] == 'imported'
    row = snapshot(values)['conversations'][0]
    assert row['project'] == 'Allowed project' and row['title'] == 'Allowed title'
    for p, expected in before.items():
        assert (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns) == expected
    assert Path(result['pricing_profile']).parent == Path(values['app_store_root'])
    metadata.unlink()
    failed = helper.collect(config)
    assert failed['status'] == 'unavailable' and failed['snapshot_id'] == result['snapshot_id']


def test_one_writer_kernel_lock(setup):
    config, values, _ = setup
    first = helper.collect(config)
    lock = Path(values['app_store_root']) / 'writer.lock'
    with lock.open('r+') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert helper.collect(config) == {'status': 'busy', 'reason': 'writer_active', 'retryable': True}
    assert helper.collect(config)['status'] == 'partial'


def test_transaction_failure_rolls_back_rows_and_snapshot(setup):
    config, values, path = setup
    first = helper.collect(config)
    session(path, 400)
    with patch.object(helper.ExplicitService, '_build_from_rows', side_effect=ValueError('synthetic publication failure')):
        failed = helper.collect(config)
    assert failed['snapshot_id'] == first['snapshot_id'] and failed['status'] == 'unavailable'
    store = helper.UsageStore(Path(values['app_store_root']) / 'recent-72h.sqlite3')
    assert store.rows()[0]['input_tokens'] == 100
    assert helper.collect(config)['changed_files'] == 1
    assert snapshot(values)['conversations'][0]['total_tokens'] == 420


def test_owned_child_sigkill_rolls_back_snapshot_releases_flock_and_cli_retries(setup, tmp_path):
    config, values, path = setup
    first = helper.collect(config)
    session(path, 400)
    source_before = path.read_bytes(), path.stat().st_mode, path.stat().st_mtime_ns
    # A bundle-shaped synthetic fixture proves ordinary isolated CLI retry too.
    bundle = tmp_path / 'bundle'
    package = bundle / 'agent_usage_insights'
    package.mkdir(parents=True)
    repo = Path(__file__).parents[1]
    shutil.copyfile(repo / 'native-mac/collection_helper.py', bundle / 'collection_helper.py')
    for name in ('__init__.py', 'adapter.py', 'conversation_health.py', 'pricing.py', 'pricing-catalog.json', 'service.py', 'store.py', 'recent.py', 'token_cache.py'):
        shutil.copyfile(repo / 'src/agent_usage_insights' / name, package / name)
    ready = tmp_path / 'transaction-ready'
    # commit_refresh invokes its builder after upserts inside `with conn:`.
    # This replacement is test-child-only; the production helper has no hook.
    code = '''
import pathlib, runpy, sys, threading
module = runpy.run_path(sys.argv[1])
def block_after_transaction_upserts(*args, **kwargs):
    with open(sys.argv[3], 'x') as marker:
        marker.write('transaction-builder-reached')
    threading.Event().wait()
module['ExplicitService']._build_from_rows = block_after_transaction_upserts
module['collect'](pathlib.Path(sys.argv[2]))
'''
    child = subprocess.Popen([sys.executable, '-I', '-B', '-c', code,
                              str(bundle / 'collection_helper.py'), str(config), str(ready)],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.read_text() == 'transaction-builder-reached'
        child.kill()  # Only this Popen-owned synthetic collector receives SIGKILL.
        assert child.wait(timeout=5) == -9
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
    assert snapshot(values)['snapshot_id'] == first['snapshot_id']
    assert snapshot(values)['conversations'][0]['total_tokens'] == 120
    assert (path.read_bytes(), path.stat().st_mode, path.stat().st_mtime_ns) == source_before
    retry = subprocess.run([sys.executable, '-I', '-B', str(bundle / 'collection_helper.py'), 'collect', str(config)],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    assert retry.returncode == 0
    result = json.loads(retry.stdout)
    assert result['changed_files'] == 1 and result['snapshot_id'] != first['snapshot_id']
    assert result['status'] == 'partial'  # A busy result would prove the old lock survived.
    assert snapshot(values)['conversations'][0]['total_tokens'] == 420
    assert (path.read_bytes(), path.stat().st_mode, path.stat().st_mtime_ns) == source_before


def test_partial_profile_write_error_never_publishes_and_retries(setup):
    config, values, path = setup
    original_dump = helper.json.dump
    def interrupted_dump(value, stream, **kwargs):
        if isinstance(value, dict) and 'schema_version' in value:
            stream.write('{')
            stream.flush()
            raise OSError('synthetic interrupted profile initialization')
        return original_dump(value, stream, **kwargs)
    with patch.object(helper.json, 'dump', side_effect=interrupted_dump):
        failed = helper.collect(config)
    root = Path(values['app_store_root'])
    assert failed['status'] == 'unavailable' and failed['snapshot_id'] is None
    assert not (root / 'pricing-profile.json').exists()
    artifact = next(root.glob('.publish-pricing-profile.json-*.tmp'))
    assert artifact.read_bytes() == b'{'
    result = helper.collect(config)
    assert result['status'] == 'partial' and result['changed_files'] == 1
    assert artifact.read_bytes() == b'{'  # No orphan deletion or replacement.


@pytest.mark.parametrize(('kind', 'phase'), [('profile', 'partial_write'), ('profile', 'after_link'),
                                           ('owner', 'partial_write'), ('owner', 'after_link')])
def test_initial_publication_sigkill_retains_artifact_and_retry_boundary(setup, tmp_path, kind, phase):
    config, values, source = setup
    bundle = tmp_path / 'bundle'
    package = bundle / 'agent_usage_insights'
    package.mkdir(parents=True)
    repo = Path(__file__).parents[1]
    shutil.copyfile(repo / 'native-mac/collection_helper.py', bundle / 'collection_helper.py')
    for name in ('__init__.py', 'adapter.py', 'conversation_health.py', 'pricing.py', 'pricing-catalog.json', 'service.py', 'store.py', 'recent.py', 'token_cache.py'):
        shutil.copyfile(repo / 'src/agent_usage_insights' / name, package / name)
    ready = tmp_path / 'publication-ready'
    code = '''
import pathlib, runpy, sys, threading
module = runpy.run_path(sys.argv[1])
def ready():
    pathlib.Path(sys.argv[3]).write_text('publication-interrupted')
    threading.Event().wait()
if sys.argv[4] == 'partial_write':
    original = module['json'].dump
    def interrupted(value, stream, **kwargs):
        if isinstance(value, dict) and ('schema_version' in value if sys.argv[5] == 'profile' else value.get('owner') == 'agent-usage-insights-native'):
            stream.write('{'); stream.flush(); ready()
        return original(value, stream, **kwargs)
    module['json'].dump = interrupted
else:
    original = module['os'].link
    def interrupted(source, target, **kwargs):
        original(source, target, **kwargs)
        if pathlib.Path(target).name == ('pricing-profile.json' if sys.argv[5] == 'profile' else 'owner.json'): ready()
    module['os'].link = interrupted
module['collect'](pathlib.Path(sys.argv[2]))
'''
    before = source.read_bytes(), source.stat().st_mode, source.stat().st_mtime_ns
    child = subprocess.Popen([sys.executable, '-I', '-B', '-c', code, str(bundle / 'collection_helper.py'), str(config), str(ready), phase, kind],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.read_text() == 'publication-interrupted'
        child.kill()
        assert child.wait(timeout=5) == -9
    finally:
        if child.poll() is None:
            child.kill(); child.wait(timeout=5)
    root = Path(values['app_store_root'])
    target = 'pricing-profile.json' if kind == 'profile' else 'owner.json'
    assert (root / target).exists() == (phase == 'after_link')
    artifact = next(root.glob(f'.publish-{target}-*.tmp'))
    retained = artifact.read_bytes(), artifact.stat().st_ino
    retry = subprocess.run([sys.executable, '-I', '-B', str(bundle / 'collection_helper.py'), 'collect', str(config)],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    if kind == 'owner' and phase == 'partial_write':
        assert retry.returncode == 2  # An unmarked directory must not be adopted.
        assert not (root / 'owner.json').exists()
        assert not (root / 'recent-72h.sqlite3').exists()
    else:
        assert retry.returncode == 0
        result = json.loads(retry.stdout)
        assert result['status'] == 'partial' and result['changed_files'] == 1
    assert (artifact.read_bytes(), artifact.stat().st_ino) == retained
    assert (source.read_bytes(), source.stat().st_mode, source.stat().st_mtime_ns) == before


def test_exclusive_publication_never_replaces_existing_destination(tmp_path):
    path = tmp_path / 'pricing-profile.json'
    path.write_bytes(b'preserved existing bytes')
    before = path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns
    with pytest.raises(FileExistsError):
        helper.exclusive_json(path, {'synthetic': True})
    assert (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns) == before


@pytest.mark.parametrize('attack', ['permissions', 'symlink', 'unknown_name', 'external_hardlink'])
def test_retained_publication_artifact_validation_stays_strict(setup, attack):
    config, values, source = setup
    helper.collect(config)
    root = Path(values['app_store_root'])
    name = '.publish-pricing-profile.json-' + 'a' * 32 + '.tmp'
    artifact = root / name
    if attack == 'symlink':
        artifact.symlink_to(source)
    elif attack == 'external_hardlink':
        artifact.hardlink_to(source)
    else:
        if attack == 'unknown_name':
            artifact = root / '.publish-arbitrary.tmp'
        artifact.write_bytes(b'{')
        artifact.chmod(0o644 if attack == 'permissions' else 0o600)
    before = source.read_bytes(), source.stat().st_mode, source.stat().st_mtime_ns
    with pytest.raises(ValueError):
        helper.collect(config)
    assert (source.read_bytes(), source.stat().st_mode, source.stat().st_mtime_ns) == before


def test_existing_engine_usage_cost_health_parity(setup, tmp_path):
    config, values, path = setup
    helper.collect(config)
    reference = helper.UsageService(helper.UsageStore(tmp_path / 'reference.sqlite3'), path.parent)
    with patch.object(reference, '_metadata_index', return_value={}):
        expected = reference.refresh()
    actual = snapshot(values)
    assert actual['stats'] == expected['stats']
    for key in ('input_tokens', 'output_tokens', 'total_tokens', 'estimated_cost', 'quality', 'quality_reasons', 'health'):
        observed, reference_value = actual['conversations'][0][key], expected['conversations'][0][key]
        if key == 'health':
            observed = {k: v for k, v in observed.items() if k != 'collected_at'}
            reference_value = {k: v for k, v in reference_value.items() if k != 'collected_at'}
        assert observed == reference_value


def test_explicit_metadata_change_updates_without_reparsing_and_deletion_reconciles(setup, tmp_path):
    config, values, path = setup
    metadata = tmp_path / 'explicit.json'
    metadata.write_text(json.dumps({'synthetic-1': {'name': 'Before', 'project': 'Project A'}}))
    rewrite(config, values, metadata_json_sources=[str(metadata)])
    helper.collect(config)
    metadata.write_text(json.dumps({'synthetic-1': {'name': 'After', 'project': 'Project B'}}))
    result = helper.collect(config)
    assert result['changed_files'] == 0
    row = snapshot(values)['conversations'][0]
    assert row['title'] == 'After' and row['project'] == 'Project B'
    metadata.write_text('{}')
    assert helper.collect(config)['changed_files'] == 0
    row = snapshot(values)['conversations'][0]
    assert row['title'] == '' and row['project'] == 'unknown'
    path.unlink()
    assert helper.collect(config)['scanned_files'] == 0
    assert snapshot(values)['conversations'] == []


@pytest.mark.parametrize('attack', ['source_output', 'source_link', 'file_link', 'metadata_link', 'traversal', 'adopt', 'hardlink'])
def test_reject_paths_without_touching_original(setup, tmp_path, attack):
    config, values, path = setup
    original = path.read_bytes()
    if attack == 'source_output':
        rewrite(config, values, app_store_root=str(path.parent / 'output'))
    elif attack == 'source_link':
        alias = tmp_path / 'alias'
        alias.symlink_to(path.parent)
        rewrite(config, values, sessions_root=str(alias))
    elif attack == 'file_link':
        (path.parent / 'linked.jsonl').symlink_to(path)
    elif attack == 'metadata_link':
        alias = tmp_path / 'metadata.json'
        alias.symlink_to(path)
        rewrite(config, values, metadata_json_sources=[str(alias)])
    elif attack == 'traversal':
        rewrite(config, values, app_store_root=str(tmp_path / '..' / 'output'))
    elif attack == 'adopt':
        Path(values['app_store_root']).mkdir(mode=0o700)
    elif attack == 'hardlink':
        helper.collect(config)
        (Path(values['app_store_root']) / 'untrusted').hardlink_to(path)
    if attack == 'file_link':
        assert helper.collect(config)['status'] == 'unavailable'
    else:
        with pytest.raises((ValueError, OSError)):
            helper.collect(config)
    assert path.read_bytes() == original
