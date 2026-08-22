"""trend_main_wave_annotator 离线纯函数测试（0 连库）。"""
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

from trend_main_wave_annotator import (  # noqa: E402
    ATTEMPT_COLUMNS,
    VARIANT_PARAMS,
    WAVE_COLUMNS,
    build_market_state,
    build_summary,
    hash_series,
    label_stock,
    prepare_stock_frame,
)

INFO = {"name": "测试股", "market": "主板", "list_date": "20200101"}
ANALYSIS_START = "20200101"


def make_frame(p: list[float] | np.ndarray, amount: float = 100000.0) -> pd.DataFrame:
    n = len(p)
    dates = pd.date_range("2020-01-01", periods=n, freq="B").strftime("%Y%m%d").tolist()
    return pd.DataFrame({
        "trade_date": dates,
        "adj_close": np.asarray(p, dtype="float64"),
        "amount": np.full(n, amount, dtype="float64"),
    })


class LabelStockW1Test(unittest.TestCase):
    def test_confirms_one_wave_and_suppresses_interior_anchors(self) -> None:
        n = 400
        p = np.full(n, 10.0)
        p[250] = 10.1
        for i in range(251, 311):
            p[i] = 10.1 * (1.01 ** (i - 250))
        peak = p[310]
        p[311:] = peak * 0.8
        waves, attempts = label_stock(
            "000001.SZ", make_frame(p), VARIANT_PARAMS["w1"],
            ANALYSIS_START, {}, INFO,
        )
        self.assertEqual(len(waves), 1)
        self.assertEqual(len(attempts), 61)
        wave = waves[0]
        self.assertEqual(wave["duration_days"], 60)
        self.assertAlmostEqual(wave["peak_ret"], 1.01 ** 60 - 1.0, places=6)
        self.assertEqual(wave["max_dd_peak"], 0.0)
        self.assertFalse(wave["exit_time_stop"])
        self.assertEqual(wave["amount_ma20_yi"], 1.0)
        self.assertEqual(wave["prior_base_days"], 250)
        self.assertFalse(attempts[0]["inside_wave"])
        self.assertTrue(all(a["inside_wave"] for a in attempts[1:]))
        self.assertTrue(all(a["wave_id"] == wave["wave_id"] for a in attempts[1:]))


class LabelStockFalseBreakoutTest(unittest.TestCase):
    def test_no_wave_when_no_follow_through(self) -> None:
        n = 400
        p = np.full(n, 10.0)
        p[250] = 10.1
        p[251:] = 9.5
        waves, attempts = label_stock(
            "000001.SZ", make_frame(p), VARIANT_PARAMS["w1"],
            ANALYSIS_START, {}, INFO,
        )
        self.assertEqual(waves, [])
        self.assertEqual(len(attempts), 1)
        self.assertFalse(attempts[0]["hit_target"])
        self.assertFalse(attempts[0]["inside_wave"])
        self.assertEqual(attempts[0]["wave_id"], "")


class LabelStockDrawdownFilterTest(unittest.TestCase):
    def test_drawdown_before_peak_blocks_wave(self) -> None:
        n = 400
        p = np.full(n, 10.0)
        p[250] = 10.1
        p[251] = 14.2  # +40.6%
        p[252] = 14.2 * 0.8  # -20% from running peak
        for i in range(253, 311):
            p[i] = 11.5 + (16.0 - 11.5) * (i - 253) / 57.0
        p[311:] = 16.0
        waves, attempts = label_stock(
            "000001.SZ", make_frame(p), VARIANT_PARAMS["w1"],
            ANALYSIS_START, {}, INFO,
        )
        self.assertEqual(waves, [])
        self.assertTrue(attempts[0]["hit_target"])
        self.assertAlmostEqual(attempts[0]["max_dd_peak"], -0.20, places=5)


class LabelStockFastStartTest(unittest.TestCase):
    def test_s2_requires_fast_start_but_w1_does_not(self) -> None:
        n = 400
        p = np.full(n, 10.0)
        p[250] = 10.1
        for i in range(251, 311):
            p[i] = 10.1 * (1.006 ** (i - 250))
        p[311:] = p[310]
        frame = make_frame(p)
        w1_waves, _ = label_stock(
            "000001.SZ", frame, VARIANT_PARAMS["w1"],
            ANALYSIS_START, {}, INFO,
        )
        s2_waves, s2_attempts = label_stock(
            "000001.SZ", frame, VARIANT_PARAMS["s2"],
            ANALYSIS_START, {}, INFO,
        )
        self.assertEqual(len(w1_waves), 1)
        self.assertEqual(s2_waves, [])
        self.assertFalse(s2_attempts[0]["fast_start_hit"])


class LabelStockMissingAdjExitTest(unittest.TestCase):
    def test_end_truncates_at_first_missing_adj(self) -> None:
        n = 400
        p = np.full(n, 10.0)
        p[250] = 10.1
        for i in range(251, 311):
            p[i] = 10.1 * (1.01 ** (i - 250))
        p[311:] = np.nan
        waves, _ = label_stock(
            "000001.SZ", make_frame(p), VARIANT_PARAMS["w1"],
            ANALYSIS_START, {}, INFO,
        )
        self.assertEqual(len(waves), 1)
        wave = waves[0]
        self.assertTrue(wave["exit_time_stop"])
        self.assertFalse(np.isnan(wave["end_close"]))
        self.assertAlmostEqual(wave["ret_to_end"], wave["peak_ret"], places=6)


class LabelStockLookbackGapTest(unittest.TestCase):
    def test_single_missing_adj_in_lookback_does_not_kill_anchors(self) -> None:
        n = 400
        p = np.full(n, 10.0)
        p[250] = np.nan
        for i in range(251, n):
            p[i] = 10.0 * (1.01 ** (i - 250))
        frame = make_frame(p)
        waves, attempts = label_stock(
            "000001.SZ", frame, VARIANT_PARAMS["w1"],
            ANALYSIS_START, {}, INFO,
        )
        expected_t0 = frame["trade_date"].iloc[251]
        self.assertGreater(len(attempts), 0)
        self.assertEqual(attempts[0]["t0"], expected_t0)
        self.assertEqual(len(waves), 1)
        self.assertEqual(waves[0]["t0"], expected_t0)


class BuildMarketStateTest(unittest.TestCase):
    def test_thresholds(self) -> None:
        dates = pd.date_range("2020-01-01", periods=30, freq="B").strftime("%Y%m%d").tolist()
        close = [100.0 + i * 0.2 for i in range(30)]
        close[25] = 95.0  # 拉低 cum20 到 down
        frame = pd.DataFrame({"trade_date": dates, "close": close})
        state = build_market_state(frame)
        self.assertEqual(state[dates[0]], "unknown")
        self.assertEqual(state[dates[25]], "down")
        self.assertEqual(state[dates[29]], "up")


class PrepareStockFrameTest(unittest.TestCase):
    def test_filters_list_date_and_adj_valid(self) -> None:
        frame = pd.DataFrame({
            "trade_date": ["20191230", "20200102", "20200103"],
            "close": [10.0, 11.0, 12.0],
            "adj_factor": [1.0, 2.0, 0.0],
            "amount": [1000.0, 2000.0, 3000.0],
        })
        out = prepare_stock_frame(frame, INFO)
        self.assertEqual(out["trade_date"].tolist(), ["20200102", "20200103"])
        self.assertEqual(out["adj_close"].tolist()[0], 22.0)
        self.assertTrue(np.isnan(out["adj_close"].tolist()[1]))


class HashSeriesTest(unittest.TestCase):
    def test_deterministic_and_bool_format(self) -> None:
        frame = pd.DataFrame({
            "a": [1.0, None],
            "b": [True, False],
            "c": ["x", "y"],
        })
        hashes = hash_series(frame, ["a", "b", "c"])
        self.assertEqual(len(hashes), 2)
        self.assertTrue(all(len(h) == 64 for h in hashes))
        self.assertEqual(hashes[0], hash_series(frame.iloc[[0]], ["a", "b", "c"]).iloc[0])


class BuildSummaryTest(unittest.TestCase):
    def test_counts_on_empty(self) -> None:
        waves = pd.DataFrame(columns=WAVE_COLUMNS)
        attempts = pd.DataFrame(columns=ATTEMPT_COLUMNS)
        summary = build_summary(
            waves, attempts, VARIANT_PARAMS["w1"], "20200101", "20201231", {}
        )
        self.assertEqual(summary["counts"]["waves"], 0)
        self.assertEqual(summary["counts"]["attempts"], 0)

    def test_counts_on_one_wave(self) -> None:
        waves = pd.DataFrame([{
            "ts_code": "601899.SH", "name": "紫金矿业", "market": "主板",
            "wave_id": "601899.SH:20200101",
            "t0": "20200101", "t0_close": 10.0, "peak_date": "20200301",
            "peak_close": 14.0, "peak_ret": 0.4, "first_target_date": "20200201",
            "end_date": "20200401", "end_close": 12.0, "ret_to_end": 0.2,
            "duration_days": 40, "max_dd_peak": -0.05, "exit_time_stop": False,
            "amount_ma20_yi": 3.0, "market_state": "up", "pre_20d_ret": 0.05,
            "pre_60d_ret": 0.10, "prior_base_days": 180,
        }], columns=WAVE_COLUMNS)
        attempts = pd.DataFrame(columns=ATTEMPT_COLUMNS)
        summary = build_summary(
            waves, attempts, VARIANT_PARAMS["w1"], "20200101", "20201231", {}
        )
        self.assertEqual(summary["counts"]["waves"], 1)
        self.assertEqual(summary["counts"]["stocks_with_waves"], 1)
        self.assertEqual(summary["distributions"]["peak_ret"]["n"], 1)
        self.assertEqual(summary["zijin_sample"][0]["ts_code"], "601899.SH")


if __name__ == "__main__":
    unittest.main()
