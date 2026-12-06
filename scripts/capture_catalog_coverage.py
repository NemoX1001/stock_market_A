"""Freeze a read-only catalog review, capture bounded provider queries, replay offline."""
import argparse
from contextlib import ExitStack
from datetime import datetime,timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import time

from research_catalog_coverage import queries,validated,compare

ROOT = Path(__file__).resolve().parents[1]
RULES = 'schemas/research_catalog_coverage_v1.json'
CODE = ['scripts/capture_catalog_coverage.py','scripts/research_catalog_coverage.py',
        'scripts/research_expanded_integrity.py','scripts/probe_limit_event_sources.py',
        'scripts/runtime.py','scripts/git_repro.py','scripts/limit_list_d_publication.py',
        'tests/test_research_catalog_coverage.py']


def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()
def read(path): return json.loads(path.read_text(encoding='utf-8'))
def stamp(): return datetime.now(timezone.utc).isoformat()
def write(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(data,ensure_ascii=False,sort_keys=True,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    temp.replace(path)


def checks(folder):
    write(folder/'checksums.json',{str(p.relative_to(folder)):sha(p) for p in sorted(folder.rglob('*')) if p.is_file() and p.name != 'checksums.json' and p.name != '.lock'})


def verify(folder):
    for name,digest in read(folder/'checksums.json').items():
        p=(folder/name).resolve()
        if not p.is_relative_to(folder.resolve()) or not p.is_file() or sha(p)!=digest:
            raise ValueError('frozen evidence checksum mismatch: '+name)


def new_output(path):
    if path.exists() or not path.resolve().is_relative_to(ROOT/'reports'):
        raise ValueError('new isolated reports directory required')
    path.mkdir(parents=True)


def prepare(output):
    from sqlalchemy import text
    from runtime import get_engine
    from limit_list_d_publication import engine_for_database
    rules=read(ROOT/RULES)
    previous=ROOT/'reports/expanded_window_20261023'
    original_plan=read(previous/'preflight/plan.json')
    days=original_plan['dependency_dates']
    if len(days)!=44 or days[0]!='20260814' or days[-1]!='20261022':
        raise ValueError('original dependency window changed')
    new_output(output)
    for name in [RULES,*CODE]:
        p=output/'execution_code'/name
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_bytes((ROOT/name).read_bytes())
    code_hashes={name:sha(ROOT/name) for name in [RULES,*CODE]}
    baseline={}
    for day in rules['target_days']:
        p=previous/'raw_repairs/sources/kpl_concept_cons'/day/'rows.json'
        row=next(x for x in read(previous/'raw_repairs/summary.json')['targets'] if x['date']==day and x['endpoint']=='kpl_concept_cons')
        if sha(p)!=row['sha256']: raise ValueError('original candidate changed')
        baseline[day]=read(p)
        validated(baseline[day],day)
        write(output/'baseline'/f'{day}.json',baseline[day])
    engines=[get_engine(),engine_for_database('stock_research_20261021_1008_1009')]
    catalog=[]; snapshots=[]; databases={}
    try:
        with ExitStack() as stack:
            for index,engine in enumerate(engines):
                conn=stack.enter_context(engine.connect())
                conn.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
                database=conn.execute(text('SELECT current_database()')).scalar_one()
                expected='stock_db' if index==0 else 'stock_research_20261021_1008_1009'
                if database != expected: raise ValueError('unexpected source database')
                selected=[d for d in days if (d in ('20261008','20261009')) == (index==1)]
                rows=conn.execute(text('SELECT trade_date,ts_code,name,count(*) AS members FROM raw_kpl_concept_cons WHERE trade_date=ANY(:days) GROUP BY trade_date,ts_code,name ORDER BY trade_date,ts_code,name'),dict(days=selected)).mappings()
                catalog.extend([dict(row,source_database=database) for row in rows])
                if index==0:
                    for day in rules['target_days']:
                        rows=conn.execute(text('SELECT ts_code,name,con_name,con_code,trade_date,"desc",hot_num FROM raw_kpl_concept_cons WHERE trade_date=:day ORDER BY ts_code,con_code'),dict(day=day)).mappings()
                        databases[day]=json.loads(json.dumps([dict(r) for r in rows],default=str))
                        validated(databases[day],day)
                snapshots.append(dict(database=database,snapshot=conn.execute(text('SELECT txid_current_snapshot()::text')).scalar_one(),read_only=conn.execute(text('SHOW transaction_read_only')).scalar_one()))
                if snapshots[-1]['read_only'] != 'on': raise ValueError('read-only guard lost')
    finally:
        for engine in engines: engine.dispose()
    codes=sorted({r['ts_code'] for r in catalog} | {r['ts_code'] for rows in baseline.values() for r in rows})
    plan=dict(policy=rules,prepared_at=stamp(),code_sha256=code_hashes,dependency_dates=days,
              known_codes=codes,queries=queries(codes,rules),read_only_snapshots=snapshots,
              source_plan_sha256=sha(previous/'preflight/plan.json'),production_writes=0)
    write(output/'known_catalog.json',catalog)
    write(output/'database_targets.json',databases)
    write(output/'plan.json',plan)
    checks(output)
    print(json.dumps(dict(prepared=str(output),concept_codes=len(codes),queries=len(plan['queries']),max_attempts=2,request_budget=rules['request_budget']),ensure_ascii=False))


def require_code(plan):
    if any(sha(ROOT/name)!=value for name,value in plan['code_sha256'].items()):
        raise ValueError('active research code changed; create a new frozen version')


def envelope(payload):
    if not isinstance(payload,dict) or type(payload.get('code')) is not int or payload.get('code') != 0:
        raise ValueError('provider returned non-success envelope')
    data=payload.get('data')
    if not isinstance(data,dict) or not isinstance(data.get('fields'),list) or not isinstance(data.get('items'),list):
        raise ValueError('invalid provider fields/items envelope')
    fields=data['fields']
    if len(fields)!=len(set(fields)) or any(not isinstance(f,str) for f in fields):
        raise ValueError('invalid provider field names')
    if any(not isinstance(row,list) or len(row)!=len(fields) for row in data['items']):
        raise ValueError('invalid provider row width')
    return [dict(zip(fields,row)) for row in data['items']]


def validate_journal(plan,journal):
    known={q['id']:q for q in plan['queries']}
    counters={}; success=set()
    if len(journal['attempts']) > plan['policy']['request_budget']:
        raise ValueError('recorded request budget exceeded')
    for item in journal['attempts']:
        qid=item['query']; counters[qid]=counters.get(qid,0)+1
        if (qid not in known or item.get('params')!=known[qid]['params']
                or item['attempt']!=counters[qid]
                or counters[qid]>plan['policy']['max_attempts_per_query_including_resumes']
                or item.get('status') not in ('started','failed','success') or qid in success):
            raise ValueError('invalid cumulative request ledger')
        if item['status']=='success': success.add(qid)


def capture(bundle,output,resume=False):
    import requests
    from runtime import required_setting
    verify(bundle)
    plan=read(bundle/'plan.json'); require_code(plan)
    rules=plan['policy']
    if not resume: new_output(output)
    elif (not output.is_dir() or not output.resolve().is_relative_to(ROOT/'reports')
          or (output/'checksums.json').exists()):
        raise ValueError('only unfinished capture can resume')
    with (output/'.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        path=output/'journal.json'
        journal=read(path) if resume else dict(bundle=str(bundle.resolve()),bundle_checksums_sha256=sha(bundle/'checksums.json'),started_at=stamp(),attempts=[],status='running')
        if journal['bundle_checksums_sha256']!=sha(bundle/'checksums.json'):
            raise ValueError('capture belongs to another frozen plan')
        validate_journal(plan,journal)
        token=required_setting('TUSHARE_TOKEN')
        last=time.monotonic() if journal['attempts'] else None
        session=requests.Session()
        try:
            for i,query in enumerate(plan['queries']):
                previous=[a for a in journal['attempts'] if a['query']==query['id']]
                successful=[a for a in previous if a['status']=='success']
                if successful:
                    receipt=successful[-1]
                    if sha(output/receipt['path'])!=receipt['sha256']: raise ValueError('captured response changed')
                    continue
                done=False
                while len(previous)<rules['max_attempts_per_query_including_resumes']:
                    require_code(plan)
                    if len(journal['attempts'])>=rules['request_budget']: raise ValueError('request budget exhausted')
                    if last is not None: time.sleep(max(0,rules['minimum_request_interval_seconds']-(time.monotonic()-last)))
                    item=dict(query=query['id'],attempt=len(previous)+1,status='started',started_at=stamp(),params=query['params'])
                    journal['attempts'].append(item); write(path,journal)
                    try:
                        response=session.post(rules['api_url'],json=dict(api_name=rules['endpoint'],token=token,params=query['params'],fields=''),timeout=rules['http_timeout_seconds'])
                        item['http_status']=response.status_code
                        if response.status_code!=200: raise ValueError('non-200 HTTP response')
                        payload=response.json()
                        if isinstance(payload,dict): item['provider_code']=payload.get('code')
                        rows=envelope(payload)
                        raw_path=output/'responses'/f"{query['id']}_{item['attempt']}.json"
                        # Store only the non-secret provider data envelope; never the token or request body.
                        write(raw_path,dict(code=payload['code'],data=payload['data']))
                        item.update(path=str(raw_path.relative_to(output)),sha256=sha(raw_path),rows=len(rows))
                        validated(rows,query['day'],query['params'].get('ts_code'))
                        item['status']='success'; done=True
                    except Exception as exc:
                        item.update(status='failed',error_type=type(exc).__name__)
                    finally:
                        last=time.monotonic(); item['finished_at']=stamp(); write(path,journal)
                    previous.append(item)
                    if done: break
                if not done: raise ValueError('query failed or attempts exhausted: '+query['id'])
                if i%20==0 or i==len(plan['queries'])-1:
                    print('CATALOG_CAPTURE',i+1,'/',len(plan['queries']),'attempts',len(journal['attempts']),flush=True)
            require_code(plan)
            journal.update(status='captured',finished_at=stamp()); write(path,journal); checks(output)
        except BaseException:
            journal.update(status='incomplete',finished_at=stamp()); write(path,journal)
            raise
        finally: session.close()


def replay(bundle,captured,output):
    verify(bundle); verify(captured)
    plan=read(bundle/'plan.json'); require_code(plan)
    journal=read(captured/'journal.json')
    validate_journal(plan,journal)
    if journal['status']!='captured' or journal['bundle_checksums_sha256']!=sha(bundle/'checksums.json'):
        raise ValueError('incomplete or unrelated capture')
    by_id={}
    for item in journal['attempts']:
        if item['status']=='success':
            if item['query'] in by_id: raise ValueError('multiple success receipts')
            by_id[item['query']]=item
    if set(by_id)!={q['id'] for q in plan['queries']}: raise ValueError('query receipt coverage mismatch')
    new_output(output)
    summaries=[]
    for day in plan['policy']['target_days']:
        observations=[]
        for query in plan['queries']:
            if query['day']!=day: continue
            item=by_id[query['id']]
            if item['params']!=query['params'] or item.get('http_status')!=200:
                raise ValueError('receipt request or status mismatch')
            payload=read(captured/item['path'])
            if sha(captured/item['path'])!=item['sha256']: raise ValueError('response hash mismatch')
            observations.append((query,envelope(payload)))
        result=compare(day,read(bundle/'baseline'/f'{day}.json'),observations)
        write(output/f'{day}.json',result)
        summaries.append(result['summary'])
    write(output/'summary.json',dict(policy_id=plan['policy']['policy_id'],days=summaries,
        known_concept_codes=len(plan['known_codes']),completed_queries=len(by_id),requests_used=len(journal['attempts']),
        whole_market_catalog_certified=False,production_writes=0,publication_performed=False,
        signals_generated=False,returns_computed=False,historical_availability='unverified reconstruction'))
    checks(output)
    print(json.dumps(summaries,ensure_ascii=False))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['prepare','capture','replay'])
    parser.add_argument('--bundle',type=Path)
    parser.add_argument('--capture',type=Path)
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--resume',action='store_true')
    args=parser.parse_args()
    if args.action=='prepare': prepare(args.output)
    elif args.action=='capture': capture(args.bundle,args.output,args.resume)
    else: replay(args.bundle,args.capture,args.output)


if __name__=='__main__': main()
