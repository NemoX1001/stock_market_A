"""Read-only signal-file adapter; never reads legacy trade returns as executions."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from datetime import datetime
from pathlib import Path

import pandas as pd

from portfolio_execution import compare_three_lines

LINES = {'M6': 'm6', 'A1': 's26', 'BC1': 's27'}
RANKING = 'ts_code ascending; fixed research tie-break, not an optimized strategy rank'


def validate_signal(raw, line, day):
    """Use existing row-hash contracts; reject unknown quality, even on zero signals."""
    if line == 'M6':
        import verify_m6_daily_signal as verifier
        from m6_daily_signal import BOOL_COLUMNS
        from fill_m6_trades import main_l1_f4_signal_mask, main_signal_mask
        frame = pd.read_csv(io.BytesIO(raw), dtype={'trade_date': str, 'ts_code': str})
    else:
        if line == 'A1':
            import verify_s2_6_daily_signal as verifier
            from s2_6_daily_signal import BOOL_COLUMNS
        elif line == 'BC1':
            import verify_s2_7_daily_signal as verifier
            from s2_7_daily_signal import BOOL_COLUMNS
        else:
            raise ValueError('unknown strategy')
        frame = pd.read_csv(io.BytesIO(raw), dtype=str, keep_default_na=False)
        for column in BOOL_COLUMNS:
            if column in frame:
                frame[column] = frame[column].map(
                    lambda v: {'True': True, 'False': False, '1': True, '0': False}.get(v, v))
    if frame.empty:
        raise ValueError('empty pool needs an explicit no-candidate source record')
    if 'preview' not in frame:
        raise ValueError('legacy file has no explicit preview/source-quality flag')
    for column in BOOL_COLUMNS:
        if column not in frame or not frame[column].isin([True, False]).all():
            raise ValueError('missing/unknown boolean: ' + column)
    if not frame.trade_date.eq(day).all():
        raise ValueError('signal date mismatch')
    if not frame.ts_code.str.fullmatch(r'\d{6}\.(SZ|SH|BJ)').all():
        raise ValueError('invalid symbol')
    verifier.check_schema(frame)
    if frame.preview.astype(bool).any() or frame.source_gap.astype(bool).any():
        raise ValueError('preview or source gap: not eligible for research execution')
    if not frame.decision_time_scope.eq('post_close').all() or not frame.auction_scope.eq('post_close_only').all():
        raise ValueError('unsupported signal information timing')
    if line == 'M6':
        # The legacy verifier checks the broader main line. Validate its common
        # factor semantics on a copy, then assert the actual frozen v2 mask.
        common = frame.copy()
        common['is_signal'] = main_signal_mask(common)
        verifier.check_signal_semantics(common, 'main')
        expected = main_l1_f4_signal_mask(frame)
        if not expected.eq(frame.is_signal).all():
            raise ValueError('M6 file is not the frozen main_l1_f4 line')
    elif line == 'A1':
        verifier.check_semantics(frame, 'a1')
    else:
        verifier.check_semantics(frame)
    return frame


def freeze_orders(frame, day):
    """No future prices or execution outcomes are accepted by this ranking step."""
    selected = frame.loc[frame.is_signal.astype(bool)].sort_values('ts_code')
    return [dict(signal_date=day, symbol=row.ts_code, rank=rank,
                 source_row_hash=row.row_hash)
            for rank, row in enumerate(selected.itertuples(), 1)]


def audit_history(root, signal_days):
    days = list(signal_days)
    if not days or days != sorted(set(days)):
        raise ValueError('explicit sorted, unique exchange signal days required')
    for day in days:
        datetime.strptime(day, '%Y%m%d')
    orders, evidence, blockers, snapshots = {k: [] for k in LINES}, [], [], {}
    for line, directory in LINES.items():
        for day in days:
            relative = f'{directory}/signals/T_{day}.csv'
            item = dict(line=line, date=day, path=relative)
            try:
                raw = (Path(root) / relative).read_bytes()
                snapshots[relative] = raw
                item['sha256'] = hashlib.sha256(raw).hexdigest()
                frame = validate_signal(raw, line, day)
                frozen = freeze_orders(frame, day)
                orders[line].extend(frozen)
                item.update(status='validated', candidates=len(frame), signals=len(frozen))
            except (OSError, ValueError, RuntimeError, KeyError) as exc:
                item.update(status='blocked', reason=str(exc))
                blockers.append(dict(item))
            evidence.append(item)
    bundle = dict(schema_version=1, status='blocked' if blockers else 'orders_ready_research_only',
                  signal_days=days, ranking=RANKING, evidence=evidence, blockers=blockers,
                  orders=None if blockers else orders,
                  validation='local row hashes and semantics; no database recomputation',
                  historical_availability='unverified: a file hash does not prove point-in-time availability')
    return bundle, snapshots


def run_bundle(bundle, calendar, market, **settings):
    if bundle['status'] != 'orders_ready_research_only' or bundle['orders'] is None:
        raise ValueError('incomplete history cannot be simulated or silently shortened')
    days = list(calendar)
    if market['calendar'] != days or not market.get('provenance'):
        raise ValueError('market snapshot needs matching exchange calendar and provenance')
    if bundle['signal_days'] != [d for d in days if bundle['signal_days'][0] <= d <= bundle['signal_days'][-1]]:
        raise ValueError('signal-day coverage differs from calendar')
    if len(days) < 3 or bundle['signal_days'][-1] > days[-3]:
        raise ValueError('need at least two trading days beyond the signal horizon')
    bars = {}
    for row in market['bars']:
        key = (row['date'], row['symbol'])
        if key in bars or row['date'] not in days:
            raise ValueError('duplicate or out-of-calendar market bar')
        bars[key] = row
    return compare_three_lines(days, bundle['orders'], bars, **settings)


def main():
    from business_rules import open_days
    from git_repro import working_tree_fingerprint
    from runtime import PROJECT_ROOT, validate_trade_date
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('start', type=validate_trade_date)
    parser.add_argument('end', type=validate_trade_date)
    parser.add_argument('--through', required=True, type=validate_trade_date)
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--market-snapshot', type=Path)
    args = parser.parse_args()
    if not args.start <= args.end <= args.through:
        parser.error('require start <= end <= through')
    calendar = list(open_days(args.start, args.through))
    bundle, snapshots = audit_history(PROJECT_ROOT, [d for d in calendar if d <= args.end])
    bundle['calendar'] = calendar
    bundle['calendar_source'] = 'Tushare SSE confirmed open_days'
    bundle['git'] = working_tree_fingerprint(PROJECT_ROOT)
    bundle['adapter_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    if args.market_snapshot and not bundle['blockers']:
        raw = args.market_snapshot.read_bytes()
        snapshots['market.json'] = raw
        bundle['market_sha256'] = hashlib.sha256(raw).hexdigest()
        bundle['results'] = run_bundle(bundle, calendar, json.loads(raw))
        statuses = [result['status'] for result in bundle['results'].values()]
        bundle['execution_status'] = ('incomplete' if 'incomplete' in statuses else
                                      'open_positions' if 'research_open_positions' in statuses else
                                      'research_complete')
    args.output_dir.mkdir(parents=True, exist_ok=False)
    for relative, raw in snapshots.items():
        path = args.output_dir / 'inputs' / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    (args.output_dir / 'manifest.json').write_text(
        json.dumps(bundle, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    print(bundle['status'], 'files=', len(bundle['evidence']), 'blockers=', len(bundle['blockers']))
    print(args.output_dir / 'manifest.json')
    return 2 if bundle['blockers'] or bundle.get('execution_status') == 'incomplete' else 0


if __name__ == '__main__':
    raise SystemExit(main())
