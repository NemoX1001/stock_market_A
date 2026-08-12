import json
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

from board_ladder_v2 import (  # noqa: E402
    CONTRACT_PATH,
    board_streak_from_event,
    candidate_pool_eligible_v2,
    layer_of,
    load_contract,
    rank_and_cut_per_layer,
)


def contract() -> dict:
    data = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise AssertionError("契约版本不是 1")
    return data


def eligible_row(**overrides):
    row = {
        "event_type": "U", "board_streak": 1,
        "research_eligible_post_close": True,
        "event_conflict": False, "source_gap": False,
        "ts_code": "600001.SH", "name": "测试股份",
        "trade_date": "20250116", "list_date": "20230101",
        "amount_yi": 8.0, "ll_first_time": 95000.0,
        "ll_zero_time_sentinel": False,
    }
    row.update(overrides)
    return row


class TestContract(unittest.TestCase):
    def test_load_contract(self):
        data = contract()
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["mode"], "board_ladder_v2_report")
        layers = data["board_streak"]["layers"]
        self.assertEqual([layer["id"] for layer in layers], ["L1", "L2", "L3"])
        self.assertEqual(data["board_streak"]["min_streak"], 1)
        self.assertEqual(data["board_streak"]["max_streak"], 4)
        self.assertEqual(data["selection"]["is_signal"], False)
        self.assertEqual(data["selection"]["max_candidates_per_day_per_layer"],
                         2)
        binding = data["frozen_binding"]
        for key in ("event_dir", "concept_dir", "auction_dir",
                    "event_normalized_sha256", "concept_day_sha256",
                    "concept_stock_day_sha256", "stock_concept_day_sha256",
                    "auction_stock_day_sha256", "auction_market_day_sha256"):
            self.assertIn(key, binding)


class TestBoardStreak(unittest.TestCase):
    def test_statuses_parsing(self):
        cases = [
            ({"kpl_statuses_json": '["3连板"]'}, 3),
            ({"kpl_statuses_json": '["首板"]'}, 1),
            ({"kpl_statuses_json": '["2天2板"]'}, 2),
            ({"kpl_statuses_json": '["4连板"]'}, 4),
            ({"kpl_statuses_json": '["5连板"]'}, 5),
            ({"kpl_statuses_json": '["2天3板"]'}, None),
            ({"kpl_statuses_json": '["首板", "2连板"]'}, 2),
        ]
        for row, expect in cases:
            self.assertEqual(board_streak_from_event(row), expect, row)

    def test_ll_up_stat_fallback(self):
        cases = [
            ({"kpl_statuses_json": None, "ll_up_stat": "3/3"}, 3),
            ({"kpl_statuses_json": None, "ll_up_stat": "2/3"}, None),
            ({"kpl_statuses_json": None, "ll_up_stat": "3连板"}, None),
            ({"kpl_statuses_json": None, "ll_up_stat": None}, None),
        ]
        for row, expect in cases:
            self.assertEqual(board_streak_from_event(row), expect, row)

    def test_malformed_statuses(self):
        self.assertIsNone(board_streak_from_event(
            {"kpl_statuses_json": "not-json", "ll_up_stat": None}))
        self.assertIsNone(board_streak_from_event(
            {"kpl_statuses_json": '{"a": 1}', "ll_up_stat": None}))
        self.assertIsNone(board_streak_from_event(
            {"kpl_statuses_json": '["未知状态"]', "ll_up_stat": None}))


class TestLayerOf(unittest.TestCase):
    def test_layer_mapping(self):
        data = contract()
        cases = [(1, "L1"), (2, "L2"), (3, "L3"), (4, "L3"),
                 (5, None), (6, None), (None, None)]
        for streak, expect in cases:
            self.assertEqual(layer_of(streak, data), expect, streak)


class TestCandidatePoolEligibleV2(unittest.TestCase):
    def test_eligible_pass(self):
        ok, reasons = candidate_pool_eligible_v2(eligible_row(), contract())
        self.assertTrue(ok)
        self.assertEqual(reasons, [])

    def test_streak_rules(self):
        data = contract()
        for streak, reason in ((None, "board_streak_unparsed"),
                               (0, "board_streak_below_1"),
                               (5, "board_streak_gt_4")):
            ok, reasons = candidate_pool_eligible_v2(
                eligible_row(board_streak=streak), data)
            self.assertFalse(ok)
            self.assertIn(reason, reasons)

    def test_quality_gates(self):
        data = contract()
        ok, reasons = candidate_pool_eligible_v2(
            eligible_row(research_eligible_post_close=False), data)
        self.assertIn("not_research_eligible_post_close", reasons)
        ok, reasons = candidate_pool_eligible_v2(
            eligible_row(event_conflict=True), data)
        self.assertIn("event_conflict", reasons)
        ok, reasons = candidate_pool_eligible_v2(
            eligible_row(source_gap=True), data)
        self.assertIn("source_gap", reasons)

    def test_market_and_st(self):
        data = contract()
        ok, reasons = candidate_pool_eligible_v2(
            eligible_row(ts_code="300001.SZ"), data)
        self.assertIn("not_main_board", reasons)
        ok, reasons = candidate_pool_eligible_v2(
            eligible_row(name="*ST测试"), data)
        self.assertIn("st_excluded", reasons)

    def test_amount_listed_and_one_word(self):
        data = contract()
        ok, reasons = candidate_pool_eligible_v2(
            eligible_row(amount_yi=5.0), data)
        self.assertIn("amount_below_5_yi", reasons)
        ok, reasons = candidate_pool_eligible_v2(
            eligible_row(list_date="20250110"), data)
        self.assertIn("listed_below_60_days", reasons)
        ok, reasons = candidate_pool_eligible_v2(
            eligible_row(ll_first_time=93000.0), data)
        self.assertIn("one_word_board_open_instant", reasons)
        ok, reasons = candidate_pool_eligible_v2(
            eligible_row(ll_first_time=None), data)
        self.assertIn("first_limit_time_unreliable", reasons)
        ok, reasons = candidate_pool_eligible_v2(
            eligible_row(ll_zero_time_sentinel=True), data)
        self.assertIn("first_limit_time_unreliable", reasons)


def candidate_frame():
    rows = [
        {"trade_date": "20250116", "ts_code": "600001.SH", "name": "甲",
         "layer": "L1", "board_streak": 1, "amount_yi": 30.0,
         "excluded": False, "exclude_reasons": ""},
        {"trade_date": "20250116", "ts_code": "600002.SH", "name": "乙",
         "layer": "L1", "board_streak": 1, "amount_yi": 20.0,
         "excluded": False, "exclude_reasons": ""},
        {"trade_date": "20250116", "ts_code": "600003.SH", "name": "丙",
         "layer": "L1", "board_streak": 1, "amount_yi": 10.0,
         "excluded": False, "exclude_reasons": ""},
        {"trade_date": "20250116", "ts_code": "000001.SZ", "name": "丁",
         "layer": "L2", "board_streak": 2, "amount_yi": 15.0,
         "excluded": False, "exclude_reasons": ""},
        {"trade_date": "20250116", "ts_code": "000002.SZ", "name": "戊",
         "layer": "L2", "board_streak": 2, "amount_yi": 12.0,
         "excluded": False, "exclude_reasons": ""},
        {"trade_date": "20250117", "ts_code": "601001.SH", "name": "己",
         "layer": "L1", "board_streak": 1, "amount_yi": 40.0,
         "excluded": False, "exclude_reasons": ""},
    ]
    return pd.DataFrame(rows)


class TestRankAndCutPerLayer(unittest.TestCase):
    def test_top2_per_day_per_layer(self):
        data = contract()
        out = rank_and_cut_per_layer(candidate_frame(), data)
        top2 = out[out["is_top2"]]
        self.assertEqual(len(top2), 5)  # 20250116 L1×2 + L2×2 + 20250117 L1×1
        day_layer_counts = out[out["is_top2"]].groupby(
            ["trade_date", "layer"]).size().to_dict()
        self.assertEqual(day_layer_counts, {
            ("20250116", "L1"): 2, ("20250116", "L2"): 2,
            ("20250117", "L1"): 1,
        })

    def test_deterministic_order_by_amount(self):
        data = contract()
        out = rank_and_cut_per_layer(candidate_frame(), data)
        l1 = out[(out["trade_date"] == "20250116") & (out["layer"] == "L1")]
        self.assertEqual(
            l1.sort_values("rank_in_day")["ts_code"].tolist(),
            ["600001.SH", "600002.SH", "600003.SH"],
        )

    def test_excluded_not_ranked(self):
        data = contract()
        frame = candidate_frame()
        frame.loc[frame["ts_code"] == "600001.SH", "excluded"] = True
        frame.loc[frame["ts_code"] == "600001.SH", "exclude_reasons"] = "st_excluded"
        out = rank_and_cut_per_layer(frame, data)
        self.assertEqual(
            out.loc[out["ts_code"] == "600001.SH", "rank_in_day"].iloc[0], "")
        self.assertFalse(
            out.loc[out["ts_code"] == "600001.SH", "is_top2"].iloc[0])


if __name__ == "__main__":
    unittest.main()
