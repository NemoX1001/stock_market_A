"""Bounded API observations for frozen missing price keys; never fill price rows."""
import argparse
from collections import Counter
from datetime import datetime,timezone
from pathlib import Path

import pandas as pd
import tushare as ts

from capture_non_st_research import records
from historical_identity_replay import sha,write_json
from probe_limit_event_sources import ApiReader
from replay_non_st_research import read
from runtime import required_setting,PROJECT_ROOT
from verify_expanded_repair_candidates import verify_manifest

FIELDS=dict(daily='ts_code,trade_date,open,high,low,close,pre_close,vol,amount',
    suspend_d='ts_code,trade_date,suspend_timing,suspend_type')


def missing_keys(comparisons):
    result=set()
    for comparison in comparisons:
        for label in ['before','after']:
            result.update((comparison['date'],code) for code in comparison[label]['missing_codes'])
    return sorted(result)


def validate(query,frame):
    endpoint=query['endpoint'];params=query['params']
    if not isinstance(frame,pd.DataFrame) or not set(FIELDS[endpoint].split(',')).issubset(frame.columns):
        raise ValueError('incomplete response schema')
    if len(frame)>=5000 or frame.duplicated().any():raise ValueError('duplicate or capped response')
    if not frame.empty and (not frame.ts_code.eq(params['ts_code']).all() or not frame.trade_date.eq(params['trade_date']).all()):
        raise ValueError('wrong-key diagnostic response')
    if endpoint=='daily' and len(frame)>1:raise ValueError('nonunique daily response')
    if endpoint=='suspend_d' and not frame.empty and not frame.suspend_type.isin(['S','R']).all():
        raise ValueError('unknown suspension type')
    return frame


def diagnose(daily,suspension):
    if daily:return 'fresh_daily_exists_database_reconciliation_required'
    if suspension and all(r.get('suspend_type')=='S' and r.get('suspend_timing') in (None,'') for r in suspension):
        return 'daily_absent_full_day_suspension_observed'
    return 'daily_absent_cause_not_proven'


def audit(plan,receipts,folder):
    if len(receipts)!=len(plan['queries']):raise ValueError('incomplete query receipt list')
    by_key={}
    for query,receipt in zip(plan['queries'],receipts):
        if query['endpoint']!=receipt['endpoint'] or query['params']!=receipt['params']:
            raise ValueError('query receipt mismatch')
        key=(query['params']['trade_date'],query['params']['ts_code'])
        item=by_key.setdefault(key,{})
        if receipt['status']=='captured':
            path=(folder/receipt['path']).resolve()
            if not path.is_relative_to(folder.resolve()) or sha(path)!=receipt['sha256']:raise ValueError('response hash changed')
            item[query['endpoint']]=read(path)
    cases=[]
    for (day,code),observations in sorted(by_key.items()):
        verdict=diagnose(observations['daily'],observations['suspend_d']) if set(observations)==set(FIELDS) else 'incomplete_api_evidence'
        cases.append(dict(date=day,symbol=code,diagnosis=verdict,observations=observations,
            original_dependency_rate_remains=None,price_row_filled=False,denominator_changed=False,
            historical_availability='unverified provider reconstruction'))
    return dict(cases=cases,diagnosis_counts=dict(Counter(r['diagnosis'] for r in cases)),
        missing_price_keys_retained=len(cases),numeric_rates_promoted_to_complete=0,
        production_writes=0,rows_merged=False,signals_generated=False,returns_computed=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--replay',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    if a.output.exists() or not a.output.resolve().is_relative_to(PROJECT_ROOT/'reports'):
        p.error('new isolated output required')
    verify_manifest(a.replay)
    keys=missing_keys(read(a.replay/'promotion_comparison.json'))
    if not keys or len(keys)>10:raise ValueError('unexpected diagnostic scope')
    queries=[dict(endpoint=endpoint,params=dict(trade_date=day,ts_code=code,fields=FIELDS[endpoint]))
        for day,code in keys for endpoint in FIELDS]
    plan=dict(replay_path=str(a.replay.resolve()),replay_manifest_sha256=sha(a.replay/'checksums.json'),
        keys=[list(k) for k in keys],queries=queries,planned_requests=len(queries),request_budget=2*len(queries),
        code_sha256=sha(Path(__file__)),tests_sha256=sha(PROJECT_ROOT/'tests/test_missing_promotion_prices.py'),
        interpretation='suspension observation explains absence, not a stored limit_times value or authority to change denominators')
    a.output.mkdir(parents=True);(a.output/'responses').mkdir()
    write_json(a.output/'plan.json',plan)
    # Explicit token avoids ts.set_token and its home-directory credential cache write.
    pro=ts.pro_api(token=required_setting('TUSHARE_TOKEN'),timeout=20)
    reader=ApiReader(minimum_interval=.6,max_attempts=2,max_requests=plan['request_budget'])
    receipts=[]
    for i,query in enumerate(queries):
        receipt=dict(endpoint=query['endpoint'],params=query['params'],captured_at=datetime.now(timezone.utc).isoformat())
        try:
            frame=validate(query,reader.call(query['endpoint'],lambda:getattr(pro,query['endpoint'])(**query['params'])))
            file=a.output/'responses'/f'{i:02d}_{query["endpoint"]}.json'
            write_json(file,records(frame))
            receipt.update(status='captured',rows=len(frame),path=str(file.relative_to(a.output)),sha256=sha(file))
        except Exception as exc:receipt.update(status='unresolved',error=type(exc).__name__)
        receipts.append(receipt)
    verify_manifest(a.replay)
    if sha(a.replay/'checksums.json')!=plan['replay_manifest_sha256']:raise ValueError('prior replay changed')
    result=audit(plan,receipts,a.output)
    result.update(receipts=receipts,requests_used=reader.request_count,
        unresolved_requests=sum(r['status']!='captured' for r in receipts))
    write_json(a.output/'summary.json',result)
    write_json(a.output/'checksums.json',{str(f.relative_to(a.output)):sha(f) for f in sorted(a.output.rglob('*')) if f.is_file()})
    print('MISSING_PRICE_DIAGNOSIS',result['diagnosis_counts'],'requests',reader.request_count,flush=True)


if __name__=='__main__':main()
