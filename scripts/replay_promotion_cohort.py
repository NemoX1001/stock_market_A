"""Freeze/replay a suspension-aware research metric from offline evidence only."""
import argparse
from collections import Counter
from copy import deepcopy
from pathlib import Path
import random

from historical_identity_replay import sha,write_json
from replay_non_st_research import read
from research_identity_corrections_v3 import digest
from research_promotion_cohort import definition,cohort,threshold_view
from research_promotion_snapshot import query_plan
from verify_expanded_repair_candidates import verify_manifest

ROOT=Path(__file__).resolve().parents[1]
CODE=['schemas/research_promotion_cohort_v2.json','scripts/research_promotion_cohort.py',
    'scripts/replay_promotion_cohort.py','tests/test_research_promotion_cohort.py',
    'scripts/research_promotion_snapshot.py','scripts/first_board_scoring.py',
    'schemas/first_board_scoring_v1.json','scripts/report_market_context.py']


def new_output(path):
    if path.exists() or not path.resolve().is_relative_to(ROOT/'reports'):
        raise ValueError('new isolated report directory required')


def manifest(path):
    write_json(path/'checksums.json',{str(p.relative_to(path)):sha(p)
        for p in sorted(path.rglob('*')) if p.is_file() and p!=path/'checksums.json'})


def load_source(plan):
    prior=Path(plan['prior_path'])
    if sha(prior/'checksums.json')!=plan['prior_manifest_sha256']:raise ValueError('prior manifest changed')
    verify_manifest(prior)
    if plan['policy']!=definition():raise ValueError('cohort policy changed')
    for f,h in plan['code_sha256'].items():
        if sha(ROOT/f)!=h:raise ValueError('frozen code/threshold changed')
    oldplan=read(prior/'frozen/plan.json')
    for f,h in oldplan['code_sha256'].items():
        if sha(ROOT/f)!=h:raise ValueError('strict v1 implementation changed')
    original=Path(oldplan['prior_path'])
    if sha(original/'checksums.json')!=oldplan['prior_manifest_sha256']:raise ValueError('multi-axis dependency source changed')
    verify_manifest(original)
    queries=query_plan(read(original/'replay/downstream_comparison.json')['promotion_dependencies'])
    if queries!=oldplan['queries'] or queries!=plan['queries']:raise ValueError('cohort dependency changed')
    capture=read(prior/'capture/summary.json')
    if capture['frozen_bundle_sha256']!=sha(prior/'frozen/checksums.json'):raise ValueError('price snapshot plan mismatch')
    if len(capture['receipts'])!=len(queries):raise ValueError('incomplete original capture')
    prices={}
    for query,receipt in zip(queries,capture['receipts']):
        if receipt['date']!=query['date'] or receipt['database']!=query['database']:raise ValueError('price receipt key/source mismatch')
        file=(prior/'capture'/receipt['path']).resolve()
        if not file.is_relative_to((prior/'capture').resolve()) or sha(file)!=receipt['sha256']:raise ValueError('price hash mismatch')
        prices[query['date']]=read(file)
    checks=prior/'missing_price_checks'
    check_plan=read(checks/'plan.json');check_summary=read(checks/'summary.json')
    if (sha(prior/'replay/checksums.json')!=check_plan['replay_manifest_sha256']
            or len(check_summary['receipts'])!=len(check_plan['queries'])):
        raise ValueError('paired evidence source plan changed')
    evidence={}
    for query,receipt in zip(check_plan['queries'],check_summary['receipts']):
        if query['endpoint']!=receipt['endpoint'] or query['params']!=receipt['params'] or receipt['status']!='captured':
            raise ValueError('missing or changed response receipt')
        day,code=query['params']['trade_date'],query['params']['ts_code']
        endpoint=query['endpoint']
        if endpoint not in {'daily','suspend_d'}:raise ValueError('unexpected evidence endpoint')
        envelope=evidence.setdefault((day,code),dict(date=day,symbol=code,response_sha256={}))
        if endpoint in envelope:raise ValueError('duplicate paired response')
        file=(checks/receipt['path']).resolve()
        if not file.is_relative_to(checks.resolve()) or sha(file)!=receipt['sha256']:raise ValueError('paired response changed')
        envelope[endpoint]=read(file)
        envelope['response_sha256'][endpoint]=receipt['sha256']
        envelope['daily_response_complete' if endpoint=='daily' else 'suspension_response_complete']=True
    allowed={(q['date'],code) for q in queries for code in q['query_codes']}
    if set(evidence)-allowed:raise ValueError('evidence outside frozen cohort')
    score=read(ROOT/'schemas/first_board_scoring_v1.json')['scoring']['component_breaks']['market_promotion_rate']
    if score!=plan['score_spec']:raise ValueError('score specification changed')
    return prior,prices,evidence


def prepare(output):
    new_output(output)
    prior=ROOT/'reports/promotion_dependencies_20261024'
    verify_manifest(prior)
    oldplan=read(prior/'frozen/plan.json')
    scoring=read(ROOT/'schemas/first_board_scoring_v1.json')
    plan=dict(policy=definition(),prior_path=str(prior),prior_manifest_sha256=sha(prior/'checksums.json'),
        queries=oldplan['queries'],score_spec=scoring['scoring']['component_breaks']['market_promotion_rate'],
        report_promotion_predicate=dict(operator='>',value=.4,other_inputs_not_recomputed=True),
        code_sha256={f:sha(ROOT/f) for f in CODE},new_api_requests=0,database_connections=0,
        production_writes=0,signals_generated=False,returns_computed=False)
    _,prices,evidence=load_source(plan)
    plan['price_payload_sha256']=digest(prices)
    plan['paired_evidence_sha256']=digest([dict(event_key=list(k),**v) for k,v in sorted(evidence.items())])
    output.mkdir(parents=True);write_json(output/'plan.json',plan);manifest(output)
    print('PROMOTION_COHORT_RULES_FROZEN',len(plan['queries']),'days;',len(evidence),'paired observations',flush=True)


def calculate(plan,prices,evidence):
    results=[]
    for query in plan['queries']:
        day=query['date'];rows=prices[day]
        # Validate the full captured union, then each original cohort independently.
        cohort(day,query['query_codes'],rows,{c:proof for (d,c),proof in evidence.items() if d==day})
        outputs={}
        for label in ['before','after']:
            wanted=query[label+'_codes']
            current_rows=[r for r in rows if r['ts_code'] in wanted]
            proof={c:value for (d,c),value in evidence.items() if d==day and c in wanted}
            value=cohort(day,wanted,current_rows,proof)
            value['primary_threshold_view']=threshold_view(value['cohort_primary']['rate'],plan['score_spec'])
            value['comparator_threshold_view']=threshold_view(value['excluding_observed_suspension_comparator']['rate'],plan['score_spec'])
            value['legacy_missing_row_ignored_compatibility_rate']=(round(sum(r['limit_times']>=2 for r in current_rows)/len(wanted),6)
                if value['status']=='research_cohort_resolved' and wanted else None)
            outputs[label]=value
        results.append(dict(date=day,previous=query['previous'],database=query['database'],**outputs,
            same_cohort_primary_rates=outputs['before']['cohort_primary']==outputs['after']['cohort_primary'],
            same_excluding_suspension_comparator=outputs['before']['excluding_observed_suspension_comparator']==outputs['after']['excluding_observed_suspension_comparator']))
    return results


def replay(bundle,output):
    new_output(output);verify_manifest(bundle)
    bundle_hash=sha(bundle/'checksums.json');plan=read(bundle/'plan.json')
    prior,prices,evidence=load_source(plan)
    if (digest(prices)!=plan['price_payload_sha256']
            or digest([dict(event_key=list(k),**v) for k,v in sorted(evidence.items())])!=plan['paired_evidence_sha256']):
        raise ValueError('frozen input payload changed')
    results=calculate(plan,prices,evidence)
    strict=read(prior/'replay/promotion_comparison.json')
    if len(strict)!=len(results):raise ValueError('signal-day count changed')
    for original,current in zip(strict,results):
        if original['date']!=current['date']:raise ValueError('signal calendar changed')
        for label in ['before','after']:
            if current[label]['strict_v1']!=original[label]:raise ValueError('strict v1 baseline not reproduced')
    for mode in ['reverse','shuffle_seed_20261025']:
        copied=deepcopy(prices)
        for rows in copied.values():
            if mode=='reverse':rows.reverse()
            else:random.Random(20261025).shuffle(rows)
        if digest(calculate(plan,copied,evidence))!=digest(results):raise ValueError('order-sensitive cohort outcome')
    differences=[]
    threshold_changes=[]
    for row in results:
        value=row['before'];main=value['cohort_primary'];alt=value['excluding_observed_suspension_comparator']
        if main['rate']!=alt['rate']:
            differences.append(dict(date=row['date'],suspended_codes=value['suspension_observed_codes'],
                primary=main,excluding_suspension_comparator=alt,
                difference_percentage_points=round((alt['rate']-main['rate'])*100,6) if None not in (alt['rate'],main['rate']) else None))
        if value['primary_threshold_view']!=value['comparator_threshold_view']:
            threshold_changes.append(dict(date=row['date'],primary=value['primary_threshold_view'],comparator=value['comparator_threshold_view']))
    summary=dict(status='suspension_cohort_research_reproduced_project_still_blocked',
        frozen_bundle_sha256=bundle_hash,signal_days=len(results),cohort_members=sum(len(r['before']['members']) for r in results),
        stored_price_rows=sum(len(rows) for rows in prices.values()),
        strict_v1_complete_days=sum(r['before']['strict_v1']['status']=='complete' for r in results),
        resolved_research_cohort_days=sum(r['before']['status']=='research_cohort_resolved' for r in results),
        research_blocked_days=[r['date'] for r in results if r['before']['status']!='research_cohort_resolved'],
        member_outcome_counts=dict(Counter(m['outcome'] for r in results for m in r['before']['members'])),
        all_before_after_primary_equal=all(r['same_cohort_primary_rates'] for r in results),
        all_before_after_comparator_equal=all(r['same_excluding_suspension_comparator'] for r in results),
        legacy_numeric_compatibility=all(r['before']['cohort_primary']['rate']==r['before']['legacy_missing_row_ignored_compatibility_rate'] for r in results),
        comparator_difference_days=differences,threshold_view_changes=threshold_changes,
        threshold_checks_are_not_full_signal_recomputation=True,comparator_not_certified_tradable=True,
        old_price_rows_filled=0,strict_v1_changed=False,source_gap_blockers_cleared=0,
        legacy_v3_blocked_events=5,hypothetical_multi_axis_blocked_events=2,
        concept_catalog_blockers_retained=['20260817','20260824'],source_lineage_blocker_groups_retained=4,
        full_factor_snapshots_complete=False,new_api_requests=0,database_connections=0,
        historical_availability='unverified current reconstruction',retrospective_case_derived=True,
        production_deployed=False,production_writes=0,signals_generated=False,returns_computed=False)
    load_source(plan);verify_manifest(bundle)
    if sha(bundle/'checksums.json')!=bundle_hash:raise ValueError('frozen bundle changed')
    output.mkdir(parents=True)
    write_json(output/'cohort_comparison.json',results);write_json(output/'summary.json',summary);manifest(output)
    print('PROMOTION_COHORT_REPLAY',summary['strict_v1_complete_days'],'strict days;',summary['resolved_research_cohort_days'],'research days;',
        len(differences),'comparator difference days;',len(threshold_changes),'threshold view changes',flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode',choices=['prepare','replay']);p.add_argument('--bundle',type=Path)
    p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    if a.mode=='prepare':prepare(a.output)
    elif a.bundle is None:p.error('--bundle required')
    else:replay(a.bundle,a.output)


if __name__=='__main__':main()
