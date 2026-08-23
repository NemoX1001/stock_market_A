"""trend_main_wave_backtest_v3 纯函数离线测试（不连库、不发请求）。

覆盖：更快 regime 离场 down 日集合构建（ma20/ma10/ma20s/state10/ma60）、
空表、预热期 NaN、斜率确认、10 日动量阈值边界、常量口径。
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

from trend_main_wave_backtest_v3 import (  # noqa: E402
    MAIN_LINE,
    REGIMES_V3,
    STATE10_THRESHOLD,
    build_regime_off_v3,
)


def make_index(closes: list[float]) -> pd.DataFrame:
    return pd.DataFrame({
        "trade_date": [f"d{i:04d}" for i in range(len(closes))],
        "close": closes,
    })


class BuildRegimeOffV3Test(unittest.TestCase):
    def test_empty(self):
        frame = pd.DataFrame({"trade_date": [], "close": []})
        out = build_regime_off_v3(frame)
        self.assertEqual(set(out), set(REGIMES_V3))
        for k in REGIMES_V3:
            self.assertEqual(out[k], frozenset())

    def test_ma20_down(self):
        closes = [10.0] * 20 + [5.0] * 5
        frame = make_index(closes)
        out = build_regime_off_v3(frame)
        expected = {frame["trade_date"].iloc[i] for i in range(20, 25)}
        self.assertEqual(out["ma20"], frozenset(expected))

    def test_ma10_down(self):
        closes = [10.0] * 10 + [5.0] * 3
        frame = make_index(closes)
        out = build_regime_off_v3(frame)
        expected = {frame["trade_date"].iloc[i] for i in range(10, 13)}
        self.assertEqual(out["ma10"], frozenset(expected))

    def test_ma20s_excludes_rising_slope(self):
        # 上升序列最后一日跳水到 MA20 下方，但 MA20 斜率仍 >0：ma20 命中、ma20s 不命中
        closes = [10.0 + 0.1 * i for i in range(30)] + [10.0]
        frame = make_index(closes)
        out = build_regime_off_v3(frame)
        last = frame["trade_date"].iloc[-1]
        self.assertIn(last, out["ma20"])
        self.assertNotIn(last, out["ma20s"])

    def test_state10_threshold(self):
        # 前 10 日 100；−2% 精确触发、−1.9% 不触发、−3% 触发
        closes = [100.0] * 10 + [98.0, 98.1, 97.0]
        frame = make_index(closes)
        out = build_regime_off_v3(frame)
        self.assertIn(frame["trade_date"].iloc[10], out["state10"])
        self.assertNotIn(frame["trade_date"].iloc[11], out["state10"])
        self.assertIn(frame["trade_date"].iloc[12], out["state10"])

    def test_ma60_baseline(self):
        closes = [10.0] * 60 + [9.0] * 40
        frame = make_index(closes)
        out = build_regime_off_v3(frame)
        last = frame["trade_date"].iloc[-1]
        self.assertIn(last, out["ma60"])

    def test_warmup_no_down(self):
        closes = [10.0, 20.0, 30.0, 40.0, 50.0]
        frame = make_index(closes)
        out = build_regime_off_v3(frame)
        for k in REGIMES_V3:
            self.assertEqual(out[k], frozenset(), k)


class ConstantsTest(unittest.TestCase):
    def test_main_line(self):
        self.assertEqual(MAIN_LINE, "P1:trail15:ma20")

    def test_regimes(self):
        self.assertEqual(REGIMES_V3, ["ma20", "ma10", "ma20s", "state10", "ma60"])

    def test_state10_threshold_negative(self):
        self.assertLess(STATE10_THRESHOLD, 0.0)


if __name__ == "__main__":
    unittest.main()
