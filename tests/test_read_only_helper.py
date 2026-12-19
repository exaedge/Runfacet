from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
from unittest.mock import patch

import pytest
from agent_usage_insights.service import UsageService
from agent_usage_insights.store import UsageStore
from agent_usage_insights.pricing import BUNDLED_PRICING_PROFILE, PricingProfileStore, profile_document

ROOT = Path(__file__).parents[1]
H = runpy.run_path(str(ROOT/'native-mac/read_only_helper.py'))
FIXTURE = runpy.run_path(str(ROOT/'native-mac/synthetic_helper.py'))['write_fixture']


def setup(tmp_path):
    source=tmp_path/'sessions';FIXTURE(source, datetime.now(UTC))
    database=tmp_path/'usage.sqlite3'
    service=UsageService(UsageStore(database),source)
    service.refresh()
    # Closed synthetic fixture uses rollback journal; dedicated WAL test keeps
    # an actual writer connection alive with existing sidecars.
    with sqlite3.connect(database) as conn:conn.execute('PRAGMA journal_mode=DELETE')
    pricing=tmp_path/'pricing.json';pricing.write_text(json.dumps(profile_document(BUNDLED_PRICING_PROFILE)))
    config=tmp_path/'config.json';config.write_text(json.dumps(dict(database=str(database),pricing_profile=str(pricing))));config.chmod(0o600)
    return config,service,pricing


def run(config):return H['compact'](config)


def test_reuses_filter_with_no_init_scan_metadata_or_chmod(tmp_path, monkeypatch):
    config,service,pricing=setup(tmp_path)
    before={p:(p.read_bytes(),p.stat().st_mode) for p in (config,pricing,service.store.database)}
    expected=service.snapshot(period='3h',metric='tokens',breakdown='project',series_breakdown='project')
    monkeypatch.setattr(UsageStore,'__init__',lambda *args: pytest.fail('store init'))
    monkeypatch.setattr(PricingProfileStore,'__init__',lambda *args: pytest.fail('pricing init/fallback'))
    monkeypatch.setattr(UsageService,'refresh',lambda *args: pytest.fail('scan'))
    monkeypatch.setattr(UsageService,'_metadata_index',lambda *args: pytest.fail('metadata lookup'))
    monkeypatch.setattr(H['os'],'chmod',lambda *args: pytest.fail('permission mutation'))
    result=run(config)
    assert result['snapshot_id']==expected['snapshot_id']
    assert result['stats']['total_tokens']==83500
    assert result['stats']['estimated_cost']==expected['stats']['estimated_cost']==0.0648025
    assert result['priced_coverage']==expected['priced_coverage']
    assert result['breakdown']==[{k:row[k] for k in ('key','label','tokens')} for row in expected['breakdown'][:3]]
    assert result['comparison']['profile_digest'] and result['comparison']['profile_version']
    assert result['usage_source']=='session-jsonl'
    assert set(result)=={'snapshot_id','generated_at','usage_source','source_status','currency','priced_coverage','stats','breakdown','series_breakdown','series_groups','filter_options','comparison'}
    assert len(json.dumps(result).encode())<16384
    for p,value in before.items():assert (p.read_bytes(),p.stat().st_mode)==value


@pytest.mark.parametrize('source, expected', [('codex-hook', 'codex-hook'), ('unknown-source', None)])
def test_compact_reports_only_the_saved_snapshot_source(tmp_path, source, expected):
    config, service, _ = setup(tmp_path)
    with sqlite3.connect(service.store.database) as conn:
        raw = json.loads(conn.execute('SELECT payload FROM snapshots').fetchone()[0])
        raw['usage_source'] = source
        conn.execute('UPDATE snapshots SET payload=?', (json.dumps(raw),))

    assert run(config).get('usage_source') == expected


def test_aligned_range_and_large_project_lists_are_trimmed(tmp_path):
    config,service,pricing=setup(tmp_path)
    conn=sqlite3.connect(service.store.database)
    raw=json.loads(conn.execute('SELECT payload FROM snapshots').fetchone()[0])
    raw['filter_options']['models']=['unnecessary-model-'+str(i) for i in range(3000)]
    raw['filter_options']['reasoning']=['unnecessary']*3000
    # Large normalized metadata population must not expand Compact IPC lists.
    row=raw['conversations'][0]
    raw['conversations'].extend([{**row,'id':'extra-'+str(i),'project':'project-'+str(i)} for i in range(300)])
    conn.execute('UPDATE snapshots SET payload=?',(json.dumps(raw),));conn.commit();conn.close()
    stamp=datetime.now(UTC);data=json.loads(config.read_text());data['evaluation_time']=stamp.isoformat();config.write_text(json.dumps(data))
    result=run(config)
    assert result['comparison']['end']==stamp.isoformat()
    assert result['comparison']['start']==(stamp-timedelta(hours=3)).isoformat()
    assert len(result['breakdown'])<=3 and result['filter_options']=={'projects':[],'models':[]}
    assert len(json.dumps(result).encode())<16384


def test_wal_committed_view_and_concurrent_uncommitted_writer(tmp_path):
    config,service,pricing=setup(tmp_path)
    conn=sqlite3.connect(service.store.database)
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('BEGIN IMMEDIATE')
    original=conn.execute('SELECT snapshot_id FROM snapshots').fetchone()[0]
    # A writer's uncommitted row must not replace the previous committed view.
    conn.execute("UPDATE snapshots SET snapshot_id='not-committed'")
    assert run(config)['snapshot_id']==original
    conn.rollback()
    raw=json.loads(conn.execute('SELECT payload FROM snapshots').fetchone()[0]);raw['snapshot_id']='committed-wal'
    conn.execute('UPDATE snapshots SET payload=?',(json.dumps(raw),));conn.commit()
    assert run(config)['snapshot_id']=='committed-wal'
    conn.close()


@pytest.mark.parametrize('case',['missing_db','empty','invalid_pricing','missing_pricing','unsafe_config','unsafe_wal','unsafe_shm','oversize','locked','symlink'])
def test_fail_closed_inputs_without_creation_or_fallback(tmp_path,case):
    config,service,pricing=setup(tmp_path);db=service.store.database
    if case=='missing_db':db.unlink()
    elif case=='empty':
        with sqlite3.connect(db) as conn:conn.execute('DELETE FROM snapshots')
    elif case=='invalid_pricing':pricing.write_text('{}')
    elif case=='missing_pricing':pricing.unlink()
    elif case=='unsafe_config':config.chmod(0o644)
    elif case in ('unsafe_wal','unsafe_shm'):
        suffix='-wal' if case=='unsafe_wal' else '-shm'
        db.with_name(db.name+suffix).symlink_to(tmp_path/'absent-sidecar')
    elif case=='oversize':
        with sqlite3.connect(db) as conn:conn.execute('UPDATE snapshots SET payload=?',('x'*(H['MAX_SNAPSHOT_BYTES']+1),))
    elif case=='symlink':
        link=tmp_path/'link';link.symlink_to(pricing);data=json.loads(config.read_text());data['pricing_profile']=str(link);config.write_text(json.dumps(data))
    lock=None
    if case=='locked':
        lock=sqlite3.connect(db);lock.execute('PRAGMA journal_mode=DELETE');lock.execute('BEGIN EXCLUSIVE')
    try:
        with pytest.raises(Exception):run(config)
    finally:
        if lock:lock.rollback();lock.close()
    assert db.exists()==(case!='missing_db')
    assert pricing.exists()==(case!='missing_pricing')


def test_cli_errors_are_fixed_and_do_not_expose_input_paths(tmp_path):
    p=tmp_path/'PRIVATE_INPUT_DO_NOT_PRINT.json';p.write_text('{}');p.chmod(0o600)
    result=subprocess.run([sys.executable,'-B',str(ROOT/'native-mac/read_only_helper.py'),'snapshot',str(p)],capture_output=True,text=True)
    assert result.returncode==2 and not result.stdout
    assert result.stderr.strip()=='read-only-helper: unavailable'
    assert 'PRIVATE_INPUT' not in result.stderr


def test_concurrent_profile_replacement_rejects_mixed_pair(tmp_path, monkeypatch):
    config,service,pricing=setup(tmp_path)
    projection=H['SnapshotProjection']
    original=projection._filter
    def replacing(self,*args,**kwargs):
        result=original(self,*args,**kwargs)
        document=json.loads(pricing.read_text());document['profile_version']='concurrent-replacement'
        pricing.write_text(json.dumps(document))
        return result
    monkeypatch.setattr(projection,'_filter',replacing)
    with pytest.raises(ValueError,match='pricing changed'):run(config)


def test_idle_wal_without_sidecars_preserves_db_profile_schema_and_modes(tmp_path):
    config,service,pricing=setup(tmp_path)
    db=service.store.database
    conn=sqlite3.connect(db)
    assert conn.execute('PRAGMA journal_mode=WAL').fetchone()[0]=='wal'
    schema=conn.execute('PRAGMA schema_version').fetchone()[0]
    conn.close()
    sidecars=[db.with_name(db.name+suffix) for suffix in ('-wal','-shm')]
    assert all(not p.exists() for p in sidecars)
    before={p:(p.read_bytes(),p.stat().st_mode) for p in (db,pricing,config)}
    for _ in range(2):
        result=run(config)
        assert result['stats']['total_tokens']==83500
        for p,state in before.items():assert (p.read_bytes(),p.stat().st_mode)==state
    conn=sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)
    assert conn.execute('PRAGMA schema_version').fetchone()[0]==schema
    conn.close()


def test_existing_wal_committed_reads_preserve_main_inputs(tmp_path):
    config,service,pricing=setup(tmp_path)
    db=service.store.database
    writer=sqlite3.connect(db)
    writer.execute('PRAGMA journal_mode=WAL')
    raw=json.loads(writer.execute('SELECT payload FROM snapshots').fetchone()[0])
    raw['snapshot_id']='committed-in-wal'
    writer.execute('UPDATE snapshots SET payload=?',(json.dumps(raw),));writer.commit()
    before={p:(p.read_bytes(),p.stat().st_mode) for p in (db,pricing)}
    assert run(config)['snapshot_id']=='committed-in-wal'
    for p,state in before.items():assert (p.read_bytes(),p.stat().st_mode)==state
    writer.close()


@pytest.mark.parametrize('period',list(H['PERIOD_HOURS']))
@pytest.mark.parametrize('dimension',sorted(H['DIMENSIONS']))
def test_all_typed_queries_share_web_snapshot_profile_range_and_values(tmp_path,period,dimension):
    config,service,pricing=setup(tmp_path)
    # Synthetic normalized timeline spans the three distinct acceptance windows.
    now=datetime.now(UTC)
    conn=sqlite3.connect(service.store.database)
    raw=json.loads(conn.execute('SELECT payload FROM snapshots').fetchone()[0])
    timeline=json.loads(conn.execute('SELECT timeline FROM snapshots').fetchone()[0])
    original_id=raw['conversations'][0]['id']
    points=[p for p in timeline if p['id']==original_id]
    for index,hours in enumerate((6,48),1):
        row=json.loads(json.dumps(raw['conversations'][0]))
        row['id']='older-synthetic-'+str(index)
        for key in ('started_at','updated_at','last_active_at'):
            if key in row:row[key]=(now-timedelta(hours=hours)).isoformat()
        for point in points:
            timeline.append({**point,'id':row['id'],'observed_at':(now-timedelta(hours=hours)).isoformat()})
        raw['conversations'].append(row)
    conn.execute('UPDATE snapshots SET payload=?,timeline=?',(json.dumps(raw),json.dumps(timeline)));conn.commit();conn.close()
    totals=[service.snapshot(period=p,start=(now-timedelta(hours=H['PERIOD_HOURS'][p])).isoformat(),end=now.isoformat())['stats']['total_tokens'] for p in ('3h','12h','90d')]
    assert totals[0]<totals[1]<totals[2]
    doc=json.loads(config.read_text());doc['evaluation_time']=now.isoformat();config.write_text(json.dumps(doc))
    query={'period':period,'dimension':dimension,'revision':37}
    result=H['compact'](config,query)
    expected=service.snapshot(period=period,metric='tokens',breakdown=dimension,series_breakdown=dimension,
                              start=result['comparison']['start'],end=result['comparison']['end'])
    assert result['comparison']['period']==period and result['comparison']['breakdown']==dimension
    assert result['comparison']['query_revision']==37
    assert result['snapshot_id']==expected['snapshot_id'] and result['generated_at']==expected['generated_at']
    assert result['stats']=={k:expected['stats'][k] for k in result['stats']}
    assert result['priced_coverage']==expected['priced_coverage']
    top=sorted(expected['breakdown'],key=lambda row:row['tokens'],reverse=True)[:3]
    assert result['breakdown']==[{k:row[k] for k in ('key','label','tokens')} for row in top]
    assert len(result['filter_options']['models'])<=3


@pytest.mark.parametrize('query',[{},[],{'period':'1h','dimension':'project','revision':1},
    {'period':'3h','dimension':'arbitrary','revision':1},{'period':'3h','dimension':'project','revision':True},
    {'period':'3h','dimension':'project','revision':-1},{'period':'3h','dimension':'project','revision':1,'path':'forbidden'}])
def test_invalid_query_rejected_before_config_or_db_access(query,tmp_path):
    with pytest.raises(ValueError,match='invalid Compact query'):H['compact'](tmp_path/'not-read',query)


def test_palette_group_recency_keeps_off_top_three_members_bounded(tmp_path):
    config,service,pricing=setup(tmp_path)
    conn=sqlite3.connect(service.store.database)
    raw=json.loads(conn.execute('SELECT payload FROM snapshots').fetchone()[0])
    recency={f'old-{i}':f'2026-01-{i+1:02d}T00:00:00Z' for i in range(14)}
    timeline=json.loads(conn.execute('SELECT timeline FROM snapshots').fetchone()[0])
    timeline.extend({**timeline[0],'model':model,'observed_at':stamp} for model,stamp in recency.items())
    conn.execute('UPDATE snapshots SET timeline=?',(json.dumps(timeline),));conn.commit();conn.close()
    query={'period':'3h','dimension':'model','revision':1,'color_assignments':{f'old-{i}':i%7 for i in range(14)}}
    result=H['compact'](config,query)
    dates=result['filter_options']['model_last_used_at']
    assert all(f'old-{i}' in dates for i in range(7,14))
    assert all(f'old-{i}' not in dates for i in range(7))
    assert len(dates)<=10 and len(json.dumps(result).encode())<16384


@pytest.mark.parametrize('groups',[{'bad':7},{'bad':True},{'Upper':0},{'x'*257:0},{str(i):0 for i in range(513)},[]])
def test_palette_auxiliary_input_rejects_invalid_or_overflow(groups,tmp_path):
    with pytest.raises(ValueError,match='invalid Compact query'):
        H['compact'](tmp_path/'not-read',{'period':'3h','dimension':'model','revision':1,'color_assignments':groups})


def test_typed_stdin_palette_supports_513_assignments_with_bounded_output(tmp_path):
    import io
    config,service,pricing=setup(tmp_path)
    groups={f'synthetic-{i}':i%7 for i in range(701)}
    parsed=H['palette_record'](io.BytesIO(json.dumps(groups).encode()))
    assert parsed==groups
    q={'period':'3h','dimension':'model','revision':1}
    result=H['compact'](config,q,palette=parsed)
    assert len(result['filter_options']['model_last_used_at'])<=10
    child=subprocess.run([sys.executable,'-B',str(ROOT/'native-mac/read_only_helper.py'),'snapshot',str(config),json.dumps(q),'--palette-stdin'],input=json.dumps(groups),capture_output=True,text=True)
    assert child.returncode==0 and len(child.stdout.encode())<16*1024
    assert json.loads(child.stdout)['comparison']['query_revision']==1


@pytest.mark.parametrize('value',[[],{'Upper':0},{'x':True},{'x':7},{'x\n':0},{'x'*513:0}])
def test_typed_stdin_palette_rejects_invalid_values(value):
    import io
    with pytest.raises(ValueError):H['palette_record'](io.BytesIO(json.dumps(value).encode()))


def test_typed_stdin_palette_size_guard(monkeypatch):
    import io
    monkeypatch.setitem(H['palette_record'].__globals__,'MAX_PALETTE_BYTES',8)
    with pytest.raises(ValueError):H['palette_record'](io.BytesIO(b'{"synthetic":0}'))
