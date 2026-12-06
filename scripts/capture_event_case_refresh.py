"""Bounded refresh of two source gaps; no database access or production writes."""
from pathlib import Path
from datetime import datetime,timezone
import argparse,json,subprocess,shutil
from capture_factor_snapshot import read,write,sha,seal,verify
from probe_limit_event_sources import ApiReader,KPL_TAGS,REQUIRED_COLUMNS,validate_partition
from backfill_kpl_list_dry_run import normalize_source_frame
from runtime import get_tushare_pro
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'reports/event_case_resolution_20261101'
RULE='schemas/research_event_case_resolution_v1.json'
CODE=[RULE,'scripts/capture_event_case_refresh.py','scripts/research_event_case_resolution.py',
 'scripts/reconcile_event_cases.py','tests/test_event_case_resolution.py',
 'scripts/research_multi_axis_events.py','scripts/research_case_diagnosis.py',
 'scripts/backfill_kpl_list_dry_run.py','scripts/probe_limit_event_sources.py',
 'schemas/research_multi_axis_events_v1.json']
PARENTS=['reports/multi_axis_events_20261023','reports/expanded_cases_20261023',
 'reports/expanded_integrity_20261023/evidence_final','reports/promotion_dependencies_20261024',
 'reports/research_admission_20261101_after_lineage']
def require(plan):
    for p,h in {**plan['code_sha256'],**plan['protected_tracked_sha256']}.items():
        if sha(ROOT/p)!=h:raise ValueError('frozen or protected input changed: '+p)
    for p,h in plan['parent_manifests'].items():
        if sha(ROOT/p/'checksums.json')!=h:raise ValueError('prior manifest changed')
def prepare():
    if BASE.exists():raise ValueError('new directory required')
    for p in PARENTS:verify(ROOT/p)
    BASE.mkdir();frozen=BASE/'frozen';frozen.mkdir()
    tracked=subprocess.check_output(['git','diff','--name-only'],text=True).splitlines()
    plan=dict(policy=read(ROOT/RULE),created_at=datetime.now(timezone.utc).isoformat(),
        code_sha256={p:sha(ROOT/p) for p in CODE},protected_tracked_sha256={p:sha(ROOT/p) for p in tracked},
        parent_manifests={p:sha(ROOT/p/'checksums.json') for p in PARENTS})
    for p in CODE:
        target=frozen/'execution_code'/p;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(ROOT/p,target)
    write(frozen/'plan.json',plan);seal(frozen);print('EVENT_CASE_PLAN_FROZEN',flush=True)
def capture():
    verify(BASE/'frozen');plan=read(BASE/'frozen/plan.json');require(plan)
    output=BASE/'capture'
    if output.exists():raise ValueError('new capture required')
    output.mkdir();policy=plan['policy']['fresh_queries']
    if policy['max_requests']!=10 or policy['attempts']!=1 or policy['tags']!=list(KPL_TAGS):
        raise ValueError('unexpected bounded request policy')
    reader=ApiReader(minimum_interval=policy['minimum_interval'],max_attempts=1,max_requests=10)
    pro=get_tushare_pro();receipts=[]
    for day in policy['days']:
        for index,tag in enumerate(KPL_TAGS):
            start=datetime.now(timezone.utc).isoformat();path=output/(day+'_'+str(index)+'.json')
            try:
                raw=reader.call('event_gap '+day+' '+str(index),lambda:pro.kpl_list(
                    trade_date=day,tag=tag,limit=8000,fields=','.join(REQUIRED_COLUMNS['kpl_list'])))
                validated=validate_partition(raw,endpoint='kpl_list',trade_date=day,allow_empty=True)
                if len(validated)>=8000 or (not validated.empty and not validated.tag.eq(tag).all()):
                    raise ValueError('capped or wrong-tag response')
                # Preserve SDK rows as a table snapshot; normalized text is separately labelled.
                payload=json.loads(raw.to_json(orient='table',index=False,double_precision=15))
                write(path,payload)
                normalized=normalize_source_frame(validated).to_dict('records')
                norm=output/(day+'_'+str(index)+'_normalized.json');write(norm,normalized)
                receipt=dict(day=day,tag=tag,index=index,status='captured',rows=len(validated),
                    started_at=start,completed_at=datetime.now(timezone.utc).isoformat(),path=path.name,sha256=sha(path),
                    normalized_path=norm.name,normalized_sha256=sha(norm),hit_source_limit=False,
                    parameters=dict(trade_date=day,tag=tag,limit=8000,fields=REQUIRED_COLUMNS['kpl_list']))
            except Exception as exc:
                receipt=dict(day=day,tag=tag,index=index,status='failed',error_class=type(exc).__name__,
                    started_at=start,completed_at=datetime.now(timezone.utc).isoformat())
            receipts.append(receipt);write(output/'progress.json',dict(receipts=receipts,requests=reader.request_count))
        print('EVENT_GAP_REFRESH',day,sum(r.get('rows',0) for r in receipts if r['day']==day),flush=True)
    require(plan)
    write(output/'summary.json',dict(receipts=receipts,requests=reader.request_count,production_writes=0,
        database_connections=0,historical_availability='current retrospective reconstruction',
        complete=len(receipts)==10 and all(r['status']=='captured' for r in receipts)))
    seal(output);print('EVENT_GAP_CAPTURE_DONE',reader.request_count,flush=True)
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['prepare','capture']);args=p.parse_args()
    prepare() if args.action=='prepare' else capture()
if __name__=='__main__':main()
