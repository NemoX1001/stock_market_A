"""Offline replay on a user-approved SQLite snapshot; never connects to production."""
import argparse
import json
import os
from pathlib import Path
import shutil
from unittest.mock import patch
import pandas as pd
from sqlalchemy import create_engine, text


def replay(snapshot, calendar_path, output, env_file=None):
    output.mkdir(parents=True, exist_ok=True)
    work = output / 'working.sqlite'
    if snapshot.resolve() == work.resolve():
        raise ValueError('snapshot and working database must differ')
    shutil.copy2(snapshot, work)
    os.environ['STOCK_DB_URL'] = 'sqlite:///' + str(work.resolve())
    from runtime import load_env_file
    # Optional API credentials for validating suspension evidence. Database URL
    # was set above and load_env_file cannot replace it.
    if env_file is not None:
        load_env_file(env_file)
    import business_rules
    from deep_fix_streak import calculate_updates
    from export_report import get_sentiment_pk
    from generate_ai_prompt import get_advanced_sentiment
    calendar = json.loads(calendar_path.read_text())
    engine = create_engine(os.environ['STOCK_DB_URL'])
    with engine.connect() as conn:
        dates = [str(r[0]) for r in conn.execute(text('SELECT DISTINCT trade_date FROM daily_price ORDER BY trade_date'))][-30:]
    if len(dates) < 30:
        raise RuntimeError('at least 30 real sessions required')
    changes, counts, resumed = [], [], []
    with patch('business_rules.open_days', side_effect=lambda start,end:tuple(d for d in calendar if start<=d<=end)):
        with engine.begin() as conn:
            for day in dates:
                old = {str(r.ts_code):(int(r.limit_times or 0),bool(r.is_limit)) for r in conn.execute(
                    text('SELECT ts_code,limit_times,is_limit FROM daily_price WHERE trade_date=:d'),{'d':day})}
                updates, suspension = calculate_updates(conn, day)
                for row in updates:
                    before=old[row['ts_code']]
                    changes.append({**row,'old_limit_times':before[0],'old_is_limit':before[1]})
                if updates:
                    conn.execute(text('UPDATE daily_price SET limit_times=:limit_times,is_limit=:is_limit '
                                      'WHERE trade_date=:trade_date AND ts_code=:ts_code'),updates)
                resumed.extend({'date':day,'ts_code':c} for c in suspension)
                pk=get_sentiment_pk(conn,day)
                ai=get_advanced_sentiment(conn,day)
                assert int(pk.loc['跌停','今日'])==int(ai['dt']), day
                counts.append({'date':day,'changes':len(updates),'down_limits':int(ai['dt'])})
        # Re-running the exact sequence must be a no-op.
        with engine.connect() as conn:
            for day in dates:
                updates,_=calculate_updates(conn,day)
                assert not updates, f'non-idempotent: {day}'
    pd.DataFrame(changes).to_csv(output/'streak_changes.csv',index=False)
    result={'status':'passed','days':len(dates),'start':dates[0],'end':dates[-1],
            'changed_rows':len(changes),'idempotent':True,'excel_ai_down_limits_agree':True,
            'resumed_streaks':resumed,'daily':counts,'production_writes':0}
    (output/'summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
    print(json.dumps({k:v for k,v in result.items() if k not in ('daily','resumed_streaks')},ensure_ascii=False))
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('snapshot',type=Path)
    parser.add_argument('calendar',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--env-file',type=Path)
    args=parser.parse_args()
    replay(args.snapshot,args.calendar,args.output,args.env_file)
