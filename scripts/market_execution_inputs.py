"""Pure daily suspension adapter for research execution, with explicit unknowns.

Contract: https://tushare.pro/document/2?doc_id=214 . Null S timing is
non-intraday suspension. A daily R record does not prove opening-auction access.
"""
import re
from datetime import datetime
from math import isfinite


def positive(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value) and value > 0


def date_value(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{8}', value):
        raise ValueError('invalid date')
    datetime.strptime(value, '%Y%m%d')
    return value


def intervals(value):
    result = []
    for part in re.split(r'[,;]', value):
        match = re.fullmatch(r'\s*(\d{2}):(\d{2})-(\d{2}):(\d{2})\s*', part)
        if not match:
            raise ValueError('unsupported suspension timing')
        h1,m1,h2,m2 = map(int,match.groups())
        if max(h1,h2)>23 or max(m1,m2)>59:
            raise ValueError('invalid suspension timing')
        start,end = h1*60+m1,h2*60+m2
        if not 9*60 <= start < end <= 15*60:
            raise ValueError('unsupported suspension interval')
        result.append((start,end))
    return result


def session_state(events, *, response_complete, observed_price):
    unknown = dict(suspended=None,open_tradable=None,close_tradable=None)
    if not response_complete:
        return dict(unknown,reason='suspension_response_unverified')
    if any(r.get('suspend_type') not in ('S','R') for r in events):
        return dict(unknown,reason='unknown_suspension_type')
    if not events:
        if not observed_price:
            return dict(unknown,reason='no_price_without_suspension_evidence')
        return dict(suspended=False,open_tradable=True,close_tradable=True,reason='daily_bar_no_suspension_event')
    types = {r['suspend_type'] for r in events}
    if types == {'S'} and all(r.get('suspend_timing') in (None,'') for r in events):
        if observed_price:
            return dict(unknown,reason='full_suspension_conflicts_with_price')
        return dict(suspended=True,open_tradable=False,close_tradable=False,reason='full_day_suspension')
    if types == {'R'} and all(r.get('suspend_timing') in (None,'') for r in events) and observed_price:
        return dict(suspended=False,open_tradable=None,close_tradable=True,reason='resumed_daily_close_observed_open_unverified')
    if types == {'S'} and all(isinstance(r.get('suspend_timing'),str) and r['suspend_timing'] for r in events) and observed_price:
        try:
            ranges = [span for r in events for span in intervals(r['suspend_timing'])]
        except ValueError:
            return dict(unknown,reason='unsupported_intraday_timing')
        # Open is a point in [start,end); at 15:00 even an endpoint is
        # conservatively unavailable for a closing fill.
        return dict(suspended=False,
                    open_tradable=not any(a<=570<b for a,b in ranges),
                    close_tradable=not any(a<=900<=b for a,b in ranges),
                    reason='intraday_suspension_intervals')
    return dict(unknown,reason='mixed_or_unresolved_suspension_events')


def build_market_inputs(calendar, symbols, prices, suspension, *, factors=(), references=(), auctions=()):
    days = list(calendar)
    codes = list(symbols)
    if not days or days!=sorted(set(days)) or len(codes)!=len(set(codes)):
        raise ValueError('unique sorted calendar and unique symbols required')
    for day in days:
        date_value(day)
    if any(not re.fullmatch(r'\d{6}\.(SH|SZ|BJ)',code) for code in codes):
        raise ValueError('invalid symbol')
    index, factor_index, auction_index, prior = {}, {}, {}, {}
    for source, target in [(prices,index),(factors,factor_index),(auctions,auction_index)]:
        for row in source:
            key = row['date'],row['symbol']
            if key in target or key[0] not in days or key[1] not in codes:
                raise ValueError('duplicate or out-of-universe input')
            target[key] = row
    for row in references:
        code = row['symbol']
        date_value(row['date'])
        if code not in codes or code in prior or row['date']>=days[0]:
            raise ValueError('invalid initial valuation reference')
        if not positive(row.get('close')) or not positive(row.get('adj_factor')):
            raise ValueError('invalid reference close/factor')
        prior[code] = dict(row)
    bars,issues = [],[]
    for day in days:
        response = suspension.get('responses',{}).get(day,{})
        rows = response.get('rows',[])
        required = {'ts_code','trade_date','suspend_type','suspend_timing'}
        complete = (day not in suspension.get('failures',{}) and
                    required.issubset(response.get('columns',[])) and
                    isinstance(rows,list) and len(rows)<5000)
        if complete:
            complete = all(required.issubset(row) and str(row['trade_date'])==day and
                           isinstance(row['ts_code'],str) and
                           re.fullmatch(r'\d{6}\.(SH|SZ|BJ)',row['ts_code']) for row in rows)
        for code in sorted(codes):
            key = day,code
            price = index.get(key,{})
            observed = positive(price.get('open')) and positive(price.get('close'))
            events = [r for r in rows if isinstance(r,dict) and r.get('ts_code')==code] if isinstance(rows,list) else []
            state = session_state(events,response_complete=bool(complete),observed_price=observed)
            auction = auction_index.get(key)
            if state['reason']=='resumed_daily_close_observed_open_unverified' and auction is not None:
                valid_auction = (auction.get('source_endpoint')=='stk_auction' and
                    auction.get('row_hash_verified') is True and
                    isinstance(auction.get('source_row_hash'),str) and
                    re.fullmatch(r'[0-9a-f]{64}',auction['source_row_hash']) and
                    all(positive(auction.get(k)) for k in ('price','vol','amount')) and
                    abs(auction['price']-price['open'])<=.005 and
                    abs(auction['amount']-auction['price']*auction['vol'])<=max(.01,auction['amount']*.001))
                if valid_auction:
                    state.update(open_tradable=True,reason='resumption_open_auction_observed')
                else:
                    state['reason']='resumption_auction_evidence_conflict'
            bar = dict(date=day,symbol=code,**{k:price.get(k) for k in ('open','close','up_limit','down_limit','adj_factor')},**state)
            if state['reason']=='resumption_open_auction_observed':
                bar['opening_auction_evidence']=dict(auction)
            factor = factor_index.get(key,{}).get('adj_factor')
            if factor is not None:
                if positive(price.get('adj_factor')) and factor!=price['adj_factor']:
                    bar['adj_factor'] = None
                    issues.append(dict(date=day,symbol=code,reason='adjustment_source_disagreement'))
                elif not positive(price.get('adj_factor')):
                    bar['adj_factor'] = factor
            if state['suspended'] is True:
                bar['valuation_reference'] = prior.get(code)
                bar['valuation_mode'] = 'carry_previous_observed_close_if_factor_unchanged'
                if not prior.get(code):
                    issues.append(dict(date=day,symbol=code,reason='no_previous_observed_valuation'))
                elif positive(bar['adj_factor']) and prior[code]['adj_factor']!=bar['adj_factor']:
                    issues.append(dict(date=day,symbol=code,reason='corporate_action_requires_entitlement_model'))
            if state['suspended'] is None or state['open_tradable'] is None or state['close_tradable'] is None:
                issues.append(dict(date=day,symbol=code,reason=state['reason']))
            if not positive(bar.get('adj_factor')):
                issues.append(dict(date=day,symbol=code,reason='no_observed_current_adjustment_factor'))
            if state['open_tradable'] is True and not positive(bar.get('up_limit')):
                issues.append(dict(date=day,symbol=code,reason='missing_open_limit_price'))
            if state['close_tradable'] is True and not positive(bar.get('down_limit')):
                issues.append(dict(date=day,symbol=code,reason='missing_close_limit_price'))
            if state['suspended'] is False and observed and positive(bar.get('adj_factor')):
                prior[code] = dict(date=day,symbol=code,close=price['close'],adj_factor=bar['adj_factor'])
            bars.append(bar)
    return dict(calendar=days,bars=bars,issues=issues,status='incomplete' if issues else 'research_inputs_ready',
                policy='daily close valuation; no inferred opening access on resumption; no fabricated suspension prices')
