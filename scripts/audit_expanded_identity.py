"""Bounded full-event historical identity capture and frozen non-ST v2 audit."""
import argparse
from collections import Counter
from datetime import datetime,timezone
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor,as_completed
import threading
import time

import pandas as pd

import m6_daily_signal as m6
from capture_non_st_research import records
from historical_identity_replay import sha,write_json
from limit_event_normalized import verify_normalized_row_hash
from replay_non_st_research import read
from research_identity_display_v2 import event_identities,definition
from research_non_st_universe import classify,validate_st_snapshot
from runtime import get_tushare_pro
from verify_expanded_repair_candidates import verify_manifest


def validate_history(code,frame):
    required={'ts_code','name','start_date','end_date','ann_date','change_reason'}
    if (not required.issubset(frame.columns) or not 0<len(frame)<1000
            or not frame.ts_code.eq(code).all() or frame.duplicated().any()):
        raise ValueError('empty, capped, wrong-symbol or duplicate historical name response')
    return records(frame)


class RequestGate:
    """Shared start-rate and budget gate; provider calls run outside the lock."""
    def __init__(self,budget,interval=.65):
        self.budget,self.interval,self.count,self.last=budget,interval,0,None
        self.lock=threading.Lock()

    def reserve(self):
        with self.lock:
            if self.count>=self.budget:
                raise RuntimeError('frozen request budget exhausted')
            if self.last is not None:
                time.sleep(max(0,self.interval-(time.monotonic()-self.last)))
            self.count+=1
            self.last=time.monotonic()


def capture_name(code,gate,pro=None):
    if pro is None:
        pro=get_tushare_pro()
    for attempt in range(2):
        try:
            gate.reserve()
            frame=pro.namechange(ts_code=code,fields='ts_code,name,start_date,end_date,ann_date,change_reason')
            return validate_history(code,frame)
        except Exception:
            if attempt==1:
                raise


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--evidence',type=Path,required=True)
    p.add_argument('--repairs',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--resume-evidence',type=Path)
    a=p.parse_args()
    if a.output.exists() or not a.output.resolve().is_relative_to(m6.PROJECT_ROOT/'reports'):
        p.error('new isolated output required')
    inputs=verify_manifest(a.evidence)
    repair_inputs=verify_manifest(a.repairs)
    capture=read(a.evidence/'summary.json')
    rules=capture['rules_sha256']
    if any(sha(m6.PROJECT_ROOT/f)!=h for f,h in rules.items()):
        raise ValueError('frozen rules changed')
    plan=read(a.evidence/'name_capture_plan.json')
    inherited=Path(plan['inherited_path'])
    checks=verify_manifest(inherited.parent)
    if checks.get(inherited.name)!=plan['inherited_sha256']:
        raise ValueError('inherited history changed')
    old=read(inherited)
    if old.get('errors'):
        raise ValueError('inherited history has errors')
    events=pd.DataFrame(read(a.evidence/'normalized_events.json'))
    if (sorted(set(events.trade_date))!=capture['dependency_dates']
            or sorted(set(events.ts_code))!=plan['universe']
            or not all(verify_normalized_row_hash(r) for r in events.to_dict('records'))):
        raise ValueError('event snapshot integrity failed')
    if sorted(set(plan['universe'])-set(old['universe']))!=plan['missing']:
        raise ValueError('name capture plan incomplete')
    if len(plan['missing'])*2>plan['request_budget']:
        raise ValueError('frozen name capture request budget too small; do not silently truncate')
    a.output.mkdir(parents=True)
    (a.output/'name_history').mkdir()
    write_json(a.output/'planned_symbols.json',plan)
    summary=dict(captured_at=datetime.now(timezone.utc).isoformat(),
        production_writes=0,rows_merged=False,signals_generated=False,returns_computed=False,
        execution_ready=False,historical_availability='unverified reconstruction',
        policy_id=definition()['policy_id'],errors=[],requests_budget=plan['request_budget'],
        inherited_history_sha256=sha(inherited),inherited_manifest_sha256=sha(inherited.parent/'checksums.json'),
        evidence_manifest_sha256=sha(a.evidence/'checksums.json'),
        repairs_manifest_sha256=sha(a.repairs/'checksums.json'),rules_sha256=rules)
    rows=list(old['records'])
    reused={}
    prior_upper=0
    if a.resume_evidence:
        verify_manifest(a.resume_evidence)
        receipt=read(a.resume_evidence/'resume_receipt.json')
        if read(a.resume_evidence/'planned_symbols.json')!=plan:
            raise ValueError('resume scope changed')
        for file in sorted((a.resume_evidence/'name_history').glob('*.json')):
            code=file.stem
            if code not in plan['missing']:
                raise ValueError('unexpected resume symbol')
            reused[code]=validate_history(code,pd.DataFrame(read(file)))
        if receipt['captured_symbols']!=sorted(reused):
            raise ValueError('resume receipt disagrees')
        prior_upper=receipt['request_upper_bound']
        summary['resume_manifest_sha256']=sha(a.resume_evidence/'checksums.json')
    todo=[c for c in plan['missing'] if c not in reused]
    if prior_upper+2*len(todo)>plan['request_budget']:
        raise ValueError('resume cannot fit frozen total budget')
    gate=RequestGate(plan['request_budget']-prior_upper)
    summary.update(concurrency=4,minimum_start_interval_seconds=.65,
        prior_requests_upper_bound=prior_upper,reused_captured_symbols=len(reused))
    write_json(a.output/'capture_execution_plan.json',dict(symbols=plan['missing'],fresh_symbols=todo,
        reused_symbols=sorted(reused),total_budget=plan['request_budget'],prior_requests_upper_bound=prior_upper,
        workers=4,minimum_start_interval_seconds=.65))
    captured_by_code=dict(reused)
    # runtime.get_tushare_pro writes the SDK cache. Initialize once before any
    # workers; DataApi.query builds a local request and has no shared session.
    pro=get_tushare_pro()
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures={pool.submit(capture_name,code,gate,pro):code for code in todo}
        for i,future in enumerate(as_completed(futures),1):
            code=futures[future]
            try:
                captured_by_code[code]=future.result()
                write_json(a.output/'name_history'/f'{code}.json',captured_by_code[code])
            except Exception as exc:
                summary['errors'].append(dict(symbol=code,error=type(exc).__name__,reason='name_history_capture_invalid'))
            if i%50==0 or i==len(todo):
                print('EXPANDED_NAMES',i,'of',len(todo),'fresh; reused',len(reused),'errors',len(summary['errors']),flush=True)
    for code in sorted(captured_by_code):
        if code in reused:
            write_json(a.output/'name_history'/f'{code}.json',captured_by_code[code])
        rows.extend(captured_by_code[code])
    history=dict(provider='Tushare namechange',records=rows,universe=sorted(set(old['universe'])|set(plan['universe'])),
        errors=summary['errors'],historical_availability='unverified reconstruction')
    write_json(a.output/'name_history.json',history)
    snapshots={d:read(a.repairs/'st_snapshots'/f'{d}.json') for d in capture['dependency_dates']}
    for day,snapshot in snapshots.items():
        validate_st_snapshot(day,snapshot)
    identities=event_identities(events,history)
    decision=classify(events,snapshots,identities)
    decision['policy_id']=summary['policy_id']
    decision['display_comparisons']=[dict(date=d,symbol=c,**v['display_comparison'])
        for (d,c),v in identities.items() if 'display_comparison' in v]
    write_json(a.output/'identities.json',[dict(event_key=[d,c],**v) for (d,c),v in sorted(identities.items())])
    write_json(a.output/'scope_audit.json',decision)
    per_day=[]
    for day in capture['dependency_dates']:
        audit=[r for r in decision['audit'] if r['date']==day]
        per_day.append(dict(date=day,event_rows=len(audit),scope_counts=dict(Counter(r['scope'] for r in audit)),
            issue_count=sum(r['scope']=='blocked' for r in audit)))
    summary.update(status='identity_audit_complete_full_replay_blocked',scope_status=decision['status'],
        event_rows=len(events),symbols=len(plan['universe']),new_name_symbols=len(plan['missing']),
        requests_used=gate.count,total_requests_upper_bound=prior_upper+gate.count,
        scope_counts=dict(Counter(r['scope'] for r in decision['audit'])),
        identity_statuses=dict(Counter(v['status'] for v in identities.values())),
        identity_reason_counts=dict(Counter(reason for v in identities.values() for reason in v['reasons'])),
        scope_issue_counts=dict(Counter(reason for r in decision['issues'] for reason in r.get('reasons',[r.get('reason')]))),
        display_comparisons=len(decision['display_comparisons']),daily=per_day,
        catalog_reviews_retained=capture['catalog_reviews_retained'],
        pending=['two concept catalog reviews','exact original CSV/source-row-hash reconstruction',
            'full isolated feature snapshot','full-window deterministic preview and boundary checks'])
    if decision['issues'] or summary['errors']:
        summary['pending'].insert(0,'historical identity/source disagreement review; no policy relaxation')
    if capture['field_conflict_targets'] or capture['lineage_issues']:
        summary['pending'].insert(0,'raw candidate field or stored-chain conflicts')
    summary['code_sha256']={str(f.relative_to(m6.PROJECT_ROOT)):sha(f) for f in
        [Path(__file__),Path(__file__).with_name('research_identity_display_v2.py'),
         Path(__file__).with_name('historical_identity.py'),Path(__file__).with_name('research_non_st_universe.py')]}
    if (inputs!=verify_manifest(a.evidence) or repair_inputs!=verify_manifest(a.repairs)
            or any(sha(m6.PROJECT_ROOT/f)!=h for f,h in rules.items())):
        raise ValueError('input evidence or frozen rules changed')
    write_json(a.output/'summary.json',summary)
    write_json(a.output/'checksums.json',{str(f.relative_to(a.output)):sha(f) for f in
        sorted(a.output.rglob('*')) if f.is_file()})
    print('EXPANDED_IDENTITY_DONE',summary['scope_status'],summary['scope_counts'],flush=True)


if __name__=='__main__':
    main()
