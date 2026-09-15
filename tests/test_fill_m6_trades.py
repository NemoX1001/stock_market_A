"""M6 trades 预填工具离线测试（不连库）。

覆盖：prefill_trade_row 全部分支（一字板/竞价低于挂单价/竞价缺失/无 T+1/
无涨停价/开盘高于挂单价）、gross/net 公式（open/up_limit−1，net −20bp）、
merge_existing 保留人工列、main_signal_mask 主口径、line_metrics 聚合。
"""
from __future__ import annotations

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

from fill_m6_trades import (  # noqa: E402
    COST_BPS,
    TRADES_COLUMNS,
    line_metrics,
    main_signal_mask,
    merge_existing,
    non_preview_signal_mask,
    prefill_trade_row,
    selection_mask,
)


def base_signal(**overrides: object) -> dict:
    row = {
        "trade_date": "20260728",
        "ts_code": "600775.SH",
        "name": "南京熊猫",
        "layer": "L2",
        "theme_leader": True,
        "overheat": False,
        "market_state_up": False,
        "up_limit": 10.35,
        "is_sel_f4": True,
        "one_word_t_open": False,
    }
    row.update(overrides)
    return row


class PrefillTradeRowTest(unittest.TestCase):
    def test_columns(self) -> None:
        row = prefill_trade_row(base_signal(), "20260729", 9.9, 9.9)
        self.assertEqual(list(row.keys()), TRADES_COLUMNS)

    def test_fill_at_or_below_limit_price(self) -> None:
        row = prefill_trade_row(base_signal(), "20260729", 9.9, 9.9)
        self.assertEqual(row["filled"], "1")
        self.assertEqual(row["exit_date"], "20260729")
        self.assertEqual(row["open_price"], "9.9")
        self.assertIn("低于挂单价", row["notes"])
        self.assertIn("预案：竞价≤挂单价，按挂单价买入", row["notes"])
        # gross = 9.9 / 10.35 - 1
        self.assertEqual(row["gross_return"], "-0.043478")
        self.assertEqual(
            row["net_return"], f"{-0.043478 - COST_BPS:.6f}"
        )

    def test_fill_exact_limit_price(self) -> None:
        row = prefill_trade_row(base_signal(), "20260729", 10.35, 10.35)
        self.assertEqual(row["filled"], "1")
        self.assertEqual(row["gross_return"], "0.000000")
        self.assertNotIn("低于挂单价", row["notes"])

    def test_open_above_order_price_unfilled(self) -> None:
        row = prefill_trade_row(base_signal(), "20260729", 11.39, 11.39)
        self.assertEqual(row["filled"], "0")
        self.assertIn("高于挂单价", row["fill_reason"])
        self.assertIn("预案：不追价", row["notes"])
        self.assertEqual(row["gross_return"], "")
        self.assertEqual(row["net_return"], "")

    def test_one_word_t_open_unfillable(self) -> None:
        row = prefill_trade_row(
            base_signal(one_word_t_open=True), "20260729", 9.9, 9.9
        )
        self.assertEqual(row["filled"], "0")
        self.assertIn("一字板", row["fill_reason"])
        self.assertIn("预案：一字板不追价", row["notes"])

    def test_missing_auction_pending(self) -> None:
        row = prefill_trade_row(base_signal(), "20260729", None, 9.9)
        self.assertEqual(row["filled"], "")
        self.assertIn("竞价缺失", row["fill_reason"])
        self.assertIn("预案：9:25 记录竞价后按分支复核", row["notes"])
        self.assertEqual(row["gross_return"], "")

    def test_missing_auction_assume_filled(self) -> None:
        row = prefill_trade_row(
            base_signal(), "20260729", None, 9.9,
            auction_missing_filled=True,
        )
        self.assertEqual(row["filled"], "1")
        self.assertEqual(row["exit_date"], "20260729")
        self.assertEqual(row["open_price"], "9.9")
        self.assertIn("按默认规则", row["fill_reason"])
        self.assertIn("默认成交规则", row["notes"])
        # gross = 9.9 / 10.35 - 1，与真实竞价口径同公式
        self.assertEqual(row["gross_return"], "-0.043478")
        self.assertEqual(
            row["net_return"], f"{-0.043478 - COST_BPS:.6f}"
        )

    def test_missing_auction_assume_filled_one_word_excluded(self) -> None:
        row = prefill_trade_row(
            base_signal(one_word_t_open=True), "20260729", None, 9.9,
            auction_missing_filled=True,
        )
        self.assertEqual(row["filled"], "0")
        self.assertIn("一字板", row["fill_reason"])
        self.assertEqual(row["gross_return"], "")
        self.assertEqual(row["net_return"], "")

    def test_no_t1_trading_day_pending(self) -> None:
        row = prefill_trade_row(base_signal(), None, None, None)
        self.assertEqual(row["filled"], "")
        self.assertEqual(row["exit_date"], "")
        self.assertIn("无 T+1 交易日", row["fill_reason"])

    def test_no_up_limit(self) -> None:
        row = prefill_trade_row(
            base_signal(up_limit=None), "20260729", 9.9, 9.9
        )
        self.assertEqual(row["filled"], "")
        self.assertIn("无 T 日涨停价", row["fill_reason"])

    def test_signal_derived_fields(self) -> None:
        row = prefill_trade_row(base_signal(), "20260729", 9.9, 9.9)
        self.assertEqual(row["signal_date"], "20260728")
        self.assertEqual(row["ts_code"], "600775.SH")
        self.assertEqual(row["name"], "南京熊猫")
        self.assertEqual(row["layer"], "L2")
        self.assertEqual(row["theme_leader"], "1")
        self.assertEqual(row["overheat"], "0")
        self.assertEqual(row["market_state_up"], "0")
        self.assertEqual(row["up_limit"], "10.35")
        self.assertEqual(row["is_sel_f4"], "1")


class MergeExistingTest(unittest.TestCase):
    def test_keeps_manual_fields_and_rebuilds_derived(self) -> None:
        existing = pd.DataFrame([{
            "signal_date": "20260728",
            "ts_code": "600775.SH",
            "name": "旧名",
            "layer": "L1",
            "theme_leader": "0",
            "overheat": "0",
            "market_state_up": "0",
            "up_limit": "9.99",
            "is_sel_f4": "0",
            "auction_price": "9.90",
            "filled": "1",
            "fill_reason": "",
            "exit_date": "20260729",
            "open_price": "9.90",
            "gross_return": "0.000000",
            "net_return": "-0.002000",
            "notes": "人工备注",
        }])
        new = prefill_trade_row(base_signal(), "20260729", 9.9, 9.9)
        merged = merge_existing(existing, [new])
        self.assertEqual(len(merged), 1)
        row = merged.iloc[0].to_dict()
        self.assertEqual(row["filled"], "1")
        self.assertEqual(row["notes"], "人工备注")
        self.assertEqual(row["layer"], "L2")
        self.assertEqual(row["up_limit"], "10.35")
        self.assertEqual(row["gross_return"], "-0.043478")

    def test_sorted_and_empty_existing(self) -> None:
        merged = merge_existing(
            pd.DataFrame(), [prefill_trade_row(base_signal(), None, None, None)]
        )
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged.iloc[0]["ts_code"], "600775.SH")


class MergeExistingPreserveTest(unittest.TestCase):
    def test_preserves_foreign_history_rows(self) -> None:
        # 旧判定线（v1）历史行不在本次重建集合中时，必须原样保留（只增不删）。
        existing = pd.DataFrame([
            {
                "signal_date": "20260728", "ts_code": "600775.SH",
                "name": "南京熊猫", "layer": "L2", "theme_leader": "1",
                "overheat": "0", "market_state_up": "0", "up_limit": "10.35",
                "is_sel_f4": "1", "auction_price": "9.9", "filled": "1",
                "fill_reason": "", "exit_date": "20260729", "open_price": "9.9",
                "gross_return": "-0.043478", "net_return": "-0.045478",
                "notes": "预填自 DB，9:25 人工复核",
            }
        ])
        new_row = prefill_trade_row(
            base_signal(trade_date="20260817"), None, None, None
        )
        merged = merge_existing(existing, [new_row])
        self.assertEqual(len(merged), 2)
        keys = set(zip(merged["signal_date"], merged["ts_code"]))
        self.assertIn(("20260728", "600775.SH"), keys)
        kept = merged[
            (merged["signal_date"] == "20260728")
            & (merged["ts_code"] == "600775.SH")
        ].iloc[0]
        self.assertEqual(kept["auction_price"], "9.9")
        self.assertEqual(kept["filled"], "1")
        self.assertEqual(kept["net_return"], "-0.045478")


class MainSignalMaskTest(unittest.TestCase):
    def test_main_signal_predicate(self) -> None:
        frame = pd.DataFrame([
            {"excluded": False, "theme_leader": True,
             "overheat": False, "market_state_up": False},
            {"excluded": True, "theme_leader": True,
             "overheat": False, "market_state_up": False},
            {"excluded": False, "theme_leader": False,
             "overheat": False, "market_state_up": False},
            {"excluded": False, "theme_leader": True,
             "overheat": True, "market_state_up": False},
            {"excluded": False, "theme_leader": True,
             "overheat": False, "market_state_up": True},
        ])
        mask = main_signal_mask(frame)
        self.assertEqual(list(mask), [True, False, False, False, False])


class FormalSelectionMaskTest(unittest.TestCase):
    def test_default_v2_excludes_legacy_and_preview_rows(self) -> None:
        frame = pd.DataFrame([
            {"excluded": False, "theme_leader": True, "overheat": False,
             "market_state_up": False, "is_sel_f4": True, "layer": "L1",
             "preview": "False"},
            {"excluded": False, "theme_leader": True, "overheat": False,
             "market_state_up": False, "is_sel_f4": False, "layer": "L1",
             "preview": "False"},
            {"excluded": False, "theme_leader": True, "overheat": False,
             "market_state_up": False, "is_sel_f4": True, "layer": "L1",
             "preview": "True"},
        ])
        mask = (
            non_preview_signal_mask(frame)
            & selection_mask(frame, "main_l1_f4")
        )
        self.assertEqual(list(mask), [True, False, False])


class LineMetricsTest(unittest.TestCase):
    def test_empty(self) -> None:
        metrics = line_metrics([])
        self.assertEqual(metrics["n"], 0)
        self.assertIsNone(metrics["pf"])

    def test_metrics(self) -> None:
        metrics = line_metrics([0.05, -0.02, 0.01])
        self.assertEqual(metrics["n"], 3)
        self.assertAlmostEqual(metrics["mean"], 0.013333, places=6)
        self.assertAlmostEqual(metrics["win_rate"], 2 / 3, places=6)
        self.assertAlmostEqual(metrics["pf"], 0.06 / 0.02, places=6)
        self.assertAlmostEqual(metrics["profit_loss_ratio"], 1.5, places=6)


if __name__ == "__main__":
    unittest.main()
