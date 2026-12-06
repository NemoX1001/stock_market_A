"""Pure adjustment-factor evidence overlay and observation-only position replay.

No file, database, network, strategy-selection or return access. Factors are
compared as exact finite decimals; position values follow the legacy float
formula only where its explicit dependencies are available.
"""
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import random
import re

FIELDS = ('price_pct_60', 'gain_5d')


def _key(code, day):
    if not isinstance(code, str) or not re.fullmatch(r'\d{6}\.(SH|SZ|BJ)', code):
        raise ValueError('invalid adjustment symbol')
    if not isinstance(day, str) or not re.fullmatch(r'\d{8}', day):
        raise ValueError('invalid adjustment date')
    try:
        datetime.strptime(day, '%Y%m%d')
    except ValueError as exc:
        raise ValueError('invalid adjustment calendar date') from exc
    return code, day


def _positive(value):
    if isinstance(value, bool) or value is None:
        raise ValueError('adjustment factor must be positive finite numeric data')
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError('invalid adjustment number') from exc
    if not number.is_finite() or number <= 0:
        raise ValueError('adjustment factor must be positive and finite')
    return number


def _decimal_text(value):
    text = format(value, 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def _keys(rows):
    result = set()
    for row in rows:
        if isinstance(row, dict):
            key = _key(row.get('ts_code'), row.get('trade_date'))
        elif isinstance(row, (tuple, list)) and len(row) == 2:
            key = _key(*row)
        else:
            raise ValueError('invalid declared adjustment key')
        if key in result:
            raise ValueError('duplicate declared adjustment key')
        result.add(key)
    return result


def _listed(keys):
    return [dict(ts_code=c, trade_date=d) for c, d in sorted(keys)]


def validate_factor_rows(rows, *, trade_date=None, ts_code=None):
    """Validate a single response's requested filters; retain no unrelated fields.

    Empty success responses stay empty. They do not certify target coverage;
    build_overlay separately requires every declared target and anchor.
    """
    if trade_date is not None:
        _key(ts_code or '000001.SH', trade_date)
    if ts_code is not None:
        _key(ts_code, trade_date or '20000101')
    result = {}
    for row in rows:
        if not isinstance(row, dict) or 'adj_factor' not in row:
            raise ValueError('adjustment response field absent')
        key = _key(row.get('ts_code'), row.get('trade_date'))
        if key in result:
            raise ValueError('duplicate adjustment response key')
        if (trade_date is not None and key[1] != trade_date) or (ts_code is not None and key[0] != ts_code):
            raise ValueError('adjustment response differs from requested filter')
        result[key] = _positive(row['adj_factor'])
    return [dict(ts_code=c, trade_date=d, adj_factor=_decimal_text(result[(c, d)]))
            for c, d in sorted(result)]


def _history(rows):
    result = {}
    for row in rows:
        if not isinstance(row, dict) or 'close' not in row or 'adj_factor' not in row:
            raise ValueError('raw history field absent')
        key = _key(row.get('ts_code'), row.get('trade_date'))
        if key in result:
            raise ValueError('duplicate raw history key')
        if row['adj_factor'] is not None:
            _positive(row['adj_factor'])
        result[key] = dict(row)
    return result


def build_overlay(history, provider_rows, target_keys, anchor_keys, *, require_complete=True):
    """Fill only declared raw nulls after exact, per-symbol overlap validation.

    Any conflicting stored non-null overlap in the target-symbol universe is
    fatal, even if it was not a selected anchor. No factor rescaling is allowed.
    An unanchored symbol cannot receive an overlay in partial-evidence mode.
    """
    raw = _history(history)
    targets, anchors = _keys(target_keys), _keys(anchor_keys)
    target_symbols = {c for c, _ in targets}
    for key in targets:
        if key not in raw or raw[key]['adj_factor'] is not None:
            raise ValueError('target is not an existing raw null adjustment')
    for key in anchors:
        if key not in raw or raw[key]['adj_factor'] is None:
            raise ValueError('anchor is not an existing non-null adjustment')
    supplied = {(r['ts_code'], r['trade_date']): _positive(r['adj_factor'])
                for r in validate_factor_rows(provider_rows)}
    overlaps = {key for key in supplied if key in raw and raw[key]['adj_factor'] is not None
                and (key[0] in target_symbols or key in anchors)}
    for key in sorted(overlaps):
        if supplied[key] != _positive(raw[key]['adj_factor']):
            raise ValueError('stored/provider adjustment mismatch: ' + '/'.join(key))
    absent_targets, absent_anchors = targets - supplied.keys(), anchors - supplied.keys()
    matched_anchor_symbols = {c for c, d in anchors if (c, d) in supplied}
    unanchored = target_symbols - matched_anchor_symbols
    complete = not absent_targets and not absent_anchors and not unanchored
    if require_complete and not complete:
        raise ValueError('adjustment evidence incomplete: missing targets/anchors or unanchored symbols')
    filled = sorted(key for key in targets & supplied.keys() if key[0] not in unanchored)
    return dict(status='evidence_complete' if complete else 'blocked_incomplete_evidence',
        target_keys=len(targets), anchor_keys=len(anchors), matched_nonnull_overlaps=len(overlaps),
        provider_rows=len(supplied), unused_provider_rows=len(supplied.keys() - targets - anchors),
        missing_target_keys=_listed(absent_targets), missing_anchor_keys=_listed(absent_anchors),
        unanchored_symbols=sorted(unanchored),
        overlay_rows=[dict(ts_code=c, trade_date=d, adj_factor=_decimal_text(supplied[(c, d)])) for c, d in filled],
        raw_history_mutated=False, stored_nonnull_overwritten=False, rescaling_performed=False,
        whole_market_coverage_certified=False, historical_availability='unverified reconstruction')


def _adjusted(row, mode):
    factor = row['adj_factor']
    if factor is None:
        if mode == 'legacy_fill_one':
            factor = 1
        else:
            return None, 'missing_adjustment'
    close = row['close']
    if close is None:
        return None, 'missing_close'
    try:
        result = float(_positive(close)) * float(_positive(factor))
    except (ValueError, OverflowError):
        return None, 'invalid_numeric'
    if not math.isfinite(result) or result <= 0:
        return None, 'invalid_numeric'
    return result, 'observed'


def _position(rows, day, mode):
    selected = [row for row in rows if row['trade_date'] <= day]
    selected.sort(key=lambda row: row['trade_date'])
    base = dict(price_pct_60=None, gain_5d=None)
    if not selected or selected[-1]['trade_date'] != day:
        return dict(status='T_row_missing', values=base, field_status=dict.fromkeys(FIELDS, 'T_row_missing'))
    if len(selected) < 61:
        return dict(status='insufficient_history', values=base,
                    field_status=dict.fromkeys(FIELDS, 'fewer_than_61_observed_bars'))
    window = selected[-61:]
    observations = [_adjusted(row, mode) for row in window[:-1]]
    known = [value for value, state in observations if state == 'observed']
    field_status = {}
    previous, previous_status = observations[-1]
    if any(state == 'invalid_numeric' for _, state in observations):
        field_status['price_pct_60'] = 'invalid_numeric'
    elif mode != 'legacy_fill_one' and len(known) != 60:
        reasons = {state for _, state in observations if state != 'observed'}
        field_status['price_pct_60'] = 'incomplete_60_bar_inputs:' + ','.join(sorted(reasons))
    elif len(known) < 40 or previous_status != 'observed':
        field_status['price_pct_60'] = 'legacy_min_periods_or_previous_price_unavailable'
    else:
        lo, hi = min(known), max(known)
        if hi == lo:
            field_status['price_pct_60'] = 'flat_price_range'
        else:
            base['price_pct_60'] = (previous - lo) / (hi - lo)
            field_status['price_pct_60'] = 'computed'
    denominator, denominator_status = _adjusted(window[-7], mode)
    if previous_status == denominator_status == 'observed':
        value = previous / denominator - 1.0
        if math.isfinite(value):
            base['gain_5d'] = value
            field_status['gain_5d'] = 'computed'
        else:
            field_status['gain_5d'] = 'invalid_numeric'
    else:
        field_status['gain_5d'] = 'lag_inputs_unavailable:' + ','.join(sorted({previous_status, denominator_status} - {'observed'}))
    return dict(status='computed' if all(base[f] is not None for f in FIELDS) else 'partially_or_fully_unavailable',
                values=base, field_status=field_status)


def compare_windows(history, overlay_rows, windows):
    """Compare every declared window; never turn observation changes into trades."""
    raw = _history(history)
    overlay = validate_factor_rows(overlay_rows)
    patched = {key: dict(row) for key, row in raw.items()}
    for row in overlay:
        key = (row['ts_code'], row['trade_date'])
        if key not in raw or raw[key]['adj_factor'] is not None:
            raise ValueError('overlay attempted row insertion or non-null overwrite')
        patched[key]['adj_factor'] = row['adj_factor']
    original_by_code, patched_by_code = defaultdict(list), defaultdict(list)
    for key in sorted(raw):
        original_by_code[key[0]].append(raw[key])
        patched_by_code[key[0]].append(patched[key])
    results = []
    changed = Counter(); restored = Counter(); short = 0; low_pos_changed = 0
    for code, day in sorted(_keys(windows), key=lambda key: (key[1], key[0])):
        before = original_by_code[code]
        legacy = _position(before, day, 'legacy_fill_one')
        strict = _position(before, day, 'strict_raw')
        supplemented = _position(patched_by_code[code], day, 'strict_supplemented')
        changed_fields = [f for f in FIELDS if legacy['values'][f] is not None
                          and supplemented['values'][f] is not None and legacy['values'][f] != supplemented['values'][f]]
        restored_fields = [f for f in FIELDS if strict['values'][f] is None and supplemented['values'][f] is not None]
        legacy_pct = legacy['values']['price_pct_60']
        strict_pct = strict['values']['price_pct_60']
        supplemented_pct = supplemented['values']['price_pct_60']
        low_pos = dict(legacy_boolean=legacy_pct is not None and legacy_pct <= 1 / 3,
                       strict_original=None if strict_pct is None else strict_pct <= 1 / 3,
                       supplemented=None if supplemented_pct is None else supplemented_pct <= 1 / 3,
                       legacy_position_value_available=legacy_pct is not None)
        low_pos_changed += (legacy_pct is not None and supplemented_pct is not None
                            and low_pos['legacy_boolean'] != low_pos['supplemented'])
        changed.update(changed_fields); restored.update(restored_fields)
        short += legacy['status'] == 'insufficient_history'
        results.append(dict(ts_code=code, trade_date=day,
            captured_history_rows_through_T=sum(r['trade_date'] <= day for r in before),
            legacy=legacy, strict_original=strict, supplemented=supplemented,
            changed_vs_legacy_fields=changed_fields, newly_available_vs_strict_fields=restored_fields,
            low_pos_weak=low_pos))
    return dict(window_count=len(results), windows=results,
        changed_field_counts_vs_legacy=dict(sorted(changed.items())),
        newly_available_field_counts=dict(sorted(restored.items())), short_history_windows=short,
        low_pos_weak_changed_windows=low_pos_changed,
        observation_fields=[*FIELDS, 'low_pos_weak'], decision_fields_recomputed=False,
        full_strategy_decision_invariance_certified=False, signals_generated=False,
        returns_computed=False, production_data_mutated=False)


def _hash(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')
    return hashlib.sha256(data).hexdigest()


def check_order_invariance(history, provider_rows, target_keys, anchor_keys, windows, *, seeds=(0, 1, 2)):
    """Return one business result and fingerprints for finite row-order checks."""
    groups = [list(v) for v in (history, provider_rows, target_keys, anchor_keys, windows)]
    overlay = build_overlay(*groups[:4])
    comparison = compare_windows(groups[0], overlay['overlay_rows'], groups[4])
    baseline = dict(overlay=overlay, comparison=comparison)
    expected = _hash(baseline)
    checks = [dict(variant='original', business_sha256=expected, equal=True)]
    variants = [('reverse', None), *[(f'shuffle_{seed}', seed) for seed in seeds]]
    for name, seed in variants:
        transformed = [list(reversed(rows)) if seed is None else list(rows) for rows in groups]
        if seed is not None:
            rng = random.Random(seed)
            for rows in transformed:
                rng.shuffle(rows)
        new_overlay = build_overlay(*transformed[:4])
        new_comparison = compare_windows(transformed[0], new_overlay['overlay_rows'], transformed[4])
        actual = _hash(dict(overlay=new_overlay, comparison=new_comparison))
        if actual != expected:
            raise ValueError('row-order invariance failed: ' + name)
        checks.append(dict(variant=name, business_sha256=actual, equal=True))
    return dict(**baseline, business_sha256=expected, order_checks=checks,
                exhaustive_permutation_proof=False)
