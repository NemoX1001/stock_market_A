"""trend_main_wave_supercycle_precheck 纯函数离线测试（不连库、不发请求）。

覆盖：连续窗口收段、S1/S2/S3/S0 超级周期窗口、t0 窗口命中向量、非法 regime。
"""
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

from trend_main_wave_supercycle_precheck import (  # noqa: E402
    MIN_WINDOW_DAYS,
    build_supercycle_windows,
    contiguous_windows,
    t0_flag_vector,
)


def make_index(closes: list[float]) -> pd.DataFrame:
    return pd.DataFrame({
        "trade_date": [f"d{i:04d}" for i in range(len(closes))],
        "close": closes,
    })


class ContiguousWindowsTest(unittest.TestCase):
    def test_basic(self):
        dates = pd.Series([f"d{i}" for i in range(7)])
        cond = pd.Series([False, False, True, True, True, False, False])
        out = contiguous_windows(dates, cond, 3)
        self.assertEqual(out, [("d2", "d4")])

    def test_min_days_too_long(self):
        dates = pd.Series([f"d{i}" for i in range(5)])
        cond = pd.Series([True, True, False, False, False])
        self.assertEqual(contiguous_windows(dates, cond, 3), [])

    def test_trailing_run(self):
        dates = pd.Series([f"d{i}" for i in range(5)])
        cond = pd.Series([False, False, True, True, True])
        self.assertEqual(contiguous_windows(dates, cond, 3), [("d2", "d4")])

    def test_empty(self):
        dates = pd.Series([], dtype=str)
        cond = pd.Series([], dtype=bool)
        self.assertEqual(contiguous_windows(dates, cond, 1), [])


class BuildSupercycleWindowsTest(unittest.TestCase):
    def test_s1_rising_series(self):
        # 单调上升：close>MA200 且 MA50>MA200 自 MA200 首个有效日起成立
        closes = [100.0 + i for i in range(300)]
        frame = make_index(closes)
        out = build_supercycle_windows(frame, "S1", 60)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0], ("d0199", "d0299"))

    def test_s2_rising_series(self):
        # ret250 自第 250 日起有效，run 250..399 长 150 日
        closes = [100.0 + i for i in range(400)]
        frame = make_index(closes)
        out = build_supercycle_windows(frame, "S2", 60)
        self.assertEqual(out, [("d0250", "d0399")])

    def test_s3_rising_series(self):
        # ma200_slope 自第 219 日起有效，run 219..299 长 81 日
        closes = [100.0 + i for i in range(300)]
        frame = make_index(closes)
        out = build_supercycle_windows(frame, "S3", 60)
        self.assertEqual(out, [("d0219", "d0299")])

    def test_s0_up_regime(self):
        # 强上升：cum20 = 1.05^20-1 >> 2% → 自第 20 日起 up
        closes = [100.0 * (1.05 ** i) for i in range(100)]
        frame = make_index(closes)
        out = build_supercycle_windows(frame, "S0", 60)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0], ("d0020", "d0099"))

    def test_invalid_regime(self):
        frame = make_index([100.0, 101.0])
        with self.assertRaises(ValueError):
            build_supercycle_windows(frame, "S9", 1)


class T0FlagVectorTest(unittest.TestCase):
    def test_hits(self):
        windows = [("20200101", "20200110"), ("20200301", "20200305")]
        t0 = pd.Series([20191231, 20200105, 20200201, 20200303, 20200401])
        flags = t0_flag_vector(t0, windows)
        self.assertEqual(flags.tolist(), [False, True, False, True, False])

    def test_boundary_inclusive(self):
        windows = [("20200101", "20200110")]
        t0 = pd.Series([20200101, 20200110, 20200111])
        flags = t0_flag_vector(t0, windows)
        self.assertEqual(flags.tolist(), [True, True, False])


class ConstantsTest(unittest.TestCase):
    def test_min_window_days(self):
        self.assertEqual(MIN_WINDOW_DAYS, 60)


if __name__ == "__main__":
    unittest.main()
