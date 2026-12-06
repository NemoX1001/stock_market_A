"""Freeze exact promotion dependencies, capture read-only DB rows, replay offline."""
import argparse
from contextlib import ExitStack
from datetime import datetime,timezone
from pathlib import Path
import random

from sqlalchemy import text

from historical_identity_replay import sha,write_json
from limit_list_d_publication import engine_for_database
from replay_non_st_research import read
from research_identity_corrections_v3 import digest
from research_promotion_snapshot import definition,query_plan,compare_promotion,coverage_observation
from verify_expanded_repair_candidates import verify_manifest

ROOT=Path(__file__).resolve().parents[1]
SQL='SELECT trade_date, ts_code, limit_times, close, vol FROM daily_price WHERE trade_date=:day AND ts_code=ANY(:codes) ORDER BY ts_code'
CODE=['schemas/research_promotion_snapshot_v1.json','scripts/research_promotion_snapshot.py',
    'scripts/capture_promotion_dependencies.py','tests/test_research_promotion_snapshot.py',
    'docs/source_gap_review_20261024.json','scripts/limit_list_d_publication.py',
    'scripts/historical_identity_replay.py','scripts/research_identity_corrections_v3.py']


def new_output(path):
    if path.exists() or not path.resolve().is_relative_to(ROOT/'reports'):
        raise ValueError('new isolated output directory required')


def manifest(path):
    write_json(path/'checksums.json',{str(p.relative_to(path)):sha(p)
        for p in sorted(path.rglob('*')) if p.is_file() and p!=path/'checksums.json'})


def read_only_snapshot(conn,db):
    conn.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
    conn.execute(text("SET LOCAL statement_timeout='30s'"))
    actual=conn.execute(text('SELECT current_database()')).scalar_one()
    if actual!=db or conn.execute(text('SHOW transaction_read_only')).scalar_one()!='on':
        raise ValueError('database identity/read-only guard mismatch')
    columns={r[0]:r[1] for r in conn.execute(text("SELECT column_name,data_type FROM information_schema.columns WHERE table_schema='public' AND table_name='daily_price'"))}
    if columns.get('limit_times')!='integer': raise ValueError('unexpected daily_price.limit_times schema')
    return dict(database=db,transaction_read_only=True,isolation='repeatable read',
        snapshot=conn.execute(text('SELECT txid_current_snapshot()::text')).scalar_one())


def validate_plan(plan):
    prior=Path(plan['prior_path'])
    if sha(prior/'checksums.json')!=plan['prior_manifest_sha256']:
        raise ValueError('prior manifest changed')
    verify_manifest(prior)
    if plan['policy']!=definition() or plan['sql']!=SQL:
        raise ValueError('research policy/query changed')
    for f,h in plan['code_sha256'].items():
        if sha(ROOT/f)!=h: raise ValueError('frozen implementation changed')
    queries=query_plan(read(prior/'replay/downstream_comparison.json')['promotion_dependencies'])
    if queries!=plan['queries']: raise ValueError('dependency keys changed')
    return prior


def prepare(output):
    new_output(output)
    prior=ROOT/'reports/multi_axis_events_20261023'
    verify_manifest(prior)
    plan=dict(policy=definition(),sql=SQL,prior_path=str(prior),
        prior_manifest_sha256=sha(prior/'checksums.json'),
        queries=query_plan(read(prior/'replay/downstream_comparison.json')['promotion_dependencies']),
        code_sha256={f:sha(ROOT/f) for f in CODE},
        production_writes=0,rows_merged=False,signals_generated=False,returns_computed=False)
    plan['planned_target_keys']=sum(len(q['query_codes']) for q in plan['queries'])
    validate_plan(plan)
    output.mkdir(parents=True)
    write_json(output/'plan.json',plan)
    manifest(output)
    print('PROMOTION_PLAN_FROZEN',len(plan['queries']),'days',plan['planned_target_keys'],'target keys',flush=True)


def capture(bundle,output):
    new_output(output);verify_manifest(bundle)
    plan=read(bundle/'plan.json');validate_plan(plan)
    bundle_hash=sha(bundle/'checksums.json')
    output.mkdir(parents=True);(output/'prices').mkdir()
    summary=dict(status='read_only_dependency_capture_not_full_factors',
        frozen_bundle_sha256=bundle_hash,captured_at=datetime.now(timezone.utc).isoformat(),
        snapshots=[],receipts=[],production_writes=0,rows_merged=False,signals_generated=False,returns_computed=False,
        historical_availability='unverified current database reconstruction',source_fallbacks=0)
    engines={db:engine_for_database(db) for db in sorted({q['database'] for q in plan['queries']})}
    try:
        with ExitStack() as stack:
            connections={db:stack.enter_context(e.connect()) for db,e in engines.items()}
            for db,conn in connections.items():
                summary['snapshots'].append(read_only_snapshot(conn,db))
            for query in plan['queries']:
                day,db=query['date'],query['database']
                result=connections[db].execute(text(SQL),dict(day=day,codes=query['query_codes']))
                rows=[dict(r._mapping) for r in result]
                comparison=compare_promotion(query,rows)
                file=output/'prices'/f'{day}.json'
                write_json(file,rows)
                summary['receipts'].append(dict(date=day,database=db,rows=len(rows),
                    expected_rows=len(query['query_codes']),path=str(file.relative_to(output)),sha256=sha(file),
                    strict_dependency_complete=comparison['numeric_rates_verified']))
            for conn in connections.values():
                if conn.execute(text('SHOW transaction_read_only')).scalar_one()!='on':
                    raise ValueError('read-only guard lost')
    finally:
        for engine in engines.values(): engine.dispose()
    validate_plan(plan);verify_manifest(bundle)
    if sha(bundle/'checksums.json')!=bundle_hash: raise ValueError('frozen plan changed')
    write_json(output/'summary.json',summary);manifest(output)
    print('PROMOTION_CAPTURED',len(summary['receipts']),'days',sum(r['rows'] for r in summary['receipts']),'rows',flush=True)


def coverage(prior):
    old=read(prior/'frozen/plan.json')
    identity=Path(old['identity_path'])
    if sha(identity/'checksums.json')!=old['identity_manifest_sha256']: raise ValueError('old identity changed')
    verify_manifest(identity)
    paths={k:Path(v) for k,v in read(identity/'frozen/plan.json')['paths'].items()}
    for folder in paths.values(): verify_manifest(folder)
    evidence=paths['previous']/'evidence_final';repairs=paths['repairs']
    targets={(t['date'],t['endpoint']):t for t in read(repairs/'summary.json')['targets']}
    calendar=read(evidence/'plan.json')
    cases=[]
    for day,code,token,aliases in [('20260820','920059.BJ','双英',('874617',)),('20261019','603337.SH','杰克',())]:
        observations=[]
        for date in calendar['dependency_dates']:
            target=targets.get((date,'kpl_list'))
            file=repairs/target['path'] if target else evidence/'raw'/f'kpl_list_{date}.json'
            if target and sha(file)!=target['sha256']: raise ValueError('staged coverage candidate changed')
            observed=coverage_observation(date,read(file),code=code,name_token=token,alias_digits=aliases)
            observed.update(origin='frozen_staged_not_merged' if target else 'frozen_database_raw',
                path=str(file),sha256=sha(file))
            observations.append(observed)
        event=next(r for r in read(evidence/'normalized_events.json') if (r['trade_date'],r['ts_code'])==(day,code))
        if not event['source_gap']: raise ValueError('frozen source gap unexpectedly changed')
        exact=next(r for r in observations if r['date']==day)
        cases.append(dict(date=day,symbol=code,observations=observations,
            observed_exact_code_days=sum(bool(r['exact_code_rows']) for r in observations),
            observed_name_token_days=sum(bool(r['name_token_rows']) for r in observations),
            historical_code_lead_days=sum(bool(r['historical_code_leads']) for r in observations),
            target_day_exact_rows=len(exact['exact_code_rows']),target_day_bj_symbols=exact['bj_symbols'],
            raw_limit_type=event['ll_limit'],raw_first_time=event['ll_first_time'],
            disposition='blocked_unchanged_requires_provider_coverage_or_auction_definition_evidence',
            alias_merge_applied=False,absence_is_not_provider_rule=True))
    return dict(status='coverage_observations_complete_causes_unproven',cases=cases,
        primary_review=read(ROOT/'docs/source_gap_review_20261024.json'),
        blockers_cleared=0,source_gaps_waived=False,raw_rows_added=0)


def replay(bundle,capture_folder,output):
    new_output(output);verify_manifest(bundle);verify_manifest(capture_folder)
    plan=read(bundle/'plan.json');prior=validate_plan(plan)
    bundle_hash=sha(bundle/'checksums.json');capture_hash=sha(capture_folder/'checksums.json')
    captured=read(capture_folder/'summary.json')
    if captured['frozen_bundle_sha256']!=bundle_hash or captured['production_writes']!=0 or captured['source_fallbacks']!=0:
        raise ValueError('unexpected capture provenance')
    snapshots=captured['snapshots']
    if (len(snapshots)!=len({q['database'] for q in plan['queries']})
            or {r['database'] for r in snapshots}!={q['database'] for q in plan['queries']}
            or any(r['transaction_read_only'] is not True or r['isolation']!='repeatable read' for r in snapshots)):
        raise ValueError('missing read-only transaction receipt')
    receipts=captured['receipts']
    if [r['date'] for r in receipts]!=[q['date'] for q in plan['queries']]:
        raise ValueError('missing/duplicate/reordered dependency capture')
    comparisons=[]
    for query,receipt in zip(plan['queries'],receipts):
        file=(capture_folder/receipt['path']).resolve()
        if not file.is_relative_to(capture_folder.resolve()) or sha(file)!=receipt['sha256'] or receipt['database']!=query['database']:
            raise ValueError('price path/hash/source mismatch')
        rows=read(file)
        if receipt['rows']!=len(rows) or receipt['expected_rows']!=len(query['query_codes']):
            raise ValueError('receipt row counts changed')
        comparison=compare_promotion(query,rows)
        if receipt['strict_dependency_complete']!=comparison['numeric_rates_verified']:
            raise ValueError('receipt completeness claim changed')
        shuffled=list(rows);random.Random(20261024).shuffle(shuffled)
        if compare_promotion(query,list(reversed(rows)))!=comparison or compare_promotion(query,shuffled)!=comparison:
            raise ValueError('order-sensitive promotion calculation')
        comparisons.append(comparison)
    covered=coverage(prior)
    result=dict(status='promotion_dependencies_reproduced_source_gaps_retained',
        frozen_bundle_sha256=bundle_hash,capture_manifest_sha256=capture_hash,
        signal_days=len(comparisons),target_keys=plan['planned_target_keys'],
        captured_rows=sum(r['rows'] for r in receipts),numeric_verified_days=sum(r['numeric_rates_verified'] for r in comparisons),
        blocked_dependency_days=[r['date'] for r in comparisons if not r['numeric_rates_verified']],
        different_numeric_rate_days=[r['date'] for r in comparisons if r['numeric_rates_equal'] is False],
        all_dependency_sets_equal=all(r['dependencies_equal'] for r in comparisons),
        legacy_gate_blocked_events=5,hypothetical_multi_axis_blocked_events=2,source_gap_blockers_cleared=0,
        concept_catalog_blockers_retained=['20260817','20260824'],source_lineage_blocker_groups_retained=4,
        full_factor_snapshots_complete=False,historical_availability='unverified',production_deployed=False,
        production_writes=0,rows_merged=False,signals_generated=False,returns_computed=False,new_api_requests=0)
    validate_plan(plan);verify_manifest(capture_folder)
    if sha(capture_folder/'checksums.json')!=capture_hash: raise ValueError('capture changed during replay')
    output.mkdir(parents=True)
    write_json(output/'promotion_comparison.json',comparisons)
    write_json(output/'source_gap_audit.json',covered)
    write_json(output/'summary.json',result);manifest(output)
    print('PROMOTION_REPLAY',result['numeric_verified_days'],'of',len(comparisons),'verified;',
        len(result['blocked_dependency_days']),'dependency-blocked days;',len(result['different_numeric_rate_days']),'rate changes',flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode',choices=['prepare','capture','replay'])
    p.add_argument('--bundle',type=Path);p.add_argument('--capture',type=Path)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    if a.mode=='prepare': prepare(a.output)
    elif a.bundle is None: p.error('--bundle required')
    elif a.mode=='capture': capture(a.bundle,a.output)
    elif a.capture is None: p.error('--capture required')
    else: replay(a.bundle,a.capture,a.output)


if __name__=='__main__':main()
