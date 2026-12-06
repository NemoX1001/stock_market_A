"""Pure research simulator; no database access or production-ledger writes.

Orders must be ranked using signal-time information BEFORE calling this module.
Bars require explicit suspension status and raw prices/limits/adjustment factor.
Unchanged factors are supported; corporate actions fail closed pending a cash/
share entitlement model. Daily bars cannot prove actual auction fills/liquidity.
"""
from __future__ import annotations

from datetime import datetime
from math import floor, isfinite


def compare_three_lines(calendar, strategy_orders, bars, **settings):
    """Apply identical rules to three independent portfolios, NOT pooled capital.

    This accepts already frozen/ranked orders, not the legacy trades CSVs. The
    historical signal adapters and source-completeness audit remain separate.
    """
    if set(strategy_orders) != {'M6', 'A1', 'BC1'}:
        raise ValueError('explicit M6, A1 and BC1 order lists are required')
    days = list(calendar)
    return {name: simulate(days, strategy_orders[name], bars, **settings)
            for name in ('M6', 'A1', 'BC1')}


def simulate(calendar, orders, bars, *, initial_cash=100000.0, slots=2,
             top_n=1, lot_size=100, buy_bps=10.0, sell_bps=10.0):
    """Enter D+1 open; attempt D+2 close, then each subsequent close.

    Fixed capital slots never borrow from another holding. Entries precede exits
    so today's closing proceeds cannot finance today's opening purchases.
    Missing data invalidates the run, not just the losing/unknown observation.
    Bar keys: (date, symbol); order keys: signal_date, symbol, rank.
    """
    days = list(calendar)
    if not days or days != sorted(set(days)):
        raise ValueError('calendar must be nonempty, unique and sorted')
    for day in days:
        datetime.strptime(day, '%Y%m%d')
    if any(type(x) is not int or x < 1 for x in (slots, top_n, lot_size)):
        raise ValueError('slots, top_n and lot_size must be positive integers')
    if slots < 2 or not isfinite(initial_cash) or initial_cash <= 0:
        raise ValueError('positive cash and at least two slots required')
    if any(not isfinite(x) or x < 0 or x >= 10000 for x in (buy_bps, sell_bps)):
        raise ValueError('costs must be finite and in [0, 10000)')
    lookup = {d: i for i, d in enumerate(days)}
    scheduled, unique = {}, set()
    for order in orders:
        day, symbol, rank = order['signal_date'], order['symbol'], order['rank']
        if day not in lookup or not symbol or type(rank) is not int or rank < 1:
            raise ValueError('invalid signal date, symbol or rank')
        if (day, symbol) in unique or (day, rank) in unique:
            raise ValueError('duplicate signal or rank')
        unique.update(((day, symbol), (day, rank)))
        if rank > top_n:
            continue
        i = lookup[day]
        if i + 2 >= len(days):
            raise ValueError('calendar must include entry and earliest exit')
        scheduled.setdefault(days[i + 1], []).append((symbol, i + 2, rank))
    accounts = [{'cash': initial_cash / slots, 'position': None} for _ in range(slots)]
    events, equity = [], [{'date': None, 'equity': initial_cash}]
    peak, drawdown = initial_cash, 0.0

    def positive(bar, field):
        value = bar.get(field)
        try:
            valid = value is not None and not isinstance(value, bool) and isfinite(value) and value > 0
        except (TypeError, ValueError):
            valid = False
        if not valid:
            raise ValueError('missing/invalid ' + field)
        return value

    def session_available(bar, phase):
        field = phase + '_tradable'
        if field not in bar:
            return not bar['suspended']  # Legacy explicitly supplied state.
        if type(bar[field]) is not bool:
            raise ValueError('unknown ' + phase + ' session availability')
        return bar[field]

    try:
        for i, day in enumerate(days):
            free = [a for a in accounts if a['position'] is None]
            for symbol, due, rank in sorted(scheduled.get(day, []), key=lambda x: x[2]):
                if not free:
                    events.append({'date': day, 'symbol': symbol, 'status': 'no_cash_slot'})
                    continue
                account = free.pop(0)  # A rejected order does not promote another slot.
                bar = bars.get((day, symbol))
                if bar is None or type(bar.get('suspended')) is not bool:
                    raise ValueError('missing entry bar/suspension state: ' + symbol)
                if bar['suspended']:
                    events.append({'date': day, 'symbol': symbol, 'status': 'entry_suspended'})
                    continue
                if not session_available(bar, 'open'):
                    events.append({'date': day, 'symbol': symbol, 'status': 'entry_open_unavailable'})
                    continue
                price = positive(bar, 'open')
                if price >= positive(bar, 'up_limit') - .01:
                    events.append({'date': day, 'symbol': symbol, 'status': 'entry_limit_up'})
                    continue
                factor = positive(bar, 'adj_factor')
                quantity = floor(account['cash'] / (price * (1 + buy_bps / 10000)) / lot_size) * lot_size
                if not quantity:
                    events.append({'date': day, 'symbol': symbol, 'status': 'below_lot'})
                    continue
                account['cash'] -= quantity * price * (1 + buy_bps / 10000)
                account['position'] = dict(symbol=symbol, quantity=quantity, due=due,
                                           factor=factor, mark=price, mark_date=day)
                events.append({'date': day, 'symbol': symbol, 'status': 'bought', 'quantity': quantity})
            total, carried_marks = 0.0, []
            for account in accounts:
                position = account['position']
                if position is not None:
                    symbol = position['symbol']
                    bar = bars.get((day, symbol))
                    if bar is None or type(bar.get('suspended')) is not bool:
                        raise ValueError('missing holding bar/suspension state: ' + symbol)
                    if positive(bar, 'adj_factor') != position['factor']:
                        raise ValueError('corporate action requires entitlement model: ' + symbol)
                    if not bar['suspended']:
                        position['mark'] = positive(bar, 'close')
                        position['mark_date'] = day
                    else:
                        carried_marks.append(dict(symbol=symbol,price=position['mark'],
                                                  as_of=position['mark_date']))
                    if i >= position['due']:
                        blocked = (bar['suspended'] or not session_available(bar, 'close')
                                   or position['mark'] <= positive(bar, 'down_limit') + .01)
                        if blocked:
                            events.append({'date': day, 'symbol': symbol, 'status': 'exit_deferred'})
                        else:
                            account['cash'] += position['quantity'] * position['mark'] * (1 - sell_bps / 10000)
                            account['position'] = None
                            events.append({'date': day, 'symbol': symbol, 'status': 'sold'})
                    if account['position'] is not None:
                        total += position['quantity'] * position['mark']
                total += account['cash']
            equity.append({'date': day, 'equity': total, 'carried_marks': carried_marks})
            peak = max(peak, total)
            drawdown = min(drawdown, total / peak - 1)
    except ValueError as exc:
        return dict(status='incomplete', reason=str(exc), total_return=None,
                    max_drawdown=None, equity=equity, events=events, accounts=accounts)
    open_count = sum(a['position'] is not None for a in accounts)
    return dict(status='research_open_positions' if open_count else 'research_complete',
                total_return=equity[-1]['equity'] / initial_cash - 1,
                max_drawdown=drawdown, equity=equity, events=events, accounts=accounts,
                open_positions=open_count)
