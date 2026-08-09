import json
import numpy as np
import os
import sys
import unittest
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from first_board_scoring import (  # noqa: E402
    CONTRACT_PATH,
    candidate_pool_eligible,
    is_main_board,
    is_st_name,
    load_contract,
    market_metrics_day,
    rank_and_cut,
    row_hash,
    score_components,
    total_score,
)


def contract() -> dict:
    data = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise AssertionError("契约版本不是 1")
    return data


def eligible_row(**overrides):
    row = {
        "event_type": "U", "ll_limit_times": 1,
        "research_eligible_post_close": True,
        "event_conflict": False, "source_gap": False,
        "ts_code": "600001.SH", "name": "测试股份",
        "trade_date": "20250116", "list_date": "20230101",
        "amount_yi": 8.0, "first_limit_time": "09:50:00",
        "first_limit_data_source": "BS真实",
    }
    row.update(overrides)
    return row


class TestContract(unittest.TestCase):
    def test_load_contract(self):
        data = contract()
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["dataset"], "first_board_scoring")
        self.assertEqual(data["decision_time_policy"]["auction_weight"], 0.0)
        self.assertEqual(data["decision_time_policy"]["auction_scope"],
                         "post_close_only")
        self.assertEqual(data["scoring"]["weights"]["auction"], 0.0)
        self.assertEqual(data["scoring"]["max_candidates_per_day"], 2)


class TestCandidatePool(unittest.TestCase):
    def test_eligible_pass(self):
        ok, reasons = candidate_pool_eligible(eligible_row(), contract())
        self.assertTrue(ok)
        self.assertEqual(reasons, [])

    def test_event_type_and_board(self):
        bad, reasons = candidate_pool_eligible(
            eligible_row(event_type="Z"), contract())
        self.assertFalse(bad)
        self.assertIn("event_type_not_U", reasons)
        bad, reasons = candidate_pool_eligible(
            eligible_row(ll_limit_times=2), contract())
        self.assertFalse(bad)
        self.assertIn("not_first_board", reasons)

    def test_quality_gates(self):
        bad, reasons = candidate_pool_eligible(
            eligible_row(research_eligible_post_close=False), contract())
        self.assertIn("not_research_eligible_post_close", reasons)
        bad, reasons = candidate_pool_eligible(
            eligible_row(event_conflict=True), contract())
        self.assertIn("event_conflict", reasons)
        bad, reasons = candidate_pool_eligible(
            eligible_row(source_gap=True), contract())
        self.assertIn("source_gap", reasons)

    def test_market_and_st(self):
        for code in ("300001.SZ", "301001.SZ", "688001.SH", "830001.BJ",
                     "430001.BJ"):
            self.assertFalse(is_main_board(code, contract()), code)
        for code in ("600001.SH", "601001.SH", "603001.SH", "605001.SH",
                     "000001.SZ", "001001.SZ", "002001.SZ"):
            self.assertTrue(is_main_board(code, contract()), code)
        bad, reasons = candidate_pool_eligible(
            eligible_row(ts_code="300001.SZ"), contract())
        self.assertIn("not_main_board", reasons)
        self.assertTrue(is_st_name("*ST测试"))
        self.assertTrue(is_st_name("ST测试"))
        self.assertFalse(is_st_name("测试股份"))
        bad, reasons = candidate_pool_eligible(
            eligible_row(name="*ST测试"), contract())
        self.assertIn("st_excluded", reasons)

    def test_amount_listed_and_one_word(self):
        bad, reasons = candidate_pool_eligible(
            eligible_row(amount_yi=5.0), contract())
        self.assertIn("amount_below_5_yi", reasons)
        bad, reasons = candidate_pool_eligible(
            eligible_row(amount_yi=5.1), contract())
        self.assertNotIn("amount_below_5_yi", reasons)
        bad, reasons = candidate_pool_eligible(
            eligible_row(list_date="20250110"), contract())
        self.assertIn("listed_below_60_days", reasons)
        bad, reasons = candidate_pool_eligible(
            eligible_row(list_date=None), contract())
        self.assertIn("listed_below_60_days", reasons)
        bad, reasons = candidate_pool_eligible(
            eligible_row(first_limit_data_source="未知"), contract())
        self.assertIn("first_limit_time_unreliable", reasons)
        bad, reasons = candidate_pool_eligible(
            eligible_row(first_limit_time=None,
                         first_limit_data_source="BS真实"), contract())
        self.assertIn("first_limit_time_unreliable", reasons)
        bad, reasons = candidate_pool_eligible(
            eligible_row(first_limit_time="09:30:00"), contract())
        self.assertIn("one_word_board_open_instant", reasons)
        bad, reasons = candidate_pool_eligible(
            eligible_row(first_limit_time="09:31:00"), contract())
        self.assertNotIn("one_word_board_open_instant", reasons)


class TestMarketMetrics(unittest.TestCase):
    def test_metrics(self):
        events = pd.DataFrame([
            {"trade_date": "20250116", "ts_code": "600001.SH",
             "event_type": "U", "ll_limit_times": 1},
            {"trade_date": "20250116", "ts_code": "600002.SH",
             "event_type": "U", "ll_limit_times": 2},
            {"trade_date": "20250116", "ts_code": "600003.SH",
             "event_type": "Z", "ll_limit_times": 1},
        ])
        metrics = market_metrics_day(
            events, prev_first_board_codes={"600001.SH", "600002.SH"},
            promotion_count=1, contract=contract(),
        )
        self.assertEqual(metrics["prev_first_board_count"], 2)
        self.assertEqual(metrics["broken_count"], 1)
        self.assertAlmostEqual(metrics["broken_rate"], 1 / 3, places=6)
        self.assertEqual(metrics["max_board_height"], 2)
        self.assertAlmostEqual(metrics["promotion_rate"], 0.5)


class TestScoring(unittest.TestCase):
    def full_features(self):
        return {
            "primary_source": "limit_list_d", "ll_open_times": 1,
            "ll_first_time": 94000.0, "limit_amount_ratio": 1.5,
            "max_u_market_share": 0.2, "max_hot_num": 60,
            "broad_u_concept_count": 3, "max_is_top3_u_member": 1,
            "amount_yi": 25.0, "circ_mv_yi": 80.0, "vol_ratio": 2.5,
            "turnover_rate": 12.0, "top_list_event_count": 1,
            "promotion_rate": 0.4, "broken_rate": 0.15,
            "market_amount_yi": 18000.0, "sh_index_pct": 1.0,
        }

    def test_full_score(self):
        components, missing = score_components(self.full_features(), contract())
        self.assertEqual(missing, [])
        for key in ("score_event", "score_theme", "score_fund", "score_market"):
            self.assertEqual(components[key], 1.0)
        self.assertEqual(components["score_auction"], 0.0)
        self.assertEqual(total_score(components, contract()), 1.0)

    def test_all_missing(self):
        features = {key: None for key in self.full_features()}
        components, missing = score_components(features, contract())
        self.assertEqual(total_score(components, contract()), 0.0)
        self.assertEqual(len(missing), 17)

    def test_numpy_scalar_types(self):
        features = self.full_features()
        features["ll_open_times"] = np.float64(1.0)
        components, _ = score_components(features, contract())
        self.assertEqual(components["score_event"], 1.0)
        features["ll_open_times"] = np.int64(2)
        components, _ = score_components(features, contract())
        self.assertAlmostEqual(components["score_event"],
                               (1.0 + 0.5 + 1.0 + 1.0) / 4)
        features["ll_open_times"] = 0
        components, _ = score_components(features, contract())
        self.assertAlmostEqual(components["score_event"],
                               (1.0 + 0.0 + 1.0 + 1.0) / 4)
        features["ll_open_times"] = pd.NA
        components, missing = score_components(features, contract())
        self.assertIn("missing_open_times", missing)
        features["ll_open_times"] = np.float64(np.nan)
        components, missing = score_components(features, contract())
        self.assertIn("missing_open_times", missing)

    def test_mid_breaks(self):
        features = self.full_features()
        features.update({"amount_yi": 12.0, "vol_ratio": 1.5,
                         "max_hot_num": 30, "promotion_rate": 0.2})
        components, missing = score_components(features, contract())
        self.assertEqual(components["score_fund"],
                         (0.5 + 1.0 + 0.5 + 1.0 + 1.0) / 5)
        self.assertEqual(components["score_theme"],
                         (1.0 + 0.5 + 1.0 + 1.0) / 4)
        self.assertEqual(components["score_market"],
                         (0.5 + 1.0 + 1.0 + 1.0) / 4)

    def test_auction_weight_zero(self):
        components, _ = score_components(self.full_features(), contract())
        self.assertEqual(components["score_auction"], 0.0)
        self.assertEqual(total_score(components, contract()), 1.0)


class TestRankAndCut(unittest.TestCase):
    def test_top2_and_threshold(self):
        frame = pd.DataFrame([
            {"trade_date": "20250116", "ts_code": "600001.SH",
             "total_score": 0.9, "excluded": False},
            {"trade_date": "20250116", "ts_code": "600002.SH",
             "total_score": 0.7, "excluded": False},
            {"trade_date": "20250116", "ts_code": "600003.SH",
             "total_score": 0.4, "excluded": False},
            {"trade_date": "20250116", "ts_code": "600004.SH",
             "total_score": 0.8, "excluded": True},
        ])
        out = rank_and_cut(frame, contract())
        self.assertEqual(list(out.loc[~out["excluded"], "is_top2"]),
                         [True, True, False])
        self.assertFalse(out.loc[out["excluded"], "is_top2"].iloc[0])
        self.assertTrue(pd.isna(out.loc[out["excluded"], "rank_in_day"].iloc[0]))

    def test_rank_order(self):
        frame = pd.DataFrame([
            {"trade_date": "20250116", "ts_code": "600001.SH",
             "total_score": 0.5, "excluded": False},
            {"trade_date": "20250116", "ts_code": "600002.SH",
             "total_score": 0.9, "excluded": False},
        ])
        out = rank_and_cut(frame, contract())
        ranks = out.set_index("ts_code")["rank_in_day"]
        self.assertEqual(ranks["600002.SH"], 1)
        self.assertEqual(ranks["600001.SH"], 2)


class TestHashing(unittest.TestCase):
    def test_row_hash_stable(self):
        base = {"trade_date": "20250116", "ts_code": "600001.SH",
                "total_score": 0.75, "excluded": False}
        columns = list(base)
        self.assertEqual(row_hash(base, columns), row_hash(base, columns))
        changed = dict(base, total_score=0.76)
        self.assertNotEqual(row_hash(base, columns), row_hash(changed, columns))


if __name__ == "__main__":
    unittest.main()
