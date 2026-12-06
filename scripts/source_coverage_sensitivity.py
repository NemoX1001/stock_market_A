"""Research-only source-gap ST ablation; not a backtest acceptance policy.

Never changes production. Diagnostic CSVs are preview=1; removed candidate
rows remain in an audit sidecar. Shared frozen calculations are baseline
reproduced, not claimed to be an independent strategy implementation.
"""
import argparse
import json
from collections import Counter
from pathlib import Path

import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import make_url

import m6_daily_signal as m6
import s2_6_daily_signal as a1
import s2_7_daily_signal as bc1
from historical_identity import resolve_identity
from historical_identity_replay import LINES, compare, sha, validate_saved, write_json
from kpl_concept_research import concept_day_metrics, stock_event_day
from limit_list_d_publication import engine_for_database, require_read_only
from runtime import required_setting
from three_line_history import audit_history
from walk_forward import market_state

POLICY = 'diagnostic_gap_st_ablation_v1'


def event_identities(events, history):
    by_symbol = {}
    for row in history['records']:
        by_symbol.setdefault(row['ts_code'], []).append(row)
    result = {}
    for row in events.to_dict('records'):
        names = json.loads(row['kpl_names_json'])
        if row['ll_name']:
            names.append(row['ll_name'])
        key = (str(row['trade_date']), str(row['ts_code']))
        if key in result:
            raise ValueError('duplicate normalized event key')
        result[key] = resolve_identity(key[1], key[0], by_symbol.get(key[1], []),
                                       event_names=names)
    return result


def omission_keys(events, identities):
    """Unknown, conflicted and non-ST gaps must stay in the experiment."""
    result = set()
    for row in events.to_dict('records'):
        key = (str(row['trade_date']), str(row['ts_code']))
        identity = identities.get(key, {})
        if (row['source_gap'] is True and row['source_presence'] == 'kpl_only'
                and not row['event_conflict']
                and identity.get('status') == 'name_evidence_consistent'
                and identity.get('st_name_flag') is True):
            result.add(key)
    return result


def without_events(frame, omitted):
    keys = list(zip(frame.trade_date.astype(str), frame.ts_code.astype(str)))
    return frame.loc[[key not in omitted for key in keys]].copy()


def context_metrics(events, raw, concepts, prices, day, prev):
    now = events[events.trade_date == day].copy()
    previous = events[events.trade_date == prev]
    first = set(previous.loc[previous.event_type.eq('U') &
                pd.to_numeric(previous.ll_limit_times, errors='coerce').eq(1), 'ts_code'])
    promotion = int((prices.loc[prices.ts_code.isin(first), 'limit_times'] >= 2).sum())
    numeric = now.copy()
    numeric['ll_limit_times'] = pd.to_numeric(numeric.ll_limit_times, errors='coerce')
    metrics = m6.compute_day_metrics(numeric, first, promotion)
    metrics.update(event_counts=dict(Counter(now.event_type)),
                   kpl_u_count=int(stock_event_day(raw[day]).has_u.sum()))
    concept_metrics = {d: concept_day_metrics(concepts[d], stock_event_day(raw[d]))
                       for d in (prev, day)}
    return first, promotion, metrics, concept_metrics


def build_lines(events, raw, concepts, prices, basic, positions, identities,
                day, prev, index_pct, market_value, lg_imb):
    first, promotion, metrics, concept_metrics = context_metrics(
        events, raw, concepts, prices, day, prev)
    day_events = events[events.trade_date == day].copy()
    candidates = set()
    price_codes = set(prices.ts_code)
    for row in day_events[day_events.event_type == 'U'].to_dict('records'):
        streak = m6.board_streak_from_event(row)
        if streak is not None and not pd.isna(streak) and int(streak) <= 4:
            if row['ts_code'] in price_codes:
                candidates.add((day, row['ts_code']))
    leader, group = m6.concept_theme_features(concepts[day], raw[day], candidates)
    frame = m6.assemble_day_signal(day_events, first, promotion, leader, group,
        prices, basic, index_pct, market_value, selection='main_l1_f4',
        position_map=positions, identity_map=identities)
    frames = {'m6': frame}
    frames['s26'] = a1.apply_selection(a1.add_a_line_markers(frame.copy()), 'a1')
    delta = bc1.concept_share_delta_map(concepts[day], raw[day], concepts[prev], raw[prev])
    frames['s27'] = bc1.apply_selection_bc1(bc1.add_bc1_markers(frame.copy(), delta, lg_imb))
    for folder, module, _ in LINES:
        for column in module.BOOL_COLUMNS:
            frames[folder][column] = frames[folder][column].astype(bool)
        frames[folder]['preview'] = 0
    return frames, metrics, concept_metrics


def export(frame, folder, path, preview):
    module = dict((f, m) for f, m, _ in LINES)[folder]
    out = frame.copy()
    out['preview'] = int(preview)
    columns = [c for c in module.SIGNAL_COLUMNS if c != 'row_hash']
    out['row_hash'] = m6.hash_series(out, columns)
    if folder != 'm6':
        out = pd.DataFrame({c: [m6.fmt(v) for v in out[c]] for c in columns + ['row_hash']})
    path.parent.mkdir(parents=True, exist_ok=True)
    out[columns + ['row_hash']].to_csv(path, index=False, encoding='utf-8')
    _, _, verifier = next(x for x in LINES if x[0] == folder)
    validate_saved(path, folder, module, verifier)


def csv_frame(path):
    return pd.read_csv(path, dtype=str, keep_default_na=False).set_index('ts_code')


def selected(frame):
    return sorted(frame.index[frame.is_signal.str.lower().isin(['true', '1'])])


def difference(before, after):
    removed = sorted(set(before.index) - set(after.index))
    if set(after.index) - set(before.index):
        raise ValueError('ablation unexpectedly added candidates')
    if any(before.at[c, 'excluded'].lower() not in ('1', 'true') for c in removed):
        raise ValueError('cannot silently omit an eligible candidate')
    common = before.index.intersection(after.index)
    changes = compare(before.loc[common], after.loc[common])
    return dict(removed_candidates=removed, selected_before=selected(before),
                selected_after=selected(after), changes=changes,
                changed_fields=dict(Counter(x['field'] for x in changes)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True)
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--history', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if (not args.database.startswith('stock_research_') or
            args.database == make_url(required_setting('STOCK_DB_URL')).database):
        parser.error('an independent stock_research_* database is required')
    if not args.output.resolve().is_relative_to(m6.PROJECT_ROOT / 'reports'):
        parser.error('diagnostics must live in reports, not live signal directories')
    days = sorted(p.stem[2:] for p in (args.baseline / 'm6/signals').glob('T_*.csv'))
    if not days:
        parser.error('baseline signal files are required')
    history = json.loads(args.history.read_text())
    if history.get('provider') != 'Tushare namechange' or history.get('errors'):
        parser.error('complete historical-name evidence capture is required')
    args.output.mkdir(parents=True, exist_ok=False)
    inputs = args.output / 'inputs'
    inputs.mkdir()
    (inputs / 'name_history.json').write_bytes(args.history.read_bytes())
    originals = {str(args.baseline / folder / 'signals' / f'T_{d}.csv'):
                 sha(args.baseline / folder / 'signals' / f'T_{d}.csv')
                 for d in days for folder, _, _ in LINES}
    summary = dict(policy=POLICY, policy_scope='diagnostic only; not a coherent non-ST universe',
        database=args.database, production_writes=0, returns_computed=False,
        historical_availability='unverified reconstruction',
        verification='shared calculations; baseline reproduction plus saved hash/semantics checks',
        baseline_sha256=originals, days=[], comparisons=[])
    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        conn.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
        if require_read_only(conn)[0] != args.database:
            raise ValueError('wrong database')
        summary['transaction_snapshot'] = conn.execute(text('SELECT txid_current_snapshot()::text')).scalar_one()
        previous = {d: list(reversed(m6.recent_trading_days(conn, d, 21)))[-2] for d in days}
        dependencies = sorted(set(days) | set(previous.values()))
        source = m6.load_event_sources(conn, dependencies[0], dependencies[-1])
        source.to_csv(inputs / 'event_source.csv', index=False)
        events = m6.event_rows_to_normalized(source)
        events = events[events.trade_date.isin(dependencies)].copy()
        events.to_csv(inputs / 'normalized_events.csv', index=False)
        identities = event_identities(events, history)
        omitted = omission_keys(events, identities)
        filtered = without_events(events, omitted)
        gaps = []
        for row in events[events.source_gap].to_dict('records'):
            key = (row['trade_date'], row['ts_code'])
            gaps.append(dict(date=key[0], symbol=key[1], event_type=row['event_type'],
                source_presence=row['source_presence'], identity=identities[key],
                diagnostically_omitted=key in omitted))
        write_json(args.output / 'source_gaps.json', gaps)
        summary.update(dependency_dates=dependencies, normalized_event_count=len(events),
                       source_gap_count=len(gaps), omitted_event_count=len(omitted),
                       unomitted_source_gaps=len(gaps)-len(omitted))
        basic = m6.load_stock_basic(conn)
        basic.to_csv(inputs / 'stock_basic.csv')
        concepts, raw = {}, {}
        for d in dependencies:
            concepts[d], raw[d] = m6.load_concept_sources(conn, d)
            concepts[d].to_csv(inputs / f'concepts_{d}.csv', index=False)
            raw[d].to_csv(inputs / f'kpl_{d}.csv', index=False)
        filtered_raw = {d: without_events(frame, omitted) for d, frame in raw.items()}
        for day in days:
            prev = previous[day]
            days21 = list(reversed(m6.recent_trading_days(conn, day, 21)))
            index = m6.load_sh_index(conn, days21)
            index.to_csv(inputs / f'index_{day}.csv', index=False)
            index_map = {str(r.trade_date): m6.to_float(r.pct_chg) for r in index.itertuples(index=False)}
            value = market_state(m6.sh_cum20_single(index_map, days21), m6.S2_CONTRACT)
            prices = m6.load_day_prices(conn, day)
            prices.to_csv(inputs / f'prices_{day}.csv', index=False)
            codes = list(csv_frame(args.baseline / 'm6/signals' / f'T_{day}.csv').index)
            day_identity = {c: identities[(day, c)] for c in codes}
            if any(x['status'] != 'name_evidence_consistent' for x in day_identity.values()):
                raise ValueError('unresolved candidate identity')
            positions = m6.load_position_features(conn, day, codes)
            imbalance = bc1.load_lg_imbalance(conn, day, codes)
            write_json(inputs / f'features_{day}.json', dict(positions=positions, imbalance=imbalance,
                identities=day_identity, trading_days=days21, market_state=value))
            base, metrics, concept_metrics = build_lines(events, raw, concepts, prices, basic,
                positions, day_identity, day, prev, index_map.get(day), value, imbalance)
            variant, metrics_after, concept_after = build_lines(filtered, filtered_raw, concepts,
                prices, basic, positions, day_identity, day, prev, index_map.get(day), value, imbalance)
            summary['days'].append(dict(date=day, previous=prev, baseline_metrics=metrics,
                                        ablation_metrics=metrics_after))
            for d in (prev, day):
                for name, frames in [('baseline', concept_metrics), ('ablation', concept_after)]:
                    dest = args.output / 'concept_metrics' / name
                    dest.mkdir(parents=True, exist_ok=True)
                    frames[d].to_csv(dest / f'{d}.csv', index=False)
            for folder, _, _ in LINES:
                original = args.baseline / folder / 'signals' / f'T_{day}.csv'
                copied = inputs / folder / 'signals' / original.name
                copied.parent.mkdir(parents=True, exist_ok=True)
                copied.write_bytes(original.read_bytes())
                rebuilt = args.output / 'baseline_reproduced' / folder / 'signals' / original.name
                experimental = args.output / 'ablation' / folder / 'signals' / original.name
                export(base[folder], folder, rebuilt, preview=False)
                baseline = csv_frame(original)
                if compare(baseline, csv_frame(rebuilt)):
                    raise ValueError(f'baseline reproduction changed {folder} {day}')
                export(variant[folder], folder, experimental, preview=True)
                after = csv_frame(experimental)
                change = difference(baseline, after)
                change.update(date=day, line=folder)
                summary['comparisons'].append(change)
                baseline.loc[change['removed_candidates']].to_csv(
                    experimental.parent / f'omitted_{day}.csv', index=True)
                print('COVERAGE_ABLATION', day, folder, 'removed', len(change['removed_candidates']),
                      'changes', len(change['changes']), 'signals', change['selected_after'], flush=True)
        if conn.execute(text('SHOW transaction_read_only')).scalar_one() != 'on':
            raise ValueError('transaction must remain read-only')
    engine.dispose()
    summary['baseline_strict_audit'] = audit_history(args.output / 'baseline_reproduced', days)[0]
    summary['ablation_strict_audit'] = audit_history(args.output / 'ablation', days)[0]
    if not summary['ablation_strict_audit']['blockers']:
        raise ValueError('diagnostic output unexpectedly passed strict history audit')
    if not all(sha(Path(path)) == digest for path, digest in originals.items()):
        raise ValueError('baseline files changed')
    summary['originals_unchanged'] = True
    summary['status'] = 'diagnostic_complete_not_backtest_ready'
    summary['code_sha256'] = {str(p.relative_to(m6.PROJECT_ROOT)): sha(p) for p in
        [*sorted((m6.PROJECT_ROOT / 'scripts').glob('*.py')),
         *sorted((m6.PROJECT_ROOT / 'schemas').glob('*.json')), m6.SOURCE_SQL_PATH]}
    write_json(args.output / 'summary.json', summary)
    write_json(args.output / 'checksums.json', {str(p.relative_to(args.output)): sha(p)
        for p in sorted(args.output.rglob('*')) if p.is_file()})
    print('COVERAGE_DONE', summary['status'], flush=True)


if __name__ == '__main__':
    main()
