"""Offline reproducibility checks for expanded identity audit, not gate approval."""
import argparse
from collections import Counter
from pathlib import Path

import pandas as pd

import m6_daily_signal as m6
from historical_identity_replay import sha,write_json
from limit_event_normalized import verify_normalized_row_hash
from replay_non_st_research import read
from research_expanded_integrity import reconcile,digest
from research_identity_display_v2 import event_identities,definition
from research_non_st_universe import classify,validate_st_snapshot
from verify_expanded_repair_candidates import verify_manifest


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--evidence',type=Path,required=True)
    p.add_argument('--identity',type=Path,required=True)
    p.add_argument('--repairs',type=Path,required=True)
    p.add_argument('--archives',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    if a.output.exists() or not a.output.resolve().is_relative_to(m6.PROJECT_ROOT/'reports'):
        p.error('new isolated output directory required')
    manifests={}
    for label in ['evidence','identity','repairs','archives']:
        folder=getattr(a,label)
        verify_manifest(folder)
        manifests[label]=sha(folder/'checksums.json')
    capture=read(a.evidence/'summary.json')
    summary=read(a.identity/'summary.json')
    if (summary['evidence_manifest_sha256']!=manifests['evidence']
            or summary['repairs_manifest_sha256']!=manifests['repairs']):
        raise ValueError('identity input manifest mismatch')
    if summary['policy_id']!=definition()['policy_id']:
        raise ValueError('identity policy changed')
    for item in [capture,summary,read(a.archives/'summary.json')]:
        for file,value in item.get('code_sha256',{}).items():
            if sha(m6.PROJECT_ROOT/file)!=value:
                raise ValueError('audit code changed')
    for file,value in capture['rules_sha256'].items():
        if sha(m6.PROJECT_ROOT/file)!=value:
            raise ValueError('frozen research rule changed')
    plan=read(a.evidence/'name_capture_plan.json')
    inherited=Path(plan['inherited_path'])
    if sha(inherited)!=plan['inherited_sha256']:
        raise ValueError('inherited names changed')
    old=read(inherited)
    history=read(a.identity/'name_history.json')
    expected=list(old['records'])
    files=sorted((a.identity/'name_history').glob('*.json'))
    missing=sorted(set(plan['missing'])-{file.stem for file in files})
    if missing!=sorted(x['symbol'] for x in summary['errors']):
        raise ValueError('undeclared missing historical names')
    for file in files:
        if file.stem not in plan['missing']:
            raise ValueError('unexpected captured name symbol')
        expected.extend(read(file))
    if history['records']!=expected or history['errors']!=summary['errors']:
        raise ValueError('aggregate history not reproducible from per-symbol evidence')
    events=pd.DataFrame(read(a.evidence/'normalized_events.json'))
    if (sorted(set(events.trade_date))!=capture['dependency_dates']
            or sorted(set(events.ts_code))!=plan['universe']
            or not all(verify_normalized_row_hash(r) for r in events.to_dict('records'))):
        raise ValueError('event snapshot inconsistent')
    identities=event_identities(events,history)
    identity_rows=[dict(event_key=[d,c],**v) for (d,c),v in sorted(identities.items())]
    if identity_rows!=read(a.identity/'identities.json'):
        raise ValueError('historical identity audit not reproducible')
    snapshots={d:read(a.repairs/'st_snapshots'/f'{d}.json') for d in capture['dependency_dates']}
    for day,snapshot in snapshots.items():
        validate_st_snapshot(day,snapshot)
    decision=classify(events,snapshots,identities)
    decision['policy_id']=definition()['policy_id']
    decision['display_comparisons']=[dict(date=d,symbol=c,**v['display_comparison'])
        for (d,c),v in identities.items() if 'display_comparison' in v]
    if digest(decision)!=digest(read(a.identity/'scope_audit.json')):
        raise ValueError('non-ST/source scope audit not reproducible')
    targets=read(a.repairs/'summary.json')['targets']
    checks=[reconcile(t['endpoint'],t['date'],read(a.evidence/'raw'/f"{t['endpoint']}_{t['date']}.json"),
        read(a.repairs/t['path'])) for t in targets]
    def indexed(items):
        result={(r['date'],r['endpoint']):r for r in items}
        if len(result)!=len(items):
            raise ValueError('duplicate reconciliation target')
        return result
    if indexed(checks)!=indexed(capture['reconciliations']):
        raise ValueError('field comparison not reproducible')
    archives=read(a.archives/'summary.json')
    for file,value in archives['archive_hashes'].items():
        if sha(Path(file))!=value:
            raise ValueError('original raw archive changed')
    for item in [capture,summary,archives]:
        if any(item.get(f) is not False for f in ['rows_merged','signals_generated','returns_computed']):
            raise ValueError('unexpected integration/signal/return claim')
        if item.get('production_writes')!=0:
            raise ValueError('unexpected production mutation')
    a.output.mkdir(parents=True)
    result=dict(status='offline_audit_reproduced_full_window_still_blocked',
        manifests=manifests,events=len(events),dependency_days=len(snapshots),
        declared_signal_days=len(capture['signal_days']),symbols=len(plan['universe']),
        scope_counts=dict(Counter(x['scope'] for x in decision['audit'])),
        identity_capture_failures=missing,field_comparisons=len(checks),
        field_conflict_targets=capture['field_conflict_targets'],lineage_issues=capture['lineage_issues'],
        archive_issues=archives['issues'],catalog_reviews_retained=capture['catalog_reviews_retained'],
        production_writes=0,rows_merged=False,signals_generated=False,returns_computed=False,
        code_sha256={str(Path(__file__).relative_to(m6.PROJECT_ROOT)):sha(Path(__file__))})
    write_json(a.output/'summary.json',result)
    write_json(a.output/'checksums.json',{'summary.json':sha(a.output/'summary.json')})
    print('EXPANDED_OFFLINE_REPRODUCED',len(events),'events;',len(checks),'field comparisons;',
          result['scope_counts'],flush=True)


if __name__=='__main__':
    main()
