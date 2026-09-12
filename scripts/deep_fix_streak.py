"""Recompute a dated limit streak only from confirmed adjacent sessions."""
import argparse
import json
from pathlib import Path
import pandas as pd
from sqlalchemy import text
from runtime import get_engine, latest_stored_trade_date, validate_trade_date
from business_rules import at_price_limit, require_previous_partition, effective_previous_streak

engine = get_engine()


def is_limit_up(row):
    # Missing official limits are unknown, not a license to infer from percent change.
    return at_price_limit(row['close'], row['up_limit'])


def calculate_updates(conn, day):
    previous = require_previous_partition(conn, day)
    today = pd.read_sql(text('SELECT ts_code, close, up_limit, limit_times, is_limit '
                             'FROM daily_price WHERE trade_date=:d'), conn, params={'d':day})
    if today.empty:
        raise RuntimeError(f'daily_price 中不存在 {day}')
    prior = conn.execute(text('SELECT ts_code, limit_times FROM daily_price WHERE trade_date=:d'),
                         {'d':previous}).fetchall()
    streaks = {str(r[0]): int(r[1] or 0) for r in prior}
    updates, resumed = [], []
    for row in today.to_dict('records'):
        limit = is_limit_up(row)
        height = 0
        if limit:
            old, suspension = effective_previous_streak(conn, row['ts_code'], day, streaks, previous)
            height = old + 1
            if suspension:
                resumed.append(row['ts_code'])
        if height != row['limit_times'] or limit != row['is_limit']:
            updates.append(dict(ts_code=row['ts_code'], trade_date=day,
                                limit_times=height, is_limit=limit))
    return updates, resumed


def deep_fix_limit_streak(target_date=None, rebuild_through=None, preview=False):
    if preview and engine.dialect.name != 'sqlite':
        raise RuntimeError('--preview 仅支持隔离 SQLite 副本，禁止在生产库执行试写')
    day = validate_trade_date(target_date) if target_date else latest_stored_trade_date(engine)
    latest = latest_stored_trade_date(engine)
    if day < latest and not rebuild_through and not preview:
        raise RuntimeError('历史修正必须显式 --rebuild-through 覆盖后续日期；先使用 --preview')
    end = validate_trade_date(rebuild_through) if rebuild_through else day
    if end < day or (not preview and end < latest):
        raise RuntimeError('重算终点必须覆盖库内最新日，避免留下后续旧连板')
    from business_rules import open_days
    days = open_days(day, end)
    if not days or days[0] != day or days[-1] != end:
        raise RuntimeError('重算范围端点不是交易日')
    evidence = []
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            for date in days:
                updates, resumed = calculate_updates(conn, date)
                if updates:
                    conn.execute(text('UPDATE daily_price SET limit_times=:limit_times, is_limit=:is_limit '
                                      'WHERE ts_code=:ts_code AND trade_date=:trade_date'), updates)
                evidence.append({'date':date, 'updates':updates, 'resumed_streaks':resumed})
            if preview:
                tx.rollback()
            else:
                tx.commit()
        except Exception:
            tx.rollback()
            raise
    # Preview uses a transaction rollback; run against an isolated database for audit.
    print(json.dumps({'preview':preview, 'days':evidence}, ensure_ascii=False))
    return evidence


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('date', nargs='?')
    parser.add_argument('--rebuild-through')
    parser.add_argument('--preview', action='store_true')
    args = parser.parse_args()
    deep_fix_limit_streak(args.date, args.rebuild_through, args.preview)
