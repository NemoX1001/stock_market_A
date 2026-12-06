from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from research_adjustment_overlay import validate_factor_rows, build_overlay, compare_windows, check_order_invariance


CODE = '600000.SH'


def history(n=62):
    start = datetime(2026, 1, 1)
    return [dict(ts_code=CODE, trade_date=(start+timedelta(days=i)).strftime('%Y%m%d'),
                 close=10+i*.5, adj_factor=2.0) for i in range(n)]


def key(row):
    return dict(ts_code=row['ts_code'], trade_date=row['trade_date'])


def factor(row, value=2):
    return dict(key(row), adj_factor=value)


class AdjustmentOverlayTests(unittest.TestCase):
    def fixture(self):
        rows = history()
        target, anchor = key(rows[3]), key(rows[60])
        rows[3]['adj_factor'] = None
        evidence = [dict(target, adj_factor=2), dict(anchor, adj_factor=2)]
        return rows, evidence, [target], [anchor], [key(rows[60]), key(rows[61])]

    def test_filters_dates_duplicates_and_positive_finite_numbers(self):
        r = factor(history()[0], Decimal('2.000'))
        self.assertEqual(validate_factor_rows([r])[0]['adj_factor'], '2')
        for bad in [None, True, 0, -1, 'NaN', 'Infinity', 'bad']:
            with self.subTest(value=bad), self.assertRaises(ValueError): validate_factor_rows([dict(r,adj_factor=bad)])
        for bad in [dict(r, trade_date='20260230'), dict(r, ts_code='600000'), {}]:
            with self.assertRaises(ValueError): validate_factor_rows([bad])
        with self.assertRaises(ValueError): validate_factor_rows([r,r])
        with self.assertRaises(ValueError): validate_factor_rows([r],trade_date='20260102')
        with self.assertRaises(ValueError): validate_factor_rows([r],ts_code='600001.SH')

    def test_complete_overlay_never_mutates_original_or_stored_nonnull(self):
        rows,evidence,targets,anchors,windows = self.fixture()
        original = deepcopy(rows)
        result=build_overlay(rows,evidence,targets,anchors)
        self.assertEqual(result['status'],'evidence_complete')
        self.assertEqual(result['overlay_rows'],[dict(targets[0],adj_factor='2')])
        self.assertEqual(rows,original)
        self.assertFalse(result['stored_nonnull_overwritten'])
        json.dumps(result,allow_nan=False)

    def test_missing_targets_or_anchors_never_become_complete(self):
        rows,evidence,targets,anchors,windows = self.fixture()
        for chosen in [[],evidence[:1],evidence[1:]]:
            with self.assertRaises(ValueError): build_overlay(rows,chosen,targets,anchors)
        partial=build_overlay(rows,evidence[:1],targets,anchors,require_complete=False)
        self.assertEqual(partial['status'],'blocked_incomplete_evidence')
        self.assertEqual(partial['overlay_rows'],[])
        self.assertEqual(partial['unanchored_symbols'],[CODE])

    def test_anchor_mismatch_and_scaling_are_rejected(self):
        rows,evidence,targets,anchors,windows = self.fixture()
        evidence[1]['adj_factor']=20
        with self.assertRaises(ValueError): build_overlay(rows,evidence,targets,anchors)
        evidence[1]['adj_factor']='2.0000000000000001'
        with self.assertRaises(ValueError): build_overlay(rows,evidence,targets,anchors)

    def test_additional_stored_overlap_conflict_cannot_be_ignored(self):
        rows,evidence,targets,anchors,windows = self.fixture()
        evidence.append(factor(rows[20],3))
        with self.assertRaises(ValueError): build_overlay(rows,evidence,targets,anchors)

    def test_each_target_symbol_needs_its_own_anchor(self):
        rows,evidence,targets,anchors,windows = self.fixture()
        other=dict(rows[3],ts_code='600001.SH')
        rows.append(other); targets.append(key(other)); evidence.append(factor(other,2))
        with self.assertRaises(ValueError): build_overlay(rows,evidence,targets,anchors)

    def test_wrong_declared_key_nonnull_overwrite_or_row_insertion_rejected(self):
        rows,evidence,targets,anchors,windows = self.fixture()
        with self.assertRaises(ValueError): build_overlay(rows,evidence,[anchors[0]],anchors)
        with self.assertRaises(ValueError): build_overlay(rows,evidence,[dict(targets[0],trade_date='20250101')],anchors)
        with self.assertRaises(ValueError): build_overlay(rows,evidence,targets,[targets[0]])
        with self.assertRaises(ValueError): compare_windows(rows,[factor(rows[20],3)],windows)
        with self.assertRaises(ValueError): compare_windows(rows,[dict(targets[0],trade_date='20250101',adj_factor=2)],windows)

    def test_strict_fields_keep_their_exact_separate_dependencies(self):
        rows,evidence,targets,anchors,windows = self.fixture()
        overlay=build_overlay(rows,evidence,targets,anchors)
        result=compare_windows(rows,overlay['overlay_rows'],windows)
        first=result['windows'][0]
        self.assertIsNone(first['strict_original']['values']['price_pct_60'])
        self.assertIsNotNone(first['strict_original']['values']['gain_5d'])
        self.assertEqual(first['supplemented']['values']['price_pct_60'],1.0)
        self.assertEqual(first['supplemented']['values']['gain_5d'],rows[59]['close']/rows[54]['close']-1)
        self.assertFalse(result['full_strategy_decision_invariance_certified'])
        self.assertFalse(result['signals_generated'])

    def test_T_row_factor_is_not_required_for_Tminus1_features(self):
        rows=history(); rows[60]['adj_factor']=None
        result=compare_windows(rows,[],[key(rows[60])])['windows'][0]
        self.assertEqual(result['strict_original']['values'],result['legacy']['values'])

    def test_future_observations_cannot_rescue_short_or_missing_T(self):
        rows=history(64); day=rows[59]['trade_date']
        result=compare_windows(rows,[],[dict(ts_code=CODE,trade_date=day)])['windows'][0]
        self.assertEqual(result['legacy']['status'],'insufficient_history')
        self.assertIsNone(result['supplemented']['values']['gain_5d'])
        result=compare_windows(rows[:59]+rows[60:],[],[dict(ts_code=CODE,trade_date=day)])['windows'][0]
        self.assertEqual(result['legacy']['status'],'T_row_missing')

    def test_missing_lag_factor_keeps_gain_unavailable_until_supported(self):
        rows=history(); target=key(rows[54]); anchor=key(rows[61]); rows[54]['adj_factor']=None
        overlay=build_overlay(rows,[dict(target,adj_factor=2),dict(anchor,adj_factor=2)],[target],[anchor])
        result=compare_windows(rows,overlay['overlay_rows'],[key(rows[60])])['windows'][0]
        self.assertIsNone(result['strict_original']['values']['gain_5d'])
        self.assertIsNotNone(result['supplemented']['values']['gain_5d'])

    def test_flat_prices_have_null_range_not_false_zero(self):
        rows=history()
        for row in rows: row['close']=10
        result=compare_windows(rows,[],[key(rows[60])])['windows'][0]
        self.assertIsNone(result['legacy']['values']['price_pct_60'])
        self.assertEqual(result['legacy']['field_status']['price_pct_60'],'flat_price_range')
        self.assertEqual(result['legacy']['values']['gain_5d'],0.0)

    def test_real_numeric_position_change_is_separate_from_gain(self):
        rows,evidence,targets,anchors,windows = self.fixture()
        rows[59]['close']=30
        overlay=build_overlay(rows,evidence,targets,anchors)
        result=compare_windows(rows,overlay['overlay_rows'],[windows[0]])
        first=result['windows'][0]
        self.assertNotEqual(first['legacy']['values']['price_pct_60'],first['supplemented']['values']['price_pct_60'])
        self.assertEqual(first['legacy']['values']['gain_5d'],first['supplemented']['values']['gain_5d'])
        self.assertEqual(result['changed_field_counts_vs_legacy'],{'price_pct_60':1})

    def test_low_position_observation_uses_existing_one_third_boundary(self):
        rows=history()
        for r in rows: r['close']=1
        rows[58]['close']=4
        rows[59]['close']=2
        out=compare_windows(rows,[],[key(rows[60])])['windows'][0]
        self.assertEqual(out['legacy']['values']['price_pct_60'],1/3)
        self.assertTrue(out['low_pos_weak']['legacy_boolean'])
        self.assertTrue(out['low_pos_weak']['supplemented'])
        out=compare_windows(rows[:60],[],[key(rows[59])])['windows'][0]
        self.assertFalse(out['low_pos_weak']['legacy_boolean'])
        self.assertIsNone(out['low_pos_weak']['supplemented'])

    def test_invalid_price_is_not_dropped_into_a_healthy_legacy_range(self):
        rows=history(); rows[10]['close']=0
        out=compare_windows(rows,[],[key(rows[60])])['windows'][0]
        self.assertIsNone(out['legacy']['values']['price_pct_60'])
        self.assertEqual(out['legacy']['field_status']['price_pct_60'],'invalid_numeric')
        self.assertIsNotNone(out['legacy']['values']['gain_5d'])

    def test_partial_evidence_keeps_missing_target_and_can_fill_only_supported_target(self):
        rows,evidence,targets,anchors,windows=self.fixture()
        missing=key(rows[4]); rows[4]['adj_factor']=None; targets.append(missing)
        out=build_overlay(rows,evidence,targets,anchors,require_complete=False)
        self.assertEqual(out['status'],'blocked_incomplete_evidence')
        self.assertEqual(out['missing_target_keys'],[missing])
        self.assertEqual(len(out['overlay_rows']),1)

    def test_row_order_fingerprints_match_and_are_json_serializable(self):
        args=self.fixture(); result=check_order_invariance(*args)
        self.assertEqual(len(result['order_checks']),5)
        self.assertEqual(len({x['business_sha256'] for x in result['order_checks']}),1)
        json.dumps(result,allow_nan=False)

    def test_duplicate_history_and_duplicate_declared_windows_rejected(self):
        rows,evidence,targets,anchors,windows = self.fixture()
        with self.assertRaises(ValueError): build_overlay(rows+[rows[0]],evidence,targets,anchors)
        with self.assertRaises(ValueError): compare_windows(rows,[],windows+[windows[0]])

    def test_legacy_formula_matches_frozen_native_loader(self):
        import m6_daily_signal as m6
        rows=history(65)
        rows[10]['adj_factor']=None
        rows[61]['close']=None
        day=rows[-1]['trade_date']
        class Result:
            def fetchall(self):
                return [(r['ts_code'],r['trade_date'],r['close'],r['adj_factor']) for r in rows]
        class Connection:
            def execute(self,sql,params):
                return Result()
        native=m6.load_position_features(Connection(),day,[CODE])[CODE]
        actual=compare_windows(rows,[],[key(rows[-1])])['windows'][0]['legacy']['values']
        self.assertEqual(actual,native)


if __name__=='__main__': unittest.main()
