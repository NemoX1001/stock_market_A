"""Capture bounded evidence for non-ST research, with zero database writes."""
import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
from sqlalchemy import text

import m6_daily_signal as m6
import s2_7_daily_signal as bc1
from historical_identity_replay import sha, write_json
from limit_list_d_publication import engine_for_database
from probe_limit_event_sources import ApiReader
from research_non_st_universe import CONTRACT_PATH, contract, dependency_calendar, validate_st_snapshot
from runtime import get_engine, get_tushare_pro
from walk_forward import market_state
import json


def records(frame):
    return json.loads(frame.to_json(orient='records', date_format='iso',double_precision=15))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',required=True,type=Path)
    parser.add_argument('--history',required=True,type=Path)
    parser.add_argument('--supplemental-database',required=True)
    parser.add_argument('--supplemental-days',nargs='+',required=True)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    if not args.supplemental_database.startswith('stock_research_'):
        parser.error('supplemental database must be an isolated research database')
    if not args.output.resolve().is_relative_to(m6.PROJECT_ROOT/'reports'):
        parser.error('evidence must be isolated under reports')
    definition = contract()
    frozen_hash = sha(CONTRACT_PATH)
    days = json.loads(args.manifest.read_text())['signal_days']
    if not set(args.supplemental_days).issubset(days):
        parser.error('supplemental days outside research window')
    args.output.mkdir(parents=True,exist_ok=False)
    write_json(args.output/'contract.json',definition)
    pro = get_tushare_pro()
    reader = ApiReader(minimum_interval=.6,max_attempts=2,max_requests=650)
    calendar = reader.call('trade_cal',lambda:pro.trade_cal(exchange='SSE',
        start_date='20260801',end_date=days[-1],fields='exchange,cal_date,is_open,pretrade_date'))
    calendar_rows = records(calendar)
    write_json(args.output/'calendar.json',calendar_rows)
    previous = dependency_calendar(calendar_rows,days)
    dependencies = sorted(set(days)|set(previous.values()))
    meta = dict(policy_id=definition['policy_id'],contract_sha256=frozen_hash,
        captured_at=datetime.now(timezone.utc).isoformat(),signal_days=days,previous=previous,
        dependency_dates=dependencies,production_writes=0,returns_computed=False,
        historical_availability='unverified reconstruction',errors=[],snapshots=[],
        inherited_history=dict(path=str(args.history),sha256=sha(args.history)),
        manifest_sha256=sha(args.manifest),source_selection='explicit supplemental days; no automatic fallback')
    production,research = get_engine(),engine_for_database(args.supplemental_database)
    try:
        with ExitStack() as stack:
            prod = stack.enter_context(production.connect())
            supp = stack.enter_context(research.connect())
            for conn in (prod,supp):
                conn.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
                meta['snapshots'].append(dict(database=conn.execute(text('select current_database()')).scalar_one(),
                    txid=conn.execute(text('select txid_current_snapshot()::text')).scalar_one()))
            if meta['snapshots'][0]['database']==meta['snapshots'][1]['database']:
                raise ValueError('supplemental source must not be production')
            events = []
            for day in dependencies:
                conn = supp if day in args.supplemental_days else prod
                source = m6.load_event_sources(conn,day,day)
                source.to_csv(args.output/f'event_source_{day}.csv',index=False)
                normalized = m6.event_rows_to_normalized(source)
                events.append(normalized)
                concepts,raw = m6.load_concept_sources(conn,day)
                write_json(args.output/f'concepts_{day}.json',records(concepts))
                write_json(args.output/f'kpl_{day}.json',records(raw))
                if normalized.empty or concepts.empty or raw.empty:
                    meta['errors'].append(dict(date=day,reason='empty dependency source'))
                meta.setdefault('event_source_databases',{})[day]=conn.execute(text('select current_database()')).scalar_one()
                print('DB_EVIDENCE',day,len(normalized),len(raw),len(concepts),flush=True)
            events = pd.concat(events,ignore_index=True)
            write_json(args.output/'normalized_events.json',records(events))
            write_json(args.output/'stock_basic.json',records(m6.load_stock_basic(prod).reset_index()))
            open_days = sorted(r['cal_date'] for r in calendar_rows if r['is_open']==1)
            for day in days:
                prices = m6.load_day_prices(prod,day)
                write_json(args.output/f'prices_{day}.json',records(prices))
                codes = []
                for row in events[events.trade_date.eq(day)&events.event_type.eq('U')].to_dict('records'):
                    streak = m6.board_streak_from_event(row)
                    if streak is not None and not pd.isna(streak) and int(streak)<=4:
                        codes.append(row['ts_code'])
                missing_prices = sorted(set(codes)-set(prices.ts_code))
                if missing_prices:
                    meta['errors'].append(dict(date=day,reason='candidate prices missing',symbols=missing_prices))
                days21 = list(reversed(m6.recent_trading_days(prod,day,21)))
                expected21 = [d for d in open_days if d<=day][-21:]
                if days21 != expected21 or len(days21)!=21:
                    meta['errors'].append(dict(date=day,reason='warmup trading calendar mismatch'))
                index = m6.load_sh_index(prod,days21)
                index_map = {str(r.trade_date):m6.to_float(r.pct_chg) for r in index.itertuples(index=False)}
                if set(index_map)!=set(days21) or any(v is None for v in index_map.values()):
                    meta['errors'].append(dict(date=day,reason='index warmup incomplete'))
                write_json(args.output/f'features_{day}.json',dict(codes=sorted(codes),trading_days=days21,
                    positions=m6.load_position_features(prod,day,codes),
                    imbalance=bc1.load_lg_imbalance(prod,day,codes),index_map=index_map,
                    index_pct=index_map.get(day),market_value=market_state(
                        m6.sh_cum20_single(index_map,days21),m6.S2_CONTRACT)))
            for conn in (prod,supp):
                if conn.execute(text('SHOW transaction_read_only')).scalar_one()!='on':
                    raise ValueError('read-only transaction required')
    finally:
        production.dispose()
        research.dispose()
    for day in dependencies:
        try:
            frame = reader.call('stock_st',lambda:pro.stock_st(trade_date=day,
                fields='ts_code,name,trade_date,type,type_name'))
            snapshot = dict(endpoint='stock_st',trade_date=day,response_complete=True,records=records(frame))
            validate_st_snapshot(day,snapshot)
            write_json(args.output/f'st_{day}.json',snapshot)
            print('ST_EVIDENCE',day,len(frame),flush=True)
        except Exception as exc:
            meta['errors'].append(dict(date=day,reason='ST capture failed',error=type(exc).__name__))
    inherited = json.loads(args.history.read_text())
    old_checks = json.loads((args.history.parent/'checksums.json').read_text())
    if old_checks[args.history.name]!=sha(args.history) or inherited.get('errors'):
        raise ValueError('invalid inherited historical identity snapshot')
    rows = list(inherited['records'])
    missing = sorted(set(events.ts_code)-set(inherited['universe']))
    raw_history = args.output/'name_history'
    raw_history.mkdir()
    for i,code in enumerate(missing,1):
        try:
            frame = reader.call('namechange',lambda:pro.namechange(ts_code=code,
                fields='ts_code,name,start_date,end_date,ann_date,change_reason'))
            if (not {'ts_code','name','start_date','end_date','ann_date'}.issubset(frame.columns)
                    or not 0<len(frame)<1000 or not frame.ts_code.eq(code).all()):
                raise ValueError('invalid history response')
            captured = records(frame)
            write_json(raw_history/(code+'.json'),captured)
            rows.extend(captured)
        except Exception as exc:
            meta['errors'].append(dict(symbol=code,reason='name capture failed',error=type(exc).__name__))
        if i%10==0 or i==len(missing):
            print('NAME_EVIDENCE',i,'of',len(missing),'errors',len(meta['errors']),flush=True)
    write_json(args.output/'name_history.json',dict(provider='Tushare namechange',records=rows,
        universe=sorted(set(events.ts_code)|set(inherited['universe'])),errors=meta['errors'],
        historical_availability='unverified reconstruction'))
    if sha(CONTRACT_PATH)!=frozen_hash:
        raise ValueError('contract changed during capture')
    meta['code_sha256'] = {str(p.relative_to(m6.PROJECT_ROOT)):sha(p) for p in
        [Path(__file__),Path(m6.__file__),Path(bc1.__file__),
         Path(__file__).with_name('research_non_st_universe.py'),
         Path(__file__).with_name('limit_event_normalized.py'),m6.SOURCE_SQL_PATH]}
    meta['status'] = 'blocked' if meta['errors'] else 'captured_research_only'
    write_json(args.output/'metadata.json',meta)
    write_json(args.output/'checksums.json',{str(p.relative_to(args.output)):sha(p)
        for p in sorted(args.output.rglob('*')) if p.is_file()})
    print('EVIDENCE_DONE',meta['status'],'events',len(events),'new symbols',len(missing),flush=True)


if __name__=='__main__':
    main()
