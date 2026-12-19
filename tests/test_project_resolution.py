"""Synthetic owner-project inheritance; no real metadata or source access."""
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import runpy
import sqlite3

import pytest

from agent_usage_insights.service import _resolve_project_metadata
from agent_usage_insights.pricing import BUNDLED_PRICING_PROFILE
from test_backend import records, service, usage, write_session


def owner(thread, parent=None, project=None):
    return dict(id=thread, thread_id=thread, parent_thread_id=parent,
                agent_kind='subagent' if parent else 'primary', project=project or f'cwd-{thread}')


def test_explicit_multilevel_unknown_legacy_and_missing_parent():
    rows = [owner('root'), owner('child', 'root'), owner('grandchild', 'child'),
            owner('other', 'root'), owner('other-child', 'other'),
            owner('orphan', 'missing'), owner('legacy', 'root', 'old-label'), owner('standalone', project='ee-project')]
    identity = {row['thread_id']: {'project': row['project'], '_project_origin': 'cwd'} for row in rows}
    identity['root'] = dict(project='Named Project', _project_origin='explicit')
    identity['other'] = dict(project='Different Project', _project_origin='explicit')
    identity.pop('legacy')
    result = _resolve_project_metadata(rows, identity)
    assert [r['project'] for r in result] == ['Named Project'] * 3 + ['Different Project'] * 2 + ['cwd-orphan', 'old-label', 'ee-project']
    assert all('_project_origin' not in r for r in result)
    assert rows[1]['project'] == 'cwd-child'


@pytest.mark.parametrize('parents', [dict(a='a'), dict(a='b', b='a'), dict(a='b', b='c', c='b')])
def test_cycle_and_tails_keep_each_own_fallback(parents):
    rows = [owner(k, p) for k, p in parents.items()]
    identity = {r['thread_id']: dict(project=r['project'], _project_origin='cwd') for r in rows}
    assert [r['project'] for r in _resolve_project_metadata(rows, identity)] == [r['project'] for r in rows]


def test_deep_chain_is_iterative_and_ambiguous_parent_is_not_guessed():
    rows = [owner(str(i), str(i-1) if i else None) for i in range(3000)]
    identity = {r['thread_id']: dict(project=r['project'], _project_origin='cwd') for r in rows}
    assert _resolve_project_metadata(rows, identity)[-1]['project'] == 'cwd-0'
    assert _resolve_project_metadata([owner('p'), owner('p', project='different'), owner('c', 'p')],
                                     {'c': dict(project='child-cwd', _project_origin='cwd')})[-1]['project'] == 'child-cwd'


def setup_group(tmp_path):
    app, root = service(tmp_path)
    for thread, model, tokens in [('parent', 'gpt-5.6-sol', (10, 5)), ('child', 'gpt-6-astra', (20, 8)), ('other', 'gpt-5.6-sol', (3, 2))]:
        source = records(thread=thread, model=model, totals=[usage(*tokens)])
        for record in source:
            record['timestamp'] = (datetime.now(UTC) - timedelta(minutes=30)).isoformat()
        if thread != 'parent':
            source[0]['payload']['source'] = {'subagent': {'thread_spawn': {'parent_thread_id': 'parent', 'depth': 1}}}
        write_session(root, f'{thread}.jsonl', source)
    metadata = {'threads': {'parent': {'project': 'Named Project'}, 'child': {'cwd': '/synthetic/ee-directory'}, 'other': {'project': 'Other Project'}}}
    path = root.parent/'metadata.json'; path.write_text(json.dumps(metadata))
    return app, path, metadata


def test_collection_web_filters_series_totals_and_saved_readonly_projection(tmp_path, monkeypatch):
    app, path, metadata = setup_group(tmp_path)
    published = app.refresh()
    saved = app.store.latest_snapshot()
    projects = {r['thread_id']: r['project'] for r in saved['conversations']}
    assert projects == dict(parent='Named Project', child='Named Project', other='Other Project')
    common = dict(period='3h', breakdown='project', series_breakdown='project', limit='all')
    web = app.snapshot(**common)
    assert {r['key']: r['tokens'] for r in web['breakdown']} == {'Named Project': 43, 'Other Project': 5}
    assert web['stats']['total_tokens'] == published['stats']['total_tokens'] == 48
    assert web['filter_options']['projects'] == ['Named Project', 'Other Project']
    assert {r['label']: sum(p['tokens'] for p in r['points']) for r in web['series_groups']} == {'Named Project': 43, 'Other Project': 5}
    parent = next(r for r in web['conversations'] if r['thread_id'] == 'parent')
    assert parent['own_total_tokens'] == 15 and parent['total_tokens'] == 48
    scoped = app.snapshot(**common, project=['Named Project'])
    assert scoped['stats']['total_tokens'] == 43
    # Parent excluded by a model filter still supplies Project before filtering.
    assert app.snapshot(**common, model=['gpt-6-astra'])['conversations'][0]['project'] == 'Named Project'
    projection = runpy.run_path(str(Path(__file__).parents[1]/'native-mac/read_only_helper.py'))['SnapshotProjection']()
    monkeypatch.setattr(type(app), '_metadata_index', lambda *a: pytest.fail('readonly metadata access'))
    readonly = projection._filter(saved, BUNDLED_PRICING_PROFILE, **common)
    assert readonly['breakdown'] == web['breakdown'] and readonly['stats'] == web['stats']
    assert '_project_origin' not in json.dumps(web) and '_project_origin' not in json.dumps(saved)


def test_immediate_metadata_rename_and_normal_full_publication_without_source_reparse(tmp_path, monkeypatch):
    app, path, metadata = setup_group(tmp_path)
    app.refresh()
    before = app.snapshot(period='3h', breakdown='project')
    metadata['threads']['parent']['project'] = 'Renamed Project'; path.write_text(json.dumps(metadata))
    after = app.snapshot(period='3h', breakdown='project')
    assert {r['key'] for r in after['breakdown']} == {'Renamed Project', 'Other Project'}
    assert after['stats'] == before['stats']
    monkeypatch.setattr('agent_usage_insights.service.session_and_health_from_jsonl', lambda *a, **k: pytest.fail('unchanged source reparse'))
    app.refresh()
    assert {r['project'] for r in app.store.latest_snapshot()['conversations']} == {'Renamed Project', 'Other Project'}


def test_fresh_rollout_only_sub_inherits_without_persisted_origin_schema(tmp_path):
    app, root = service(tmp_path)
    for thread, cwd, parent in [('p', '/synthetic/root-directory', None), ('c', '/synthetic/child-directory', 'p')]:
        source = records(thread=thread)
        source[0]['payload']['cwd'] = source[1]['payload']['cwd'] = cwd
        if parent: source[0]['payload']['source'] = {'subagent': {'thread_spawn': {'parent_thread_id': parent}}}
        write_session(root, f'{thread}.jsonl', source)
    app.refresh()
    assert {r['project'] for r in app.store.latest_snapshot()['conversations']} == {'root-directory'}


def test_desktop_assignment_even_if_thread_missing_from_state_table(tmp_path, monkeypatch):
    home = tmp_path/'.codex'; home.mkdir(); monkeypatch.setenv('CODEX_HOME', str(home))
    from agent_usage_insights.service import UsageService
    from agent_usage_insights.store import UsageStore
    app = UsageService(UsageStore(tmp_path/'usage.sqlite3'), home/'sessions')
    with sqlite3.connect(home/'state_5.sqlite') as conn:
        conn.executescript('CREATE TABLE projects(id TEXT,name TEXT); CREATE TABLE threads(id TEXT,name TEXT,project_id TEXT,cwd TEXT);')
        conn.execute("INSERT INTO threads VALUES('parent','Parent',NULL,'/synthetic/root')")
    (home/'.codex-global-state.json').write_text(json.dumps({'thread-project-assignments': {'child': {'projectId': 'different'}}, 'local-projects': {'different': {'name': 'Explicit Child Project'}}}))
    identity = app._metadata_index()
    assert identity['child'] == dict(project='Explicit Child Project', _project_origin='explicit')
    result = _resolve_project_metadata([owner('parent'), owner('child', 'parent')], identity)
    assert result[-1]['project'] == 'Explicit Child Project'


def test_desktop_parent_assignment_and_child_state_cwd_overlay_end_to_end(tmp_path, monkeypatch):
    app, _, _ = setup_group(tmp_path)
    monkeypatch.setenv('CODEX_HOME', str(tmp_path))
    with sqlite3.connect(tmp_path/'state_5.sqlite') as conn:
        conn.executescript('CREATE TABLE projects(id TEXT,name TEXT); CREATE TABLE threads(id TEXT,name TEXT,project_id TEXT,cwd TEXT);')
        conn.execute("INSERT INTO projects VALUES('other-project','Other Project')")
        conn.executemany('INSERT INTO threads VALUES(?,?,?,?)', [
            ('parent', 'Parent', None, '/synthetic/ee-directory'),
            ('child', 'Child', None, '/synthetic/ee-directory'),
            ('other', 'Explicit child', 'other-project', '/synthetic/ee-directory')])
    state = {'thread-project-assignments': {'parent': {'projectId': 'named'}}, 'local-projects': {'named': {'name': 'Desktop Project'}}}
    path = tmp_path/'.codex-global-state.json';path.write_text(json.dumps(state))
    app.refresh()
    common = dict(period='3h', breakdown='project', limit='all')
    result = app.snapshot(**common)
    assert {r['key']: r['tokens'] for r in result['breakdown']} == {'Desktop Project': 43, 'Other Project': 5}
    state['local-projects']['named']['name'] = 'Renamed Desktop';path.write_text(json.dumps(state))
    result = app.snapshot(**common, model=['gpt-6-astra'])
    assert result['conversations'][0]['project'] == 'Renamed Desktop'
    assert result['stats']['total_tokens'] == 28
