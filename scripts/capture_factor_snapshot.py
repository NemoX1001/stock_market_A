"""Freeze raw factor observations in named read-only DB snapshots, then audit offline."""
import argparse
from collections import Counter,defaultdict
from contextlib import ExitStack
from datetime import datetime,timezone
import gzip
import hashlib
import json
from pathlib import Path
import shutil

from research_factor_snapshot import audit_day,opens_from_calendar,index_rows,number

ROOT=Path(__file__).resolve().parents[1]
RULE='schemas/research_factor_snapshot_v1.json'
CODE=[RULE,'scripts/capture_factor_snapshot.py','scripts/research_factor_snapshot.py',
      'tests/test_research_factor_snapshot.py','scripts/runtime.py',
      'scripts/m6_daily_signal.py','scripts/s2_6_daily_signal.py','scripts/s2_7_daily_signal.py',
      'scripts/research_concept_determinism.py','schemas/research_concept_determinism_v1.json']
PRIORS={
 'preflight':'reports/expanded_window_20261023/preflight',
 'repairs':'reports/expanded_window_20261023/raw_repairs',
 'events':'reports/expanded_integrity_20261023/evidence_final',
 'names':'reports/expanded_integrity_20261023/identity_final',
 'identity':'reports/identity_corrections_v3_20261023',
 'multi_axis':'reports/multi_axis_events_20261023',
 'promotion':'reports/promotion_dependencies_20261024',
 'cohort':'reports/promotion_cohort_20261025',
 'catalog':'reports/catalog_coverage_20261027_v2'}
PRICE_SQL='trade_date,ts_code,open,high,low,close,pre_close,pct_chg,vol,amount,limit_times,up_limit,adj_factor'


def read(path):
    if path.name.endswith('.jsonl.gz'):
        with gzip.open(path,'rt',encoding='utf-8') as stream:
            return [json.loads(line) for line in stream]
    return json.loads(path.read_text(encoding='utf-8'))


def write(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(data,ensure_ascii=False,sort_keys=True,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    temp.replace(path)


def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''): h.update(chunk)
    return h.hexdigest()


def seal(folder):
    write(folder/'checksums.json',{str(p.relative_to(folder)):sha(p) for p in sorted(folder.rglob('*'))
          if p.is_file() and p!=folder/'checksums.json'})


def verify(folder):
    checks=read(folder/'checksums.json')
    for name,value in checks.items():
        path=(folder/name).resolve()
        if not path.is_relative_to(folder.resolve()) or not path.is_file() or sha(path)!=value:
            raise ValueError('evidence changed: '+name)
    return checks


def new_output(path):
    if path.exists() or not path.resolve().is_relative_to(ROOT/'reports'):
        raise ValueError('new isolated reports directory required; DB captures cannot resume across snapshots')
    path.mkdir(parents=True)


def ref(plan,label,name):
    info=plan['inherited'][label]
    if name not in info['files']: raise ValueError('unlisted inherited file')
    p=(ROOT/info['relative_root']/name).resolve()
    if not p.is_relative_to((ROOT/'reports').resolve()) or sha(p)!=info['files'][name]:
        raise ValueError('inherited payload changed')
    return p


def verify_plan(plan):
    for name,value in plan['code_sha256'].items():
        if sha(ROOT/name)!=value: raise ValueError('frozen code changed; create a new experiment')
    for label,info in plan['inherited'].items():
        folder=ROOT/info['relative_root']
        if sha(folder/'checksums.json')!=info['manifest_sha256']: raise ValueError('inherited manifest changed')
        for name in info['files']: ref(plan,label,name)


def expected_receipts(plan):
    result={}
    def add(path,db,params): result[path]=dict(database=db,params=params)
    for db in ['stock_db','stock_research_20261021_1008_1009']: add('schema_'+db+'.jsonl.gz',db,{})
    for day in plan['dependency_dates']:
        add('prices/'+day+'.jsonl.gz','stock_db',dict(day=day))
        add('concepts_database/'+day+'.jsonl.gz',
            'stock_research_20261021_1008_1009' if day in ('20261008','20261009') else 'stock_db',dict(day=day))
    for day in ('20261008','20261009'):
        add('supplemental_prices/'+day+'.jsonl.gz','stock_research_20261021_1008_1009',dict(day=day))
    params=dict(codes=plan['observed_symbols'],start=plan['signal_days'][0],end=plan['signal_days'][-1])
    for name in ['position_history_before.jsonl.gz','position_history_window.jsonl.gz']: add(name,'stock_db',params)
    add('moneyflow.jsonl.gz','stock_db',dict(days=plan['dependency_dates']))
    add('index.jsonl.gz','stock_db',dict(days=plan['warmup_dates']))
    add('stored_market_days.jsonl.gz','stock_db',dict(end=plan['signal_days'][-1]))
    add('stock_basic.jsonl.gz','stock_db',{})
    return result


def validate_receipts(plan,meta):
    wanted=expected_receipts(plan)
    if len(meta['receipts'])!=len(wanted) or {r['path'] for r in meta['receipts']}!=set(wanted):
        raise ValueError('query receipt closure incomplete or duplicated')
    for item in meta['receipts']:
        if any(item.get(key)!=value for key,value in wanted[item['path']].items()):
            raise ValueError('query source or frozen keys changed')
    if {s['database'] for s in meta['snapshots']}!={'stock_db','stock_research_20261021_1008_1009'} or any(s['read_only']!='on' for s in meta['snapshots']):
        raise ValueError('invalid named read-only snapshots')


def prepare(output):
    inherited={}
    for label,name in PRIORS.items():
        folder=ROOT/name
        inherited[label]=dict(relative_root=name,manifest_sha256=sha(folder/'checksums.json'),files=verify(folder))
    plan=dict(policy=read(ROOT/RULE),inherited=inherited,
              code_sha256={name:sha(ROOT/name) for name in CODE})
    window=read(ref(plan,'preflight','plan.json'))
    events=read(ref(plan,'events','normalized_events.json'))
    days=window['signal_days']; deps=window['dependency_dates']
    if len(days)!=43 or len(deps)!=44 or days[0]!='20260817' or days[-1]!='20261022' or len(events)!=4315:
        raise ValueError('original research window or event set changed')
    codes=sorted({r['ts_code'] for r in events})
    if len(codes)!=1737: raise ValueError('event observation universe changed')
    opens=opens_from_calendar(read(ref(plan,'preflight','calendar.json')))
    previous={day:[d for d in opens if d<day][-1] for day in days}
    if previous!=window['previous'] or sorted(set(days)|set(previous.values()))!=deps:
        raise ValueError('independent calendar dependency closure changed')
    candidates=read(ref(plan,'repairs','summary.json'))['targets']
    if len(candidates)!=23 or any(t['status']!='captured_not_merged' for t in candidates):
        raise ValueError('candidate-source selection changed')
    plan.update(signal_days=days,dependency_dates=deps,previous=previous,observed_symbols=codes,
                warmup_dates=sorted({d for day in days for d in [v for v in opens if v<=day][-21:]}),
                staged_sources={t['date']+':'+t['endpoint']:t['path'] for t in candidates},
                created_at=datetime.now(timezone.utc).isoformat(),
                source_semantics=plan['policy']['price_source_semantics'])
    plan['expected_queries']=expected_receipts(plan)
    plan['effective_event_sources']={}
    for day in deps:
        for endpoint in ('kpl_list','limit_list_d'):
            key=day+':'+endpoint
            candidate=plan['staged_sources'].get(key)
            label,path=('repairs',candidate) if candidate else ('events','raw/'+endpoint+'_'+day+'.json')
            ref(plan,label,path)
            plan['effective_event_sources'][key]=dict(inherited_label=label,path=path,
                origin='frozen_unmerged_candidate' if candidate else 'frozen_database_raw')
    # Preserve previously frozen calculation versions, not merely current filenames.
    prior_rules=read(ref(plan,'multi_axis','frozen/plan.json'))['code_sha256']
    for name,value in prior_rules.items():
        if sha(ROOT/name)!=value: raise ValueError('previous research calculation changed: '+name)
    plan['prior_rule_sha256']=prior_rules
    new_output(output)
    for name in CODE:
        p=output/'execution_code'/name; p.parent.mkdir(parents=True,exist_ok=True); shutil.copyfile(ROOT/name,p)
    write(output/'plan.json',plan); seal(output)
    print('FACTOR_INPUT_PLAN_FROZEN',len(days),'signal days',len(deps),'dependencies',len(codes),'symbols',flush=True)


def dump_query(conn,output,name,sql,params,database,receipts):
    from sqlalchemy import text
    path=output/name; path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+'.tmp'); count=0
    with temp.open('wb') as raw:
        with gzip.GzipFile(filename='',mode='wb',fileobj=raw,mtime=0) as stream:
            result=conn.execute(text('SELECT row_to_json(snapshot_row)::text FROM ('+sql+') AS snapshot_row')
                                .execution_options(stream_results=True,max_row_buffer=2000),params)
            for row in result:
                stream.write((row[0]+'\n').encode('utf-8')); count+=1
            result.close()
    temp.replace(path)
    receipts.append(dict(path=name,database=database,rows=count,sha256=sha(path),sql=sql,params=params))
    print('RAW_FACTOR',database,name,count,flush=True)


def capture(bundle,output):
    from sqlalchemy import text
    from runtime import get_engine
    from limit_list_d_publication import engine_for_database
    verify(bundle); plan=read(bundle/'plan.json'); verify_plan(plan); new_output(output)
    summary=dict(status='running',started_at=datetime.now(timezone.utc).isoformat(),
                 frozen_bundle_sha256=sha(bundle/'checksums.json'),snapshots=[],receipts=[],effective_concepts={},
                 production_writes=0,api_requests=0,signals_generated=False,returns_computed=False)
    write(output/'summary.json',summary)
    engines=[get_engine(),engine_for_database('stock_research_20261021_1008_1009')]
    try:
        with ExitStack() as stack:
            conns=[]
            for engine,expected in zip(engines,['stock_db','stock_research_20261021_1008_1009']):
                conn=stack.enter_context(engine.connect())
                conn.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
                conn.execute(text('SET LOCAL statement_timeout=120000'))
                database=conn.execute(text('SELECT current_database()')).scalar_one()
                if database!=expected: raise ValueError('source database identity mismatch')
                summary['snapshots'].append(dict(database=database,txid=conn.execute(text('SELECT txid_current_snapshot()::text')).scalar_one(),
                    started_at=datetime.now(timezone.utc).isoformat(),read_only=conn.execute(text('SHOW transaction_read_only')).scalar_one()))
                if summary['snapshots'][-1]['read_only']!='on': raise ValueError('read-only guard lost')
                conns.append(conn)
            prod,supp=conns; receipts=summary['receipts']
            for conn,database in zip(conns,['stock_db','stock_research_20261021_1008_1009']):
                dump_query(conn,output,'schema_'+database+'.jsonl.gz',
                    "SELECT table_name,column_name,data_type,udt_name FROM information_schema.columns WHERE table_schema='public' AND table_name IN ('daily_price','raw_kpl_concept_cons','stock_moneyflow','stock_basic','index_daily') ORDER BY table_name,ordinal_position",{},database,receipts)
            for day in plan['dependency_dates']:
                dump_query(prod,output,'prices/'+day+'.jsonl.gz','SELECT '+PRICE_SQL+' FROM daily_price WHERE trade_date=:day ORDER BY ts_code',dict(day=day),'stock_db',receipts)
                conn=supp if day in ('20261008','20261009') else prod
                database='stock_research_20261021_1008_1009' if conn is supp else 'stock_db'
                name='concepts_database/'+day+'.jsonl.gz'
                dump_query(conn,output,name,'SELECT * FROM raw_kpl_concept_cons WHERE trade_date=:day ORDER BY ts_code,con_code',dict(day=day),database,receipts)
                candidate=plan['staged_sources'].get(day+':kpl_concept_cons')
                summary['effective_concepts'][day]=(dict(origin='frozen_unmerged_candidate',inherited_label='repairs',path=candidate)
                    if candidate else dict(origin='database_snapshot',path=name,database=database))
                write(output/'summary.json',summary)
            for day in ('20261008','20261009'):
                dump_query(supp,output,'supplemental_prices/'+day+'.jsonl.gz','SELECT '+PRICE_SQL+' FROM daily_price WHERE trade_date=:day ORDER BY ts_code',dict(day=day),'stock_research_20261021_1008_1009',receipts)
            params=dict(codes=plan['observed_symbols'],start=plan['signal_days'][0],end=plan['signal_days'][-1])
            dump_query(prod,output,'position_history_before.jsonl.gz',
                'SELECT ts_code,trade_date,close,adj_factor,source_row_count FROM (SELECT ts_code,trade_date,close,adj_factor,ROW_NUMBER() OVER (PARTITION BY ts_code ORDER BY trade_date DESC) AS rn,COUNT(*) OVER (PARTITION BY ts_code) AS source_row_count FROM daily_price WHERE ts_code=ANY(:codes) AND trade_date<:start) AS bars WHERE rn<=61 ORDER BY ts_code,trade_date',params,'stock_db',receipts)
            dump_query(prod,output,'position_history_window.jsonl.gz',
                'SELECT ts_code,trade_date,close,adj_factor FROM daily_price WHERE ts_code=ANY(:codes) AND trade_date BETWEEN :start AND :end ORDER BY ts_code,trade_date',params,'stock_db',receipts)
            dump_query(prod,output,'moneyflow.jsonl.gz',
                'SELECT trade_date,ts_code,buy_lg_amount,sell_lg_amount FROM stock_moneyflow WHERE trade_date=ANY(:days) ORDER BY trade_date,ts_code',dict(days=plan['dependency_dates']),'stock_db',receipts)
            dump_query(prod,output,'index.jsonl.gz',
                "SELECT ts_code,trade_date,pct_chg FROM index_daily WHERE ts_code='000001.SH' AND trade_date=ANY(:days) ORDER BY trade_date",dict(days=plan['warmup_dates']),'stock_db',receipts)
            dump_query(prod,output,'stored_market_days.jsonl.gz',
                'SELECT DISTINCT trade_date FROM daily_price WHERE trade_date<=:end ORDER BY trade_date',dict(end=plan['signal_days'][-1]),'stock_db',receipts)
            dump_query(prod,output,'stock_basic.jsonl.gz',
                'SELECT ts_code,name,market,list_date FROM stock_basic ORDER BY ts_code',{},'stock_db',receipts)
            for conn in conns:
                if conn.execute(text('SHOW transaction_read_only')).scalar_one()!='on': raise ValueError('read-only guard lost')
        verify_plan(plan)
        validate_receipts(plan,summary)
        summary.update(status='raw_snapshot_captured',finished_at=datetime.now(timezone.utc).isoformat(),
                       no_resume_across_database_snapshots=True,historical_availability='unverified reconstruction')
        write(output/'summary.json',summary); seal(output)
    except BaseException as exc:
        summary.update(status='failed',error_type=type(exc).__name__,finished_at=datetime.now(timezone.utc).isoformat())
        write(output/'summary.json',summary); raise
    finally:
        for engine in engines: engine.dispose()


def replay(bundle,captured,output):
    verify(bundle); verify(captured); plan=read(bundle/'plan.json'); verify_plan(plan)
    capture_meta=read(captured/'summary.json')
    if capture_meta['status']!='raw_snapshot_captured' or capture_meta['frozen_bundle_sha256']!=sha(bundle/'checksums.json'):
        raise ValueError('incomplete or unrelated DB snapshot')
    validate_receipts(plan,capture_meta)
    for receipt in capture_meta['receipts']:
        path=(captured/receipt['path']).resolve()
        if not path.is_relative_to(captured.resolve()) or sha(path)!=receipt['sha256'] or len(read(path))!=receipt['rows']:
            raise ValueError('raw query receipt mismatch')
    events=read(ref(plan,'events','normalized_events.json'))
    opens=opens_from_calendar(read(ref(plan,'preflight','calendar.json')))
    index=read(captured/'index.jsonl.gz'); stored=[r['trade_date'] for r in read(captured/'stored_market_days.jsonl.gz')]
    history=defaultdict(list)
    for name in ['position_history_before.jsonl.gz','position_history_window.jsonl.gz']:
        for row in read(captured/name): history[row['ts_code']].append(row)
    money=defaultdict(list)
    for row in read(captured/'moneyflow.jsonl.gz'): money[row['trade_date']].append(row)
    daily=[]; concepts=[]
    for day in plan['signal_days']:
        daily.append(audit_day(day,read(captured/'prices'/f'{day}.jsonl.gz'),money[day],events,history,opens,index,stored))
    for day in plan['dependency_dates']:
        item=capture_meta['effective_concepts'][day]
        rows=(read(ref(plan,item['inherited_label'],item['path'])) if item['origin']=='frozen_unmerged_candidate' else read(captured/item['path']))
        _,duplicates=index_rows(rows,['trade_date','ts_code','con_code'],day)
        hot=Counter()
        for r in rows:
            try:
                value=number(r['hot_num'])
                state=('null' if value is None else 'invalid' if value<0 or value!=value.to_integral_value() else 'observed_integer')
            except (ValueError,KeyError): state='invalid'
            hot[state]+=1
        concepts.append(dict(day=day,origin=item['origin'],rows=len(rows),concepts=len({r['ts_code'] for r in rows}),duplicate_keys=duplicates,hot_num_observations=dict(hot),coverage_certified=False if day in ['20260817','20260824'] else None))
    totals=dict(position_states=dict(sum((Counter(d['U_position_states']) for d in daily),Counter())),
                moneyflow_states=dict(sum((Counter(d['U_moneyflow_states']) for d in daily),Counter())),
                U_price_missing=sum(len(d['U_price_missing_or_ambiguous']) for d in daily),
                index_complete_days=sum(d['index']['complete'] for d in daily))
    new_output(output)
    write(output/'daily_input_audit.json',daily); write(output/'concept_input_audit.json',concepts)
    write(output/'summary.json',dict(status='raw_input_snapshot_audited_project_still_blocked',signal_days=len(daily),dependency_days=len(concepts),
        observed_symbols=len(plan['observed_symbols']),query_receipts=len(capture_meta['receipts']),raw_rows=sum(r['rows'] for r in capture_meta['receipts']),
        totals=totals,inherited_blockers=plan['policy']['inherited_blockers'],factor_inputs_admitted=False,
        production_writes=0,api_requests=0,signals_generated=False,returns_computed=False,
        dependency_scope='conservative U-event upper bound; no final-signal selection',historical_availability='unverified reconstruction'))
    seal(output); print(json.dumps(totals,ensure_ascii=False))


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('action',choices=['prepare','capture','replay'])
    p.add_argument('--bundle',type=Path); p.add_argument('--capture',type=Path); p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    if a.action=='prepare': prepare(a.output)
    elif a.action=='capture': capture(a.bundle,a.output)
    else: replay(a.bundle,a.capture,a.output)


if __name__=='__main__': main()
