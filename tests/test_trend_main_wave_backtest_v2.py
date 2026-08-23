"""trend_main_wave_backtest_v2 离线纯函数测试（0 连库）。"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from trend_main_wave_backtest import prepare_price_frame  # noqa: E402
from trend_main_wave_backtest_v2 import (  # noqa: E402
    apply_regime_exit,
    build_regime_off,
    equity_from_weighted_daily,
    simulate_portfolio,
    trade_daily_map,
)

INFO = {"name": "测试股", "market": "主板", "list_date": "20200101"}


def make_frame(close: list[float] | np.ndarray) -> pd.DataFrame:
    close = np.asarray(close, dtype="float64")
    n = len(close)
    open_ = close.copy()
    high = close.copy()
    low = close.copy()
    pre_close = np.roll(close, 1)
    pre_close[0] = close[0]
    raw = pd.DataFrame({
        "trade_date": pd.date_range("2020-01-01", periods=n, freq="B").strftime("%Y%m%d").tolist(),
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "pre_close": pre_close,
        "adj_factor": np.ones(n),
        "amount": np.full(n, 3e5),
        "up_limit": np.full(n, 1e9),
        "down_limit": np.full(n, 0.0),
    })
    return prepare_price_frame(raw, INFO)


class BuildRegimeOffTest(unittest.TestCase):
    def test_ma60_and_state_down_detected(self) -> None:
        n = 120
        dates = pd.date_range("2020-01-01", periods=n, freq="B").strftime("%Y%m%d").tolist()
        close = np.linspace(100.0, 170.0, 70).tolist() + np.linspace(170.0, 50.0, 50).tolist()
        frame = pd.DataFrame({"trade_date": dates, "close": close})
        regimes = build_regime_off(frame)
        self.assertGreater(len(regimes["ma60"]), 0)
        self.assertGreater(len(regimes["state"]), 0)
        self.assertIn(dates[-1], regimes["ma60"])
        self.assertIn(dates[-1], regimes["state"])


class ApplyRegimeExitTest(unittest.TestCase):
    def test_force_exit_on_regime_down(self) -> None:
        frame = make_frame([100.0] * 10)
        dates = frame["trade_date"].tolist()
        base = {
            "entry_date": dates[1],
            "exit_date": dates[9],
            "entry_adj": 100.0,
            "gross_ret": 0.0,
            "duration_days": 8,
            "time_stop": True,
            "held_over": False,
        }
        out = apply_regime_exit(base, frame, frozenset({dates[5]}))
        self.assertTrue(out["regime_exit"])
        self.assertEqual(out["exit_date"], dates[5])
        self.assertEqual(out["duration_days"], 4)
        self.assertFalse(out["time_stop"])

    def test_no_change_without_regime_down(self) -> None:
        frame = make_frame([100.0] * 10)
        dates = frame["trade_date"].tolist()
        base = {
            "entry_date": dates[1],
            "exit_date": dates[9],
            "entry_adj": 100.0,
            "gross_ret": 0.0,
            "duration_days": 8,
            "time_stop": True,
            "held_over": False,
        }
        out = apply_regime_exit(base, frame, frozenset())
        self.assertFalse(out["regime_exit"])
        self.assertEqual(out["exit_date"], dates[9])


class TradeDailyMapTest(unittest.TestCase):
    def test_cost_on_entry_and_exit(self) -> None:
        frame = make_frame([100.0, 110.0, 121.0])
        dates = frame["trade_date"].tolist()
        trade = {"entry_date": dates[1], "exit_date": dates[2], "entry_adj": 110.0}
        daily = trade_daily_map(trade, frame, 0.0015)
        self.assertEqual(set(daily), {dates[1], dates[2]})
        self.assertAlmostEqual(daily[dates[1]], -0.0015, places=6)
        self.assertAlmostEqual(daily[dates[2]], 0.10 - 0.0015, places=6)


class EquityFromWeightedDailyTest(unittest.TestCase):
    def test_sum_and_max_dd(self) -> None:
        daily = {"d1": [0.01, -0.005], "d2": [0.02]}
        df, max_dd = equity_from_weighted_daily(daily)
        self.assertAlmostEqual(df["equity"].iloc[0], 1.005, places=6)
        self.assertAlmostEqual(df["equity"].iloc[1], 1.005 * 1.02, places=6)
        self.assertAlmostEqual(max_dd, 0.0, places=6)

    def test_single_day_drop(self) -> None:
        _, max_dd = equity_from_weighted_daily({"d1": [-0.5]})
        self.assertAlmostEqual(max_dd, -0.5, places=6)


class SimulatePortfolioTest(unittest.TestCase):
    def _entries(self) -> list[dict]:
        return [
            {
                "ts_code": "A", "t0": "20200101",
                "entry_date": "20200106", "exit_date": "20200110",
                "daily_map": {"20200106": 0.01, "20200107": 0.02,
                              "20200108": 0.0, "20200109": 0.0, "20200110": -0.01},
            },
            {
                "ts_code": "B", "t0": "20200102",
                "entry_date": "20200108", "exit_date": "20200114",
                "daily_map": {"20200108": 0.0, "20200109": 0.0, "20200110": 0.01,
                              "20200113": 0.0, "20200114": 0.02},
            },
        ]

    def test_cap1_skips_overlap(self) -> None:
        admitted, skipped, _, _ = simulate_portfolio(self._entries(), 1)
        self.assertEqual(len(admitted), 1)
        self.assertEqual(skipped, 1)

    def test_cap2_admits_both(self) -> None:
        admitted, skipped, _, _ = simulate_portfolio(self._entries(), 2)
        self.assertEqual(len(admitted), 2)
        self.assertEqual(skipped, 0)


if __name__ == "__main__":
    unittest.main()
