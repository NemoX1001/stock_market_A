"""Batch-verify five known cases and current bounded gap observations offline."""
from pathlib import Path
import argparse,json,sys
from copy import deepcopy
import requests,sqlalchemy.engine
from capture_factor_snapshot import read,write,sha,seal,verify,new_output
from capture_event_case_refresh import BASE,ROOT,require
from research_multi_axis_events import model_events,compare_metrics
from research_identity_corrections_v3 import digest
from research_event_case_resolution import classify_case,gap_observation
ATTEMPTS=[]
def guards():
    def deny(*args,**kwargs):ATTEMPTS.append('transport');raise RuntimeError('offline reconciliation')
    requests.Session.request=deny;sqlalchemy.engine.Engine.connect=deny
    def audit(event,args):
        if event in ['socket.connect','sqlite3.connect']:deny()
    sys.addaudithook(audit)
def replay(output,reverse):
    verify(BASE/'frozen');verify(BASE/'capture')
    plan=read(BASE/'frozen/plan.json');require(plan)
    prior=ROOT/'reports/multi_axis_events_20261023'
    old=read(prior/'frozen/plan.json')
    event_root=ROOT/'reports/expanded_integrity_20261023/evidence_final'
    events=read(event_root/'normalized_events.json');calendar=read(event_root/'plan.json')
    identity=Path(old['identity_path'])
    if sha(identity/'checksums.json')!=old['identity_manifest_sha256']:raise ValueError('identity reference changed')
    verify(identity)
    baseline=read(identity/'replay/scope_audit.json')
    if any(digest(v)!=old[k] for k,v in [('events_sha256',events),('calendar_sha256',calendar),('baseline_sha256',baseline)]):
        raise ValueError('old baseline input differs')
    cases=ROOT/'reports/expanded_cases_20261023'
    evidence={}
    for r in read(cases/'capture/summary.json')['receipts']:
        if r['endpoint'] not in ['daily','stk_limit']:continue
        path=cases/'capture'/r['path']
        if r['status']!='captured' or sha(path)!=r['sha256']:raise ValueError('paired price receipt differs')
        key=r['params']['trade_date'],r['params']['ts_code']
        entry=evidence.setdefault(key,{'sha256':{}})
        field='daily' if r['endpoint']=='daily' else 'limits'
        if field in entry:raise ValueError('duplicate price receipt')
        entry[field]=read(path);entry['sha256'][r['endpoint']]=r['sha256']
    if len(evidence)!=12 or any(set(v)!={'daily','limits','sha256'} for v in evidence.values()):
        raise ValueError('paired evidence coverage differs')
    if digest([dict(event_key=list(k),**v) for k,v in sorted(evidence.items())])!=old['paired_price_evidence_sha256']:
        raise ValueError('price evidence signature differs')
    if reverse:events.reverse()
    models=model_events(events,evidence)
    model_rows=[models[k] for k in sorted(models)]
    if digest(model_rows)!=digest(read(prior/'replay/multi_axis_events.json')):
        raise ValueError('4315-event model differs')
    metrics=compare_metrics(events,models,baseline,calendar)
    if digest(metrics)!=digest(read(prior/'replay/downstream_comparison.json')):
        raise ValueError('44-day downstream metrics differ')
    index={(r['trade_date'],r['ts_code']):r for r in events}
    capture=read(BASE/'capture/summary.json');resolutions=[]
    for day,code,kind in plan['policy']['cases']:
        event=index[(day,code)];model=models[(day,code)]
        record=classify_case(event,model)
        if kind=='source_gap':
            batches=[]
            receipts=[r for r in capture['receipts'] if r['day']==day]
            for r in receipts:
                data=[]
                if r['status']=='captured':
                    path=BASE/'capture'/r['normalized_path']
                    if sha(path)!=r['normalized_sha256'] or sha(BASE/'capture'/r['path'])!=r['sha256']:
                        raise ValueError('fresh response changed')
                    data=read(path)
                    if len(data)!=r['rows']:raise ValueError('fresh row count differs')
                    if reverse:data.reverse()
                batches.append(dict(tag=r['tag'],status=r['status'],hit_source_limit=r.get('hit_source_limit'),rows=data))
            observed=gap_observation(day,code,batches,
                name_token='双英' if code=='920059.BJ' else '杰克',
                old_code_digits=['874617'] if code=='920059.BJ' else [])
            for field in ['exact_rows','name_or_old_code_leads']:
                observed[field].sort(key=lambda r:(r['ts_code'],r['tag']))
            record['fresh_coverage']=observed
            record['resolution']='candidate_requires_review' if observed['exact_rows'] else 'source_gap_retained'
        record['existing_price_state']=model['close_price_state']
        record['provider_close_claims']=model['provider_close_claims']
        record['failed_upper_claim']=model['upper_failed_source_claim']
        record['price_evidence_sha256']=model['evidence_sha256']
        resolutions.append(record)
    if sum(r['resolution']=='research_explanation_complete' for r in resolutions)!=3:
        raise ValueError('expected three diagnostic explanations')
    new_output(output)
    write(output/'case_resolutions.json',resolutions)
    write(output/'summary.json',dict(status='case_evidence_verified_no_legacy_gate_changes',
        known_cases=5,explanations_complete=3,source_gap_cases=2,
        new_exact_source_candidates=sum(bool(r.get('fresh_coverage',{}).get('exact_rows')) for r in resolutions),
        full_event_rows_rechecked=len(model_rows),price_supported_cases=len(evidence),
        dependency_days=44,signal_days=43,all_prior_models_and_downstream_metrics_equal=True,
        fresh_request_count=capture['requests'],fresh_capture_complete=capture['complete'],
        production_writes=0,database_connections=0,signals_generated=False,returns_computed=False,
        legacy_gate_changed=False,strict_project_admission=False,historical_availability_verified=False))
    require(plan)
    if ATTEMPTS:raise ValueError('transport attempted')
    seal(output);print('FIVE_CASES_VERIFIED',reverse,len(model_rows),flush=True)
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--reverse',action='store_true');a=p.parse_args();guards();replay(a.output.resolve(),a.reverse)
if __name__=='__main__':main()
