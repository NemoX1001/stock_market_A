"""Replay three research signals with explicit historical-name evidence.

This command reads only an existing stock_research_* database. It writes a new
artifact directory, validates hashes/semantics, and never calculates returns.
"""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import make_url

import m6_daily_signal as m6
import s2_6_daily_signal as a1
import s2_7_daily_signal as bc1
import verify_m6_daily_signal as vm6
import verify_s2_6_daily_signal as va1
import verify_s2_7_daily_signal as vbc1
from historical_identity import resolve_identity
from limit_list_d_publication import engine_for_database, require_read_only
from runtime import required_setting
from three_line_history import audit_history
from fill_m6_trades import main_l1_f4_signal_mask, main_signal_mask

LINES = [('m6',m6,vm6),('s26',a1,va1),('s27',bc1,vbc1)]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def generate(conn, day, folder, verifier, identities):
    if folder == 'm6':
        days = list(reversed(m6.recent_trading_days(conn,day,21)))
        return verifier.recompute_frame(conn,day,'main_l1_f4',days,days[-2],False,identity_map=identities)
    if folder == 's26':
        return verifier.recompute_frame(conn,day,'a1',identity_map=identities)
    return verifier.recompute_frame(conn,day,identity_map=identities)


def validate_saved(path, folder, module, verifier):
    if folder == 'm6':
        frame = pd.read_csv(path,dtype={'trade_date':str,'ts_code':str})
    else:
        frame = pd.read_csv(path,dtype=str,keep_default_na=False)
        for col in module.BOOL_COLUMNS:
            frame[col] = frame[col].map({'True':True,'False':False,'1':True,'0':False})
    verifier.check_schema(frame)
    if folder == 'm6':
        common = frame.copy()
        common['is_signal'] = main_signal_mask(common)
        verifier.check_signal_semantics(common,'main')
        assert main_l1_f4_signal_mask(frame).eq(frame.is_signal).all()
    elif folder == 's26':
        verifier.check_semantics(frame,'a1')
    else:
        verifier.check_semantics(frame)


def compare(before,after):
    rows = []
    assert before.index.is_unique and after.index.is_unique
    assert set(before.index)==set(after.index), 'candidate universe changed'
    for code in before.index:
        for col in sorted(set(before.columns)&set(after.columns)-{'row_hash'}):
            x,y = before.at[code,col],after.at[code,col]
            if x == y:
                continue
            try:
                if float(x)==float(y):continue
            except ValueError:
                pass
            rows.append(dict(symbol=code,field=col,before=x,after=y))
    return rows


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--database',required=True)
    p.add_argument('--baseline',type=Path,required=True)
    p.add_argument('--history',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    args=p.parse_args()
    if not args.database.startswith('stock_research_') or args.database==make_url(required_setting('STOCK_DB_URL')).database:
        p.error('an independent stock_research_* database is required')
    history=json.loads(args.history.read_text())
    assert history['provider']=='Tushare namechange'
    days=sorted(path.stem[2:] for path in (args.baseline/'m6/signals').glob('T_*.csv'))
    assert days
    expected=set()
    originals={}
    for day in days:
        expected.update(pd.read_csv(args.baseline/'m6/signals'/f'T_{day}.csv',dtype=str).ts_code)
        for folder,_,_ in LINES:
            path=args.baseline/folder/'signals'/f'T_{day}.csv'
            originals[str(path)]=sha(path)
    assert set(history['universe'])==expected, 'historical identity universe mismatch'
    args.output.mkdir(parents=True,exist_ok=False)
    inputs=args.output/'inputs'
    inputs.mkdir()
    (inputs/'name_history.json').write_bytes(args.history.read_bytes())
    by_symbol={}
    for row in history['records']:
        assert isinstance(row,dict)
        by_symbol.setdefault(row['ts_code'],[]).append(row)
    summary=dict(database=args.database,production_writes=0,returns_computed=False,
                 historical_availability='unverified reconstruction',source_sha256=sha(args.history),
                 original_signal_sha256=originals,days=[],comparisons=[],verification='saved row hashes and factor semantics; generation reuses existing database recompute functions')
    engine=engine_for_database(args.database)
    with engine.connect() as conn:
        conn.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
        actual,_=require_read_only(conn)
        assert actual==args.database
        summary['transaction_snapshot']=conn.execute(text('SELECT txid_current_snapshot()::text')).scalar_one()
        for day in days:
            codes=sorted(pd.read_csv(args.baseline/'m6/signals'/f'T_{day}.csv',dtype=str).ts_code)
            names=conn.execute(text('SELECT ts_code,name FROM raw_kpl_list WHERE trade_date=:d AND ts_code=ANY(:codes) UNION SELECT ts_code,name FROM raw_limit_list_d WHERE trade_date=:d AND ts_code=ANY(:codes)'),dict(d=day,codes=codes)).all()
            identities={code:resolve_identity(code,day,by_symbol.get(code,[]),
                event_names=[name for symbol,name in names if symbol==code]) for code in codes}
            summary['days'].append(dict(date=day,statuses=dict(Counter(x['status'] for x in identities.values())),identities=identities))
            for folder,module,verifier in LINES:
                before_path=args.baseline/folder/'signals'/f'T_{day}.csv'
                snapshot=inputs/folder/'signals'/before_path.name
                snapshot.parent.mkdir(parents=True,exist_ok=True)
                snapshot.write_bytes(before_path.read_bytes())
                frame=generate(conn,day,folder,verifier,identities)
                frame['preview']=0
                cols=[c for c in module.SIGNAL_COLUMNS if c!='row_hash']
                frame['row_hash']=m6.hash_series(frame,cols)
                out=args.output/folder/'signals'/before_path.name
                out.parent.mkdir(parents=True,exist_ok=True)
                exported=(frame[cols+['row_hash']].copy() if folder=='m6' else
                          pd.DataFrame({c:[m6.fmt(v) for v in frame[c]] for c in cols+['row_hash']}))
                exported.to_csv(out,index=False,encoding='utf-8')
                validate_saved(out,folder,module,verifier)
                before=pd.read_csv(before_path,dtype=str,keep_default_na=False).set_index('ts_code')
                after=pd.read_csv(out,dtype=str,keep_default_na=False).set_index('ts_code')
                changes=compare(before,after)
                selected=lambda f:sorted(f.index[f.is_signal.str.lower().isin(['true','1'])])
                summary['comparisons'].append(dict(date=day,line=folder,pool=len(after),
                    selected_before=selected(before),selected_after=selected(after),changes=changes,
                    changed_fields=dict(Counter(x['field'] for x in changes)),sha256=sha(out)))
                print('IDENTITY_REPLAY',day,folder,'changes',len(changes),'signals',selected(after),flush=True)
        assert conn.execute(text('SHOW transaction_read_only')).scalar_one()=='on'
    engine.dispose()
    bundle,_=audit_history(args.output,days)
    summary['strict_signal_audit']=bundle
    summary['status']='blocked' if bundle['blockers'] or any(x['status']!='name_evidence_consistent' for d in summary['days'] for x in d['identities'].values()) else 'identity_replay_validated_research_only'
    assert all(sha(Path(path))==digest for path,digest in originals.items())
    summary['originals_unchanged']=True
    summary['code_sha256']={p.name:sha(p) for p in [Path(__file__),Path(m6.__file__),Path(a1.__file__),Path(bc1.__file__),Path(vm6.__file__),Path(va1.__file__),Path(vbc1.__file__),Path(__file__).with_name('historical_identity.py')]}
    write_json(args.output/'summary.json',summary)
    print('IDENTITY_REPLAY_DONE',summary['status'],flush=True)


if __name__=='__main__':
    main()
