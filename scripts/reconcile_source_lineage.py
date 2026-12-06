"""Freeze and replay a bounded lineage bridge. Never modifies old evidence or DBs."""
from pathlib import Path
import argparse,csv,hashlib,json,shutil,sys
from datetime import datetime
import requests
import sqlalchemy.engine
from capture_factor_snapshot import read,write,sha,seal,verify,new_output
from audit_expanded_raw_archives import verify_archive
from research_source_lineage_bridge import exact_rows,formal_metadata,research_import
from research_expanded_integrity import lineage
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'reports/source_lineage_20261101_v3'
EVIDENCE=ROOT/'reports/expanded_integrity_20261023/evidence_final'
HISTORY=ROOT/'reports/history_rebuild_20261021'
RULE='schemas/research_source_lineage_bridge_v1.json'
RUN_IDS={'20261008':{'limit_list_d':'ff1fe656-b549-4080-acc1-dc3b257eea1d','kpl_list':'c3654523-6d12-4525-8f09-45e0486650bc'},
         '20261009':{'limit_list_d':'adc650db-a20e-4fd3-b0b8-605c3b55bdb1','kpl_list':'a810534d-fcc8-4436-92bd-a3702e66d43a'}}
ATTEMPTS=[]
def guards():
    def deny(*args,**kwargs):ATTEMPTS.append('transport');raise RuntimeError('offline only')
    def audit(event,args):
        if event in ['socket.connect','sqlite3.connect']:deny()
    requests.Session.request=deny;sqlalchemy.engine.Engine.connect=deny;sys.addaudithook(audit)
def source_paths():
    paths=[HISTORY/'gap_diagnosis/checksums.json',HISTORY/'gap_diagnosis/summary.json',
        HISTORY/'recompute_isolated.py',HISTORY/'recomputed_1008_1009/progress.json',
        HISTORY/'recomputed_1008_1009/raw_limit_list_d.csv',HISTORY/'recomputed_1008_1009/raw_kpl_list.csv']
    paths+=list((BASE/'capture').glob('*.json'))
    for day,ids in RUN_IDS.items():
        paths += [EVIDENCE/'raw'/(ep+'_'+day+'.json') for ep in ids]
        paths += [HISTORY/'gap_diagnosis'/('kpl_'+day+'_'+str(i)+'.json') for i in range(5)]
        pub=ROOT/'reports'/('limit_list_d_publication_plan_stock_db_'+ids['limit_list_d']+'.json')
        paths.append(pub);plan=read(pub);folder=Path(plan['run_dir']).resolve()
        if not folder.is_relative_to(ROOT/'reports'):raise ValueError('unexpected archive path')
        paths += [folder/'manifest.json',folder/'summary.csv',folder/'partitions'/(day+'.json'),folder/'partitions'/(day+'.csv.gz')]
        receipts=list((ROOT/'reports').glob('limit_list_d_publication_stock_db_'+ids['limit_list_d'].replace('-','')[:12]+'*.json'))
        if len(receipts)!=1:raise ValueError('unique publication receipt required')
        paths+=receipts
        receipt=read(receipts[0]);backup=Path(receipt['backup_manifest']).resolve()
        if not backup.is_relative_to(ROOT/'backups') or sha(backup)!=receipt['backup_manifest_sha256']:
            raise ValueError('backup receipt mismatch')
        paths.append(backup)
    return sorted(set(paths))
def prepare():
    dest=BASE/'frozen'
    if dest.exists():raise ValueError('new frozen directory required')
    verify(BASE/'capture');verify(EVIDENCE)
    capture_plan=read(BASE/'plan.json')
    for p,h in capture_plan['source_sha256'].items():
        if sha(ROOT/p)!=h:raise ValueError('prior source manifest changed')
    paths=source_paths()
    codes=[RULE,'scripts/research_source_lineage_bridge.py','scripts/reconcile_source_lineage.py',
        'scripts/capture_lineage_bridge.py','scripts/audit_expanded_raw_archives.py',
        'scripts/research_expanded_integrity.py','scripts/backfill_kpl_list_dry_run.py',
        'scripts/probe_limit_event_sources.py','tests/test_source_lineage_bridge.py']
    dest.mkdir()
    plan=dict(policy=read(ROOT/RULE),code_sha256={p:sha(ROOT/p) for p in codes},
        source_sha256={str(p.relative_to(ROOT)):sha(p) for p in paths},
        inherited_manifests={str(EVIDENCE.relative_to(ROOT))+'/checksums.json':sha(EVIDENCE/'checksums.json')},
        protected_tracked_sha256=capture_plan['protected_tracked_sha256'])
    for p in codes:
        target=dest/'execution_code'/p;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(ROOT/p,target)
    write(dest/'plan.json',plan);seal(dest);print('LINEAGE_FROZEN',len(paths),flush=True)
def require(plan):
    for p,h in {**plan['code_sha256'],**plan['source_sha256'],**plan['inherited_manifests']}.items():
        if sha(ROOT/p)!=h:raise ValueError('frozen dependency changed: '+p)
    for p,h in plan['protected_tracked_sha256'].items():
        if sha(ROOT/p)!=h:raise ValueError('protected file changed: '+p)
def replay(output,reverse):
    verify(BASE/'frozen');plan=read(BASE/'frozen/plan.json');require(plan);verify(BASE/'capture')
    new_output(output)
    def ordered(rows):return list(reversed(rows)) if reverse else rows
    runs={r['run_id']:r for r in read(BASE/'capture/stock_db_runs.json')}
    parts=read(BASE/'capture/stock_db_partitions.json')
    progress=read(HISTORY/'recomputed_1008_1009/progress.json')
    copied={}
    for endpoint in ['limit_list_d','kpl_list']:
        path=HISTORY/'recomputed_1008_1009'/('raw_'+endpoint+'.csv')
        receipt=next(r for r in progress['tables'] if r['table']=='raw_'+endpoint)
        if sha(path)!=receipt['sha256']:raise ValueError('original research copy changed')
        with path.open(newline='') as stream:copied[endpoint]=list(csv.DictReader(stream))
        if len(copied[endpoint])!=receipt['rows']:raise ValueError('copy count differs')
    gap_checks=read(HISTORY/'gap_diagnosis/checksums.json')
    records=[]
    for day,ids in RUN_IDS.items():
        for endpoint,run_id in ids.items():
            frozen=read(EVIDENCE/'raw'/(endpoint+'_'+day+'.json'))
            current=[r for r in read(BASE/'capture'/('stock_research_20261021_1008_1009_'+endpoint+'.json')) if r['trade_date']==day]
            observations=dict(frozen=ordered(frozen),current_research=ordered(current))
            if endpoint=='limit_list_d':
                observations['current_production']=ordered([r for r in read(BASE/'capture/stock_db_limit_list_d.json') if r['trade_date']==day])
                observations['original_research_copy']=ordered([r for r in copied[endpoint] if r['trade_date']==day])
                pub_path=ROOT/'reports'/('limit_list_d_publication_plan_stock_db_'+run_id+'.json')
                pub=read(pub_path);folder=Path(pub['run_dir'])
                archive=folder/'partitions'/(day+'.csv.gz');source,_=verify_archive(endpoint,day,archive)
                result=exact_rows(endpoint,day,run_id,ordered(source),observations)
                part=next(r for r in parts if r['run_id']==run_id)
                receipt_path=next((ROOT/'reports').glob('limit_list_d_publication_stock_db_'+run_id.replace('-','')[:12]+'*.json'))
                h=dict(archive=sha(archive),plan=sha(pub_path),manifest=sha(folder/'manifest.json'),summary=sha(folder/'summary.csv'))
                detail=formal_metadata(day,run_id,len(source),runs[run_id],part,pub,read(receipt_path),read(archive.with_name(day+'.json')),h)
                if lineage(endpoint,day,frozen,runs,parts)['chain_status']!='stored_chain_consistent':raise ValueError('upstream chain failed')
                manifest=read(folder/'manifest.json')
                if manifest['git_commit']!=pub['dry_run_git_commit'] or manifest['script_sha256']!=pub['dry_run_script_sha256']:
                    raise ValueError('archive code identity mismatch')
                result.update(detail,annex_resolution='upstream_publication_chain_verified',
                    strict_original_snapshot_gate_changed=False)
            else:
                if any(r['trade_date']==day for r in copied[endpoint]):raise ValueError('research import was not initially empty')
                payloads=[]
                for i in range(5):
                    path=HISTORY/'gap_diagnosis'/('kpl_'+day+'_'+str(i)+'.json')
                    if gap_checks.get(path.name)!=sha(path):raise ValueError('archived response checksum mismatch')
                    payload=read(path)
                    if reverse:payload['data']=list(reversed(payload['data']))
                    payloads.append(payload)
                summary_path=HISTORY/'gap_diagnosis/summary.json'
                if gap_checks.get(summary_path.name)!=sha(summary_path):raise ValueError('capture summary changed')
                result=research_import(day,run_id,payloads,observations,progress,read(summary_path)['captured_at'])
                if run_id in runs or any(r['run_id']==run_id for r in parts):raise ValueError('unexpected formal KPL batch')
                result.update(annex_resolution='research_origin_traced_formal_publication_not_established',
                    strict_original_snapshot_gate_changed=False)
            records.append(dict(date=day,endpoint=endpoint,run_id=run_id,**result))
    if sum(r['rows'] for r in records)!=755 or len(records)!=4:raise ValueError('scope differs')
    write(output/'groups.json',records)
    write(output/'summary.json',dict(groups=4,rows=755,published_groups_verified=2,
        research_import_groups_traced=2,formal_kpl_publication_groups_verified=0,
        strict_project_admission=False,production_writes=0,api_requests=0,database_connections=0,
        historical_availability_verified=False))
    require(plan)
    if ATTEMPTS:raise ValueError('transport attempted')
    seal(output);print('LINEAGE_REPLAY_OK',reverse,755,flush=True)
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['prepare','replay'])
    p.add_argument('--output',type=Path);p.add_argument('--reverse',action='store_true');args=p.parse_args()
    guards()
    if args.action=='prepare':prepare()
    elif not args.output:p.error('--output required')
    else:replay(args.output.resolve(),args.reverse)
if __name__=='__main__':main()
