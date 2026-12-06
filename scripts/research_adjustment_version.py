"""Pure, explicitly separate current-source adjustment-factor research version.

Every declared dependency row receives its provider factor, including stored
nonnull factors. This is a full replacement scenario, never a null overlay,
rescaling, historical-availability claim, trading replay or return certificate.
No file, network, database or production writes are performed here.
"""
from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import json
import random

from research_adjustment_overlay import (
    FIELDS, _decimal_text, _history, _keys, _listed, _position, _positive,
    validate_factor_rows,
)


MODES = ('legacy', 'strict_original', 'current_version')
PAIRS = {'current_vs_legacy': 'legacy', 'current_vs_strict_original': 'strict_original'}
AVAILABILITY = ('both_available', 'became_available', 'became_unavailable', 'both_unavailable')
TRISTATES = ('unavailable', 'false', 'true')


def _raw_history(history):
    raw = _history(history)
    try:
        json.dumps(list(raw.values()), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError('raw history must contain finite JSON-serializable values') from exc
    return raw


def _group(raw):
    groups = defaultdict(list)
    for code, day in sorted(raw):
        groups[code].append(raw[(code, day)])
    return groups


def derive_scope(history, windows):
    """Take the last <=61 real rows through each T; T itself must exist.

    Scope is the union of those dependencies, with all original fields retained.
    Short histories remain short, including their real T row. Neither later rows
    nor prelisting synthetic bars can enter the declared version.
    """
    raw = _raw_history(history)
    grouped = _group(raw)
    needed, audit = set(), []
    for code, day in sorted(_keys(windows), key=lambda item: (item[1], item[0])):
        if (code, day) not in raw:
            raise ValueError('scope window T row missing: ' + code + '/' + day)
        observed = [row for row in grouped[code] if row['trade_date'] <= day]
        selected = observed[-61:]
        needed.update((row['ts_code'], row['trade_date']) for row in selected)
        audit.append(dict(ts_code=code, trade_date=day,
                          captured_history_rows_through_T=len(observed),
                          selected_dependency_rows=len(selected),
                          first_dependency_date=selected[0]['trade_date'],
                          last_dependency_date=selected[-1]['trade_date'],
                          short_history=len(observed) < 61))
    return dict(expected_key_count=len(needed), expected_keys=_listed(needed),
                dependency_history_rows=[deepcopy(raw[item]) for item in sorted(needed)],
                window_count=len(audit), window_audit=audit,
                short_history_windows=sum(row['short_history'] for row in audit),
                short_window_audit=[dict(row) for row in audit if row['short_history']],
                includes_T_rows=True, synthetic_rows_created=0,
                future_rows_used=False)


def build_version(history, provider_rows, expected_keys):
    """Require exact key coverage, then replace every declared research factor.

    Any duplicate (even equal), unknown key, invalid factor or missing key raises
    ValueError and yields no version. Stored factor conflicts are recorded rather
    than reconciled: no old-factor fallback, scale conversion or null-only fill.
    """
    raw = _raw_history(history)
    declared = _keys(expected_keys)
    absent_raw = declared - raw.keys()
    if absent_raw:
        raise ValueError('declared version key absent from raw history: ' +
                         json.dumps(_listed(absent_raw), sort_keys=True))
    supplied = {(row['ts_code'], row['trade_date']): row['adj_factor']
                for row in validate_factor_rows(provider_rows)}
    missing, unexpected = declared - supplied.keys(), supplied.keys() - declared
    if missing or unexpected:
        raise ValueError('provider version coverage mismatch: ' + json.dumps(
            dict(missing_keys=_listed(missing), unexpected_keys=_listed(unexpected)), sort_keys=True))
    rows, audit, kinds = [], [], Counter()
    for code, day in sorted(declared):
        original = raw[(code, day)]
        current = supplied[(code, day)]
        stored = original['adj_factor']
        if stored is None:
            kind, stored_text = 'stored_null_replaced', None
        else:
            stored_text = _decimal_text(_positive(stored))
            kind = ('stored_nonnull_unchanged' if _positive(stored) == _positive(current)
                    else 'stored_nonnull_changed')
        replacement = deepcopy(original)
        replacement['adj_factor'] = current
        rows.append(replacement)
        audit.append(dict(ts_code=code, trade_date=day, stored_factor=stored_text,
                          current_factor=current, change_kind=kind))
        kinds[kind] += 1
    return dict(status='current_source_version_complete', expected_key_count=len(declared),
                provider_rows=len(supplied), version_rows=rows, factor_audit=audit,
                factor_change_counts={kind: kinds[kind] for kind in (
                    'stored_null_replaced', 'stored_nonnull_unchanged', 'stored_nonnull_changed')},
                all_version_factors_provider_supplied=True, legacy_factor_fallback_used=False,
                raw_history_mutated=False, non_factor_fields_changed=False,
                rescaling_performed=False, whole_market_coverage_certified=False,
                historical_availability='current provider reconstruction; point-in-time availability unverified',
                version_semantics='full current-source replacement of every declared research row')


def _transition(before, after):
    if before is None and after is None:
        availability = 'both_unavailable'
    elif before is None:
        availability = 'became_available'
    elif after is None:
        availability = 'became_unavailable'
    else:
        availability = 'both_available'
    return dict(availability=availability,
                numeric_changed=None if availability != 'both_available' else before != after,
                delta=None if availability != 'both_available' else after - before)


def _tristate(value):
    return 'unavailable' if value is None else 'true' if value else 'false'


def compare_version(history, version_rows, windows):
    """Compare positions only, with no mixing of old and current factors.

    The supplied version must equal the entire window dependency union and retain
    every nonfactor field exactly. Its old counterpart uses the original raw
    history; the current counterpart uses only the complete provider version.
    """
    history, version_rows, windows = list(history), list(version_rows), list(windows)
    raw = _raw_history(history)
    scope = derive_scope(history, windows)
    expected = _keys(scope['expected_keys'])
    current = _raw_history(version_rows)
    if set(current) != expected:
        raise ValueError('version row keys must exactly equal the full dependency scope')
    for item in sorted(expected):
        original, replacement = raw[item], current[item]
        if replacement['adj_factor'] is None:
            raise ValueError('version factor absent; old value or 1 fallback is forbidden')
        if (set(original) != set(replacement) or
            {k: v for k, v in original.items() if k != 'adj_factor'} !=
            {k: v for k, v in replacement.items() if k != 'adj_factor'}):
            raise ValueError('version changed a non-factor field or row schema')
    original_groups, current_groups = _group(raw), _group(current)
    available = {mode: dict.fromkeys(FIELDS, 0) for mode in MODES}
    states = {mode: {field: Counter() for field in FIELDS} for mode in MODES}
    changes = {pair: {field: dict.fromkeys((*AVAILABILITY, 'numeric_changed', 'numeric_unchanged'), 0)
                      for field in FIELDS} for pair in PAIRS}
    thresholds = {pair: {f'{before}_to_{after}': 0 for before in TRISTATES for after in TRISTATES}
                  for pair in PAIRS}
    low_pos_counts = {mode: dict.fromkeys(TRISTATES, 0) for mode in MODES}
    results = []
    for row_audit in scope['window_audit']:
        code, day = row_audit['ts_code'], row_audit['trade_date']
        modes = dict(legacy=_position(original_groups[code], day, 'legacy_fill_one'),
                     strict_original=_position(original_groups[code], day, 'strict_raw'),
                     current_version=_position(current_groups[code], day, 'strict_current_version'))
        low_pos = {}
        for mode, result in modes.items():
            pct = result['values']['price_pct_60']
            low_pos[mode] = None if pct is None else pct <= 1 / 3
            low_pos_counts[mode][_tristate(low_pos[mode])] += 1
            for field in FIELDS:
                available[mode][field] += result['values'][field] is not None
                states[mode][field][result['field_status'][field]] += 1
        comparisons, low_transitions = {}, {}
        for pair, before_mode in PAIRS.items():
            comparisons[pair] = {}
            for field in FIELDS:
                change = _transition(modes[before_mode]['values'][field],
                                     modes['current_version']['values'][field])
                comparisons[pair][field] = change
                changes[pair][field][change['availability']] += 1
                if change['numeric_changed'] is not None:
                    changes[pair][field]['numeric_changed' if change['numeric_changed'] else 'numeric_unchanged'] += 1
            transition = _tristate(low_pos[before_mode]) + '_to_' + _tristate(low_pos['current_version'])
            low_transitions[pair] = transition
            thresholds[pair][transition] += 1
        results.append(dict(ts_code=code, trade_date=day,
                            captured_history_rows_through_T=row_audit['captured_history_rows_through_T'],
                            short_history=row_audit['short_history'], **modes,
                            low_pos_weak=low_pos,
                            legacy_low_pos_weak_boolean=low_pos['legacy'] is True,
                            field_comparisons=comparisons, low_pos_transitions=low_transitions))
    return dict(window_count=len(results), windows=results,
                expected_key_count=scope['expected_key_count'],
                short_history_windows=scope['short_history_windows'],
                short_window_audit=scope['short_window_audit'],
                field_availability_counts=available,
                field_status_counts={mode: {field: dict(sorted(counts.items())) for field, counts in fields.items()}
                                     for mode, fields in states.items()},
                field_comparison_counts=changes, low_pos_weak_counts=low_pos_counts,
                low_pos_transition_counts=thresholds,
                observation_fields=[*FIELDS, 'low_pos_weak'],
                no_current_factor_fallback=True, raw_history_mutated=False,
                decision_fields_recomputed=False, full_strategy_decision_invariance_certified=False,
                signals_generated=False, returns_computed=False, returns_invariance_certified=False,
                production_data_mutated=False, historical_availability='unverified reconstruction')


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()


def check_order_invariance(history, provider_rows, windows, *, seeds=(0, 1, 2)):
    """Check original, reversed and fixed shuffled input orders, not every permutation."""
    groups = [list(group) for group in (history, provider_rows, windows)]

    def run(chosen):
        scope = derive_scope(chosen[0], chosen[2])
        version = build_version(chosen[0], chosen[1], scope['expected_keys'])
        comparison = compare_version(chosen[0], version['version_rows'], chosen[2])
        return dict(scope=scope, version=version, comparison=comparison)

    baseline = run(groups)
    expected = _hash(baseline)
    checks = [dict(variant='original', business_sha256=expected, equal=True)]
    for name, seed in [('reverse', None), *[(f'shuffle_{seed}', seed) for seed in seeds]]:
        chosen = [list(reversed(group)) if seed is None else list(group) for group in groups]
        if seed is not None:
            rng = random.Random(seed)
            for group in chosen:
                rng.shuffle(group)
        actual = _hash(run(chosen))
        if actual != expected:
            raise ValueError('version row-order invariance failed: ' + name)
        checks.append(dict(variant=name, business_sha256=actual, equal=True))
    return dict(**baseline, business_sha256=expected, order_checks=checks,
                exhaustive_permutation_proof=False)
