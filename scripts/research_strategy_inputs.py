"""Read-only frozen SQL stand-in for native strategy input loaders.

This is deliberately not a SQL engine. Only the exact SELECT statements used
by the three frozen native loaders are accepted. Current-scenario position
queries see the complete current-provider dependency panel, never old factors.
"""
from collections import defaultdict, namedtuple
from copy import deepcopy
from pathlib import Path
import random
import re

import pandas as pd

from capture_factor_snapshot import read, verify, sha


POSITION_SQL = ('SELECT ts_code, trade_date, close, adj_factor FROM daily_price '
    'WHERE ts_code = ANY(:codes) AND trade_date <= :date ORDER BY ts_code, trade_date')
PRICES_SQL = ('SELECT trade_date, ts_code, open, high, low, close, pre_close, '
    'pct_chg, vol, amount, limit_times, up_limit FROM daily_price WHERE trade_date = :date')
BASIC_SQL = 'SELECT ts_code, name, market, list_date FROM stock_basic'
INDEX_SQL = ("SELECT trade_date, pct_chg FROM index_daily WHERE ts_code = '000001.SH' "
    'AND trade_date = ANY(:days)')
MONEYFLOW_SQL = ('SELECT ts_code, buy_lg_amount, sell_lg_amount FROM stock_moneyflow '
    'WHERE trade_date = :date AND ts_code = ANY(:codes)')
RECENT_SQL = ('SELECT DISTINCT trade_date FROM daily_price WHERE trade_date <= :date '
    'ORDER BY trade_date DESC LIMIT :limit')
LATEST_SQL = 'SELECT max(trade_date) FROM daily_price'
READONLY_SQL = 'SHOW transaction_read_only'
PRICE_COLUMNS = ['trade_date','ts_code','open','high','low','close','pre_close',
                 'pct_chg','vol','amount','limit_times','up_limit']
BASIC_COLUMNS = ['ts_code','name','market','list_date']
MoneyRow = namedtuple('MoneyRow', ['ts_code','buy_lg_amount','sell_lg_amount'])


class InputClosureError(ValueError):
    pass


def _sql(statement):
    return ' '.join(str(statement).split())


def _keys(rows):
    return {(str(r['ts_code']),str(r['trade_date'])) for r in rows}


def _index(rows, fields, label):
    result = {}
    for row in rows:
        key=tuple(str(row[f]) for f in fields)
        if key in result:
            raise InputClosureError('duplicate '+label+' key')
        result[key]=row
    return result


def _number(value):
    if value is None:
        return None
    if isinstance(value,bool):
        raise InputClosureError('boolean is not a SQL numeric value')
    value=float(value)
    if not pd.notna(value) or value in (float('inf'),float('-inf')):
        raise InputClosureError('nonfinite SQL numeric value')
    return value


class MemoryResult:
    def __init__(self, rows=(), scalar=None):
        self.rows=list(rows); self.value=scalar

    def fetchall(self):
        return list(self.rows)

    def scalars(self):
        return MemoryResult([r[0] if isinstance(r,tuple) else r for r in self.rows])

    def all(self):
        return list(self.rows)

    def scalar(self):
        return self.value if self.value is not None else self.rows[0][0] if self.rows else None

    def scalar_one(self):
        value=self.scalar()
        if value is None:
            raise InputClosureError('required scalar absent')
        return value


class FrozenStrategyInputs:
    def __init__(self, parent, version_root, scenario='legacy', order_variant='original'):
        parent,version_root=Path(parent),Path(version_root)
        parent_manifest=verify(parent); verify(version_root)
        version_plan=read(version_root/'frozen/plan.json')
        if sha(parent/'checksums.json')!=version_plan['parent_manifest_sha256']:
            raise InputClosureError('factor parent manifest differs from version experiment')
        plan=read(parent/'frozen/plan.json')
        prices={day:read(parent/'capture/prices'/f'{day}.jsonl.gz') for day in plan['dependency_dates']}
        rows=dict(prices=prices,basic=read(parent/'capture/stock_basic.jsonl.gz'),
            index=read(parent/'capture/index.jsonl.gz'),market_days=read(parent/'capture/stored_market_days.jsonl.gz'),
            moneyflow=read(parent/'capture/moneyflow.jsonl.gz'),
            raw_history=read(parent/'capture/position_history_before.jsonl.gz')+read(parent/'capture/position_history_window.jsonl.gz'),
            version_rows=read(version_root/'replay/version_panel.jsonl.gz'))
        self._initialize(scenario,order_variant,**rows)
        self.source_info=dict(parent=str(parent),parent_manifest_sha256=sha(parent/'checksums.json'),
            version_root=str(version_root),version_manifest_sha256=sha(version_root/'checksums.json'),
            prices_source='fixed stock_db capture/prices; no supplemental-source fallback',
            inherited_signal_days=plan['signal_days'])

    @classmethod
    def from_rows(cls, *, prices, basic, index, market_days, moneyflow, raw_history,
                  version_rows, scenario='legacy', order_variant='original'):
        result=cls.__new__(cls)
        result._initialize(scenario,order_variant,prices=prices,basic=basic,index=index,
            market_days=market_days,moneyflow=moneyflow,raw_history=raw_history,version_rows=version_rows)
        result.source_info=dict(source='explicit in-memory fixture')
        return result

    def _initialize(self, scenario, order_variant, **rows):
        if scenario not in ('legacy','current_version'):
            raise ValueError('unknown factor scenario')
        self.scenario=scenario; self.order_variant=order_variant; self.audit=[]; self.conn=self
        def ordered(values):
            values=deepcopy(list(values))
            if order_variant=='reverse':
                values.reverse()
            elif order_variant!='original':
                if not re.fullmatch(r'shuffle_\d+',order_variant):
                    raise ValueError('unknown row-order variant')
                random.Random(int(order_variant.split('_')[1])).shuffle(values)
            return values
        self.prices={str(day):ordered(values) for day,values in rows['prices'].items()}
        for day,values in self.prices.items():
            _index(values,('ts_code',),'day-price')
            if any(str(r['trade_date'])!=day for r in values):
                raise InputClosureError('price partition contains wrong date')
        self.basic=ordered(rows['basic']); _index(self.basic,('ts_code',),'stock-basic')
        self.index=ordered(rows['index']); _index(self.index,('ts_code','trade_date'),'index')
        self.moneyflow=ordered(rows['moneyflow']); self.money_index=_index(self.moneyflow,('ts_code','trade_date'),'moneyflow')
        days=[str(r['trade_date']) if isinstance(r,dict) else str(r) for r in rows['market_days']]
        if len(set(days))!=len(days):
            raise InputClosureError('duplicate calendar day')
        self.market_days=sorted(days)
        self.raw_history=ordered(rows['raw_history']); self.version_rows=ordered(rows['version_rows'])
        raw=_index(self.raw_history,('ts_code','trade_date'),'raw-history')
        current=_index(self.version_rows,('ts_code','trade_date'),'version-history')
        self.version_keys=set(current)
        for key,row in current.items():
            if key not in raw or row['adj_factor'] is None:
                raise InputClosureError('new panel is not a complete-factor raw subset')
            if {k:v for k,v in row.items() if k!='adj_factor'}!={k:v for k,v in raw[key].items() if k!='adj_factor'}:
                raise InputClosureError('new panel changed a nonfactor field')
            if _number(row['adj_factor'])<=0:
                raise InputClosureError('new factor must be positive')
        self.raw_by_code=defaultdict(list); self.position_by_code=defaultdict(list)
        for row in self.raw_history:
            self.raw_by_code[str(row['ts_code'])].append(row)
        for row in self.raw_history if scenario=='legacy' else self.version_rows:
            self.position_by_code[str(row['ts_code'])].append(row)
        for mapping in (self.raw_by_code,self.position_by_code):
            for values in mapping.values():
                values.sort(key=lambda r:str(r['trade_date']))

    def _record(self, kind, params, count, **more):
        canonical=deepcopy(params)
        # SQL ANY filters are sets; preserve native output semantics while
        # avoiding process-random set iteration order in receipt fingerprints.
        for name in ('codes','days'):
            if name in canonical:
                canonical[name]=sorted(set(map(str,canonical[name])))
        self.audit.append(dict(kind=kind,params=canonical,rows=count,**more))

    def read_sql_query(self, statement, conn, params=None, **kwargs):
        if conn is not self or kwargs:
            raise InputClosureError('unrecognized read_sql connection/options')
        statement=_sql(statement); params=params or {}
        if statement==PRICES_SQL and set(params)=={'date'}:
            day=str(params['date'])
            if day not in self.prices:
                raise InputClosureError('price partition was not captured')
            result=pd.DataFrame(self.prices[day],columns=PRICE_COLUMNS)
            for column in PRICE_COLUMNS[2:]:
                result[column]=result[column].map(_number)
            self._record('prices',params,len(result),source='stock_db/capture/prices')
            return result
        if statement==BASIC_SQL and not params:
            result=pd.DataFrame(self.basic,columns=BASIC_COLUMNS)
            self._record('stock_basic',params,len(result)); return result
        if statement==INDEX_SQL and set(params)=={'days'}:
            days=set(map(str,params['days']))
            result=pd.DataFrame([dict(trade_date=str(r['trade_date']),pct_chg=_number(r['pct_chg']))
                for r in self.index if str(r['ts_code'])=='000001.SH' and str(r['trade_date']) in days],
                columns=['trade_date','pct_chg'])
            self._record('index',params,len(result)); return result
        raise InputClosureError('SQL not in frozen native loader allowlist')

    def execute(self, statement, params=None):
        statement=_sql(statement); params=params or {}
        if statement==POSITION_SQL and set(params)=={'codes','date'}:
            day=str(params['date']); codes=sorted(set(map(str,params['codes']))); result=[]; used=set()
            for code in codes:
                raw=[r for r in self.raw_by_code[code] if str(r['trade_date'])<=day]
                if not raw or str(raw[-1]['trade_date'])!=day:
                    raise InputClosureError('position T row absent from raw capture')
                required=_keys(raw[-61:]); used.update(required)
                if self.scenario=='current_version' and not required<=self.version_keys:
                    raise InputClosureError('current position dependency absent from new panel')
                selected=[r for r in self.position_by_code[code] if str(r['trade_date'])<=day]
                if self.scenario=='current_version' and _keys(selected[-61:])!=required:
                    raise InputClosureError('current panel changed native last61 dependencies')
                result.extend((code,str(r['trade_date']),_number(r['close']),_number(r['adj_factor'])) for r in selected)
            self._record('position',params,len(result),scenario=self.scenario,final_dependency_keys=len(used),
                final_dependencies_all_current=self.scenario=='current_version',future_rows=0)
            return MemoryResult(result)
        if statement==MONEYFLOW_SQL and set(params)=={'date','codes'}:
            codes=set(map(str,params['codes'])); day=str(params['date'])
            result=[MoneyRow(str(r['ts_code']),_number(r['buy_lg_amount']),_number(r['sell_lg_amount']))
                for r in self.moneyflow if str(r['trade_date'])==day and str(r['ts_code']) in codes]
            self._record('moneyflow',params,len(result)); return MemoryResult(result)
        if statement==RECENT_SQL and set(params)=={'date','limit'}:
            if type(params['limit']) is not int or params['limit']<1:
                raise InputClosureError('invalid calendar limit')
            result=[(d,) for d in reversed(self.market_days) if d<=str(params['date'])][:params['limit']]
            self._record('recent_days',params,len(result)); return MemoryResult(result)
        if statement==LATEST_SQL and not params:
            self._record('latest_day',params,1)
            return MemoryResult(scalar=self.market_days[-1] if self.market_days else None)
        if statement==READONLY_SQL and not params:
            self._record('read_only_marker',params,1,meaning='in-memory stand-in; no real DB transaction')
            return MemoryResult(scalar='on')
        raise InputClosureError('SQL not in frozen native loader allowlist')

    def promotion_inputs(self, day, prev_events):
        events=prev_events.to_dict('records') if isinstance(prev_events,pd.DataFrame) else list(prev_events)
        # Normalized events retain unavailable numeric fields as empty strings;
        # use the native pd.to_numeric(errors='coerce') predicate, never fill 0.
        levels=pd.to_numeric(pd.Series([r['ll_limit_times'] for r in events],dtype=object),errors='coerce')
        previous={str(r['ts_code']) for r,level in zip(events,levels)
                  if r['event_type']=='U' and pd.notna(level) and level==1}
        if str(day) not in self.prices:
            raise InputClosureError('promotion price partition was not captured')
        prices={str(r['ts_code']):r for r in self.prices[str(day)]}
        missing=sorted(previous-prices.keys())
        nulls=sorted(code for code in previous&prices.keys() if prices[code]['limit_times'] is None)
        promoted=sum(_number(prices[code]['limit_times'])>=2 for code in previous&prices.keys() if prices[code]['limit_times'] is not None)
        return dict(prev_first_board_codes=sorted(previous), observed_promotion_count=promoted,
            previous_first_board_count=len(previous), missing_price_codes=missing,
            null_limit_times_codes=nulls,promotion_input_complete=not missing and not nulls,
            missing_price_rows_not_synthesized=True,
            native_promotion_rate_incomplete_lower_bound=bool(missing or nulls))

    def closure_audit(self, day, codes, prev_first_codes=()):
        day=str(day); codes=set(map(str,codes)); prices={str(r['ts_code']):r for r in self.prices.get(day,[])}
        basic={str(r['ts_code']):r for r in self.basic}
        days=[d for d in self.market_days if d<=day][-21:]
        index={str(r['trade_date']):r for r in self.index if str(r['ts_code'])=='000001.SH'}
        money={code:self.money_index.get((code,day)) for code in codes}
        return dict(trade_date=day,missing_candidate_prices=sorted(codes-prices.keys()),
            missing_basic=sorted(codes-basic.keys()),index_days=days,
            calendar_21_closed=len(days)==21 and days[-1]==day,
            missing_index_days=[d for d in days if d not in index or index[d]['pct_chg'] is None],
            missing_moneyflow_codes=sorted(code for code,r in money.items() if r is None),
            one_sided_missing_moneyflow_codes=sorted(code for code,r in money.items() if r is not None and
                (r['buy_lg_amount'] is None)!=(r['sell_lg_amount'] is None)),
            both_sided_missing_moneyflow_codes=sorted(code for code,r in money.items() if r is not None and
                r['buy_lg_amount'] is None and r['sell_lg_amount'] is None),
            true_zero_moneyflow_denominator_codes=sorted(code for code,r in money.items() if r is not None and
                r['buy_lg_amount'] is not None and r['sell_lg_amount'] is not None and
                _number(r['buy_lg_amount'])+_number(r['sell_lg_amount'])==0),
            missing_promotion_prices=sorted(set(map(str,prev_first_codes))-prices.keys()),
            database_connections=0,api_requests=0,production_writes=0)
