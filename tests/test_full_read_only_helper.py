from datetime import UTC,datetime,timedelta
import hashlib,json,runpy,sqlite3,subprocess,sys
from pathlib import Path
import pytest
from agent_usage_insights.service import UsageService
from agent_usage_insights.store import UsageStore
from agent_usage_insights.pricing import PricingProfileStore

ROOT=Path(__file__).parents[1]
H=runpy.run_path(str(ROOT/'native-mac/full_read_only_helper.py'))
T=runpy.run_path(str(ROOT/'tests/test_read_only_helper.py'))


def query(**changes):
    value=dict(period='3h',start=None,end=None,interval_minutes=None,metric='tokens',breakdown='project',series_breakdown='total',project=[],model=[],reasoning=[],search='',sort='total_tokens',direction='desc',page=0,page_size=25,selected_id=None,expanded_ids=[],revision=7,rows_mode='paged',task_quality='all')
    value.update(changes);return value


def fixture(tmp_path):
    config,service,pricing=T['setup'](tmp_path)
    now=datetime.now(UTC);doc=json.loads(config.read_text());doc['evaluation_time']=now.isoformat();config.write_text(json.dumps(doc))
    with sqlite3.connect(service.store.database) as conn:
        raw=json.loads(conn.execute('SELECT payload FROM snapshots').fetchone()[0]);timeline=json.loads(conn.execute('SELECT timeline FROM snapshots').fetchone()[0])
        root=raw['conversations'][0];root['agent_kind']='primary';root['title']='Synthetic parent';root['project']='Atlas'
        root['quality']='partial';root['quality_reasons']=['legacy_partial']
        root['quality_diagnostics']=[{'reason':'legacy_partial','configured_limit':123,'occurrence_count':2,'provenance':{'file':'PRIVATE_PATH_DO_NOT_RETURN'}}]
        root['health']={'version':1,'collected_at':None,'history_scope':'locally_observed_history','recent_calls':{'coverage':'unknown','reasons':['missing_usage_records'],'sample_size':0,'median_total_tokens':None,'trend':'insufficient_data','latest_call_at':None,'crosses_compaction_boundary':None},'compaction':{'coverage':'unknown','reasons':['missing_health_records'],'count':None,'known_count':0,'latest_at':None}}
        child={**root,'id':'synthetic-sub-id','thread_id':'synthetic-sub-thread','title':'Synthetic child','agent_kind':'subagent','parent_thread_id':root['thread_id'],'agent_depth':1,'prompt':'PRIVATE_CONTENT_DO_NOT_RETURN','source_key':'PRIVATE_PATH_DO_NOT_RETURN'}
        raw['conversations'].append(child)
        points=[p for p in timeline if p['id']==root['id']]
        timeline.extend({**p,'id':child['id']} for p in points)
        # Meaningful period selection: the same normalized parent also has old usage.
        timeline.extend({**p,'observed_at':(now-timedelta(hours=6)).isoformat()} for p in points)
        conn.execute('UPDATE snapshots SET payload=?,timeline=?',(json.dumps(raw),json.dumps(timeline)))
    return config,service,pricing,root['id']


@pytest.mark.parametrize('scope', [
    {'project': [], 'model': [], 'reasoning': []},
    {'project': ['Atlas'], 'model': [], 'reasoning': []},
    {'project': ['Absent'], 'model': [], 'reasoning': []},
])
def test_activity_grids_share_the_72_hour_range_and_totals(tmp_path, scope):
    config, _, _, _ = fixture(tmp_path)
    result = H['activity'](config, scope)
    unfiltered = H['activity'](config, {name: [] for name in scope})
    now = datetime.fromisoformat(json.loads(config.read_text())['evaluation_time'])
    assert result['scope'] == scope
    end = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    start = end - timedelta(hours=72)
    full = H['full'](config, query(period='3d', start=start.isoformat(), end=now.isoformat(), **scope))
    assert list(result['grids']) == ['1h', '30m', '15m']
    for resolution, (minutes, expected_count) in {'1h': (60, 72), '30m': (30, 144), '15m': (15, 288)}.items():
        grid = result['grids'][resolution]
        cells = grid['cells']
        assert grid['minutes'] == minutes and len(cells) == expected_count
        assert cells[0]['start'] == full['comparison']['start'] == start.isoformat()
        assert cells[-1]['end'] == end.isoformat()
        current_cell = next(cell for cell in cells if cell['bucket'] == grid['current_bucket'])
        current_start = datetime.fromisoformat(current_cell['start'])
        assert current_start <= now < datetime.fromisoformat(current_cell['end'])
        assert not (current_start.minute % minutes or current_start.second or current_start.microsecond)
        assert all(left['end'] == right['start'] for left, right in zip(cells, cells[1:]))
        assert all(datetime.fromisoformat(cell['end']) - datetime.fromisoformat(cell['start'])
                   == timedelta(minutes=minutes) for cell in cells)
        assert sum(cell['tokens'] or 0 for cell in cells) == full['stats']['total_tokens']
        assert grid['thresholds'] == unfiltered['grids'][resolution]['thresholds']
    assert any(cell['tokens'] is None for cell in result['grids']['1h']['cells'])
    assert any(cell['partial'] for cell in result['grids']['15m']['cells'])
    if scope['project'] == ['Absent']:
        assert {cell['tokens'] for cell in result['grids']['1h']['cells']} == {None, 0}


@pytest.mark.parametrize('now', [datetime(2026, 11, 28, 14, 21, 32, 123456, tzinfo=UTC),
                                 datetime(2026, 11, 28, 14, 15, tzinfo=UTC)])
def test_activity_counts_boundary_once_and_distinguishes_future_cells(tmp_path, now):
    config, service, _, _ = fixture(tmp_path)
    end = datetime(2026, 11, 28, 15, tzinfo=UTC)
    start = end - timedelta(hours=72)
    current_start = end - timedelta(minutes=45)
    document = json.loads(config.read_text())
    document['evaluation_time'] = now.isoformat()
    config.write_text(json.dumps(document))
    with sqlite3.connect(service.store.database) as connection:
        payload, timeline = map(json.loads, connection.execute('SELECT payload,timeline FROM snapshots').fetchone())
        template = payload['conversations'][0]
        project_rows = [dict(template, id=str(i), thread_id=str(i), project=f'Project {i}') for i in range(7)]
        payload['conversations'] = project_rows
        payload.pop('__conversation_metadata', None)
        payload['generated_at'] = now.isoformat()
        timeline = [dict(timeline[0], id=row['id'], observed_at=current_start.isoformat(),
                         input_tokens=i + 1, output_tokens=0)
                    for i, row in enumerate(project_rows)]
        if now > current_start:
            timeline.append(dict(timeline[0], observed_at=now.isoformat()))
        for when, tokens in [(start - timedelta(microseconds=1), 100),
                             (start, 50), (current_start - timedelta(microseconds=1), 3),
                             (now + timedelta(microseconds=1), 200)]:
            timeline.append(dict(timeline[0], observed_at=when.isoformat(), input_tokens=tokens))
        connection.execute('UPDATE snapshots SET payload=?,timeline=?', (json.dumps(payload), json.dumps(timeline)))
    grid = H['activity'](config, {'project': [], 'model': [], 'reasoning': []})['grids']['15m']
    cells = grid['cells']
    assert len(cells) == 288
    assert cells[0]['start'] == start.isoformat() and cells[0]['tokens'] == 50
    assert cells[-1]['end'] == end.isoformat()
    assert grid['current_bucket'] == cells[-3]['start'] == current_start.isoformat()
    assert cells[-4]['tokens'] == 3
    assert cells[-3]['tokens'] == (29 if now > current_start else 28)
    assert cells[-3]['partial'] and not any(cell['partial'] for cell in cells[:-3])
    assert all(cell['tokens'] is None and not cell['partial'] for cell in cells[-2:])


def test_activity_projects_hook_reasoning_with_its_own_scale_and_coverage(tmp_path):
    config, service, _, root = fixture(tmp_path)
    now = datetime(2026, 11, 28, 14, 21, tzinfo=UTC)
    document = json.loads(config.read_text())
    document['evaluation_time'] = now.isoformat()
    config.write_text(json.dumps(document))
    with sqlite3.connect(service.store.database) as connection:
        payload, timeline = map(json.loads, connection.execute('SELECT payload,timeline FROM snapshots').fetchone())
        payload.update(usage_source='codex-hook', generated_at=now.isoformat())
        payload.pop('__conversation_metadata', None)
        template = dict(timeline[0], id=root, input_tokens=100, output_tokens=40)
        template.pop('reasoning_tokens', None)
        missing = dict(template, observed_at=(now - timedelta(hours=2)).isoformat())
        zero = dict(template, observed_at=(now - timedelta(hours=1)).isoformat(), reasoning_tokens=0)
        current = dict(template, observed_at=now.isoformat(), reasoning_tokens=12)
        child = dict(current, id='synthetic-sub-id', reasoning_tokens=20)
        connection.execute('UPDATE snapshots SET payload=?,timeline=?',
                           (json.dumps(payload), json.dumps([missing, zero, current, child])))

    grids = H['activity'](config, {'project': [], 'model': [], 'reasoning': []})['grids']
    for grid in grids.values():
        observed = [cell for cell in grid['cells'] if cell['tokens'] is not None]
        assert [cell['tokens'] for cell in observed] == [140, 140, 280]
        assert [cell['reasoning_tokens'] for cell in observed] == [None, 0, 32]
        assert observed[-1]['bucket'] == grid['current_bucket']
        assert grid['thresholds'] == [70, 140, 210]
        assert grid['reasoning_thresholds'] == [8, 16, 24]
        assert all(cell['reasoning_tokens'] is None for cell in grid['cells'] if cell['tokens'] is None)


def test_native_full_can_show_subtasks_directly_below_their_parent(tmp_path):
    config, _, _, root = fixture(tmp_path)
    old = H['full'](config, query())
    new = H['full'](config, query(include_subtasks=True))
    ids = [row['id'] for row in new['tasks']]
    assert ids[ids.index(root) + 1] == 'synthetic-sub-id'
    assert 'synthetic-sub-id' not in [row['id'] for row in old['tasks']]
    assert new['effective_query']['include_subtasks'] is True
    assert new['paging']['matching_groups'] == old['paging']['matching_groups']
    assert new['stats'] == old['stats']
    with pytest.raises(ValueError, match='invalid SUB display option'):
        H['query_record'](query(include_subtasks='true'))


@pytest.mark.parametrize('period',['3h','12h','3d','90d'])
@pytest.mark.parametrize('metric',['tokens','cost'])
@pytest.mark.parametrize('project',[[],['Atlas']])
def test_full_web_parity_filters_period_metric_parent_sub_and_details(tmp_path,period,metric,project):
    config,service,pricing,root=fixture(tmp_path)
    q=query(period=period,metric=metric,project=project,series_breakdown='model_reasoning',expanded_ids=[root],selected_id=root)
    result=H['full'](config,q);c=result['comparison']
    filters={k:q[k] for k in ('period','metric','breakdown','series_breakdown','project','model','reasoning','sort','direction')}
    expected=service.snapshot(**filters,start=c['start'],end=c['end'],limit='all',include_breakdown_variants=True)
    assert result['snapshot_id']==expected['snapshot_id'] and result['generated_at']==expected['generated_at']
    assert result['stats']==expected['stats'] and result['series']==expected['series']
    assert result['series_groups']==expected['series_groups']
    assert result['breakdown_variants']=={
        dimension:{'groups':sorted(groups, key=lambda group: (-group['tokens'], group['label'])),'truncated':False}
        for dimension,groups in expected['breakdown_variants'].items()
    }
    assert result['breakdown']==result['breakdown_variants'][q['breakdown']]['groups']
    assert result['comparison']['query_revision']==7 and result['effective_query']==q
    assert result['tasks']==[H['task'](r) for r in expected['conversations']]
    assert result['detail']['group_aggregate'] and result['detail']['usage_characteristics']['aggregate_scope']=='inclusive_parent_and_subagents'
    assert result['detail']['health']['recent_calls']['median_total_tokens'] is None
    assert result['detail']['health']['recent_calls']['coverage']=='unknown'
    assert not result['diagnostics']['recent_call_median_available']
    assert 0<=result['stats']['pricing_coverage']<=1
    if not project:assert result['stats']['cost_partial']
    assert 'PRIVATE_' not in json.dumps(result)


def test_recent_median_available_across_matching_pages_but_respects_search(tmp_path, monkeypatch):
    config, _, _, root = fixture(tmp_path)
    original_filter = H['SnapshotProjection']._filter

    def measured(projection, *args, **kwargs):
        result = original_filter(projection, *args, **kwargs)
        for row in result['conversations']:
            if row['id'] == root:
                row['health']['recent_calls']['median_total_tokens'] = 125
        return result

    monkeypatch.setattr(H['SnapshotProjection'], '_filter', measured)
    result = H['full'](config, query(page=2))
    assert not result['tasks'] and result['diagnostics']['recent_call_median_available']
    result = H['full'](config, query(search='no-matching-conversation'))
    assert not result['tasks'] and not result['diagnostics']['recent_call_median_available']


def test_sql_read_only_and_input_bytes_modes_unchanged_without_initialization(tmp_path,monkeypatch):
    config,service,pricing,root=fixture(tmp_path)
    before={p:(p.read_bytes(),p.stat().st_mode) for p in (config,pricing,service.store.database)}
    monkeypatch.setattr(UsageStore,'__init__',lambda *a:pytest.fail('store initialization'))
    monkeypatch.setattr(PricingProfileStore,'__init__',lambda *a:pytest.fail('profile initialization'))
    monkeypatch.setattr(UsageService,'refresh',lambda *a:pytest.fail('collection'))
    monkeypatch.setattr(UsageService,'_metadata_index',lambda *a:pytest.fail('source metadata'))
    result=H['full'](config,query())
    assert result['tasks']
    for p,state in before.items():assert (p.read_bytes(),p.stat().st_mode)==state


@pytest.mark.parametrize('change',[{'start':4,'end':'bad'},{'start':'2026-01-01','end':'2026-01-02'},
    {'start':'2025-01-01T00:00:00Z','end':'2026-01-01T00:00:00Z'},
    {'start':'2026-01-01T00:00:00Z','end':'2026-01-01T00:00:00Z'},
    {'start':'2026-01-01T00:00:00Z','end':'2026-04-01T00:00:00Z','interval_minutes':1},
    {'page_size':10000},{'revision':True},{'model':['x'*161]},{'selected_id':'x'*161},{'sort':'source_key'},
    {'project':['x']*101},{'path':'forbidden'},{'period':[]},{'interval_minutes':True}])
def test_invalid_typed_queries_and_custom_bucket_bounds(tmp_path,change):
    config,*_=fixture(tmp_path)
    with pytest.raises((ValueError,TypeError)):H['full'](config,query(**change))


def test_paging_search_sub_expansion_and_selected_detail_do_not_reprice_summary(tmp_path):
    config,service,pricing,root=fixture(tmp_path)
    normal=H['full'](config,query())
    assert all(not r.get('group_root_thread_id') for r in normal['tasks'])
    searched=H['full'](config,query(search='Synthetic child',expanded_ids=[root],selected_id='synthetic-sub-id'))
    assert searched['paging']['matching_groups']==1 and len(searched['tasks'])==2
    assert searched['detail']['agent_kind']=='subagent'
    assert searched['stats']==normal['stats']
    empty=H['full'](config,query(page=1,selected_id=root))
    assert not empty['tasks'] and empty['detail']['id']==root and empty['stats']==normal['stats']


def test_bounded_inventory_and_children_are_explicit_and_privacy_allowlist(tmp_path):
    config,service,pricing,root=fixture(tmp_path)
    with sqlite3.connect(service.store.database) as conn:
        raw=json.loads(conn.execute('SELECT payload FROM snapshots').fetchone()[0]);timeline=json.loads(conn.execute('SELECT timeline FROM snapshots').fetchone()[0])
        raw['filter_options']['models']=['synthetic-model-'+str(i) for i in range(2000)]
        child=raw['conversations'][-1];points=[p for p in timeline if p['id']==child['id']]
        for i in range(230):
            row={**child,'id':f'child-{i}','thread_id':f'child-thread-{i}'};raw['conversations'].append(row)
            timeline.extend({**p,'id':row['id']} for p in points)
        conn.execute('UPDATE snapshots SET payload=?,timeline=?',(json.dumps(raw),json.dumps(timeline)))
    result=H['full'](config,query(expanded_ids=[root]))
    assert result['paging']['inventories_truncated'] and result['paging']['children_omitted']>0
    assert len(result['tasks'])==200 and len(result['filter_options']['models'])==256
    assert all(len(frame)<=512*1024 for frame in H['encode_frames'](result))
    complete=H['full'](config,query(rows_mode='all',expanded_ids=[root]))
    assert len(complete['tasks'])>200 and complete['paging']['children_omitted']==0
    assert len(complete['color_models'])>=2000
    child=subprocess.run([sys.executable,'-B',str(ROOT/'native-mac/full_read_only_helper.py'),'snapshot',str(config),json.dumps(query(rows_mode='all',expanded_ids=[root]))],capture_output=True)
    assert child.returncode==0
    frames=[json.loads(line) for line in child.stdout.splitlines()]
    assert {frame['series_dimension']:frame['series_groups'] for frame in frames if frame['kind']=='series'}==complete['series_variants']
    assert set(complete['series_variants'])=={'model','model_reasoning','project'}
    assert frames[-1]['task_count']==len(complete['tasks'])
    assert all(len(line)+1<=512*1024 for line in child.stdout.splitlines())
    assert all(frame['snapshot_id']==complete['snapshot_id'] for frame in frames)



def test_compatibility_reason_map_is_bounded_numeric_allowlist():
    result=H['pick']({'status':'review_needed','unknown_reasons':{'invalid_envelope':2},'private':'discard'},H['COMPATIBILITY'])
    assert result=={'status':'review_needed','unknown_reasons':{'invalid_envelope':2}}
    with pytest.raises(ValueError):H['pick']({'unknown_reasons':{'bad':'PRIVATE'}},H['COMPATIBILITY'])


def test_full_cli_failure_is_fixed_and_private(tmp_path):
    config=tmp_path/'PRIVATE_PATH_DO_NOT_PRINT';config.write_text('{}')
    child=subprocess.run([sys.executable,'-B',str(ROOT/'native-mac/full_read_only_helper.py'),'snapshot',str(config),json.dumps(query())],capture_output=True,text=True)
    assert child.returncode==2 and not child.stdout and child.stderr.strip()=='read-only-helper: unavailable'


def test_full_palette_recency_uses_normalized_model_ids(tmp_path):
    config,service,pricing,root=fixture(tmp_path)
    with sqlite3.connect(service.store.database) as conn:
        raw=json.loads(conn.execute('SELECT payload FROM snapshots').fetchone()[0])
        raw['filter_options']['models']=[' GPT-6.1-TERRA ']
        conn.execute('UPDATE snapshots SET payload=?',(json.dumps(raw),))
    options=H['full'](config,query())['filter_options']
    assert options['model_last_used_at']['gpt-6.1-terra'] is not None


def test_diagnostics_own_counts_unknown_health_and_canonical_pricing_without_history_claim(tmp_path):
    config,service,pricing,root=fixture(tmp_path)
    before={p:(p.read_bytes(),p.stat().st_mode) for p in (service.store.database,pricing)}
    result=H['full'](config,query())
    reason=next(r for r in result['diagnostics']['reasons'] if r['reason']=='legacy_partial')
    assert reason==dict(reason='legacy_partial',conversations=2,occurrence_count=4,configured_limits=[123])
    assert result['diagnostics']['health']['recent_calls']['unknown']>=2
    assert result['diagnostics']['health']['recent_calls']['with_evidence'] == 0
    assert result['diagnostics']['format_scope']=='saved_snapshot_only'
    assert result['diagnostics']['live_scan_available'] is False
    profile=H['validate_profile'](json.loads(pricing.read_text()))
    displayed=result['pricing_profile']
    assert displayed['profile_version']==profile.profile_version and displayed['effective_from']==profile.effective_from
    assert displayed['source']=='configured-local-profile' and displayed['history_status']=='unavailable'
    assert displayed['provenance']=='Configured local profile; retrieval and history not established'
    assert displayed['model_rates']==[dict(model=m,input=r.input,cached_input=r.cached_input,cache_write=r.cache_write,output=r.output) for m,r in sorted(profile.rates.items())]
    assert 'PRIVATE_' not in json.dumps(result)
    for p,state in before.items():assert (p.read_bytes(),p.stat().st_mode)==state


def test_diagnostics_distinguishes_observed_empty_and_unobserved_health(tmp_path):
    config, service, _, root = fixture(tmp_path)
    scan = {'status': 'review_needed', 'known_envelope_count': 0, 'unknown_envelope_count': 2,
            'last_scan_at': '2026-12-12T00:00:00+00:00'}
    with sqlite3.connect(service.store.database) as conn:
        payload = json.loads(conn.execute('SELECT payload FROM snapshots').fetchone()[0])
        payload['compatibility'] = scan
        parent = next(row for row in payload['conversations'] if row['id'] == root)
        for row in payload['conversations']:
            if row is not parent:
                row.pop('health', None)
        health = parent['health']
        health['recent_calls'].update(coverage='partial', sample_size=2)
        health['compaction'].update(coverage='complete', count=0)
        health['descendants_compaction'] = {'coverage': 'partial', 'known_count': 0, 'count': None}
        conn.execute('UPDATE snapshots SET payload=?', (json.dumps(payload),))

    counts = H['full'](config, query(project=['Atlas']))['diagnostics']['health']
    assert (counts['recent_calls']['with_evidence'], counts['recent_calls']['confirmed_zero']) == (1, 0)
    assert (counts['compaction']['with_evidence'], counts['compaction']['confirmed_zero']) == (1, 1)
    assert counts['descendants_compaction']['partial'] == 1
    assert counts['descendants_compaction']['with_evidence'] == 0
    excluded = H['full'](config, query(project=['Absent']))['diagnostics']['health']
    assert all(item['with_evidence'] == 0 for item in excluded.values())
    web = service.snapshot(period='3h', project=['Atlas'], limit='25')
    assert web['health_observations'] == counts
    assert web['saved_compatibility'] == scan
    assert web['compatibility']['status'] == 'unchecked'
    assert service.snapshot(period='3h', project=['Absent'])['health_observations'] == excluded


def test_all_is_atomic_complete_roots_with_current_sub_expansion_not_forced(tmp_path):
    config,service,pricing,root=fixture(tmp_path)
    collapsed=H['full'](config,query(rows_mode='all'))
    expanded=H['full'](config,query(rows_mode='all',expanded_ids=[root]))
    assert collapsed['effective_query']['expanded_ids']==[]
    assert len(expanded['tasks'])==len(collapsed['tasks'])+1
    c=expanded['comparison']
    web=service.snapshot(period='3h',start=c['start'],end=c['end'],limit='all')
    assert expanded['tasks']==[H['task'](r) for r in web['conversations']]
    assert expanded['paging']['children_omitted']==0
    partial=H['full'](config,query(task_quality='partial',rows_mode='all',expanded_ids=[root]))
    assert partial['stats']==collapsed['stats']
    assert partial['tasks'] and all(r['quality']=='partial' for r in partial['tasks'])


def test_all_limits_are_distinct_failures_and_paged_recovery_keeps_expansion(tmp_path,monkeypatch):
    config,service,pricing,root=fixture(tmp_path)
    namespace=H['full'].__globals__
    monkeypatch.setitem(namespace,'MAX_TRANSPORT_BYTES',1)
    with pytest.raises(H['AllUnavailable']) as error:H['full'](config,query(rows_mode='all',expanded_ids=[root]))
    assert error.value.code==4
    monkeypatch.setitem(namespace,'MAX_TRANSPORT_BYTES',128*1024*1024)
    monkeypatch.setitem(namespace,'MAX_REPLY_BYTES',1)
    with pytest.raises(H['AllUnavailable']) as error:H['full'](config,query(rows_mode='all'))
    assert error.value.code==4
    monkeypatch.setitem(namespace,'MAX_REPLY_BYTES',512*1024)
    recovered=H['full'](config,query(expanded_ids=[root]))
    assert len(recovered['tasks'])>=2 and recovered['effective_query']['expanded_ids']==[root]


@pytest.mark.parametrize('change',[{'rows_mode':'unbounded'},{'rows_mode':'all','page':1},{'task_quality':'unknown'}])
def test_invalid_all_quality_contract(tmp_path,change):
    config,*_=fixture(tmp_path)
    with pytest.raises(ValueError):H['full'](config,query(**change))


def test_prior_query_compatibility_defaults_remain_paged_all_quality(tmp_path):
    config,*_=fixture(tmp_path)
    old=query();old.pop('rows_mode');old.pop('task_quality')
    assert H['full'](config,old)['effective_query']==query()


def test_complete_large_all_frames_one_collection_and_model_recency(tmp_path,monkeypatch):
    config,service,pricing,root=fixture(tmp_path)
    with sqlite3.connect(service.store.database) as conn:
        raw=json.loads(conn.execute('SELECT payload FROM snapshots').fetchone()[0]);timeline=json.loads(conn.execute('SELECT timeline FROM snapshots').fetchone()[0])
        seed=raw['conversations'][0];points=[p for p in timeline if p['id']==root]
        for i in range(700):
            row={**seed,'id':f'large-root-{i}','thread_id':f'large-thread-{i}','model':f'synthetic-model-{i:04d}','title':f'Synthetic {i} '+('x'*400)}
            raw['conversations'].append(row);timeline.extend({**p,'id':row['id'],'model':row['model']} for p in points)
        raw['filter_options']['models']=[r['model'] for r in raw['conversations']]
        conn.execute('UPDATE snapshots SET payload=?,timeline=?',(json.dumps(raw),json.dumps(timeline)))
    namespace=H['full'].__globals__;read=namespace['read_snapshot'];calls=[]
    monkeypatch.setitem(namespace,'read_snapshot',lambda path:(calls.append(path),read(path))[1])
    result=H['full'](config,query(rows_mode='all',expanded_ids=[root],series_breakdown='model'))
    assert len(calls)==1 and len(result['tasks'])>700
    assert len(result['filter_options']['models'])==256 and len(result['color_models'])>700
    identity=next(m for m in result['color_models'] if m['model']=='synthetic-model-0699')
    assert identity['last_used_at'] is not None
    frames=list(H['encode_frames'](result));assert sum(map(len,frames))>512*1024
    decoded=[json.loads(frame) for frame in frames]
    assert decoded[-1]['kind']=='complete' and decoded[-1]['task_count']==len(result['tasks'])
    assert [r['id'] for f in decoded for r in f.get('tasks',[])]==[r['id'] for r in result['tasks']]
    assert decoded[0]['snapshot']['breakdown']==[]
    for dimension,variant in result['breakdown_variants'].items():
        chunks=[f for f in decoded if f.get('breakdown_dimension')==dimension]
        assert chunks and {f['breakdown_truncated'] for f in chunks}=={variant['truncated']}
        assert {f['breakdown_size'] for f in chunks}=={len(variant['groups'])}
        assert [g for f in chunks for g in f['breakdown_groups']]==variant['groups']
    assert result['breakdown_variants']['model']['truncated']
    assert len(result['breakdown_variants']['model']['groups'])==256
    assert not result['breakdown_variants']['project']['truncated']
    assert all(f['snapshot_id']==result['snapshot_id'] and f['revision']==7 for f in decoded)
    assert [f['sequence'] for f in decoded]==list(range(len(decoded)))
    assert all(len(frame)<=512*1024 for frame in frames)
    assert 'PRIVATE_' not in b''.join(frames).decode()
