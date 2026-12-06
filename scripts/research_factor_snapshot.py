"""Pure closure audit of frozen raw factor observations; no strategy or returns."""
from collections import Counter
from decimal import Decimal,InvalidOperation
import re


def number(value):
    if value is None: return None
    if isinstance(value,bool): raise ValueError('boolean numeric observation')
    try: result=Decimal(str(value))
    except InvalidOperation as exc: raise ValueError('invalid numeric observation') from exc
    if not result.is_finite(): raise ValueError('nonfinite numeric observation')
    return result


def index_rows(rows,keys,day=None):
    """Never let a duplicate key silently choose its last row."""
    result={}; duplicates=[]
    for row in rows:
        if any(k not in row or row[k] in (None,'') for k in keys): raise ValueError('missing business key')
        if day and row.get('trade_date')!=day: raise ValueError('wrong partition day')
        key=tuple(row[k] for k in keys)
        if key in result:
            result[key]=None; duplicates.append(list(key))
        else: result[key]=row
    return result,duplicates


def money_state(row):
    if row is None: return 'row_missing_or_ambiguous'
    for field in ('buy_lg_amount','sell_lg_amount'):
        if field not in row: raise ValueError('moneyflow field absent')
    try: buy,sell=number(row['buy_lg_amount']),number(row['sell_lg_amount'])
    except ValueError: return 'invalid_numeric'
    if buy is None and sell is None: return 'both_sides_null'
    if buy is None or sell is None: return 'one_side_null_legacy_fills_zero'
    if buy<0 or sell<0: return 'negative_amount'
    if buy+sell==0: return 'zero_denominator'
    return 'both_sides_observed'


def position_state(history,day):
    """Explicit T cutoff; future observations cannot rescue insufficient history."""
    rows=sorted((r for r in history if r['trade_date']<=day),key=lambda r:r['trade_date'])
    if not rows or rows[-1]['trade_date']!=day: return 'T_row_missing'
    _,duplicates=index_rows(rows,['trade_date'])
    if duplicates: return 'duplicate_history'
    if len(rows)<61: return 'fewer_than_61_observed_bars'
    preceding=rows[-61:-1]
    try:
        closes=[number(r['close']) for r in preceding]
        factors=[number(r['adj_factor']) for r in preceding]
    except ValueError: return 'invalid_numeric'
    if any(v is None or v<=0 for v in closes): return 'missing_or_nonpositive_close'
    if any(v is None for v in factors): return 'adj_factor_null_legacy_fills_one'
    if any(v<=0 for v in factors): return 'nonpositive_adj_factor'
    return 'raw_60_bar_inputs_observed'


def opens_from_calendar(rows):
    result={}
    for row in rows:
        day=row.get('cal_date')
        if not isinstance(day,str) or not re.fullmatch(r'\d{8}',day) or day in result:
            raise ValueError('invalid or duplicate independent calendar day')
        if row.get('exchange')!='SSE' or type(row.get('is_open')) is not int or row['is_open'] not in (0,1):
            raise ValueError('invalid calendar exchange/open flag')
        result[day]=row['is_open']
    return sorted(d for d,opened in result.items() if opened)


def index_closure(day,open_days,index_records,stored_price_days):
    wanted=[d for d in open_days if d<=day][-21:]
    stored=[d for d in sorted(set(stored_price_days)) if d<=day][-21:]
    indexed,duplicates=index_rows([r for r in index_records if r['trade_date'] in wanted],['trade_date'])
    missing=[]; invalid=[]
    for d in wanted:
        row=indexed.get((d,))
        if row is None: missing.append(d); continue
        try: value=number(row['pct_chg'])
        except ValueError: value=None
        if value is None: invalid.append(d)
    return dict(expected_dates=wanted,expected_21=len(wanted)==21,missing=missing,
        invalid_pct=invalid,duplicate_keys=duplicates,stored_calendar_equal=stored==wanted,
        complete=len(wanted)==21 and not missing and not invalid and not duplicates and stored==wanted)


PRICE_FIELDS=('open','high','low','close','pre_close','pct_chg','vol','amount','limit_times','up_limit','adj_factor')


def audit_day(day,prices,moneyflow,events,history,open_days,index_records,stored_days):
    price_map,price_duplicates=index_rows(prices,['trade_date','ts_code'],day)
    money_map,money_duplicates=index_rows(moneyflow,['trade_date','ts_code'],day)
    u_codes=sorted({r['ts_code'] for r in events if r['trade_date']==day and r['event_type']=='U'})
    nulls=Counter(); invalid=Counter()
    for row in prices:
        for field in PRICE_FIELDS:
            if field not in row: raise ValueError('price field absent: '+field)
            try: v=number(row[field])
            except ValueError: invalid[field]+=1; continue
            if v is None: nulls[field]+=1
            if field=='limit_times' and v is not None and (type(row[field]) is not int or v<0): invalid[field]+=1
    position=Counter(position_state(history.get(code,[]),day) for code in u_codes)
    money=Counter(money_state(money_map.get((day,code))) for code in u_codes)
    return dict(day=day,market_price_rows=len(prices),price_duplicate_keys=price_duplicates,
        moneyflow_rows=len(moneyflow),money_duplicate_keys=money_duplicates,
        price_null_counts=dict(sorted(nulls.items())),price_invalid_counts=dict(sorted(invalid.items())),
        U_event_dependency_upper_bound=len(u_codes),
        U_price_missing_or_ambiguous=[code for code in u_codes if price_map.get((day,code)) is None],
        U_position_states=dict(sorted(position.items())),U_moneyflow_states=dict(sorted(money.items())),
        index=index_closure(day,open_days,index_records,stored_days))
