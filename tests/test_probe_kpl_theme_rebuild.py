"""probe_kpl_theme_rebuild 纯函数离线测试（不连库）。

覆盖：题材字段多分隔符拆分、逐日题材→涨停家数→扩散≥3 旗标、
逐日双口径一致性对比（旗标一致率 / top 差分布 / 差异示例）。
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

from probe_kpl_theme_rebuild import (  # noqa: E402
    compare_day_metrics,
    day_theme_top_counts,
    split_themes,
)


class SplitThemesTest(unittest.TestCase):
    def test_multi_separators(self):
        self.assertEqual(split_themes("算力;芯片，AI；机器人/储能"),
                         ["算力", "芯片", "AI", "机器人", "储能"])

    def test_empty_and_nan(self):
        self.assertEqual(split_themes(None), [])
        self.assertEqual(split_themes(""), [])
        self.assertEqual(split_themes("nan"), [])
        self.assertEqual(split_themes(" "), [])

    def test_dedup(self):
        self.assertEqual(split_themes("算力；算力;AI"), ["算力", "AI"])


class DayThemeTopCountsTest(unittest.TestCase):
    def _frame(self):
        return pd.DataFrame({
            "trade_date": ["20260101"] * 6 + ["20260102"] * 3,
            "ts_code": [f"s{i}" for i in range(9)],
            "theme": ["算力", "算力", "算力;芯片", "芯片", "机器人",
                      "机器人", "算力", "算力", "算力;芯片"],
        })

    def test_top_and_diffusion(self):
        out = day_theme_top_counts(self._frame())
        day1 = out["20260101"]
        self.assertEqual(day1["top_count"], 3)      # 算力 3 家
        self.assertTrue(day1["diffusion_ge3"])
        self.assertEqual(day1["n_themes"], 3)
        day2 = out["20260102"]
        self.assertEqual(day2["top_count"], 3)      # 算力 3 家（拆分后）
        self.assertTrue(day2["diffusion_ge3"])

    def test_under3(self):
        frame = pd.DataFrame({
            "trade_date": ["20260101"] * 2,
            "ts_code": ["a", "b"],
            "theme": ["算力", "算力"],
        })
        out = day_theme_top_counts(frame)
        self.assertEqual(out["20260101"]["top_count"], 2)
        self.assertFalse(out["20260101"]["diffusion_ge3"])


class CompareDayMetricsTest(unittest.TestCase):
    def _side(self, dates, tops):
        return {d: {"top_count": t, "diffusion_ge3": t >= 3,
                    "n_themes": 5, "n_stocks": 20} for d, t in zip(dates, tops)}

    def test_agree_rate(self):
        theme = self._side(["d1", "d2", "d3", "d4"], [4, 2, 5, 1])
        cons = self._side(["d1", "d2", "d3", "d4"], [4, 1, 5, 3])
        res = compare_day_metrics(theme, cons)
        self.assertEqual(res["n_days"], 4)
        self.assertEqual(res["diffusion_flag_agree"], 3)   # d1,d2,d3 一致，仅 d4 分歧
        self.assertAlmostEqual(res["diffusion_flag_agree_rate"], 0.75)
        self.assertEqual(res["top_count_diff_dist"], {"-2": 1, "0": 2, "1": 1})
        self.assertEqual(len(res["examples"]), 1)

    def test_empty(self):
        res = compare_day_metrics({}, {"d1": {"top_count": 1}})
        self.assertEqual(res["n_days"], 0)


if __name__ == "__main__":
    unittest.main()
