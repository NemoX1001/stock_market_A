"""S2-7 BC1 trades 预填工具离线测试（不连库）。

覆盖：prefill_trade_row 全部分支、gross/net 公式（open/up_limit−1，net −20bp）、
BC1 特征列透传、merge_existing 保留人工列、load_all_bc1_signals 聚合、
update_daily_log_prefill 回填 daily_log 人工列。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from fill_s2_7_trades import (  # noqa: E402
    COST_BPS,
    TRADES_COLUMNS,
    load_all_bc1_signals,
    merge_existing,
    prefill_trade_row,
    update_daily_log_prefill,
)


def base_signal(**overrides: object) -> dict:
    row = {
        "trade_date": "20260814",
        "ts_code": "601609.SH",
        "name": "金田股份",
        "layer": "L1",
        "board_streak": 1,
        "theme_leader": False,
        "up_limit": 10.95,
        "one_word_t_open": False,
        "theme_lead_share_delta": 0.02,
        "lg_imb": -0.1,
    }
    row.update(overrides)
    return row


class PrefillTradeRowTest(unittest.TestCase):
    def test_columns(self) -> None:
        row = prefill_trade_row(base_signal(), "20260817", 10.5, 10.8)
        self.assertEqual(list(row.keys()), TRADES_COLUMNS)

    def test_fill_at_or_below_limit_price(self) -> None:
        row = prefill_trade_row(base_signal(), "20260817", 10.5, 10.8)
        self.assertEqual(row["filled"], "1")
        self.assertEqual(row["exit_date"], "20260817")
        self.assertEqual(row["open_price"], "10.8")
        self.assertEqual(row["exit_price"], "10.8")
        self.assertEqual(row["selection"], "bc1")
        self.assertEqual(row["line"], "bc1")
        self.assertEqual(row["theme_lead_share_delta"], "0.02")
        self.assertEqual(row["lg_imb"], "-0.1")
        self.assertIn("低于挂单价", row["notes"])
        self.assertEqual(row["gross_return"], "-0.013699")
        self.assertEqual(row["net_return"], f"{-0.013699 - COST_BPS:.6f}")

    def test_fill_exact_limit_price(self) -> None:
        row = prefill_trade_row(base_signal(), "20260817", 10.95, 10.95)
        self.assertEqual(row["filled"], "1")
        self.assertEqual(row["gross_return"], "0.000000")

    def test_open_above_order_price_unfilled(self) -> None:
        row = prefill_trade_row(base_signal(), "20260817", 11.39, 11.39)
        self.assertEqual(row["filled"], "0")
        self.assertIn("高于挂单价", row["fill_reason"])
        self.assertEqual(row["gross_return"], "")
        self.assertEqual(row["net_return"], "")

    def test_one_word_unfillable(self) -> None:
        row = prefill_trade_row(
            base_signal(one_word_t_open=True), "20260817", 10.5, 10.8
        )
        self.assertEqual(row["filled"], "0")
        self.assertIn("一字板", row["fill_reason"])
        self.assertEqual(row["gross_return"], "")

    def test_auction_missing_pending_manual(self) -> None:
        row = prefill_trade_row(base_signal(), "20260817", None, 10.8)
        self.assertEqual(row["filled"], "")
        self.assertIn("竞价缺失", row["fill_reason"])
        self.assertEqual(row["gross_return"], "")

    def test_no_t1_trading_day_pending(self) -> None:
        row = prefill_trade_row(base_signal(), None, None, None)
        self.assertEqual(row["filled"], "")
        self.assertEqual(row["exit_date"], "")
        self.assertIn("无 T+1 交易日", row["fill_reason"])

    def test_no_up_limit(self) -> None:
        row = prefill_trade_row(
            base_signal(up_limit=None), "20260817", 10.5, 10.8
        )
        self.assertEqual(row["filled"], "")
        self.assertIn("无 T 日涨停价", row["fill_reason"])

    def test_theme_leader_bool_not_false_string(self) -> None:
        row = prefill_trade_row(
            base_signal(theme_leader=True), "20260817", 10.5, 10.8
        )
        self.assertEqual(row["theme_leader"], "1")


class MergeExistingTest(unittest.TestCase):
    def test_preserve_manual_columns(self) -> None:
        existing = pd.DataFrame([
            {"trade_date": "20260814", "ts_code": "601609.SH",
             "filled": "1", "fill_reason": "", "notes": "人工已复核"},
            {"trade_date": "20260728", "ts_code": "600775.SH",
             "filled": "0", "fill_reason": "人工否决", "notes": "9:25 观察"},
        ])
        new_rows = [
            prefill_trade_row(base_signal(), "20260817", 10.5, 10.8),
            prefill_trade_row(
                {"trade_date": "20260728", "ts_code": "600775.SH",
                 "name": "南京熊猫", "layer": "L2", "board_streak": 2,
                 "theme_leader": False, "up_limit": 10.35,
                 "one_word_t_open": False, "theme_lead_share_delta": 0.01,
                 "lg_imb": 0.2},
                "20260729", 9.9, 9.9,
            ),
        ]
        merged = merge_existing(existing, new_rows)
        by_key = {
            (str(r["trade_date"]), str(r["ts_code"])): r
            for r in merged.to_dict("records")
        }
        self.assertEqual(len(merged), 2)
        self.assertEqual(by_key[("20260814", "601609.SH")]["notes"], "人工已复核")
        self.assertEqual(by_key[("20260728", "600775.SH")]["fill_reason"], "人工否决")
        self.assertEqual(by_key[("20260728", "600775.SH")]["auction_price"], "9.9")


class LoadAllBc1SignalsTest(unittest.TestCase):
    CSV_HEADERS = (
        "trade_date,ts_code,name,layer,board_streak,theme_leader,up_limit,"
        "one_word_t_open,excluded,is_a1,is_bc1,theme_lead_share_delta,lg_imb,preview\n"
    )

    def test_aggregates_bc1_mask(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "T_20260814.csv").write_text(
                self.CSV_HEADERS
                + "20260814,601609.SH,金田,L1,1,0,10.95,0,0,1,1,0.02,-0.1,0\n"
                + "20260814,600001.SH,一字,L1,1,0,10.0,1,0,1,1,0.02,-0.1,0\n"
                + "20260814,600002.SH,非bc1,L1,1,0,10.2,0,0,1,0,-0.1,-0.2,0\n"
                + "20260814,600003.SH,预览,L1,1,0,10.3,0,0,1,1,0.03,-0.2,1\n",
                encoding="utf-8",
            )
            (directory / "T_20260728.csv").write_text(
                self.CSV_HEADERS
                + "20260728,600775.SH,熊猫,L2,2,0,10.35,0,0,1,1,0.03,0.0,0\n",
                encoding="utf-8",
            )
            signals = load_all_bc1_signals(directory)
            self.assertEqual(len(signals), 2)
            self.assertNotIn("600001.SH", set(signals["ts_code"]))
            self.assertNotIn("600002.SH", set(signals["ts_code"]))
            self.assertNotIn("600003.SH", set(signals["ts_code"]))
            self.assertFalse(bool(signals.iloc[0]["theme_leader"]))
            self.assertEqual(sorted(signals["trade_date"]),
                             ["20260728", "20260814"])


class UpdateDailyLogPrefillTest(unittest.TestCase):
    def test_fills_manual_columns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "daily_log.csv"
            log_path.write_text(
                "trade_date,selection,pool,eligible,a1,bc1,seal_med,sentiment,"
                "market_state,market_state_up,max_board_height,b_share_threshold,"
                "fillable,filled,exited,notes\n"
                "20260814,bc1,61,14,1,2,0.0662555,中,up,1,5,0.0161,,,,\n",
                encoding="utf-8",
            )
            trades = pd.DataFrame([
                {"trade_date": "20260814", "filled": "1", "open_price": "10.8"},
                {"trade_date": "20260814", "filled": "", "open_price": ""},
                {"trade_date": "20260813", "filled": "0", "open_price": "9.9"},
            ])
            update_daily_log_prefill(log_path, trades)
            log = pd.read_csv(log_path, dtype=str, keep_default_na=False)
            self.assertEqual(log.loc[0, "fillable"], "")
            self.assertEqual(log.loc[0, "filled"], "")
            self.assertEqual(log.loc[0, "exited"], "")
            self.assertIn("fill_s2_7_trades", log.loc[0, "notes"])

    def test_zero_signal_day_zeroes_manual_columns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "daily_log.csv"
            log_path.write_text(
                "trade_date,selection,pool,eligible,a1,bc1,seal_med,sentiment,"
                "market_state,market_state_up,max_board_height,b_share_threshold,"
                "fillable,filled,exited,notes\n"
                "20260814,bc1,61,14,1,0,0.0662555,中,up,1,5,0.0161,,,,\n",
                encoding="utf-8",
            )
            update_daily_log_prefill(log_path, pd.DataFrame())
            log = pd.read_csv(log_path, dtype=str, keep_default_na=False)
            self.assertEqual(log.loc[0, "fillable"], "0")
            self.assertEqual(log.loc[0, "filled"], "0")
            self.assertEqual(log.loc[0, "exited"], "0")
            self.assertIn("无 bc1 信号", log.loc[0, "notes"])


if __name__ == "__main__":
    unittest.main()
