"""M6 进度汇报工具离线测试（纯本地文件，不连库）。"""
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

from m6_progress_report import compute_progress  # noqa: E402


def _daily_log(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def _trades(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def _signals(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def _write(tmp: Path, daily: list[dict], trades: list[dict],
           signals: list[dict]) -> Path:
    m6 = tmp / "m6"
    (m6 / "signals").mkdir(parents=True, exist_ok=True)
    pd.DataFrame(daily).to_csv(m6 / "daily_log.csv", index=False)
    if trades:
        pd.DataFrame(trades).to_csv(m6 / "trades.csv", index=False)
    if signals:
        dates = sorted({r["trade_date"] for r in signals})
        for date in dates:
            sub = [r for r in signals if r["trade_date"] == date]
            pd.DataFrame(sub).to_csv(m6 / "signals" / f"T_{date}.csv", index=False)
    return m6


class ComputeProgressTest(unittest.TestCase):
    def test_excludes_preview_days_and_non_v2_trades(self) -> None:
        daily = [
            {"trade_date": "20260816", "signals": 1, "signals_sel_f4": 1},
            {"trade_date": "20260817", "signals": 1, "signals_sel_f4": 1},
            {"trade_date": "20260818", "signals": 1, "signals_sel_f4": 1},
        ]
        trades = [
            {"signal_date": "20260816", "ts_code": "OLD.SZ", "filled": 1,
             "up_limit": 10.0, "open_price": 11.0, "net_return": 0.1},
            {"signal_date": "20260817", "ts_code": "PREVIEW.SZ", "filled": 1,
             "up_limit": 10.0, "open_price": 11.0, "net_return": 0.1},
            {"signal_date": "20260818", "ts_code": "LEGACY.SZ", "filled": 1,
             "up_limit": 10.0, "open_price": 11.0, "net_return": 0.1},
            {"signal_date": "20260818", "ts_code": "V2.SZ", "filled": 1,
             "up_limit": 10.0, "open_price": 9.0, "net_return": -0.1},
            {"signal_date": "20260818", "ts_code": "V2B.SZ", "filled": 1,
             "up_limit": 10.0, "open_price": 9.5, "net_return": -0.05},
        ]
        base = {
            "excluded": False, "theme_leader": True, "overheat": False,
            "market_state_up": False, "is_sel_f4": True, "layer": "L1",
            "is_signal": True, "low_pos_weak": False,
        }
        signals = [
            {**base, "trade_date": "20260816", "ts_code": "OLD.SZ", "preview": 0},
            {**base, "trade_date": "20260817", "ts_code": "PREVIEW.SZ", "preview": 1},
            {**base, "trade_date": "20260818", "ts_code": "LEGACY.SZ",
             "preview": 0, "is_sel_f4": False},
            {**base, "trade_date": "20260818", "ts_code": "V2.SZ", "preview": 0},
            {**base, "trade_date": "20260818", "ts_code": "V2B.SZ", "preview": 0},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            m6 = _write(Path(tmp), daily, trades, signals)
            p = compute_progress(m6)
        self.assertEqual(p["first_day"], "20260818")
        self.assertEqual(p["n_days"], 1)
        self.assertEqual(p["n_filled"], 2)
        self.assertEqual(p["n_exited"], 2)
        self.assertAlmostEqual(p["stats"]["mean"], -0.075)

    def test_basic_counts_and_metrics(self) -> None:
        daily = [
            {"trade_date": "20260817", "signals": 1, "signals_sel_f4": 1},
            {"trade_date": "20260818", "signals": 0, "signals_sel_f4": 0},
            {"trade_date": "20260819", "signals": 1, "signals_sel_f4": 1},
        ]
        trades = [
            {"signal_date": "20260817", "ts_code": "A.SZ", "filled": 1,
             "up_limit": 10.0, "open_price": 10.5, "net_return": 0.02},
            {"signal_date": "20260819", "ts_code": "B.SZ", "filled": 1,
             "up_limit": 10.0, "open_price": 9.5, "net_return": -0.03},
            {"signal_date": "20260819", "ts_code": "C.SZ", "filled": 0,
             "up_limit": 10.0, "open_price": 10.8, "net_return": None},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            m6 = _write(Path(tmp), daily, trades, [])
            p = compute_progress(m6)
        self.assertEqual(p["n_days"], 3)
        self.assertEqual(p["calendar_months"], 1)
        self.assertEqual(p["n_signals"], 2)
        self.assertEqual(p["n_air"], 1)
        self.assertEqual(p["n_filled"], 2)
        self.assertEqual(p["n_exited"], 2)
        self.assertAlmostEqual(p["fill_rate"], 1.0)
        stats = p["stats"]
        self.assertAlmostEqual(stats["mean"], -0.005)
        self.assertAlmostEqual(stats["win_rate"], 0.5)
        self.assertAlmostEqual(stats["profit_factor"], 2 / 3)
        self.assertAlmostEqual(stats["max_drawdown"], -0.03)  # 先盈 0.02 再亏 0.03
        self.assertEqual(p["passed"], 1)  # 仅 e4；e5/e6 样本不足
        self.assertEqual(
            [name for name, ok in p["gates"] if ok],
            ["e4 回撤>=-30%"],
        )

    def test_g6_flags_and_low_pos(self) -> None:
        daily = [
            {"trade_date": "20260817", "signals": 2, "signals_sel_f4": 2},
        ]
        trades = [
            {"signal_date": "20260817", "ts_code": "A.SZ", "filled": 1,
             "up_limit": 10.0, "open_price": 9.0, "net_return": -0.1},
        ]
        signals = [
            {"trade_date": "20260817", "ts_code": "A.SZ",
             "is_signal": True, "low_pos_weak": True},
            {"trade_date": "20260817", "ts_code": "B.SZ",
             "is_signal": False, "low_pos_weak": True},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            m6 = _write(Path(tmp), daily, trades, signals)
            p = compute_progress(m6)
        self.assertEqual(p["fill_rate"], 0.5)
        self.assertTrue(any("成交率偏差" in f for f in p["g6_flags"]))
        self.assertTrue(any(">1%" in f for f in p["g6_flags"]))
        self.assertEqual(p["low_pos_total"], 2)
        self.assertEqual(p["low_pos_sig"], 1)

    def test_missing_daily_log_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError):
                compute_progress(Path(tmp) / "m6")

    def test_empty_trades_shows_insufficient(self) -> None:
        daily = [
            {"trade_date": "20260817", "signals": 0, "signals_sel_f4": 0},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            m6 = _write(Path(tmp), daily, [], [])
            p = compute_progress(m6)
        self.assertEqual(p["n_filled"], 0)
        self.assertEqual(p["stats"]["n"], 0)
        self.assertIsNone(p["fill_rate"])


if __name__ == "__main__":
    unittest.main()
