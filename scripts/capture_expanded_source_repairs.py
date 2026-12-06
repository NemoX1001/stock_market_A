"""Capture raw research repair candidates only. Never publishes or merges rows."""
import argparse
from datetime import datetime,timezone
from pathlib import Path

import pandas as pd
from sqlalchemy import text

import m6_daily_signal as m6
from capture_non_st_research import records
from historical_identity_replay import sha,write_json
from probe_limit_event_sources import (
    ApiReader,KPL_TAGS,LIMIT_TYPES,KEY_COLUMNS,fetch_concept_pages,validate_partition,
)
from replay_non_st_research import read
from research_non_st_universe import validate_st_snapshot
from runtime import get_engine,get_tushare_pro


class UpstreamEmpty(ValueError):
    pass


def capture_partitioned(pro,reader,endpoint,day,folder):
    partitions = KPL_TAGS if endpoint=='kpl_list' else LIMIT_TYPES
    frames,receipt = [],[]
    for i,part in enumerate(partitions):
        call = (lambda:pro.kpl_list(trade_date=day,tag=part)) if endpoint=='kpl_list' else (
                lambda:pro.limit_list_d(trade_date=day,limit_type=part))
        raw = reader.call(endpoint,call)
        frame = validate_partition(raw,endpoint=endpoint,trade_date=day,allow_empty=True)
        capped = len(frame)>=(8000 if endpoint=='kpl_list' else 2500)
        write_json(folder/f'partition_{i}.json',records(frame))
        receipt.append(dict(partition=part,rows=len(frame),raw_columns=list(raw.columns),capped=capped))
        frames.append(frame)
    write_json(folder/'partitions.json',receipt)
    result = pd.concat(frames,ignore_index=True)
    if any(p['capped'] for p in receipt):
        raise ValueError('partition capped')
    if result.empty:
        raise UpstreamEmpty('all partitions empty')
    if result.duplicated(KEY_COLUMNS[endpoint]).any():
        raise ValueError('duplicate combined keys')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--preflight',type=Path,required=True)
    parser.add_argument('--inherited-evidence',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    if not args.output.resolve().is_relative_to(m6.PROJECT_ROOT/'reports'):
        parser.error('isolated output required')
    source_checks = read(args.preflight/'checksums.json')
    for name,digest in source_checks.items():
        if sha(args.preflight/name)!=digest:
            raise ValueError('preflight changed')
    rules = read(args.preflight/'rules_frozen_before_audit.json')
    if any(sha(m6.PROJECT_ROOT/name)!=value for name,value in rules.items()):
        raise ValueError('research rules changed')
    plan = read(args.preflight/'plan.json')
    queue = read(args.preflight/'repair_queue.json')
    targets = sorted({(r['date'],r['table']) for r in queue})
    if len(targets)>30:
        parser.error('repair queue exceeds bounded capture size')
    allowed = {'raw_kpl_list','raw_limit_list_d','raw_kpl_concept_cons'}
    if any(day not in plan['dependency_dates'] or table not in allowed for day,table in targets):
        parser.error('queue contains unsupported sources or dates')
    args.output.mkdir(parents=True,exist_ok=False)
    write_json(args.output/'planned_targets.json',[dict(date=d,table=t) for d,t in targets])
    summary = dict(captured_at=datetime.now(timezone.utc).isoformat(),
        protocol_id=plan['protocol_id'],preflight_sha256=sha(args.preflight/'summary.json'),
        target_count=len(targets),targets=[],st_snapshots=[],production_writes=0,
        publication_performed=False,rows_merged=False,signals_generated=False,
        returns_computed=False,execution_ready=False,
        historical_availability='unverified reconstruction',request_budget=250)
    pro = get_tushare_pro()
    reader = ApiReader(minimum_interval=.6,max_attempts=2,max_requests=250)
    for day,table in targets:
        endpoint = table.removeprefix('raw_')
        folder = args.output/'sources'/endpoint/day
        folder.mkdir(parents=True)
        result = dict(date=day,table=table,endpoint=endpoint,status='unresolved')
        try:
            if endpoint=='kpl_concept_cons':
                frame,pages = fetch_concept_pages(pro,reader,day,page_size=3000,max_pages=8)
                write_json(folder/'pages.json',pages)
                result['concepts']=int(frame.ts_code.nunique())
            else:
                frame = capture_partitioned(pro,reader,endpoint,day,folder)
            write_json(folder/'rows.json',records(frame))
            result.update(status='captured_not_merged',rows=len(frame),
                path=str((folder/'rows.json').relative_to(args.output)),sha256=sha(folder/'rows.json'))
        except UpstreamEmpty:
            result.update(reason='upstream_all_partitions_empty')
        except Exception as exc:
            result.update(reason='capture_or_validation_failed',error=type(exc).__name__)
        summary['targets'].append(result)
        print('RAW_REPAIR',day,endpoint,result['status'],result.get('rows',0),flush=True)
    counts = read(args.preflight/'effective_counts.json')
    engine = get_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
            summary['key_comparison_snapshot'] = conn.execute(text('select txid_current_snapshot()::text')).scalar_one()
            for target in summary['targets']:
                if target['table']!='raw_kpl_concept_cons' or target['status']!='captured_not_merged':
                    continue
                day = target['date']
                existing = [list(row) for row in conn.execute(text(
                    'SELECT ts_code,con_code FROM raw_kpl_concept_cons WHERE trade_date=:d ORDER BY ts_code,con_code'),dict(d=day))]
                candidate = read(args.output/target['path'])
                old_keys = set(map(tuple,existing))
                new_keys = {(r['ts_code'],r['con_code']) for r in candidate}
                folder = args.output/target['path']
                write_json(folder.parent/'database_keys_at_comparison.json',existing)
                target['key_comparison'] = dict(database_rows=len(existing),captured_rows=len(new_keys),
                    common_keys=len(old_keys&new_keys),database_keys_not_in_capture=len(old_keys-new_keys),
                    captured_keys_not_in_database=len(new_keys-old_keys),
                    row_count_matches_preflight=len(existing)==counts['raw_kpl_concept_cons'].get(day,{}).get('rows',0),
                    field_values_not_yet_compared=True)
            if conn.execute(text('SHOW transaction_read_only')).scalar_one()!='on':
                raise ValueError('read-only transaction required')
    finally:
        engine.dispose()
    inherited_checks = read(args.inherited_evidence/'checksums.json')
    st_folder = args.output/'st_snapshots'
    st_folder.mkdir()
    for number,day in enumerate(plan['dependency_dates'],1):
        status = dict(date=day,status='unresolved')
        try:
            old = args.inherited_evidence/f'st_{day}.json'
            if old.exists():
                if sha(old)!=inherited_checks[old.name]:
                    raise ValueError('inherited ST snapshot checksum changed')
                snapshot = read(old)
                status.update(origin='inherited_frozen_evidence',original_path=str(old),original_sha256=sha(old))
            else:
                frame = reader.call('stock_st',lambda:pro.stock_st(trade_date=day,
                    fields='ts_code,name,trade_date,type,type_name'))
                snapshot = dict(endpoint='stock_st',trade_date=day,response_complete=True,records=records(frame))
                status['origin']='fresh_provider_capture'
            validate_st_snapshot(day,snapshot)
            path = st_folder/f'{day}.json'
            write_json(path,snapshot)
            status.update(status='captured',rows=len(snapshot['records']),sha256=sha(path))
        except Exception as exc:
            status.update(reason='ST_capture_or_validation_failed',error=type(exc).__name__)
        summary['st_snapshots'].append(status)
        if number%10==0 or number==len(plan['dependency_dates']):
            print('ST_WINDOW',number,'of',len(plan['dependency_dates']),flush=True)
    summary['requests_used'] = reader.request_count
    summary['captured_targets'] = sum(r['status']=='captured_not_merged' for r in summary['targets'])
    summary['unresolved_targets'] = [r for r in summary['targets'] if r['status']=='unresolved']
    summary['st_unresolved'] = [r for r in summary['st_snapshots'] if r['status']=='unresolved']
    summary['status'] = 'raw_candidates_captured_not_integrated'
    if summary['unresolved_targets'] or summary['st_unresolved']:
        summary['status'] = 'raw_capture_incomplete_not_integrated'
    summary['rules_sha256'] = rules
    summary['code_sha256'] = {str(p.relative_to(m6.PROJECT_ROOT)):sha(p) for p in
        [Path(__file__),Path(__file__).with_name('research_window_coverage.py'),
         Path(__file__).with_name('probe_limit_event_sources.py')]}
    if any(sha(m6.PROJECT_ROOT/name)!=value for name,value in rules.items()):
        raise ValueError('research rules changed during capture')
    for name,digest in source_checks.items():
        if sha(args.preflight/name)!=digest:
            raise ValueError('preflight evidence changed during capture')
    write_json(args.output/'summary.json',summary)
    write_json(args.output/'checksums.json',{str(p.relative_to(args.output)):sha(p)
        for p in sorted(args.output.rglob('*')) if p.is_file()})
    print('RAW_CAPTURE_DONE',summary['status'],'captured',summary['captured_targets'],
          'targets',len(targets),'requests',reader.request_count,flush=True)


if __name__=='__main__':
    main()
