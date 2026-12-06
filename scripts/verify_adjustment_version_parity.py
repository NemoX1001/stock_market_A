#!/usr/bin/env python3
"""Check raw and current-factor scenarios against the frozen native position AST.

Only frozen files and a SELECT-only memory connection are used. This is position
observation acceptance, not a complete strategy replay or return certificate.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
FIELDS = ('price_pct_60', 'gain_5d')
TRANSPORT_ATTEMPTS = []


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(chunk)
    return value.hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def inside(root, relative):
    path = (root / relative).resolve()
    require(path.is_relative_to(root.resolve()), 'path escapes its declared root')
    return path


def install_transport_guards():
    import requests
    import sqlalchemy.engine

    def deny(*args, **kwargs):
        TRANSPORT_ATTEMPTS.append('HTTP_or_DB_entrypoint')
        raise AssertionError('position acceptance attempted transport access')

    def audit(event, args):
        if event in ('socket.connect', 'sqlite3.connect'):
            TRANSPORT_ATTEMPTS.append(event)
            raise AssertionError('position acceptance attempted connection')

    requests.Session.request = deny
    sqlalchemy.engine.Engine.connect = deny
    sys.addaudithook(audit)


def frozen_helper(frozen, plan):
    name = 'scripts/verify_adjustment_position_parity.py'
    path = frozen / 'execution_code' / name
    require(sha(path) == plan['code_sha256'][name], 'frozen native helper changed')
    namespace = dict(__name__='frozen_native_parity_helper', __file__=str(path))
    exec(compile(path.read_text(encoding='utf-8'), str(path), 'exec'), namespace)
    return namespace


def source_functions(frozen, plan, helper):
    native = frozen / 'execution_code/scripts/m6_daily_signal.py'
    pure = frozen / 'execution_code/scripts/research_adjustment_overlay.py'
    for path, name in ((native, 'scripts/m6_daily_signal.py'),
                       (pure, 'scripts/research_adjustment_overlay.py')):
        require(sha(path) == plan['code_sha256'][name], 'frozen position source changed')
    function, position, ast_hash = helper['load_functions'](native, pure)
    return function, position, ast_hash


def self_test(frozen=None, plan=None, helper=None):
    if frozen is None:
        frozen = ROOT / 'reports/adjustment_research_20261028/frozen'
        plan = read(frozen / 'plan.json')
        # The preceding experiment predates the helper; use its retained copy
        # declared by the sealed root artifact manifest rather than live code.
        previous = frozen.parent
        manifest = read(previous / 'checksums.json')
        retained = previous / 'acceptance_code/scripts/verify_adjustment_position_parity.py'
        relative = str(retained.relative_to(previous))
        require(sha(retained) == manifest[relative], 'retained native helper changed')
        helper = dict(__name__='retained_native_parity_helper', __file__=str(retained))
        exec(compile(retained.read_text(encoding='utf-8'), str(retained), 'exec'), helper)
    native, position, _ = source_functions(frozen, plan, helper)
    result = helper['fixture_self_test'](native, position)
    history = [dict(ts_code='000001.SZ', trade_date=(date(2026, 1, 1) + timedelta(days=i)).strftime('%Y%m%d'),
                    close=str(i + 10), adj_factor=None if i == 7 else '1') for i in range(61)]
    current = [dict(row, adj_factor='10' if i < 35 else '1.5') for i, row in enumerate(history)]
    day = history[-1]['trade_date']
    for rows, mode in ((history, 'legacy_fill_one'), (current, 'strict_current_version')):
        actual = native(helper['MemoryConnection'](rows), day, ['000001.SZ'])['000001.SZ']
        require(actual == position(rows, day, mode)['values'], 'dual-scenario fixture parity failed')
    raw = native(helper['MemoryConnection'](history), day, ['000001.SZ'])['000001.SZ']
    updated = native(helper['MemoryConnection'](current), day, ['000001.SZ'])['000001.SZ']
    require(raw != updated, 'full replacement fixture did not exercise changed observations')
    cases = [*result['cases'], 'raw_and_full_current_scenarios', 'changed_full_factor_observation']
    require(not TRANSPORT_ATTEMPTS, 'transport guard was triggered')
    return dict(passed=True, case_count=len(cases), cases=cases)


def verify(experiment):
    frozen, replay = experiment / 'frozen', experiment / 'replay'
    plan = read(frozen / 'plan.json')
    require(sha(Path(__file__)) == plan['code_sha256']['scripts/verify_adjustment_version_parity.py'],
            'active native verifier differs from the frozen protocol')
    helper = frozen_helper(frozen, plan)
    helper['verify_manifest'](frozen)
    helper['verify_manifest'](replay)
    parent = inside(ROOT, plan['policy']['parent'])
    require(sha(parent / 'checksums.json') == plan['parent_manifest_sha256'], 'parent manifest changed')
    parent_manifest = helper['verify_manifest'](parent)
    for name, digest in plan['parent_files'].items():
        require(parent_manifest[name] == digest and sha(inside(parent, name)) == digest,
                'parent raw input changed')
    summary = read(replay / 'summary.json')
    require(summary['status'] == 'independent_current_provider_scenario_replayed',
            'no complete current-provider scenario is available')
    require(read(replay / 'coverage.json')['status'] == 'complete', 'new factor coverage incomplete')
    gate = read(replay / 'stability_gate.json')
    require(gate['status'] == 'matched' and not gate['missing'] and not gate['conflicts'],
            'closing finite stability check did not match')
    require(gate['atomic_provider_snapshot_certified'] is False, 'unexpected atomic-version claim')
    native, position, ast_hash = source_functions(frozen, plan, helper)
    fixtures = self_test(frozen, plan, helper)
    for field in ('close', 'adj_factor'):
        matches = [r for r in helper['read_jsonl'](parent / 'capture/schema_stock_db.jsonl.gz')
                   if r['table_name'] == 'daily_price' and r['column_name'] == field]
        require(len(matches) == 1 and matches[0]['data_type'] == 'double precision'
                and matches[0]['udt_name'] == 'float8', 'SQL float8 assumption changed')
    history = helper['read_jsonl'](parent / 'capture/position_history_before.jsonl.gz')
    history += helper['read_jsonl'](parent / 'capture/position_history_window.jsonl.gz')
    current = helper['read_jsonl'](replay / 'version_panel.jsonl.gz')
    expected = helper['read_jsonl'](frozen / 'expected_keys.jsonl.gz')
    windows = read(frozen / 'windows.json')
    comparison = read(replay / 'position_comparison.json')
    index = {}
    grouped_raw = defaultdict(list)
    for row in history:
        key = helper['key'](row)
        require(key not in index, 'duplicate raw history key')
        index[key] = row
        grouped_raw[key[0]].append(row)
    for rows in grouped_raw.values():
        rows.sort(key=lambda r: r['trade_date'])
    declared = [helper['key'](r) for r in expected]
    require(len(declared) == len(set(declared)) == 87286, 'new panel key count changed')
    current_keys = [helper['key'](r) for r in current]
    require(len(current_keys) == len(set(current_keys)) and set(current_keys) == set(declared),
            'new panel is not the exact declared dependency union')
    for row in current:
        original = index[helper['key'](row)]
        require(row['adj_factor'] is not None, 'new panel attempted old-value fallback')
        helper['sql_float'](row['adj_factor'], 'adj_factor')
        require(set(row) == set(original) and {k: v for k, v in row.items() if k != 'adj_factor'} ==
                {k: v for k, v in original.items() if k != 'adj_factor'}, 'nonfactor field changed')
    window_keys = [helper['key'](r) for r in windows]
    require(len(window_keys) == len(set(window_keys)) == 2601, 'all fixed U windows must be present')
    grouped_days = defaultdict(list)
    dependencies, short = set(), []
    for code, day in sorted(window_keys, key=lambda k: (k[1], k[0])):
        selected = [r for r in grouped_raw[code] if r['trade_date'] <= day]
        require(selected and selected[-1]['trade_date'] == day, 'window lacks T row')
        dependencies.update(helper['key'](r) for r in selected[-61:])
        grouped_days[day].append(code)
        if len(selected) < 61:
            short.append(dict(code=code, day=day, captured_observed_bars=len(selected)))
    require(dependencies == set(declared), 'declared scope differs from independent last61 union')
    days = sorted(grouped_days)
    require(len(days) == 43 and days == read(parent / 'frozen/plan.json')['signal_days'],
            'fixed signal-day range changed')
    expected_short = read(parent / 'short_history_observations.json')
    require(short == [dict(code=r['code'], day=r['day'], captured_observed_bars=r['captured_observed_bars'])
                      for r in sorted(expected_short, key=lambda r: (r['day'], r['code']))],
            'short-history keys or bar counts changed')
    saved = {helper['key'](r): r for r in comparison['windows']}
    require(len(saved) == len(comparison['windows']) == 2601 and set(saved) == set(window_keys),
            'saved comparison omitted or duplicated a window')
    connections = dict(legacy=helper['MemoryConnection'](history),
                       current_version=helper['MemoryConnection'](current))
    short_keys = {(r['code'], r['day']) for r in short}
    availability = {mode: dict.fromkeys(FIELDS, 0) for mode in connections}
    low_counts = {mode: Counter() for mode in connections}
    mismatches = []
    strict_checked = 0
    for day in days:
        values = {mode: native(conn, day, sorted(grouped_days[day])) for mode, conn in connections.items()}
        for code in sorted(grouped_days[day]):
            row = saved[code, day]
            for mode in connections:
                actual = values[mode].get(code, dict.fromkeys(FIELDS))
                expected_values = row[mode]['values']
                for field in FIELDS:
                    availability[mode][field] += actual[field] is not None
                    if actual[field] != expected_values[field]:
                        mismatches.append(dict(ts_code=code, trade_date=day, mode=mode,
                            field=field, native=actual[field], saved=expected_values[field]))
                pct = actual['price_pct_60']
                tri = None if pct is None else pct <= 1 / 3
                low_counts[mode]['unavailable' if tri is None else 'true' if tri else 'false'] += 1
                if tri != row['low_pos_weak'][mode]:
                    mismatches.append(dict(ts_code=code, trade_date=day, mode=mode,
                        field='low_pos_weak', native=tri, saved=row['low_pos_weak'][mode]))
                if (code, day) in short_keys:
                    require(code not in values[mode] and actual == dict.fromkeys(FIELDS),
                            'native scenario rescued a short window')
            strict = position(grouped_raw[code], day, 'strict_raw')
            require(strict == row['strict_original'], 'saved strict-original result differs from frozen formula')
            strict_checked += 1
    assertions = dict(
        exact_native_parity_both_scenarios=not mismatches,
        all_fixed_windows_checked=len(saved) == 2601,
        all_days_checked_each_scenario=all(c.query_count == 43 for c in connections.values()),
        full_declared_current_scope_preserved=dependencies == set(current_keys),
        short_history_keys_and_counts_preserved=len(short) == 16,
        strict_original_frozen_formula_checked=strict_checked == 2601,
        availability_matches_saved=all(availability[mode] == comparison['field_availability_counts'][mode]
                                       for mode in connections),
        low_pos_tristates_match_saved=all(dict(low_counts[mode]) ==
            {k: v for k, v in comparison['low_pos_weak_counts'][mode].items() if v}
            for mode in connections),
        zero_future_rows=all(a['future_rows'] == 0 for c in connections.values() for a in c.audit),
        no_transport_access=not TRANSPORT_ATTEMPTS)
    return dict(status='native_dual_scenario_parity_passed' if all(assertions.values()) else 'native_dual_scenario_parity_failed',
        passed=all(assertions.values()), window_count=2601, signal_day_count=43, panel_keys=87286,
        scenarios=['legacy', 'current_version'], native_query_count={m: c.query_count for m, c in connections.items()},
        availability=availability, low_pos_weak_counts={m: dict(c) for m, c in low_counts.items()},
        short_history_windows=short, strict_original_windows_checked=strict_checked,
        assertions=assertions, mismatches=mismatches, fixture_self_test=fixtures,
        exact_float_comparison=True, tolerance_used=None,
        native_function_ast_sha256=ast_hash, verifier_sha256=sha(Path(__file__)),
        native_helper_sha256=plan['code_sha256']['scripts/verify_adjustment_position_parity.py'],
        input_sha256={name: sha(experiment / name) for name in ('frozen/checksums.json', 'frozen/plan.json',
            'frozen/windows.json', 'replay/checksums.json', 'replay/version_panel.jsonl.gz', 'replay/position_comparison.json')},
        forbidden_entrypoints=['requests.Session.request', 'sqlalchemy.engine.Engine.connect', 'audit:socket.connect', 'audit:sqlite3.connect'],
        attempted_connections=list(TRANSPORT_ATTEMPTS), database_connections=0, api_requests=0, production_writes=0,
        decision_fields_recomputed=False, full_strategy_decision_invariance_certified=False,
        signals_generated=False, returns_computed=False, historical_availability_certified=False,
        atomic_provider_snapshot_certified=False, price_factor_semantic_compatibility_certified=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--experiment', type=Path, default=ROOT / 'reports/adjustment_version_20261029')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--self-test', action='store_true')
    args = parser.parse_args(argv)
    install_transport_guards()
    if args.self_test:
        print(json.dumps(self_test(), sort_keys=True))
        return 0
    experiment = args.experiment.resolve()
    output = (args.output or experiment / 'native_parity.json').resolve()
    require(output.is_relative_to(experiment) and output.name == 'native_parity.json', 'output must be inside experiment')
    require(not output.exists(), 'refusing to overwrite native parity artifact')
    result = verify(experiment)
    with output.open('x', encoding='utf-8', newline='\n') as stream:
        stream.write(json.dumps(result, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    print(json.dumps({k: result[k] for k in ('status', 'passed', 'window_count', 'signal_day_count', 'native_query_count')}, sort_keys=True))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
