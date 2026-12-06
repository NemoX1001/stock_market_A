from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from research_adjustment_version import derive_scope, build_version, compare_version, check_order_invariance


CODE = '600000.SH'


def history(n=64, code=CODE):
    start = datetime(2026, 1, 1)
    return [dict(ts_code=code, trade_date=(start + timedelta(days=i)).strftime('%Y%m%d'),
                 close=10 + i * .5, adj_factor=2.0, meta={'source': 'frozen_raw'}) for i in range(n)]


def key(row):
    return dict(ts_code=row['ts_code'], trade_date=row['trade_date'])


def factors(scope, value=3):
    return [dict(row, adj_factor=value) for row in scope['expected_keys']]


class AdjustmentVersionTests(unittest.TestCase):
    def fixture(self, rows=None, windows=None):
        rows = history() if rows is None else rows
        windows = [key(rows[60]), key(rows[63])] if windows is None else windows
        scope = derive_scope(rows, windows)
        evidence = factors(scope)
        version = build_version(rows, evidence, scope['expected_keys'])
        return rows, windows, scope, evidence, version

    def test_scope_uses_union_last_61_including_T(self):
        rows = history(100)
        scope = derive_scope(rows, [key(rows[80]), key(rows[90])])
        self.assertEqual(scope['expected_key_count'], 71)
        self.assertEqual(scope['dependency_history_rows'], rows[20:91])
        self.assertEqual([w['captured_history_rows_through_T'] for w in scope['window_audit']], [81, 91])
        self.assertEqual([w['selected_dependency_rows'] for w in scope['window_audit']], [61, 61])
        self.assertEqual(scope['synthetic_rows_created'], 0)

    def test_missing_T_not_rescued_by_future_rows(self):
        rows = history()
        with self.assertRaisesRegex(ValueError, 'T row missing'):
            derive_scope(rows[:30] + rows[31:], [key(rows[30])])

    def test_short_scope_includes_only_real_bars_and_preserves_all_16(self):
        rows, windows = [], []
        for i in range(16):
            part = history(2 + i, code=f'{600000+i}.SH')
            rows.extend(part)
            windows.append(key(part[-1]))
        scope = derive_scope(rows, windows)
        version = build_version(rows, factors(scope), scope['expected_keys'])
        comparison = compare_version(rows, version['version_rows'], windows)
        self.assertEqual(scope['short_history_windows'], 16)
        self.assertEqual(comparison['short_history_windows'], 16)
        self.assertEqual(sorted(w['captured_history_rows_through_T'] for w in comparison['windows']), list(range(2, 18)))
        for window in comparison['windows']:
            for mode in ('legacy', 'strict_original', 'current_version'):
                self.assertEqual(window[mode]['status'], 'insufficient_history')
                self.assertEqual(window[mode]['values'], dict(price_pct_60=None, gain_5d=None))
                self.assertIsNone(window['low_pos_weak'][mode])

    def test_all_declared_factors_replaced_including_stored_nonnull(self):
        rows = history()
        rows[3]['adj_factor'] = None
        rows[4]['adj_factor'] = '3.000'
        original = deepcopy(rows)
        rows, windows, scope, evidence, version = self.fixture(rows)
        self.assertEqual([r['adj_factor'] for r in version['version_rows']], ['3'] * 64)
        self.assertEqual(version['factor_change_counts'], dict(stored_null_replaced=1,
            stored_nonnull_unchanged=1, stored_nonnull_changed=62))
        self.assertTrue(version['all_version_factors_provider_supplied'])
        self.assertFalse(version['legacy_factor_fallback_used'])
        self.assertFalse(version['rescaling_performed'])
        self.assertEqual(rows, original)
        for old, new in zip(rows, version['version_rows']):
            self.assertEqual({k: v for k, v in old.items() if k != 'adj_factor'},
                             {k: v for k, v in new.items() if k != 'adj_factor'})
        version['version_rows'][0]['meta']['source'] = 'modified_copy'
        self.assertEqual(rows[0]['meta']['source'], 'frozen_raw')

    def test_provider_missing_key_blocks_even_if_old_factor_nonnull(self):
        rows, windows, scope, evidence, version = self.fixture()
        with self.assertRaisesRegex(ValueError, 'coverage mismatch'):
            build_version(rows, evidence[:-1], scope['expected_keys'])
        with self.assertRaises(ValueError):
            build_version(rows, [], scope['expected_keys'])

    def test_duplicates_equal_or_conflicting_and_unexpected_keys_block(self):
        rows, windows, scope, evidence, version = self.fixture()
        for extra in (evidence[0], dict(evidence[0], adj_factor=7),
                      dict(evidence[0], trade_date='20261231')):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                build_version(rows, [*evidence, extra], scope['expected_keys'])

    def test_invalid_factor_symbol_date_and_declared_keys_block(self):
        rows, windows, scope, evidence, version = self.fixture()
        for bad in (None, True, False, 0, -1, 'NaN', 'Infinity', '-Infinity', 'bad'):
            changed = deepcopy(evidence)
            changed[0]['adj_factor'] = bad
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                build_version(rows, changed, scope['expected_keys'])
        for bad in (dict(evidence[0], ts_code='600000'), dict(evidence[0], trade_date='20260230')):
            with self.assertRaises(ValueError):
                build_version(rows, [bad, *evidence[1:]], scope['expected_keys'])
        with self.assertRaises(ValueError):
            build_version(rows, evidence, [*scope['expected_keys'], scope['expected_keys'][0]])
        with self.assertRaises(ValueError):
            build_version(rows, evidence, [*scope['expected_keys'], dict(ts_code=CODE, trade_date='20250101')])

    def test_exact_decimal_change_audit_has_no_scaling_or_float_rounding(self):
        rows = history(61)
        scope = derive_scope(rows, [key(rows[-1])])
        evidence = factors(scope, Decimal('2.0000000000000001'))
        version = build_version(rows, evidence, scope['expected_keys'])
        self.assertEqual(version['factor_change_counts']['stored_nonnull_changed'], 61)
        self.assertEqual(version['factor_audit'][0]['current_factor'], '2.0000000000000001')
        json.dumps(version, allow_nan=False)

    def test_compare_rejects_partial_null_inserted_or_changed_price_versions(self):
        rows, windows, scope, evidence, version = self.fixture()
        malformed = []
        malformed.append(version['version_rows'][:-1])
        for field, value in (('adj_factor', None), ('close', 99), ('meta', {})):
            bad = deepcopy(version['version_rows'])
            bad[0][field] = value
            malformed.append(bad)
        malformed.append([*version['version_rows'], dict(version['version_rows'][0], trade_date='20261231')])
        malformed.append([*version['version_rows'], version['version_rows'][0]])
        for bad in malformed:
            with self.subTest(bad=bad[:1]), self.assertRaises(ValueError):
                compare_version(rows, bad, windows)

    def test_strict_missing_old_60_factor_does_not_remove_gain(self):
        rows = history(61)
        rows[5]['adj_factor'] = None
        rows, windows, scope, evidence, version = self.fixture(rows, [key(rows[-1])])
        result = compare_version(rows, version['version_rows'], windows)
        window = result['windows'][0]
        self.assertIsNone(window['strict_original']['values']['price_pct_60'])
        self.assertEqual(window['legacy']['values']['gain_5d'], window['strict_original']['values']['gain_5d'])
        self.assertEqual(window['current_version']['values']['gain_5d'], window['strict_original']['values']['gain_5d'])
        self.assertEqual(window['field_comparisons']['current_vs_strict_original']['price_pct_60']['availability'], 'became_available')
        self.assertEqual(result['field_comparison_counts']['current_vs_strict_original']['gain_5d']['numeric_unchanged'], 1)

    def test_current_gain_uses_only_current_Tminus1_and_Tminus6(self):
        rows = history(61)
        scope = derive_scope(rows, [key(rows[-1])])
        evidence = factors(scope, 10)
        evidence[59]['adj_factor'] = 15
        evidence[54]['adj_factor'] = 5
        version = build_version(rows, evidence, scope['expected_keys'])
        out = compare_version(rows, version['version_rows'], [key(rows[-1])])['windows'][0]
        expected = rows[59]['close'] * 15 / (rows[54]['close'] * 5) - 1
        self.assertEqual(out['current_version']['values']['gain_5d'], expected)
        self.assertNotEqual(out['current_version']['values']['gain_5d'], out['legacy']['values']['gain_5d'])

    def test_missing_old_lag_factor_is_restored_only_by_complete_current_evidence(self):
        rows = history(61)
        rows[54]['adj_factor'] = None
        rows, windows, scope, evidence, version = self.fixture(rows, [key(rows[-1])])
        out = compare_version(rows, version['version_rows'], windows)['windows'][0]
        self.assertIsNone(out['strict_original']['values']['gain_5d'])
        self.assertIsNotNone(out['current_version']['values']['gain_5d'])
        self.assertEqual(out['field_comparisons']['current_vs_strict_original']['gain_5d']['availability'],
                         'became_available')
        del evidence[54]
        with self.assertRaises(ValueError):
            build_version(rows, evidence, scope['expected_keys'])

    def test_T_factor_still_required_for_complete_version_but_not_position_formula(self):
        rows = history(61)
        scope = derive_scope(rows, [key(rows[-1])])
        evidence = factors(scope)
        evidence[-1]['adj_factor'] = 999
        version = build_version(rows, evidence, scope['expected_keys'])
        out = compare_version(rows, version['version_rows'], [key(rows[-1])])['windows'][0]
        self.assertEqual(out['current_version']['values'], out['legacy']['values'])
        with self.assertRaises(ValueError):
            build_version(rows, evidence[:-1], scope['expected_keys'])

    def test_future_rows_are_excluded_and_cannot_rescue_short_window(self):
        rows = history(90)
        windows = [key(rows[59])]
        scope = derive_scope(rows, windows)
        self.assertEqual(scope['expected_key_count'], 60)
        self.assertEqual(scope['dependency_history_rows'], rows[:60])
        version = build_version(rows, factors(scope), scope['expected_keys'])
        comparison = compare_version(rows, version['version_rows'], windows)
        self.assertEqual(comparison['short_history_windows'], 1)
        self.assertIsNone(comparison['windows'][0]['current_version']['values']['gain_5d'])

    def test_current_flat_range_is_unavailable_not_false_zero(self):
        rows = history(61)
        scope = derive_scope(rows, [key(rows[-1])])
        for row in rows:
            row['close'] = 10
        evidence = factors(scope, 3)
        version = build_version(rows, evidence, scope['expected_keys'])
        out = compare_version(rows, version['version_rows'], [key(rows[-1])])['windows'][0]
        self.assertIsNone(out['current_version']['values']['price_pct_60'])
        self.assertEqual(out['current_version']['field_status']['price_pct_60'], 'flat_price_range')
        self.assertIsNone(out['low_pos_weak']['current_version'])
        self.assertEqual(out['current_version']['values']['gain_5d'], 0)

    def test_threshold_crossing_is_separate_from_numeric_and_availability_changes(self):
        rows = history(61)
        for row in rows:
            row['close'] = 1
            row['adj_factor'] = 1
        rows[58]['close'], rows[59]['close'] = 4, 2
        scope = derive_scope(rows, [key(rows[-1])])
        evidence = factors(scope, 1)
        evidence[59]['adj_factor'] = 2
        version = build_version(rows, evidence, scope['expected_keys'])
        result = compare_version(rows, version['version_rows'], [key(rows[-1])])
        out = result['windows'][0]
        self.assertEqual(out['legacy']['values']['price_pct_60'], 1 / 3)
        self.assertTrue(out['low_pos_weak']['legacy'])
        self.assertFalse(out['low_pos_weak']['current_version'])
        self.assertEqual(result['low_pos_transition_counts']['current_vs_legacy']['true_to_false'], 1)
        self.assertEqual(result['field_comparison_counts']['current_vs_legacy']['price_pct_60']['numeric_changed'], 1)
        for flag in ('signals_generated', 'returns_computed', 'returns_invariance_certified',
                     'full_strategy_decision_invariance_certified', 'decision_fields_recomputed'):
            self.assertFalse(result[flag])

    def test_current_flat_version_can_remove_computability_without_false_threshold_crossing(self):
        rows = history(61)
        for row in rows:
            row['close'] = 1
        rows[58]['close'], rows[59]['close'] = 4, 2
        scope = derive_scope(rows, [key(rows[-1])])
        evidence = [dict(key(row), adj_factor=1 / row['close']) for row in rows]
        version = build_version(rows, evidence, scope['expected_keys'])
        result = compare_version(rows, version['version_rows'], [key(rows[-1])])
        out = result['windows'][0]
        self.assertTrue(out['low_pos_weak']['legacy'])
        self.assertIsNone(out['low_pos_weak']['current_version'])
        change = out['field_comparisons']['current_vs_legacy']['price_pct_60']
        self.assertEqual(change['availability'], 'became_unavailable')
        self.assertIsNone(change['numeric_changed'])
        self.assertIsNone(change['delta'])
        self.assertEqual(result['low_pos_transition_counts']['current_vs_legacy']['true_to_unavailable'], 1)
        self.assertEqual(result['low_pos_transition_counts']['current_vs_legacy']['true_to_false'], 0)

    def test_missing_close_and_invalid_price_remain_unavailable_despite_factors(self):
        for bad in (None, 0, -1, 'bad'):
            rows = history(61)
            rows[5]['close'] = bad
            rows, windows, scope, evidence, version = self.fixture(rows, [key(rows[-1])])
            out = compare_version(rows, version['version_rows'], windows)['windows'][0]
            self.assertIsNone(out['current_version']['values']['price_pct_60'])
            self.assertIsNotNone(out['current_version']['values']['gain_5d'])

    def test_duplicate_history_windows_and_non_json_history_are_rejected(self):
        rows = history()
        with self.assertRaises(ValueError):
            derive_scope([*rows, rows[0]], [key(rows[-1])])
        with self.assertRaises(ValueError):
            derive_scope(rows, [key(rows[-1]), key(rows[-1])])
        rows[0]['close'] = float('nan')
        with self.assertRaises(ValueError):
            derive_scope(rows, [key(rows[-1])])

    def test_order_invariance_outputs_stable_json_and_preserves_input(self):
        rows, windows, scope, evidence, version = self.fixture()
        original = deepcopy((rows, windows, evidence))
        result = check_order_invariance(rows, evidence, windows)
        self.assertEqual(len(result['order_checks']), 5)
        self.assertEqual(len({r['business_sha256'] for r in result['order_checks']}), 1)
        self.assertEqual((rows, windows, evidence), original)
        self.assertFalse(result['exhaustive_permutation_proof'])
        json.dumps(result, allow_nan=False)


if __name__ == '__main__':
    unittest.main()
