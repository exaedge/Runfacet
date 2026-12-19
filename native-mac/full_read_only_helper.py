"""Bounded Native Full projection of saved normalized metadata; never collects."""
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from read_only_helper import (SnapshotProjection, read_small, read_snapshot)
from agent_usage_insights.conversation_health import health_observation_counts
from agent_usage_insights.pricing import MAX_PROFILE_BYTES, validate_profile, profile_digest
from agent_usage_insights.service import (
    HOOK_TURN_SPEEDS, NICE_CUSTOM_INTERVALS, PERIOD_WINDOWS, SORT_COLUMNS, _observed_datetime, _resolve_project_metadata,
)

MAX_REPLY_BYTES = 512 * 1024
MAX_QUERY_BYTES = 64 * 1024
MAX_ROWS = 200
# Matches the two existing 64 MiB saved payload/timeline input guards.
MAX_TRANSPORT_BYTES = 128 * 1024 * 1024
FRAME_RECORDS = 100
ACTIVITY_RESOLUTIONS = {'1h': 60, '30m': 30, '15m': 15}
ACTIVITY_FILTERS = ('project', 'model', 'reasoning')


class AllUnavailable(ValueError):
    def __init__(self, code):self.code=code
# Only normalized display metadata. In particular omit source_key/path and
# quality provenance.file. Unknown producer fields never pass through IPC.
ROW_KEYS = ('id thread_id title project model reasoning model_provider execution_environment updated_at '
            'input_tokens cached_input_tokens cache_write_tokens output_tokens reasoning_tokens total_tokens '
            'estimated_cost priced_tokens pricing_coverage cost_partial quality quality_reasons agent_kind '
            'agent_nickname agent_workstream parent_thread_id agent_depth is_side_chat group_aggregate group_child_count '
            'group_root_thread_id own_total_tokens own_estimated_cost own_priced_tokens own_pricing_coverage '
            'own_cost_partial group_quality_diagnostics_scope').split()
HEALTH_METRIC = {'coverage':None,'reasons':None,'count':None,'known_count':None,'latest_at':None}
HEALTH = {'version':None,'collected_at':None,'history_scope':None,
          'recent_calls':{**HEALTH_METRIC,**dict.fromkeys(('sample_size','median_total_tokens','trend','latest_call_at','crosses_compaction_boundary'))},
          'compaction':HEALTH_METRIC,'descendants_compaction':HEALTH_METRIC}
CHARACTERISTICS = dict.fromkeys(('scope','aggregate_scope','input_tokens','output_tokens','cached_input_tokens','cache_write_tokens','non_cached_input_tokens','ordinary_input_tokens'))
CHARACTERISTICS['responses'] = dict.fromkeys(('scope','observed_count','known_count','average_input_tokens','coverage','reasons','model_reasoning_attribution'))
COMPATIBILITY = dict.fromkeys(('status','known_envelope_count','unknown_envelope_count','scanned_files','last_scan_at','coverage','unknown_reasons','affected_files','impact','parser_schema_version'))


def scalar(value):
    if value is None or type(value) in (bool,int,float):return value
    if isinstance(value,str) and len(value)<=512 and all(c.isprintable() for c in value):return value
    if isinstance(value,list) and len(value)<=64:return [scalar(v) for v in value]
    raise ValueError('invalid display metadata')


def pick(value,schema):
    if not isinstance(value,dict):return None
    if schema is COMPATIBILITY and isinstance(value.get('unknown_reasons'),dict):
        value=dict(value);counts=value.pop('unknown_reasons');out=pick(value,schema)
        if len(counts)>64 or any(not isinstance(k,str) or len(k)>128 or type(v) is not int or v<0 for k,v in counts.items()):raise ValueError('invalid compatibility reasons')
        out['unknown_reasons']=counts;return out
    return {k:(pick(value[k],child) if child is not None else scalar(value[k])) for k,child in schema.items() if k in value}


def task(row):
    out={k:scalar(row[k]) for k in ROW_KEYS if k in row}
    out['health']=pick(row.get('health'),HEALTH)
    out['usage_characteristics']=pick(row.get('usage_characteristics'),CHARACTERISTICS)
    coverage = row.get('hook_effort_coverage')
    if isinstance(coverage, dict):
        known, observed = coverage.get('known_count'), coverage.get('observed_count')
        if type(known) is int and type(observed) is int and observed > 0 and 0 <= known <= observed:
            out['hook_effort_coverage'] = {'known_count': known, 'observed_count': observed}
    telemetry = row.get('hook_turn_telemetry')
    if isinstance(telemetry, dict):
        summary = {}
        interrupted, known = telemetry.get('interrupted_turns'), telemetry.get('turns_with_status')
        if type(interrupted) is int and type(known) is int and known > 0 and 0 <= interrupted <= known:
            summary.update(interrupted_turns=interrupted, turns_with_status=known)
        speeds = telemetry.get('turns_by_speed')
        if isinstance(speeds, dict):
            counts = {speed: count for speed in HOOK_TURN_SPEEDS
                      if type(count := speeds.get(speed)) is int and count > 0}
            if counts:
                summary['turns_by_speed'] = counts
        if summary:
            out['hook_turn_telemetry'] = summary
    out['quality_diagnostics']=[pick(d,dict.fromkeys(('reason','configured_limit','occurrence_count'))) for d in row.get('quality_diagnostics',[])[:32]]
    return out


def query_record(query):
    keys={'period','start','end','interval_minutes','metric','breakdown','series_breakdown','project','model','reasoning','search','sort','direction','page','page_size','selected_id','expanded_ids','revision'}
    if isinstance(query,dict) and 'rows_mode' not in query:query={**query,'rows_mode':'paged'}
    if isinstance(query,dict) and 'task_quality' not in query:query={**query,'task_quality':'all'}
    keys.update(('rows_mode','task_quality'))
    if isinstance(query, dict) and 'include_subtasks' in query:
        if type(query['include_subtasks']) is not bool:
            raise ValueError('invalid SUB display option')
        keys.add('include_subtasks')
    if not isinstance(query,dict) or set(query)!=keys or len(json.dumps(query).encode())>MAX_QUERY_BYTES:raise ValueError('invalid Full query')
    if any(not isinstance(query[k],str) for k in ('period','metric','breakdown','series_breakdown','sort','direction')):raise ValueError('invalid Full query')
    if query['period'] not in PERIOD_WINDOWS or query['metric'] not in ('tokens','cost') or query['breakdown'] not in ('project','model','model_reasoning') or query['series_breakdown'] not in ('total','project','model','model_reasoning'):raise ValueError('invalid Full query')
    if query['sort'] not in SORT_COLUMNS or query['direction'] not in ('asc','desc'):raise ValueError('invalid Full query')
    for key in ('page','page_size','revision'):
        if type(query[key]) is not int:raise ValueError('invalid Full query')
    if not 0<=query['page']<=1_000_000 or query['page_size'] not in (25,50,100) or not 0<=query['revision']<2**63:raise ValueError('invalid Full query')
    for key in ('project','model','reasoning','expanded_ids'):
        value=query[key]
        if not isinstance(value,list) or len(value)>100 or any(not isinstance(v,str) or not 1<=len(v)<=160 for v in value):raise ValueError('invalid Full query')
    if not isinstance(query['search'],str) or len(query['search'])>160:raise ValueError('invalid Full query')
    if query['selected_id'] is not None and (not isinstance(query['selected_id'],str) or not 1<=len(query['selected_id'])<=160):raise ValueError('invalid Full query')
    if any(query[k] is not None and (not isinstance(query[k],str) or len(query[k])>64) for k in ('start','end')):raise ValueError('invalid Full query')
    if (query['start'] is None)!=(query['end'] is None):raise ValueError('invalid Full query')
    if query['interval_minutes'] is not None and (type(query['interval_minutes']) is not int or query['interval_minutes'] not in NICE_CUSTOM_INTERVALS):raise ValueError('invalid Full query')
    if query['rows_mode'] not in ('paged','all') or (query['rows_mode']=='all' and query['page']!=0):raise ValueError('invalid Full query')
    if query['task_quality'] not in ('all','partial'):raise ValueError('invalid Full query')
    return query


def projection_config(config_path):
    config=json.loads(read_small(config_path,16*1024,private=True))
    if not isinstance(config,dict) or set(config)-{'database','pricing_profile','evaluation_time'} or any(not isinstance(config.get(k),str) or not config[k] for k in ('database','pricing_profile')):raise ValueError('invalid config')
    db,pricing=Path(config['database']),Path(config['pricing_profile'])
    if len({db.resolve(),pricing.resolve(),config_path.resolve()})!=3:raise ValueError('input aliases')
    return config, db, pricing


def projection_time(config):
    end=datetime.fromisoformat(config['evaluation_time'].replace('Z','+00:00')) if 'evaluation_time' in config else datetime.now(UTC)
    if end.tzinfo is None:raise ValueError('invalid clock')
    return end.astimezone(UTC)


def activity(config_path, scope):
    if (not isinstance(scope, dict) or set(scope) != set(ACTIVITY_FILTERS)
            or any(not isinstance(values, list) or len(values) > 100 or any(
                not isinstance(value, str) or not 1 <= len(value) <= 160 for value in values
            ) for values in scope.values())):
        raise ValueError('invalid Activity filters')
    config, database, _ = projection_config(config_path)
    raw = read_snapshot(database)
    observed_hook = raw.get('usage_source') == 'codex-hook'
    now = projection_time(config)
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
            events.append((when, total, point.get('reasoning_tokens'), owner in matching))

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


def full(config_path,query):
    q=query_record(query)
    config, db, pricing = projection_config(config_path)
    profile_bytes=read_small(pricing,MAX_PROFILE_BYTES);profile=validate_profile(json.loads(profile_bytes));raw=read_snapshot(db)
    end=projection_time(config);evaluation_time=end;start=end-PERIOD_WINDOWS[q['period']][0]
    if q['start'] is not None:
        start=datetime.fromisoformat(q['start'].replace('Z','+00:00'));end=datetime.fromisoformat(q['end'].replace('Z','+00:00'))
        if start.tzinfo is None or end.tzinfo is None:raise ValueError('invalid range')
        start,end=start.astimezone(UTC),end.astimezone(UTC)
    filters={k:q[k] for k in ('period','metric','breakdown','series_breakdown','project','model','reasoning','sort','direction')}
    filters.update(evaluation_time=evaluation_time,limit='all',include_series_variants=True,include_breakdown_variants=True)
    if q['start'] is not None:filters.update(start=start.isoformat(),end=end.isoformat())
    if q['interval_minutes'] is not None:filters['interval_minutes']=q['interval_minutes']
    projection=SnapshotProjection()
    projection._compatibility=raw.get('compatibility',{'status':'unchecked'})
    result=projection._filter(raw,profile,**filters)
    if read_small(pricing,MAX_PROFILE_BYTES)!=profile_bytes:raise ValueError('pricing changed')
    rows=result['conversations'];groups=[]
    for row in rows:
        if not row.get('group_root_thread_id'):groups.append([row])
        elif groups:groups[-1].append(row)
    if q['task_quality']=='partial':groups=[g for g in groups if any(r.get('quality')=='partial' for r in g)]
    search=q['search'].strip().lower()
    if search:groups=[g for g in groups if any(search in ' '.join(str(r.get(k) or '') for k in ('id','thread_id','title','project','model','reasoning')).lower() for r in g)]
    offset=q['page']*q['page_size'];page=groups if q['rows_mode']=='all' else groups[offset:offset+q['page_size']]
    visible=[g[0] for g in page]
    children=[r for g in page if q.get('include_subtasks') or g[0]['id'] in q['expanded_ids'] for r in g[1:]]
    included=children if q['rows_mode']=='all' else children[:max(0,MAX_ROWS-len(visible))]
    child_ids={r['id'] for r in included}
    ordered=[r for g in page for r in g if r is g[0] or r['id'] in child_ids]
    selected=next((r for r in rows if r['id']==q['selected_id']),None)
    options={k:[scalar(v) for v in result['filter_options'][k][:256]] for k in ('projects','models','reasoning')}
    truncated=any(len(result['filter_options'][k])>256 for k in options)
    recency=result['filter_options'].get('model_last_used_at',{})
    options['model_last_used_at']={m.strip().lower():recency.get(m.strip().lower()) for m in options['models']}
    # Color authority is separate from the bounded visible filter inventory.
    identities=set(result['filter_options']['models']) | set(recency)
    identities.update(r.get('model','unknown') for r in raw['conversations'])
    model_groups=[*result['series_variants']['model'],*result['series_variants']['model_reasoning']]
    ranked_breakdowns={
        dimension: sorted(records, key=lambda record: (-record['tokens'], record['label']))
        for dimension, records in result['breakdown_variants'].items()
    }
    for dimension in ('model','model_reasoning'):
        model_groups.extend(ranked_breakdowns[dimension][:256])
    identities.update(g['label'].split(' · ',1)[0] for g in model_groups)
    color_models=[{'model':scalar(m),'last_used_at':scalar(recency.get(m))} for m in sorted({m.strip().lower() for m in identities if isinstance(m,str) and m.strip()})]
    summary_keys=('sessions','total_tokens','today_tokens','estimated_cost','priced_tokens','pricing_coverage','cost_partial','cache_hit_rate','incomplete_sessions','incomplete_conversations')
    point_keys=dict.fromkeys(('bucket','tokens','cost','priced_tokens','pricing_coverage','cost_partial'))
    group_keys=dict.fromkeys(('key','label','tokens','cost','priced_tokens','pricing_coverage','cost_partial'))
    def timeline_groups(groups):
        return [{**pick(g,group_keys),'points':[pick(p,point_keys) for p in g['points']]} for g in groups]
    breakdown_variants={
        dimension:{'groups':[pick(g,group_keys) for g in records[:256]],'truncated':len(records)>256}
        for dimension,records in ranked_breakdowns.items()
    }
    breakdown=breakdown_variants[q['breakdown']]
    eligible={r['id'] for r in rows}
    own=[r for r in raw['conversations'] if r['id'] in eligible]
    reason_records={}
    for row in own:
        for reason in set(row.get('quality_reasons',[])):
            if not isinstance(reason,str) or len(reason)>128:raise ValueError('invalid quality reason')
            item=reason_records.setdefault(reason,{'reason':reason,'conversations':0,'occurrence_count':0,'configured_limits':[]})
            item['conversations']+=1
        for diagnostic in row.get('quality_diagnostics',[]):
            reason=diagnostic.get('reason')
            if reason not in reason_records:continue
            count=diagnostic.get('occurrence_count',0);limit=diagnostic.get('configured_limit')
            if type(count) is not int or count<0 or (limit is not None and (type(limit) not in (int,float) or limit<0)):raise ValueError('invalid quality diagnostic')
            reason_records[reason]['occurrence_count']+=count
            if limit is not None and limit not in reason_records[reason]['configured_limits']:reason_records[reason]['configured_limits'].append(limit)
    if len(reason_records)>64:raise ValueError('too many quality reasons')
    health_counts = health_observation_counts(own)
    unpriced=result.get('unpriced_models',[])
    recent_call_median_available=any(
        ((row.get('health') or {}).get('recent_calls') or {}).get('median_total_tokens') is not None
        for group in groups for row in group
    )
    diagnostics={'usage_scope':'filtered_own_conversations','reasons':list(reason_records.values()),'health':health_counts,
                 'recent_call_median_available':recent_call_median_available,
                 'unpriced_models':[scalar(m) for m in unpriced[:256]],'unpriced_models_truncated':len(unpriced)>256,
                 'format_scope':'saved_snapshot_only','live_scan_available':False}
    canonical={'source':'configured-local-profile','provenance':'Configured local profile; retrieval and history not established',
               'schema_version':profile.schema_version,'profile_version':profile.profile_version,'currency':profile.currency,'effective_from':profile.effective_from,
               'history_status':'unavailable','model_rates':[{'model':m,'input':r.input,'cached_input':r.cached_input,'cache_write':r.cache_write,'output':r.output} for m,r in sorted(profile.rates.items())]}
    reply={k:result[k] for k in ('snapshot_id','generated_at','source_status','currency','priced_coverage','series_interval_minutes','series_breakdown','total_conversations','total_groups')}
    if 'collection_checked_at' in raw:
        reply['collection_checked_at'] = raw['collection_checked_at']
    if result.get('usage_source') == 'codex-hook':
        diagnostics['usage_scope'] = 'observed_hook_usage'
        reply.update(usage_source=result['usage_source'],source_coverage=result['source_coverage'])
    reply.update(color_models=color_models,diagnostics=diagnostics,pricing_profile=canonical,stats={k:result['stats'][k] for k in summary_keys if k in result['stats']},
                 compatibility=pick(result.get('compatibility'),COMPATIBILITY),
                 series=[pick(p,point_keys) for p in result['series']],
                 series_groups=timeline_groups(result['series_groups']),
                 series_variants={key:timeline_groups(groups) for key,groups in result['series_variants'].items()},
                 breakdown=breakdown['groups'],breakdown_variants=breakdown_variants,filter_options=options,
                 tasks=[task(r) for r in ordered],detail=task(selected) if selected else None,
                 paging={'page':q['page'],'page_size':q['page_size'],'matching_groups':len(groups),'children_omitted':len(children)-len(included),'inventories_truncated':truncated,'breakdown_truncated':breakdown['truncated']},
                 comparison={'profile_digest':profile_digest(profile),'profile_version':profile.profile_version,'period':q['period'],'breakdown':q['breakdown'],'query_revision':q['revision'],'start':start.isoformat(),'end':end.isoformat()},
                 effective_query=q)
    # Validate complete framed size without materializing another full JSON copy.
    for _ in encode_frames(reply):pass
    return reply



def encode_frames(reply):
    """One immutable projection, bounded records per frame, atomic terminal marker."""
    sequence=0;total=0
    identity={'version':1,'snapshot_id':reply['snapshot_id'],'revision':reply['effective_query']['revision']}
    def frame(kind,**fields):
        nonlocal sequence,total
        data=json.dumps({**identity,'sequence':sequence,'kind':kind,**fields},allow_nan=False,separators=(',',':')).encode()+b'\n'
        if len(data)>MAX_REPLY_BYTES:raise AllUnavailable(4)
        total+=len(data)
        if total>MAX_TRANSPORT_BYTES:raise AllUnavailable(4)
        sequence+=1
        return data
    header={**reply,'tasks':[],'color_models':[]}
    variants=header.pop('series_variants',{})
    breakdowns=header.pop('breakdown_variants',{})
    if breakdowns:header['breakdown']=[]
    yield frame('header',snapshot=header)
    for dimension,groups in variants.items():
        yield frame('series',series_dimension=dimension,series_groups=groups)
    for dimension,variant in breakdowns.items():
        groups=variant['groups']
        # Two allowlisted 512-character labels per record fit the frame even with JSON escaping.
        for start in range(0,max(1,len(groups)),32):
            yield frame('breakdown',breakdown_dimension=dimension,breakdown_groups=groups[start:start+32],
                        breakdown_size=len(groups),breakdown_truncated=variant['truncated'])
    for kind,records,key in (('tasks',reply['tasks'],'tasks'),('models',reply['color_models'],'models')):
        def batches(batch):
            probe=json.dumps({**identity,'sequence':sequence,'kind':kind,key:batch},allow_nan=False,separators=(',',':')).encode()+b'\n'
            if len(probe)<=MAX_REPLY_BYTES:yield frame(kind,**{key:batch})
            elif len(batch)>1:
                middle=len(batch)//2
                yield from batches(batch[:middle]);yield from batches(batch[middle:])
            else:raise AllUnavailable(4)
        for start in range(0,len(records),FRAME_RECORDS):yield from batches(records[start:start+FRAME_RECORDS])
    yield frame('complete',task_count=len(reply['tasks']),model_count=len(reply['color_models']))


if __name__=='__main__':
    try:
        if len(sys.argv)!=4 or sys.argv[1] not in ('snapshot', 'activity') or len(sys.argv[3].encode())>MAX_QUERY_BYTES:raise ValueError('invalid command')
        path, request = Path(sys.argv[2]), json.loads(sys.argv[3])
        if sys.argv[1] == 'activity':
            payload = json.dumps(activity(path, request), separators=(',', ':')).encode()
            if len(payload) > MAX_REPLY_BYTES:
                raise AllUnavailable(4)
            sys.stdout.buffer.write(payload)
        else:
            reply=full(path, request)
            for frame in encode_frames(reply):sys.stdout.buffer.write(frame)
    except AllUnavailable as error:
        print('read-only-helper: all-bytes-limit',file=sys.stderr)
        raise SystemExit(error.code) from None
    except Exception:
        print('read-only-helper: unavailable',file=sys.stderr)
        raise SystemExit(2) from None
