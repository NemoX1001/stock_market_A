"""Read-only raw-event evidence and staged overlay for identity audit, not signals."""
import argparse
from contextlib import ExitStack
from datetime import datetime,timezone
import json
from pathlib import Path
from uuid import uuid5,NAMESPACE_URL

import pandas as pd
from sqlalchemy import text

import m6_daily_signal as m6
from historical_identity_replay import sha,write_json
from limit_event_normalized import load_read_only_sql,verify_normalized_row_hash
from limit_list_d_publication import engine_for_database
from replay_non_st_research import read
from research_expanded_integrity import digest,keyed,lineage,reconcile
from probe_limit_event_sources import REQUIRED_COLUMNS
from runtime import get_engine
from verify_expanded_repair_candidates import verify_manifest


def json_rows(result):
    # Preserve Decimal precision as text, including provenance timestamps/UUIDs.
    return json.loads(json.dumps([dict(r._mapping) for r in result],default=str,allow_nan=False))


def normalized_sql():
    sql = load_read_only_sql()
    for endpoint,param in [('kpl_list','kpl'),('limit_list_d','limits')]:
        old = 'FROM raw_'+endpoint+'\n'
        if sql.count(old)!=1:
            raise ValueError('frozen normalization SQL shape changed')
        sql = sql.replace(old,'FROM jsonb_populate_recordset(NULL::raw_'+endpoint+
                          ',CAST(:'+param+' AS jsonb))\n')
    return sql


def load_lineage(conn,run_ids):
    present = conn.execute(text("SELECT to_regclass('limit_event_ingest_runs') IS NOT NULL "
        "AND to_regclass('limit_event_partitions') IS NOT NULL")).scalar_one()
    if not present:
        return [],[],False
    runs = json_rows(conn.execute(text('SELECT * FROM limit_event_ingest_runs WHERE run_id::text=ANY(:ids)'),dict(ids=run_ids)))
    parts = json_rows(conn.execute(text('SELECT * FROM limit_event_partitions WHERE run_id::text=ANY(:ids)'),dict(ids=run_ids)))
    return runs,parts,True


def staged_rows(endpoint,rows,origin,stamp):
    result = []
    for row in rows:
        payload = dict(row)
        for field in REQUIRED_COLUMNS[endpoint]:
            if field not in payload:
                raise ValueError('candidate field absent')
        payload.update(ingest_run_id=str(uuid5(NAMESPACE_URL,origin)),fetched_at=stamp,
            available_at=None,availability_quality='unknown',history_quality='availability_unknown',
            source_endpoint=endpoint,source_row_hash=digest(row))
        result.append(payload)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--previous',type=Path,required=True)
    p.add_argument('--history',type=Path,required=True)
    p.add_argument('--supplemental-database',required=True)
    p.add_argument('--output',type=Path,required=True)
    a = p.parse_args()
    if (a.output.exists() or not a.output.resolve().is_relative_to(m6.PROJECT_ROOT/'reports')
            or not a.supplemental_database.startswith('stock_research_')):
        p.error('new isolated report directory and research supplemental database required')
    previous_checks = verify_manifest(a.previous)
    preflight,repairs = a.previous/'preflight',a.previous/'raw_repairs'
    verify_manifest(preflight)
    verify_manifest(repairs)
    plan,counts = read(preflight/'plan.json'),read(preflight/'effective_counts.json')
    rules = read(preflight/'rules_frozen_before_audit.json')
    if any(sha(m6.PROJECT_ROOT/f)!=h for f,h in rules.items()):
        raise ValueError('research rules changed')
    history_checks = verify_manifest(a.history.parent)
    history = read(a.history)
    if a.history.name not in history_checks or history.get('errors'):
        raise ValueError('invalid inherited name evidence')
    capture = read(repairs/'summary.json')
    targets = {(t['date'],t['endpoint']):t for t in capture['targets']}
    if len(targets)!=23 or any(t['status']!='captured_not_merged' for t in targets.values()):
        raise ValueError('unexpected candidate selection')
    a.output.mkdir(parents=True)
    (a.output/'raw').mkdir()
    (a.output/'events').mkdir()
    stamp = datetime.now(timezone.utc).isoformat()
    summary = dict(captured_at=stamp,production_writes=0,rows_merged=False,
        signals_generated=False,returns_computed=False,execution_ready=False,
        signal_days=plan['signal_days'],dependency_dates=plan['dependency_dates'],
        previous=plan['previous'],rules_sha256=rules,reconciliations=[],lineage=[],
        read_only_snapshots=[],daily=[],historical_availability='unverified reconstruction',
        catalog_reviews_retained=['20260817','20260824'],errors=[],
        previous_checksums_sha256=sha(a.previous/'checksums.json'),
        inherited_history_sha256=sha(a.history),staged_hash_scheme='SHA256 canonical JSON; not original CSV hash')
    write_json(a.output/'plan.json',plan)
    production,supplemental = get_engine(),engine_for_database(a.supplemental_database)
    all_events,db_rows = [],{}
    try:
        with ExitStack() as stack:
            prod,supp = [stack.enter_context(e.connect()) for e in (production,supplemental)]
            for conn in (prod,supp):
                conn.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
                summary['read_only_snapshots'].append(dict(database=conn.execute(text('select current_database()')).scalar_one(),
                    snapshot=conn.execute(text('select txid_current_snapshot()::text')).scalar_one()))
            if summary['read_only_snapshots'][0]['database']==summary['read_only_snapshots'][1]['database']:
                raise ValueError('same source databases')
            for day in plan['dependency_dates']:
                conn = supp if day in ('20261008','20261009') else prod
                effective = {}
                for endpoint in ('limit_list_d','kpl_list','kpl_concept_cons'):
                    if endpoint=='kpl_concept_cons' and (day,endpoint) not in targets:
                        continue
                    table = 'raw_'+endpoint
                    rows = json_rows(conn.execute(text('SELECT * FROM '+table+' WHERE trade_date=:d'),dict(d=day)))
                    expected = counts[table].get(day,{}).get('rows',0)
                    if len(rows)!=expected:
                        raise ValueError('source changed since preflight: '+table+' '+day)
                    keyed(endpoint,rows,day)
                    write_json(a.output/'raw'/f'{endpoint}_{day}.json',rows)
                    db_rows[(day,endpoint)] = rows
                    effective[endpoint] = rows
                    if (day,endpoint) in targets:
                        target = targets[(day,endpoint)]
                        candidate = read(repairs/target['path'])
                        if sha(repairs/target['path'])!=target['sha256']:
                            raise ValueError('candidate changed')
                        check = reconcile(endpoint,day,rows,candidate)
                        summary['reconciliations'].append(check)
                        effective[endpoint] = staged_rows(endpoint,candidate,target['sha256'],stamp)
                params = dict(start_date=day,end_date=day,
                    kpl=json.dumps(effective['kpl_list']),limits=json.dumps(effective['limit_list_d']))
                source = pd.read_sql_query(text(normalized_sql()),prod,params=params)
                events = m6.event_rows_to_normalized(source)
                # Prove JSON-recordset adaptation reproduces the unchanged DB SELECT first.
                for field,endpoint in [('kpl','kpl_list'),('limits','limit_list_d')]:
                    params[field] = json.dumps(db_rows[(day,endpoint)])
                baseline = m6.event_rows_to_normalized(pd.read_sql_query(text(normalized_sql()),prod,params=params))
                original = m6.event_rows_to_normalized(m6.load_event_sources(conn,day,day))
                if baseline.to_dict('records')!=original.to_dict('records'):
                    raise ValueError('read-only JSON adaptation differs from frozen DB normalizer')
                output_rows = events.to_dict('records')
                if not output_rows or not all(verify_normalized_row_hash(r) for r in output_rows):
                    raise ValueError('empty or invalid event hashes')
                write_json(a.output/'events'/f'{day}.json',output_rows)
                all_events.extend(output_rows)
                summary['daily'].append(dict(date=day,events=len(events),baseline_adapter_exact=True))
                print('INTEGRITY_EVENTS',day,len(events),flush=True)
            for label,conn in [('production',prod),('supplemental',supp)]:
                run_ids = sorted({r['ingest_run_id'] for (day,_),rows in db_rows.items()
                    if (day in ('20261008','20261009'))==(label=='supplemental') for r in rows})
                runs,parts,present = load_lineage(conn,run_ids)
                summary.setdefault('lineage_tables',{})[label] = present
                write_json(a.output/f'{label}_runs.json',runs)
                write_json(a.output/f'{label}_partitions.json',parts)
                run_map = {str(r['run_id']):r for r in runs}
                for (day,endpoint),rows in db_rows.items():
                    if (day in ('20261008','20261009'))==(label=='supplemental'):
                        summary['lineage'].append(lineage(endpoint,day,rows,run_map,parts))
                if conn.execute(text('SHOW transaction_read_only')).scalar_one()!='on':
                    raise ValueError('lost read-only guard')
    finally:
        production.dispose()
        supplemental.dispose()
    universe = sorted({r['ts_code'] for r in all_events})
    missing = sorted(set(universe)-set(history['universe']))
    write_json(a.output/'normalized_events.json',all_events)
    write_json(a.output/'name_capture_plan.json',dict(universe=universe,missing=missing,
        inherited_path=str(a.history),inherited_sha256=sha(a.history),request_budget=4000,
        max_attempts=2,scope='all normalized market events, including ST and previous day'))
    summary.update(status='event_snapshot_captured_identity_pending',event_rows=len(all_events),
        symbols=len(universe),new_name_symbols=len(missing),
        field_conflict_targets=sum(r['status']!='semantic_reconciliation_pass' for r in summary['reconciliations']),
        lineage_issues=sum(len(r['issues']) for r in summary['lineage']),
        original_source_hash_validation='pending exact raw CSV reconstruction; semantic hashes are distinct')
    summary['code_sha256'] = {str(f.relative_to(m6.PROJECT_ROOT)):sha(f) for f in
        [Path(__file__),Path(__file__).with_name('research_expanded_integrity.py'),
         Path(m6.__file__),m6.SOURCE_SQL_PATH,Path(__file__).with_name('limit_event_normalized.py')]}
    if any(sha(m6.PROJECT_ROOT/f)!=h for f,h in rules.items()):
        raise ValueError('research rules changed')
    if previous_checks!=verify_manifest(a.previous):
        raise ValueError('prior evidence changed')
    write_json(a.output/'summary.json',summary)
    write_json(a.output/'checksums.json',{str(f.relative_to(a.output)):sha(f)
        for f in sorted(a.output.rglob('*')) if f.is_file()})
    print('INTEGRITY_CAPTURE_DONE',len(all_events),'events',len(universe),'symbols',
          len(missing),'new names',summary['field_conflict_targets'],'field conflicts',flush=True)


if __name__=='__main__':
    main()
