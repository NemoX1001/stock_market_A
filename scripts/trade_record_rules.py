"""Provenance-aware trade merges; frozen research and actual execution stay separate."""
from __future__ import annotations
import pandas as pd
from business_rules import positive_number

EXTRA_TRADE_COLUMNS = ['auto_filled', 'filled_source', 'auto_fill_reason', 'auto_notes', 'actual_entry_price',
                       'actual_exit_price', 'actual_fees', 'actual_gross_return',
                       'actual_net_return']
ACTUAL_INPUT_COLUMNS = ['actual_entry_price', 'actual_exit_price', 'actual_fees']
COUNTERS = ('fillable', 'filled', 'exited')


def non_preview_signal_mask(frame: pd.DataFrame) -> pd.Series:
    """Return True only for signals that may enter formal trade records.

    Older signal assets predate the ``preview`` column and are formal by
    definition. Current M6 assets serialize booleans as True/False, while the
    S2 lines use 1/0, so normalize both representations here.
    """
    if 'preview' not in frame.columns:
        return pd.Series(True, index=frame.index, dtype=bool)
    preview = frame['preview'].astype(str).str.strip().str.lower()
    return ~preview.isin({'1', 'true', 'yes'})


def recompute_returns(row, cost=0.002):
    row['gross_return'] = row['net_return'] = ''
    buy, sell = positive_number(row.get('up_limit')), positive_number(row.get('open_price'))
    if row.get('filled') == '1' and buy and sell:
        gross = round(sell / buy - 1, 6)
        row['gross_return'], row['net_return'] = f'{gross:.6f}', f'{gross-cost:.6f}'
    row['actual_gross_return'] = row['actual_net_return'] = ''
    actual_buy = positive_number(row.get('actual_entry_price'))
    actual_sell = positive_number(row.get('actual_exit_price'))
    if row.get('filled_source') == 'manual' and row.get('filled') == '1' and actual_buy and actual_sell:
        gross = actual_sell / actual_buy - 1
        row['actual_gross_return'] = f'{gross:.6f}'
        # actual_fees is the actual total cost as a fraction of entry notional.
        try:
            fees = float(row.get('actual_fees', ''))
        except (ValueError, TypeError):
            fees = None
        if fees is not None and 0 <= fees < 1:
            row['actual_net_return'] = f'{gross-fees:.6f}'
    # Conditional-exit columns are a separate frozen research series; retain its
    # existing unconditional comparison semantics (not actual executed P&L).
    return row


def merge_trade_state(row, previous):
    row = dict(row)
    automatic = row.get('filled', '')
    row['auto_filled'], row['filled_source'] = automatic, 'auto'
    row['auto_fill_reason'] = row.get('fill_reason', '')
    row['auto_notes'] = row.get('notes', '')
    if previous:
        source = previous.get('filled_source', '')
        manual = source == 'manual' or (previous.get('filled', '') != previous.get('auto_filled', '')
                                        if source == 'auto' else bool(previous.get('filled', '')))
        if manual:
            row['filled'] = previous.get('filled', '')
            row['filled_source'] = 'manual'
        for col in ['fill_reason', 'notes', *ACTUAL_INPUT_COLUMNS]:
            if previous.get(col) and (col in ACTUAL_INPUT_COLUMNS or source != 'auto'
                                      or previous[col] != previous.get('auto_' + col, '')):
                row[col] = previous[col]
    return recompute_returns(row)


def update_log(log_path, trades, date_column, *, empty_is_zero=False, source_name="fill_trades"):
    if not log_path.exists():
        return
    log = pd.read_csv(log_path, dtype=str, keep_default_na=False)
    for col in [*COUNTERS, 'notes', *[f'auto_{c}' for c in COUNTERS],
                *[f'{c}_source' for c in COUNTERS]]:
        if col not in log:
            log[col] = ''
    groups = {str(d): g for d, g in trades.groupby(date_column)} if not trades.empty else {}
    for idx in log.index:
        group = groups.get(str(log.loc[idx, 'trade_date']))
        if group is None:
            confirmed_empty = empty_is_zero and str(log.loc[idx].get('bc1', '')) == '0'
            counts = dict.fromkeys(COUNTERS, '0' if confirmed_empty else '')
        else:
            mature = group.filled.isin(['0', '1']).all()
            fills = group.filled.eq('1')
            exits_ready = group.loc[fills, 'open_price'].ne('').all()
            counts = {'fillable': str(int(fills.sum())) if mature else '',
                      'filled': str(int(fills.sum())) if mature else '',
                      'exited': str(int(fills.sum())) if mature and exits_ready else ''}
        for col, value in counts.items():
            source = log.loc[idx, f'{col}_source']
            old = log.loc[idx, col]
            manual = source == 'manual' or (old != log.loc[idx, f'auto_{col}']
                                            if source == 'auto' else bool(old))
            log.loc[idx, f'auto_{col}'] = value
            if manual:
                log.loc[idx, f'{col}_source'] = 'manual'
            else:
                log.loc[idx, col] = value
                log.loc[idx, f'{col}_source'] = 'auto'
        if not log.loc[idx, 'notes']:
            log.loc[idx, 'notes'] = ('无 bc1 信号；' if group is None and confirmed_empty else ('信号记录缺失，计数未知；' if group is None else '')) + source_name + ' 自动统计；未知保留空值；人工修改优先'
    log.to_csv(log_path, index=False)


def write_signal_log(log_path, row, columns):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    existing = pd.read_csv(log_path, dtype=str, keep_default_na=False) if log_path.exists() else pd.DataFrame()
    previous = {}
    if not existing.empty:
        matches = existing[existing.trade_date.eq(str(row['trade_date']))]
        if not matches.empty:
            previous = matches.iloc[-1].to_dict()
        existing = existing[~existing.trade_date.eq(str(row['trade_date']))]
    merged = {**previous, **{k: str(v) for k, v in row.items()}}
    # Regenerating a signal must not erase execution history or its provenance.
    for col in [*COUNTERS, 'notes']:
        if previous.get(col):
            if (col == 'notes'
                    and previous[col] == 'kpl缺席预览：待9:25完整口径复核，预览≠下单依据'
                    and row.get('notes', '') != previous[col]):
                # Generated preview warnings are replaced by formal signals;
                # preserve other notes, including manual execution history.
                continue
            merged[col] = previous[col]
    all_columns = list(dict.fromkeys([*columns, *existing.columns, *merged.keys()]))
    result = pd.concat([existing, pd.DataFrame([merged])], ignore_index=True)
    result.reindex(columns=all_columns).fillna('').sort_values('trade_date').to_csv(log_path, index=False)
