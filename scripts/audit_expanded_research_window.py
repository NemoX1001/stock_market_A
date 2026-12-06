"""Bounded read-only preflight of a predeclared retrospective research window."""
import argparse
from contextlib import ExitStack
from datetime import datetime,timezone
from pathlib import Path

from sqlalchemy import text

import m6_daily_signal as m6
from capture_non_st_research import records
from historical_identity_replay import sha,write_json
from limit_list_d_publication import engine_for_database
from probe_limit_event_sources import ApiReader
from replay_non_st_research import read
from research_window_coverage import SOURCE_TABLES,assess,build_plan
from runtime import get_engine,get_tushare_pro

PROTOCOL = m6.PROJECT_ROOT/'schemas/research_expanded_window_v1.json'
KEYS = dict(daily_price='ts_code',raw_limit_list_d='(ts_code,"limit")',
            raw_kpl_list='(ts_code,tag)',raw_kpl_concept_cons='(ts_code,con_code)',stock_moneyflow='ts_code')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--supplemental-database',required=True)
    parser.add_argument('--output',required=True,type=Path)
    args = parser.parse_args()
    if not args.supplemental_database.startswith('stock_research_'):
        parser.error('independent supplemental database required')
    if not args.output.resolve().is_relative_to(m6.PROJECT_ROOT/'reports'):
        parser.error('isolated report output required')
    args.output.mkdir(parents=True,exist_ok=False)
    protocol = read(PROTOCOL)
    protocol_hash = sha(PROTOCOL)
    write_json(args.output/'protocol.json',protocol)
    freeze_files = ['schemas/research_non_st_universe_v1.json','schemas/research_non_st_universe_v2.json',
        'schemas/research_concept_determinism_v1.json','scripts/research_concept_determinism.py']
    freeze = {p:sha(m6.PROJECT_ROOT/p) for p in freeze_files}
    write_json(args.output/'rules_frozen_before_audit.json',freeze)
    reader = ApiReader(minimum_interval=.6,max_attempts=2,max_requests=4)
    pro = get_tushare_pro()
    calendar = records(reader.call('trade_cal',lambda:pro.trade_cal(exchange='SSE',
        start_date='20260601',end_date=protocol['window_end'],fields='exchange,cal_date,is_open,pretrade_date')))
    write_json(args.output/'calendar.json',calendar)
    plan = build_plan(protocol,calendar)
    write_json(args.output/'plan.json',plan)
    coverage,index,snapshots = {},{},[]
    production,supplemental = get_engine(),engine_for_database(args.supplemental_database)
    try:
        with ExitStack() as stack:
            conn = stack.enter_context(production.connect())
            supp = stack.enter_context(supplemental.connect())
            for c in (conn,supp):
                c.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
                snapshots.append(dict(database=c.execute(text('select current_database()')).scalar_one(),
                    snapshot=c.execute(text('select txid_current_snapshot()::text')).scalar_one()))
            if snapshots[0]['database']==snapshots[1]['database']:
                raise ValueError('supplemental database must be independent')
            params=dict(start=min(plan['warmup_dates']),end=protocol['window_end'])
            for table in SOURCE_TABLES:
                extra = ',count(distinct ts_code) as concepts' if table=='raw_kpl_concept_cons' else ''
                sql = f'SELECT trade_date,count(*) as rows,count(distinct {KEYS[table]}) as unique_keys{extra} FROM {table} WHERE trade_date BETWEEN :start AND :end GROUP BY trade_date ORDER BY trade_date'
                result = [dict(row._mapping) for row in conn.execute(text(sql),params)]
                coverage[table] = {str(r['trade_date']):dict(r,source_database=snapshots[0]['database']) for r in result}
                write_json(args.output/f'{table}_production_counts.json',result)
                if table.startswith('raw_'):
                    # Fixed before inspection: reuse only the two explicitly captured supplemental days.
                    for day in ('20261008','20261009'):
                        query = f'SELECT count(*) as rows,count(distinct {KEYS[table]}) as unique_keys{extra} FROM {table} WHERE trade_date=:d'
                        r = dict(supp.execute(text(query),dict(d=day)).one()._mapping)
                        coverage[table][day] = dict(r,source_database=snapshots[1]['database'])
                print('COVERAGE',table,'days',len(result),flush=True)
            for row in conn.execute(text("SELECT trade_date,count(*) as rows,count(pct_chg) as nonnull_pct FROM index_daily WHERE ts_code='000001.SH' AND trade_date BETWEEN :start AND :end GROUP BY trade_date ORDER BY trade_date"),params):
                index[str(row.trade_date)] = dict(row._mapping)
            if any(c.execute(text('SHOW transaction_read_only')).scalar_one()!='on' for c in (conn,supp)):
                raise ValueError('read-only transaction required')
    finally:
        production.dispose()
        supplemental.dispose()
    result = assess(plan,coverage,index)
    result.update(protocol_sha256=protocol_hash,rules_sha256=freeze,database_snapshots=snapshots,
        captured_at=datetime.now(timezone.utc).isoformat(),production_writes=0,
        source_selection='production except raw sources on fixed supplemental days 20261008/20261009')
    write_json(args.output/'effective_counts.json',coverage)
    write_json(args.output/'index_counts.json',index)
    write_json(args.output/'summary.json',result)
    queue = sorted([*result['missing'],*result['review']],key=lambda r:(r['date'],r['table'],r['reason']))
    write_json(args.output/'repair_queue.json',queue)
    if sha(PROTOCOL)!=protocol_hash or any(sha(m6.PROJECT_ROOT/p)!=h for p,h in freeze.items()):
        raise ValueError('protocol/rules changed during audit')
    write_json(args.output/'checksums.json',{str(p.relative_to(args.output)):sha(p)
        for p in sorted(args.output.rglob('*')) if p.is_file()})
    print('PREFLIGHT_DONE',result['status'],'days',result['date_count'],'missing',len(result['missing']),
          'review',len(result['review']),'warmup',len(result['warmup_issues']),flush=True)


if __name__=='__main__':
    main()
