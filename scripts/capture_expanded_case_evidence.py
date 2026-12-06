"""Bounded evidence capture for exactly the twelve frozen blocked event keys."""
import argparse
from datetime import datetime,timezone
from pathlib import Path

import pandas as pd

import m6_daily_signal as m6
from capture_non_st_research import records
from historical_identity_replay import sha,write_json
from probe_limit_event_sources import ApiReader,KPL_TAGS,LIMIT_TYPES,REQUIRED_COLUMNS,validate_partition
from replay_non_st_research import read
from verify_expanded_repair_candidates import verify_manifest
from runtime import get_tushare_pro

DAILY_FIELDS='ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount'
LIMIT_FIELDS='trade_date,ts_code,pre_close,up_limit,down_limit,asset_type,exchange'
DIVIDEND_FIELDS='ts_code,end_date,ann_date,div_proc,stk_div,cash_div,cash_div_tax,record_date,ex_date,pay_date'
NAME_FIELDS='ts_code,name,start_date,end_date,ann_date,change_reason'


def build_queries(issues):
    keys=sorted({(r['date'],r['symbol']) for r in issues})
    if len(keys)!=12 or len(issues)!=12:
        raise ValueError('frozen twelve-case list changed')
    queries=[]
    for day,code in keys:
        for tag in KPL_TAGS:
            queries.append(dict(endpoint='kpl_list',purpose='case',params=dict(
                trade_date=day,ts_code=code,tag=tag,fields=','.join(REQUIRED_COLUMNS['kpl_list']),limit=8000)))
        for kind in LIMIT_TYPES:
            queries.append(dict(endpoint='limit_list_d',purpose='case',params=dict(
                trade_date=day,ts_code=code,limit_type=kind,fields=','.join(REQUIRED_COLUMNS['limit_list_d']),limit=2500)))
        queries.append(dict(endpoint='daily',purpose='case',params=dict(trade_date=day,ts_code=code,fields=DAILY_FIELDS)))
        queries.append(dict(endpoint='stk_limit',purpose='case',params=dict(trade_date=day,ts_code=code,fields=LIMIT_FIELDS)))
    name_codes=sorted({r['symbol'] for r in issues if 'identity_unknown_or_conflict' in r['reasons']})
    for code in name_codes:
        queries.append(dict(endpoint='namechange',purpose='historical_name',params=dict(ts_code=code,fields=NAME_FIELDS)))
    for code in ('603083.SH','603373.SH'):
        queries.append(dict(endpoint='dividend',purpose='corporate_action',params=dict(ts_code=code,fields=DIVIDEND_FIELDS)))
    for day in sorted({r['date'] for r in issues if 'non_st_source_gap' in r['reasons']}):
        for tag in KPL_TAGS:
            queries.append(dict(endpoint='kpl_list',purpose='full_day_gap_crosscheck',params=dict(
                trade_date=day,tag=tag,fields=','.join(REQUIRED_COLUMNS['kpl_list']),limit=8000)))
    return queries


def validate_response(query,frame):
    endpoint,params=query['endpoint'],query['params']
    fields=set(params['fields'].split(','))
    if not isinstance(frame,pd.DataFrame) or not fields.issubset(frame.columns):
        raise ValueError('response schema missing fields')
    code,day=params.get('ts_code'),params.get('trade_date')
    if not frame.empty:
        if code and not frame.ts_code.eq(code).all():
            raise ValueError('wrong symbol response')
        if day and not frame.trade_date.eq(day).all():
            raise ValueError('wrong date response')
    cap=8000 if endpoint=='kpl_list' else 2500 if endpoint=='limit_list_d' else 1000
    if len(frame)>=cap or frame.duplicated().any():
        raise ValueError('capped or duplicated response')
    if endpoint in ('kpl_list','limit_list_d'):
        frame=validate_partition(frame,endpoint=endpoint,trade_date=day,allow_empty=True)
        field,expected=('tag',params['tag']) if endpoint=='kpl_list' else ('limit',params['limit_type'])
        if not frame.empty and not frame[field].eq(expected).all():
            raise ValueError('response partition disagrees with request')
    if endpoint in ('daily','stk_limit') and len(frame)!=1:
        raise ValueError('missing/nonunique daily evidence')
    if endpoint=='namechange' and frame.empty:
        raise ValueError('empty name history')
    return frame


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--previous',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    if a.output.exists() or not a.output.resolve().is_relative_to(m6.PROJECT_ROOT/'reports'):
        p.error('new isolated report folder required')
    verify_manifest(a.previous)
    scope=a.previous/'identity_final/scope_audit.json'
    issues=read(scope)['issues']
    queries=build_queries(issues)
    if len(queries)>150:
        raise ValueError('case query plan exceeds bounded size')
    a.output.mkdir(parents=True)
    (a.output/'responses').mkdir()
    plan=dict(previous_manifest_sha256=sha(a.previous/'checksums.json'),scope_sha256=sha(scope),
        cases=issues,queries=queries,planned_queries=len(queries),request_budget=300,max_attempts=2,
        production_writes=0,rows_merged=False,signals_generated=False,returns_computed=False,
        frozen_rules=read(a.previous/'evidence_final/summary.json')['rules_sha256'])
    if any(sha(m6.PROJECT_ROOT/f)!=h for f,h in plan['frozen_rules'].items()):
        raise ValueError('frozen research rules changed')
    write_json(a.output/'plan.json',plan)
    pro=get_tushare_pro()  # single initialization, no worker cache writes
    reader=ApiReader(minimum_interval=.6,max_attempts=2,max_requests=300)
    receipts=[]
    for i,q in enumerate(queries):
        item=dict(query_index=i,endpoint=q['endpoint'],purpose=q['purpose'],params=q['params'],
                  captured_at=datetime.now(timezone.utc).isoformat())
        try:
            raw=reader.call(q['endpoint'],lambda:getattr(pro,q['endpoint'])(**q['params']))
            frame=validate_response(q,raw)
            file=a.output/'responses'/f'{i:03d}_{q["endpoint"]}.json'
            write_json(file,records(frame))
            item.update(status='captured',rows=len(frame),columns=list(frame.columns),
                path=str(file.relative_to(a.output)),sha256=sha(file))
        except Exception as exc:
            item.update(status='unresolved',error=type(exc).__name__)
        receipts.append(item)
        if (i+1)%20==0 or i+1==len(queries):
            print('CASE_EVIDENCE',i+1,'of',len(queries),'unresolved',
                  sum(x['status']!='captured' for x in receipts),flush=True)
    summary=dict(status='targeted_observations_not_rule_changes',receipts=receipts,
        requests_used=reader.request_count,unresolved=[r for r in receipts if r['status']!='captured'],
        empty_is_not_global_absence_proof=True,classification_gate_unchanged=True,
        production_writes=0,rows_merged=False,signals_generated=False,returns_computed=False,
        code_sha256={str(Path(__file__).relative_to(m6.PROJECT_ROOT)):sha(Path(__file__))})
    verify_manifest(a.previous)
    if any(sha(m6.PROJECT_ROOT/f)!=h for f,h in plan['frozen_rules'].items()):
        raise ValueError('frozen rules changed during capture')
    write_json(a.output/'summary.json',summary)
    write_json(a.output/'checksums.json',{str(f.relative_to(a.output)):sha(f)
        for f in sorted(a.output.rglob('*')) if f.is_file()})
    print('CASE_CAPTURE_DONE',len(queries),'observations;',len(summary['unresolved']),'unresolved',flush=True)


if __name__=='__main__':
    main()
