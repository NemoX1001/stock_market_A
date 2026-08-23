"""trend_main_wave_backtest 离线纯函数测试（0 连库）。"""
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

from trend_main_wave_backtest import (  # noqa: E402
    FROZEN_THRESHOLDS,
    _deferred_exit_idx,
    apply_signal_filters,
    equity_curve,
    equity_daily,
    gate_eval,
    iter_price_frames,
    parse_label_true,
    prepare_price_frame,
    run_walk_forward,
    simulate_trade,
    trade_stats,
)

INFO = {"name": "测试股", "market": "主板", "list_date": "20200101"}


def make_frame(
    close: list[float] | np.ndarray,
    open_: list[float] | np.ndarray | None = None,
    up_limit: list[float] | np.ndarray | None = None,
    down_limit: list[float] | np.ndarray | None = None,
    adj_factor: list[float] | np.ndarray | None = None,
) -> pd.DataFrame:
    close = np.asarray(close, dtype="float64")
    n = len(close)
    open_ = close.copy() if open_ is None else np.asarray(open_, dtype="float64")
    high = np.maximum(open_, close)
    low = np.minimum(open_, close)
    pre_close = np.roll(close, 1)
    pre_close[0] = close[0]
    if adj_factor is None:
        adj_factor = np.ones(n)
    adj_factor = np.asarray(adj_factor, dtype="float64")
    if up_limit is None:
        up_limit = np.full(n, 1e9)
    up_limit = np.asarray(up_limit, dtype="float64")
    if down_limit is None:
        down_limit = np.full(n, 0.0)
    down_limit = np.asarray(down_limit, dtype="float64")
    raw = pd.DataFrame({
        "trade_date": pd.date_range("2020-01-01", periods=n, freq="B").strftime("%Y%m%d").tolist(),
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "pre_close": pre_close,
        "adj_factor": adj_factor,
        "amount": np.full(n, 3e5),
        "up_limit": up_limit,
        "down_limit": down_limit,
    })
    return prepare_price_frame(raw, INFO)


class ApplySignalFiltersTest(unittest.TestCase):
    def test_freezes_thresholds(self) -> None:
        df = pd.DataFrame({
            "ts_code": ["a", "b", "c"],
            "t0": ["20200101", "20200102", "20200103"],
            "prior_base_days": [9.0, 8.0, 12.0],
            "volume_ratio": [1.70, 1.80, 1.60],
            "industry_ret20_spread": [0.068, 0.05, 0.10],
            "market_state": ["up", "up", "range"],
        })
        out = apply_signal_filters(df, FROZEN_THRESHOLDS)
        self.assertEqual(out["ts_code"].tolist(), ["a"])


class ParseLabelTrueTest(unittest.TestCase):
    def test_false_string_is_not_true(self) -> None:
        out = parse_label_true(pd.Series(["false", "true", "interior"]))
        self.assertEqual(out.tolist(), [False, True, False])


class PreparePriceFrameTest(unittest.TestCase):
    def test_adj_close_and_ffill(self) -> None:
        frame = make_frame([10.0, 11.0], adj_factor=[2.0, 2.0])
        self.assertAlmostEqual(frame["adj_close"].iloc[1], 22.0)
        self.assertAlmostEqual(frame["adj_close_ffill"].iloc[1], 22.0)


class DeferredExitTest(unittest.TestCase):
    def test_sellable_next_day(self) -> None:
        close = np.array([9.0, 10.0, 10.5])
        down_limit = np.array([9.0, 9.0, 9.0])
        adj = np.ones(3)
        idx, held = _deferred_exit_idx(0, 2, close, down_limit, adj, 0.01, 5)
        self.assertEqual(idx, 1)
        self.assertFalse(held)

    def test_limit_down_deferred_and_held_over(self) -> None:
        close = np.array([9.0, 9.0, 9.0, 9.0, 9.0, 9.0, 10.0])
        down_limit = np.array([9.0] * 7)
        adj = np.ones(7)
        idx, held = _deferred_exit_idx(0, 6, close, down_limit, adj, 0.01, 5)
        self.assertEqual(idx, 5)
        self.assertTrue(held)


class SimulateTradeTest(unittest.TestCase):
    def test_trailing_stop_takes_15pct_drawdown(self) -> None:
        close = [100.0, 100.0] + [110.0, 120.0, 130.0, 140.0, 150.0,
                                  160.0, 170.0, 180.0, 190.0, 200.0] + \
                [200.0, 200.0, 200.0, 200.0, 200.0, 169.0]
        frame = make_frame(close)
        t0 = str(frame["trade_date"].iloc[0])
        trade = simulate_trade("000001.SZ", frame, t0, "trail15")
        self.assertIsNotNone(trade)
        self.assertAlmostEqual(trade["gross_ret"], 169.0 / 100.0 - 1.0, places=6)
        self.assertEqual(trade["exit_date"], str(frame["trade_date"].iloc[-1]))
        self.assertFalse(trade["time_stop"])

    def test_time_stop_when_no_drawdown(self) -> None:
        close = [100.0] * 20
        frame = make_frame(close)
        t0 = str(frame["trade_date"].iloc[0])
        trade = simulate_trade("000001.SZ", frame, t0, "trail15")
        self.assertIsNotNone(trade)
        self.assertTrue(trade["time_stop"])
        self.assertEqual(trade["duration_days"], len(frame) - 2)

    def test_one_word_limit_up_not_buyable(self) -> None:
        close = [10.0] * 5
        up_limit = [1e9, 10.0, 1e9, 1e9, 1e9]
        frame = make_frame(close, up_limit=up_limit)
        t0 = str(frame["trade_date"].iloc[0])
        self.assertIsNone(simulate_trade("000001.SZ", frame, t0, "trail15"))

    def test_missing_adj_factor_skips(self) -> None:
        close = [10.0] * 5
        adj = [1.0, np.nan, 1.0, 1.0, 1.0]
        frame = make_frame(close, adj_factor=adj)
        t0 = str(frame["trade_date"].iloc[0])
        self.assertIsNone(simulate_trade("000001.SZ", frame, t0, "trail15"))

    def test_unknown_t0_returns_none(self) -> None:
        frame = make_frame([10.0] * 5)
        self.assertIsNone(simulate_trade("000001.SZ", frame, "19990101", "trail15"))


class TradeStatsTest(unittest.TestCase):
    def test_net_ret_and_ratios(self) -> None:
        trades = [
            {"gross_ret": 0.10, "duration_days": 20},
            {"gross_ret": -0.05, "duration_days": 5},
            {"gross_ret": 0.20, "duration_days": 40},
        ]
        stats = trade_stats(trades, 0.0015)
        self.assertAlmostEqual(stats["mean_net"], (0.10 + -0.05 + 0.20) / 3 - 0.003, places=6)
        self.assertAlmostEqual(stats["median_duration"], 20.0)
        self.assertAlmostEqual(stats["win_rate"], 2 / 3, places=6)
        self.assertGreater(stats["pf"], 1.0)
        self.assertIsNotNone(stats["payoff"])

    def test_empty(self) -> None:
        self.assertEqual(trade_stats([], 0.0015), {"n": 0})


class EquityTest(unittest.TestCase):
    def _frame_and_trade(self) -> tuple[dict[str, pd.DataFrame], dict]:
        frame = make_frame([100.0, 110.0, 121.0])
        dates = frame["trade_date"].tolist()
        trade = {
            "ts_code": "000001.SZ",
            "entry_date": dates[1],
            "exit_date": dates[2],
            "entry_adj": 110.0,
        }
        return {"000001.SZ": frame}, trade

    def test_equity_daily_applies_cost(self) -> None:
        frames, trade = self._frame_and_trade()
        df = equity_daily([trade], frames, 0.0015)
        self.assertEqual(len(df), 2)
        self.assertAlmostEqual(df["daily_ret"].iloc[0], -0.0015, places=6)
        self.assertAlmostEqual(df["daily_ret"].iloc[1], 0.10 - 0.0015, places=6)

    def test_equity_curve_max_dd(self) -> None:
        frames, trade = self._frame_and_trade()
        equity, max_dd = equity_curve([trade], frames, 0.0015)
        self.assertEqual(equity[0], 1.0)
        self.assertAlmostEqual(max_dd, -0.0015, places=6)
        equity0, max_dd0 = equity_curve([trade], frames, 0.0)
        self.assertAlmostEqual(max_dd0, 0.0, places=6)


class GateEvalTest(unittest.TestCase):
    def test_all_pass_with_calendar(self) -> None:
        stats = {
            "n": 150, "mean_net": 0.02, "pf": 1.5, "payoff": 1.5,
            "median_duration": 25.0,
        }
        trades = [{"entry_date": f"{y}0101"} for y in (2015, 2016, 2017)]
        gates = gate_eval(stats, -0.20, trades)
        self.assertTrue(all(gates[k] for k in ("e1", "e2", "e3", "e4", "e5", "e6")))

    def test_empty(self) -> None:
        gates = gate_eval({"n": 0}, 0.0, [])
        self.assertFalse(gates["e1"])
        self.assertFalse(gates["e6"])


class RunWalkForwardTest(unittest.TestCase):
    def test_p1_filtered_and_oos_years_only(self) -> None:
        rows = []
        for i in range(60):
            rows.append({
                "t0": f"2013{1000+i:04d}",
                "label": "true",
                "amount_ma20_yi": 3.0,
                "prior_base_days": 10.0,
                "volume_ratio": 1.8,
                "industry_ret20_spread": 0.03,
                "market_state": "up",
            })
        # 非 P1 的“陷阱”锚，若误纳入训练会拉低 true_rate
        rows.append({
            "t0": "20140101", "label": "false", "amount_ma20_yi": 0.5,
            "prior_base_days": 50.0, "volume_ratio": 2.5,
            "industry_ret20_spread": 0.01, "market_state": "up",
        })
        for i in range(5):
            rows.append({
                "t0": f"2015{1000+i:04d}",
                "label": "true",
                "amount_ma20_yi": 3.0,
                "prior_base_days": 10.0,
                "volume_ratio": 1.8,
                "industry_ret20_spread": 0.03,
                "market_state": "up",
            })
        features = pd.DataFrame(rows)
        features["year"] = features["t0"].astype(str).str[:4]
        features["label_true"] = features["label"].astype(bool)
        out = run_walk_forward(features, first_oos_year=2015)
        self.assertEqual(set(out), {2015})
        self.assertTrue((out[2015]["amount_ma20_yi"] >= 2.0).all())
        self.assertEqual(len(out[2015]), 5)


class _FakeResult:
    def __init__(self, rows) -> None:
        self.rows = list(rows)
        self.pos = 0

    def fetchmany(self, size: int):
        chunk = self.rows[self.pos:self.pos + size]
        self.pos += size
        return chunk


class _FakeConn:
    def __init__(self, rows) -> None:
        self.rows = rows

    def execution_options(self, **kwargs):
        return self

    def execute(self, sql, params):
        return _FakeResult(self.rows)


class IterPriceFramesTest(unittest.TestCase):
    def test_groups_across_batch_boundaries(self) -> None:
        cols = ["ts_code", "trade_date", "open", "high", "low", "close",
                "pre_close", "adj_factor", "amount", "up_limit", "down_limit"]
        rows = []
        for code, n in (("A", 3), ("B", 2), ("C", 4)):
            for i in range(n):
                rows.append(tuple(
                    [code, f"2020010{i+1}", 10.0, 10.0, 10.0, 10.0,
                     10.0, 1.0, 100.0, 11.0, 9.0]
                ))
        out = list(iter_price_frames(_FakeConn(rows), "20030101", "99991231", batch_size=3))
        self.assertEqual([c for c, _ in out], ["A", "B", "C"])
        self.assertEqual([len(f) for _, f in out], [3, 2, 4])


if __name__ == "__main__":
    unittest.main()
