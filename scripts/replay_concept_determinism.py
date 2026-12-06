"""Offline comparison plus full-row permutation invariance; no returns or DB."""
import argparse
import hashlib
import json
from pathlib import Path

import pandas as pd

import m6_daily_signal as m6
from historical_identity_replay import LINES,compare,sha,write_json
from replay_non_st_research import boundary_frame,read,verify_evidence
from research_identity_display_v2 import event_identities
from research_non_st_universe import classify,dependency_calendar,filter_context
import research_concept_determinism as fixed
from source_coverage_sensitivity import build_lines as legacy_build,csv_frame,difference,export
from three_line_history import audit_history

PERMUTATIONS = ('original','reverse','shuffle_0','shuffle_1','shuffle_2')


def permute(frame,variant):
    if variant=='original':
        return frame.copy(deep=True)
    if variant=='reverse':
        return frame.iloc[::-1].copy()
    return frame.sample(frac=1,random_state=int(variant.split('_')[1])).copy()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence',type=Path,required=True)
    parser.add_argument('--baseline',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    if not args.output.resolve().is_relative_to(m6.PROJECT_ROOT/'reports'):
        parser.error('research output must be isolated under reports')
    contract = fixed.contract()
    policy_sha = sha(fixed.CONTRACT_PATH)
    active_code = {str(p.relative_to(m6.PROJECT_ROOT)):sha(p)
                   for p in (Path(__file__),Path(fixed.__file__))}
    meta,checks = verify_evidence(args.evidence)
    baseline_checks = read(args.baseline/'checksums.json')
    for name,value in baseline_checks.items():
        if sha(args.baseline/name)!=value:
            raise ValueError('baseline evidence changed')
    old = read(args.baseline/'summary.json')
    if old['policy_id']!='research_non_st_universe_v2' or old['signal_days']!=meta['signal_days']:
        raise ValueError('wrong baseline universe or window')
    for name,value in old['code_sha256'].items():
        if sha(m6.PROJECT_ROOT/name)!=value:
            raise ValueError('legacy code changed')
    previous = dependency_calendar(read(args.evidence/'calendar.json'),meta['signal_days'])
    if previous!=meta['previous'] or meta['errors']:
        raise ValueError('incomplete evidence closure')
    args.output.mkdir(parents=True,exist_ok=False)
    write_json(args.output/'contract.json',contract)
    events = pd.DataFrame(read(args.evidence/'normalized_events.json'))
    identities = event_identities(events,read(args.evidence/'name_history.json'))
    deps = meta['dependency_dates']
    snapshots = {d:read(args.evidence/f'st_{d}.json') for d in deps}
    scope = classify(events,snapshots,identities)
    if scope['issues']:
        write_json(args.output/'blocked_scope.json',scope)
        raise ValueError('unresolved universe; no shortened replay allowed')
    raw = {d:pd.DataFrame(read(args.evidence/f'kpl_{d}.json')) for d in deps}
    concepts = {d:pd.DataFrame(read(args.evidence/f'concepts_{d}.json')) for d in deps}
    events,raw,concepts = filter_context(events,raw,concepts,scope)
    basic = pd.DataFrame(read(args.evidence/'stock_basic.json')).set_index('ts_code')
    summary = dict(policy_id=contract['policy_id'],policy_sha256=policy_sha,
        universe_policy='research_non_st_universe_v2',signal_days=meta['signal_days'],
        previous=previous,production_writes=0,returns_computed=False,
        historical_availability='unverified reconstruction',
        verification='shared frozen strategy calculation; baseline reproduction and saved hash/semantics checks',
        evidence_checksums=checks,baseline_checksums=baseline_checks,
        comparisons=[],permutation_checks=[],baseline_sha256={},active_code_sha256=active_code)
    for day in meta['signal_days']:
        data = read(args.evidence/f'features_{day}.json')
        prices = pd.DataFrame(read(args.evidence/f'prices_{day}.json'))
        ids = {c:identities[(day,c)] for c in data['codes']}
        tail = (basic,data['positions'],ids,day,previous[day],data['index_pct'],
                data['market_value'],data['imbalance'])
        legacy,_,_ = legacy_build(events,raw,concepts,prices,*tail)
        expected = None
        for variant in PERMUTATIONS:
            frames,market,metrics,lead = fixed.build_lines(permute(events,variant),
                {d:permute(f,variant) for d,f in raw.items()},
                {d:permute(f,variant) for d,f in concepts.items()},
                permute(prices,variant),permute(basic,variant),*tail[1:])
            fingerprint = dict(signals={folder:digest(fixed.encoded_signal(frames[folder],folder))
                for folder,_,_ in LINES},concept_metrics={d:digest(f.to_csv(index=False).encode())
                for d,f in metrics.items()},lead=digest(json.dumps(lead,sort_keys=True).encode()),market=market)
            if expected is None:
                expected = fingerprint
                write_json(args.output/f'lead_concepts_{day}.json',lead)
                for d,frame in metrics.items():
                    dest = args.output/'concept_metrics'
                    dest.mkdir(parents=True,exist_ok=True)
                    frame.to_csv(dest/f'{d}.csv',index=False)
                bdir = args.output/'boundaries'
                bdir.mkdir(exist_ok=True)
                boundary_frame(frames['s27']).to_csv(bdir/f'{day}.csv',index=False)
                for folder,_,_ in LINES:
                    old_path = args.baseline/'non_st'/folder/'signals'/f'T_{day}.csv'
                    old_copy = args.output/'baseline_inputs'/folder/'signals'/old_path.name
                    old_copy.parent.mkdir(parents=True,exist_ok=True)
                    old_copy.write_bytes(old_path.read_bytes())
                    summary['baseline_sha256'][str(old_path)] = sha(old_path)
                    reproduced = args.output/'baseline_reproduced'/folder/'signals'/old_path.name
                    export(legacy[folder],folder,reproduced,preview=True)
                    before = csv_frame(old_path)
                    if compare(before,csv_frame(reproduced)):
                        raise ValueError('legacy baseline failed to reproduce')
                    after_path = args.output/folder/'signals'/old_path.name
                    export(frames[folder],folder,after_path,preview=True)
                    if sha(after_path)!=fingerprint['signals'][folder]:
                        raise ValueError('export differs from invariant signal encoding')
                    change = difference(before,csv_frame(after_path))
                    if change['removed_candidates']:
                        raise ValueError('factor revision must not change the candidate universe')
                    allowed = {'max_hot_num'}
                    if folder=='s27':
                        allowed |= {'theme_lead_share_delta','is_bc1','is_signal'}
                    if set(change['changed_fields'])-allowed:
                        raise ValueError('unexpected strategy/input field changed')
                    change.update(date=day,line=folder)
                    summary['comparisons'].append(change)
                    print('CONCEPT_REPLAY',day,folder,change['selected_before'],'->',
                          change['selected_after'],flush=True)
            elif fingerprint!=expected:
                write_json(args.output/'failed_invariance.json',dict(date=day,variant=variant,
                    expected=expected,actual=fingerprint))
                raise ValueError('permutation changed research outputs')
            summary['permutation_checks'].append(dict(date=day,variant=variant,
                status='reference' if variant=='original' else 'exact_match',fingerprint=fingerprint))
            print('CONCEPT_INVARIANCE',day,variant,'exact match',flush=True)
    summary['strict_audit'] = audit_history(args.output,meta['signal_days'])[0]
    if len(summary['strict_audit']['blockers'])!=len(meta['signal_days'])*len(LINES):
        raise ValueError('research preview unexpectedly admitted')
    if sha(fixed.CONTRACT_PATH)!=policy_sha:
        raise ValueError('policy changed during replay')
    if any(sha(m6.PROJECT_ROOT/p)!=value for p,value in active_code.items()):
        raise ValueError('active code changed during replay')
    if any(sha(Path(p))!=value for p,value in summary['baseline_sha256'].items()):
        raise ValueError('old signal file changed')
    for name,value in baseline_checks.items():
        if sha(args.baseline/name)!=value:
            raise ValueError('old baseline artifact changed')
    verify_evidence(args.evidence)
    summary.update(status='permutation_invariant_research_preview_only',
        originals_unchanged=True,execution_ready=False)
    summary['code_sha256'] = {str(p.relative_to(m6.PROJECT_ROOT)):sha(p) for p in
        [*sorted((m6.PROJECT_ROOT/'scripts').glob('*.py')),
         *sorted((m6.PROJECT_ROOT/'schemas').glob('*.json'))]}
    write_json(args.output/'summary.json',summary)
    write_json(args.output/'checksums.json',{str(p.relative_to(args.output)):sha(p)
        for p in sorted(args.output.rglob('*')) if p.is_file()})
    print('CONCEPT_DONE',summary['status'],flush=True)


if __name__=='__main__':
    main()
