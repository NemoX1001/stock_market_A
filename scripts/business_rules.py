"""Shared daily business rules. Unknown data must not become a confirmed zero."""
from __future__ import annotations

from datetime import datetime, timedelta
from functools import lru_cache
import math
import pandas as pd
from sqlalchemy import text

PRICE_EPSILON = 0.000001


def positive_number(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) and result > 0 else None


def at_price_limit(price, limit, *, down=False):
    price, limit = positive_number(price), positive_number(limit)
    if price is None or limit is None:
        return False
    return price <= limit + PRICE_EPSILON if down else price >= limit - PRICE_EPSILON


def limit_sql(price='close', limit='up_limit', *, down=False):
    # Identifiers are supplied by source code, never user input.
    op, sign = ('<=', '+') if down else ('>=', '-')
    return f"({price} > 0 AND {limit} > 0 AND {price} {op} {limit} {sign} {PRICE_EPSILON})"


@lru_cache(maxsize=128)
def open_days(start, end):
    from runtime import get_tushare_pro
    frame = get_tushare_pro().trade_cal(exchange='SSE', start_date=start,
                                      end_date=end, is_open='1', fields='cal_date')
    if frame is None or 'cal_date' not in frame:
        raise RuntimeError('交易日历不可用，拒绝按库内日期或工作日猜测')
    return tuple(sorted({str(d) for d in frame.cal_date if start <= str(d) <= end}))


def adjacent_open_day(day, direction):
    origin = datetime.strptime(day, '%Y%m%d')
    start = (origin - timedelta(days=60)).strftime('%Y%m%d') if direction < 0 else day
    end = day if direction < 0 else (origin + timedelta(days=60)).strftime('%Y%m%d')
    days = open_days(start, end)
    if day not in days:
        raise RuntimeError(f'{day} 不是已确认交易日')
    candidates = [d for d in days if (d < day if direction < 0 else d > day)]
    if not candidates:
        raise RuntimeError(f'{day} 相邻交易日不可用')
    return candidates[-1] if direction < 0 else candidates[0]


def require_previous_partition(conn, day):
    previous = adjacent_open_day(day, -1)
    if not conn.execute(text('SELECT 1 FROM daily_price WHERE trade_date=:d LIMIT 1'),
                        {'d': previous}).scalar():
        raise RuntimeError(f'缺少上一交易日 {previous} 行情；先补齐，禁止跨日计算')
    return previous


def next_stored_open_day(conn, day):
    expected = adjacent_open_day(day, 1)
    stored = conn.execute(text('SELECT min(trade_date) FROM daily_price WHERE trade_date > :d'),
                          {'d': day}).scalar()
    if stored is not None and str(stored) != expected:
        raise RuntimeError(f'{day} 的下一交易日 {expected} 行情缺失；拒绝使用 {stored}')
    return str(stored) if stored is not None else None


@lru_cache(maxsize=128)
def full_day_suspensions(day):
    from runtime import get_tushare_pro
    frame = get_tushare_pro().suspend_d(trade_date=day, suspend_type='S')
    if frame is None:
        raise RuntimeError(f'{day} 停牌证据不可用')
    if frame.empty:
        return frozenset()
    required = {'ts_code', 'trade_date', 'suspend_type', 'suspend_timing'}
    if not required.issubset(frame.columns):
        raise RuntimeError(f'{day} 停牌字段不完整')
    mask = ((frame.trade_date.astype(str) == day) & (frame.suspend_type == 'S') &
            frame.suspend_timing.fillna('').eq(''))
    return frozenset(frame.loc[mask, 'ts_code'].astype(str))


def effective_previous_streak(conn, code, day, previous_rows, previous_day):
    if code in previous_rows:
        return int(previous_rows[code]), False
    row = conn.execute(text('SELECT trade_date, limit_times FROM daily_price '
                            'WHERE ts_code=:code AND trade_date<:d '
                            'ORDER BY trade_date DESC LIMIT 1'), {'code': code, 'd': day}).fetchone()
    if row is None:
        listing = conn.execute(text('SELECT list_date FROM stock_basic WHERE ts_code=:code'),
                               {'code': code}).scalar()
        if listing is not None and str(listing) == day:
            return 0, False
        raise RuntimeError(f'{code} 在 {day} 缺少历史行情或上市证据')
    last, streak = str(row[0]), int(row[1] or 0)
    days = open_days(last, day)
    for missing in (d for d in days if last < d < day):
        if code not in full_day_suspensions(missing):
            raise RuntimeError(f'{code} 缺少 {missing} 行情且无全天停牌证据')
    return streak, last != previous_day
