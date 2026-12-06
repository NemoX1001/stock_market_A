"""Offline prepare/replay of a parallel event model and downstream sensitivity."""
import argparse
from collections import Counter
from copy import deepcopy
from pathlib import Path
import random

import pandas as pd

from historical_identity_replay import sha,write_json
from replay_non_st_research import read
from replay_identity_corrections_v3 import load_inputs,canonical_rows
from research_identity_corrections_v3 import event_identities,digest
from research_non_st_universe import classify
from research_multi_axis_events import definition,model_events,scope_sensitivity,compare_metrics
from verify_expanded_repair_candidates import verify_manifest

ROOT=Path(__file__).resolve().parents[1]
CODE=['schemas/research_multi_axis_events_v1.json','scripts/research_multi_axis_events.py',
    'scripts/replay_multi_axis_events.py','tests/test_research_multi_axis_events.py',
    'scripts/first_board_scoring.py','scripts/report_market_context.py',
    'scripts/m6_daily_signal.py','scripts/s2_6_daily_signal.py','scripts/s2_7_daily_signal.py',
    'schemas/limit_event_normalized_v1.json']


def new_output(path):
    if path.exists() or not path.resolve().is_relative_to(ROOT/'reports'):
        raise ValueError('new isolated report directory required')


def manifest(path):
    write_json(path/'checksums.json',{str(p.relative_to(path)):sha(p)
        for p in sorted(path.rglob('*')) if p.is_file() and p!=path/'checksums.json'})


def inputs(plan):
    identity=Path(plan['identity_path'])
    if sha(identity/'checksums.json')!=plan['identity_manifest_sha256']:
        raise ValueError('identity source manifest changed')
    verify_manifest(identity)
    if plan['policy']!=definition():
        raise ValueError('event policy changed')
    for file,value in plan['code_sha256'].items():
        if sha(ROOT/file)!=value:
            raise ValueError('frozen code or metric consumer changed')
    old_plan=read(identity/'frozen/plan.json')
    paths,events,history,ledger,calendar,snapshots=load_inputs(old_plan)
    if ledger!=read(identity/'frozen/ledger.json'):
        raise ValueError('identity ledger changed')
    identities=event_identities(events,history,ledger)
    if canonical_rows(identities)!=read(identity/'replay/identities.json'):
        raise ValueError('identity inputs not reproducible')
    baseline=classify(pd.DataFrame(events),snapshots,identities)
    baseline['policy_id']='research_identity_corrections_v3'
    baseline['audit'].sort(key=lambda r:(r['date'],r['symbol']))
    baseline['issues'].sort(key=lambda r:(r['date'],r.get('symbol','')))
    if digest(baseline)!=digest(read(identity/'replay/scope_audit.json')):
        raise ValueError('unchanged five-issue baseline not reproducible')
    evidence={}
    cases=paths['cases']
    receipts=read(cases/'capture/summary.json')['receipts']
    for receipt in receipts:
        if receipt['endpoint'] not in {'daily','stk_limit'}: continue
        if receipt['status']!='captured' or receipt['purpose']!='case':
            raise ValueError('unexpected case response')
        key=(receipt['params']['trade_date'],receipt['params']['ts_code'])
        file=cases/'capture'/receipt['path']
        if sha(file)!=receipt['sha256']:
            raise ValueError('price receipt mismatch')
        value=evidence.setdefault(key,dict(sha256={}))
        field='daily' if receipt['endpoint']=='daily' else 'limits'
        if field in value: raise ValueError('duplicate price receipt')
        value[field]=read(file)
        value['sha256'][receipt['endpoint']]=receipt['sha256']
    if any(set(v)!={'daily','limits','sha256'} for v in evidence.values()):
        raise ValueError('incomplete paired price evidence')
    return events,calendar,baseline,evidence


def prepare(output):
    new_output(output)
    identity=ROOT/'reports/identity_corrections_v3_20261023'
    plan=dict(policy=definition(),identity_path=str(identity),
        identity_manifest_sha256=sha(identity/'checksums.json'),
        code_sha256={file:sha(ROOT/file) for file in CODE},
        full_window_scope='all frozen events; no selective days or source-gap removal',
        production_writes=0,rows_merged=False,signals_generated=False,returns_computed=False)
    events,calendar,baseline,evidence=inputs(plan)
    plan.update(events_sha256=digest(events),calendar_sha256=digest(calendar),
        baseline_sha256=digest(baseline),paired_price_evidence_sha256=digest([
            dict(event_key=list(k),**v) for k,v in sorted(evidence.items())]))
    output.mkdir(parents=True)
    write_json(output/'plan.json',plan)
    manifest(output)
    print('MULTI_AXIS_RULES_FROZEN',len(events),'events;',len(evidence),'paired price cases',flush=True)


def rows(models):
    return [models[k] for k in sorted(models)]


def replay(bundle,output):
    new_output(output)
    verify_manifest(bundle)
    bundle_hash=sha(bundle/'checksums.json')
    plan=read(bundle/'plan.json')
    events,calendar,baseline,evidence=inputs(plan)
    if (digest(events)!=plan['events_sha256'] or digest(calendar)!=plan['calendar_sha256']
            or digest(baseline)!=plan['baseline_sha256']
            or digest([dict(event_key=list(k),**v) for k,v in sorted(evidence.items())])!=plan['paired_price_evidence_sha256']):
        raise ValueError('frozen input payload changed')
    models=model_events(events,evidence)
    preview=scope_sensitivity(baseline,models)
    metrics=compare_metrics(events,models,baseline,calendar)
    if preview['omitted_keys']!=baseline['omitted_keys'] or preview['st_codes']!=baseline['st_codes']:
        raise ValueError('ST scope changed')
    original_gap_keys={(r['date'],r['symbol']) for r in baseline['audit'] if 'non_st_source_gap' in r['reasons']}
    new_gap_keys={(r['date'],r['symbol']) for r in preview['audit'] if 'non_st_source_gap' in r['reasons']}
    if new_gap_keys!=original_gap_keys: raise ValueError('source gap silently waived')
    for mode in ['reverse','shuffle_seed_20261023']:
        copied=deepcopy(events)
        if mode=='reverse': copied.reverse()
        else: random.Random(20261023).shuffle(copied)
        if digest(rows(model_events(copied,evidence)))!=digest(rows(models)):
            raise ValueError('order-dependent multi-axis model')
        if digest(compare_metrics(copied,models,baseline,calendar))!=digest(metrics):
            raise ValueError('order-dependent downstream comparison')
    differences=[r for r in metrics['daily'] if r['lower_added'] or r['lower_removed']
        or not r['upper_sets_equal'] or not r['failed_upper_sets_equal']]
    summary=dict(status='multi_axis_research_preview_complete_project_still_blocked',
        policy_id=definition()['policy_id'],frozen_bundle_sha256=bundle_hash,
        events=len(events),dependency_days=len(calendar['dependency_dates']),signal_days=len(calendar['signal_days']),
        paired_price_evidence_cases=len(evidence),price_coverage_is_targeted_not_full_market=True,
        model_status_counts=dict(Counter(v['status'] for v in models.values())),
        price_state_counts=dict(Counter(v['close_price_state'] for v in models.values())),
        legacy_v3_counts=dict(Counter(r['scope'] for r in baseline['audit'])),
        hypothetical_multi_axis_counts=dict(Counter(r['scope'] for r in preview['audit'])),
        compatible_reinterpretation_keys=preview['cleared_legacy_conflict_keys'],
        hypothetical_remaining_issues=preview['issues'],legacy_v3_gate_changed=False,
        changed_market_count_days=differences,
        all_upper_sets_unchanged=all(r['upper_sets_equal'] for r in metrics['daily']),
        all_failed_upper_sets_unchanged=all(r['failed_upper_sets_equal'] for r in metrics['daily']),
        all_first_board_dependencies_unchanged=all(r['same_previous_first_board_codes'] for r in metrics['promotion_dependencies']),
        all_max_heights_unchanged=all(r['legacy_max_height']==r['axis_max_height'] for r in metrics['daily']),
        all_failed_claim_rates_unchanged=all(r['legacy_broken_rate']==r['axis_failed_claim_rate'] for r in metrics['daily']),
        down_threshold_crossings=[r['date'] for r in metrics['daily'] if r['down_count_over_30_before']!=r['down_count_over_30_after']],
        numeric_promotion_rates_recomputed=False,order_invariance=['reverse','shuffle_seed_20261023'],
        concept_catalog_blockers_retained=['20260817','20260824'],source_lineage_blocker_groups_retained=4,
        full_factor_snapshots_complete=False,retrospective_case_derived=True,unseen_validation_claim=False,
        historical_availability='unverified',production_deployed=False,production_writes=0,
        rows_merged=False,signals_generated=False,returns_computed=False)
    inputs(plan)
    verify_manifest(bundle)
    if sha(bundle/'checksums.json')!=bundle_hash: raise ValueError('plan changed during replay')
    output.mkdir(parents=True)
    write_json(output/'multi_axis_events.json',rows(models))
    write_json(output/'scope_sensitivity.json',preview)
    write_json(output/'downstream_comparison.json',metrics)
    write_json(output/'summary.json',summary)
    manifest(output)
    print('MULTI_AXIS_REPLAY',summary['legacy_v3_counts'],'-> hypothetical',summary['hypothetical_multi_axis_counts'],flush=True)
    print('MARKET_COUNT_CHANGED_DAYS',[r['date'] for r in differences],flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=['prepare','replay'])
    parser.add_argument('--bundle',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.mode=='prepare': prepare(args.output)
    elif args.bundle is None: parser.error('--bundle required')
    else: replay(args.bundle,args.output)


if __name__=='__main__': main()
