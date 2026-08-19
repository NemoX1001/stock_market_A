"""regime_split_precheck 离线纯函数测试（不连库）。"""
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

from regime_split_precheck import (  # noqa: E402
    breadth_regime,
    build_regime_definitions,
    ma60_regime,
    make_line_predicates,
    production_market_state,
    segment_stats,
    _close_ratio_state,
)


def make_dates(n: int = 90) -> list[str]:
    return [f"2025{10000 + i + 1:05d}" for i in range(n)]


class CloseRatioStateTest(unittest.TestCase):
    def test_steep_up_is_up(self) -> None:
        dates = make_dates(45)
        close = {day: 3000.0 + 50.0 * i for i, day in enumerate(dates)}
        state = _close_ratio_state(close, dates)
        self.assertEqual(state[dates[-1]], "up")

    def test_flat_is_range(self) -> None:
        dates = make_dates(45)
        close = {day: 3000.0 for day in dates}
        state = _close_ratio_state(close, dates)
        self.assertEqual(state[dates[-1]], "range")

    def test_early_days_unknown(self) -> None:
        dates = make_dates(45)
        close = {day: 3000.0 for day in dates}
        state = _close_ratio_state(close, dates)
        self.assertEqual(state[dates[0]], "unknown")


class Ma60RegimeTest(unittest.TestCase):
    def test_flat_series_is_range(self) -> None:
        dates = make_dates(90)
        close = {day: 3000.0 for day in dates}
        state = ma60_regime(close, dates)
        self.assertEqual(state[dates[-1]], "range")

    def test_uptrend_is_up(self) -> None:
        dates = make_dates(90)
        close = {day: 3000.0 + 20.0 * i for i, day in enumerate(dates)}
        state = ma60_regime(close, dates)
        self.assertEqual(state[dates[-1]], "up")

    def test_downtrend_is_down(self) -> None:
        dates = make_dates(90)
        close = {day: 3000.0 - 20.0 * i for i, day in enumerate(dates)}
        state = ma60_regime(close, dates)
        self.assertEqual(state[dates[-1]], "down")


class BreadthRegimeTest(unittest.TestCase):
    def test_first_nineteen_unknown(self) -> None:
        dates = make_dates(40)
        counts = pd.Series(np.arange(40, dtype=float), index=dates)
        state = breadth_regime(counts, dates)
        self.assertEqual(state[dates[0]], "unknown")
        self.assertEqual(state[dates[18]], "unknown")

    def test_spike_is_up(self) -> None:
        dates = make_dates(40)
        values = [10.0] * 40
        values[-1] = 50.0
        counts = pd.Series(values, index=dates)
        state = breadth_regime(counts, dates)
        self.assertEqual(state[dates[-1]], "up")


class ProductionMarketStateTest(unittest.TestCase):
    def test_twenty_positive_days_is_up(self) -> None:
        dates = make_dates(30)
        frame = pd.DataFrame({
            "ts_code": ["000001.SH"] * len(dates),
            "trade_date": dates,
            "pct_chg": [1.0] * len(dates),
        })
        state = production_market_state(frame, dates)
        self.assertEqual(state[dates[-1]], "up")

    def test_twenty_negative_days_is_down(self) -> None:
        dates = make_dates(30)
        frame = pd.DataFrame({
            "ts_code": ["000001.SH"] * len(dates),
            "trade_date": dates,
            "pct_chg": [-1.0] * len(dates),
        })
        state = production_market_state(frame, dates)
        self.assertEqual(state[dates[-1]], "down")


class BuildDefinitionsTest(unittest.TestCase):
    def test_four_definitions_present(self) -> None:
        full_dates = make_dates(90)
        window_dates = full_dates[60:]
        frame = pd.DataFrame({
            "ts_code": ["000001.SH"] * len(full_dates),
            "trade_date": full_dates,
            "pct_chg": [0.0] * len(full_dates),
            "close": [3000.0 + i for i in range(len(full_dates))],
        })
        counts = pd.Series([10.0] * len(window_dates), index=window_dates)
        definitions = build_regime_definitions(
            frame, full_dates, window_dates, counts
        )
        self.assertEqual(
            set(definitions),
            {"mom20_pct", "mom20_close", "ma60", "breadth_z20"},
        )


class SegmentStatsTest(unittest.TestCase):
    def test_small_sample_fails_e5(self) -> None:
        rows = [
            {
                "trade_date": f"202501{i:02d}",
                "ts_code": "000001.SZ",
                "one_word": False,
                "t1_open": 0.01,
            }
            for i in range(1, 4)
        ]
        calendar = rows[0]["trade_date"], rows[-1]["trade_date"]
        calendar = [r["trade_date"] for r in rows]
        state = {day: "up" for day in calendar}
        stats = segment_stats(rows, lambda r: True, state, calendar, "up")
        self.assertFalse(stats["passed"])
        self.assertIn("e5", stats["failed_gates"])

    def test_one_word_rows_are_excluded(self) -> None:
        rows = [
            {
                "trade_date": f"202501{i:02d}",
                "ts_code": "000001.SZ",
                "one_word": True,
                "t1_open": 0.02,
            }
            for i in range(1, 60)
        ]
        calendar = [r["trade_date"] for r in rows]
        state = {day: "up" for day in calendar}
        stats = segment_stats(rows, lambda r: True, state, calendar, "up")
        self.assertEqual(stats["n"], 0)


class LinePredicatesTest(unittest.TestCase):
    def test_a4_and_b1_depend_on_state(self) -> None:
        dates = ["20250116", "20250117"]
        sentiment = {day: "热" for day in dates}
        base = {
            "trade_date": dates[0],
            "ts_code": "000001.SZ",
            "one_word": False,
            "diff_ge3": True,
            "theme_leader": False,
            "layer": "L1",
            "ll_first_time": 100000.0,
            "limit_amount_ratio": 0.5,
            "seal_med": 0.4,
            "t1_open": 0.01,
        }
        up_lines = make_line_predicates({dates[0]: "up"}, sentiment)
        a4 = dict(up_lines)["A4 A1×大盘up"]
        self.assertTrue(a4(base))
        down_lines = make_line_predicates({dates[0]: "down"}, sentiment)
        b1 = dict(down_lines)["B1 弱市线"]
        self.assertTrue(b1(base))


if __name__ == "__main__":
    unittest.main()
