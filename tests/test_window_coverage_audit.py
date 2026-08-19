"""window_coverage_audit 纯函数离线测试（不连库）。

覆盖：tercile/sentiment 分档、波峰-波谷周期计数（含退化输入）、
月度收益、连续段计数、典型特征清单代理判定（覆盖/部分/缺失边界）。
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

from window_coverage_audit import (  # noqa: E402
    check_features,
    filter_month_range,
    cycle_counts,
    longest_consecutive,
    longest_neg_run,
    monthly_returns,
    sentiment_of,
    tercile_labels,
)


class TercileSentimentTest(unittest.TestCase):
    def test_tercile_labels_bounds(self):
        values = pd.Series(range(1, 22)).values.astype(float)
        q33, q66 = tercile_labels(values)
        self.assertAlmostEqual(q33, 8.0)
        self.assertAlmostEqual(q66, 14.0)  # 同 s2_5 公式

    def test_short_series_nan(self):
        q33, q66 = tercile_labels(pd.Series([1.0, 2.0]).values)
        self.assertTrue(q33 != q33 and q66 != q66)  # NaN

    def test_sentiment_buckets(self):
        self.assertEqual(sentiment_of(5, 8.0, 15.0), "冷")
        self.assertEqual(sentiment_of(8, 8.0, 15.0), "冷")
        self.assertEqual(sentiment_of(9, 8.0, 15.0), "中")
        self.assertEqual(sentiment_of(15, 8.0, 15.0), "中")
        self.assertEqual(sentiment_of(16, 8.0, 15.0), "热")

    def test_sentiment_nan(self):
        self.assertEqual(sentiment_of(10, float("nan"), float("nan")), "?")


class CycleCountsTest(unittest.TestCase):
    def _two_cycles(self):
        # 两个完整 峰→谷 周期：低区 → 高区(85-90) → 谷底(10-12)，两轮 + 结尾低区
        low = [10, 12, 15, 10, 12]
        up = [70, 85, 90] * 4
        trough = [50, 20, 10, 10, 12]
        days = low + up + trough + low + up + trough + low
        idx = pd.date_range("20260101", periods=len(days)).strftime("%Y%m%d")
        return pd.Series(days, index=idx)

    def test_two_cycles(self):
        res = cycle_counts(self._two_cycles())
        self.assertGreaterEqual(res["n_cycles"], 2)
        self.assertGreaterEqual(res["n_peaks"], 2)
        self.assertIsNotNone(res["mean_cycle_days"])

    def test_short_series(self):
        res = cycle_counts(pd.Series([1, 2, 3]))
        self.assertEqual(res["n_cycles"], 0)

    def test_flat_series(self):
        res = cycle_counts(pd.Series([50.0] * 20))
        self.assertEqual(res["n_cycles"], 0)

    def test_monotonic_no_cycles(self):
        res = cycle_counts(pd.Series(list(range(1, 40))))
        self.assertEqual(res["n_cycles"], 0)


class MonthlyReturnsTest(unittest.TestCase):
    def test_monthly_close_to_close(self):
        dates = pd.Series(["20250103", "20250131", "20250203", "20250228", "20250305"])
        closes = pd.Series([100.0, 110.0, 110.0, 99.0, 105.0])
        monthly = monthly_returns(dates, closes)
        jan = float(monthly.loc[monthly["month"] == "2025-01", "ret"].iloc[0])
        self.assertAlmostEqual(jan, 0.10)
        feb = float(monthly.loc[monthly["month"] == "2025-02", "ret"].iloc[0])
        self.assertAlmostEqual(feb, -0.10, places=6)

    def test_longest_consecutive(self):
        self.assertEqual(longest_consecutive(pd.Series([True, True, False, True])), 2)
        self.assertEqual(longest_consecutive(pd.Series([False] * 3)), 0)

    def test_longest_neg_run(self):
        monthly = pd.DataFrame({"month": ["a", "b", "c", "d", "e"],
                                "ret": [-0.01, -0.02, 0.01, -0.03, -0.04]})
        self.assertEqual(longest_neg_run(monthly), 2)


class FilterMonthRangeTest(unittest.TestCase):
    def test_inclusive_bounds(self):
        monthly = pd.DataFrame({"month": ["2024-12", "2025-01", "2025-06",
                                          "2025-07", "2026-08"],
                                "ret": [0.0] * 5})
        out = filter_month_range(monthly, "20250116", "20260728")
        self.assertEqual(out["month"].tolist(), ["2025-01", "2025-06", "2025-07"])

    def test_no_overlap(self):
        monthly = pd.DataFrame({"month": ["2025-01"], "ret": [0.0]})
        out = filter_month_range(monthly, "20260801", "20260831")
        self.assertTrue(out.empty)


class FeatureChecklistTest(unittest.TestCase):
    def _stats(self, **over):
        base = {
            "longest_up_days": 10,
            "longest_down_days": 8,
            "range_share": 0.3,
            "max_monthly_ret": 0.08,
            "max_limit_down_cnt": 120,
            "ice_share": 0.04,
            "boil_days": 3,
            "up_cycles": 7,
            "longest_neg_month": 2,
        }
        base.update(over)
        return base

    def test_full_bull_coverage(self):
        rows = check_features(self._stats(longest_up_days=45))
        row = next(r for r in rows if r["feature"] == "完整主升浪牛市")
        self.assertEqual(row["verdict"], "覆盖")

    def test_full_bull_missing(self):
        rows = check_features(self._stats(longest_up_days=5))
        row = next(r for r in rows if r["feature"] == "完整主升浪牛市")
        self.assertEqual(row["verdict"], "缺失")

    def test_bear_coverage_via_neg_months(self):
        rows = check_features(self._stats(longest_neg_month=5))
        row = next(r for r in rows if r["feature"] == "阴跌熊市")
        self.assertEqual(row["verdict"], "覆盖")

    def test_range_coverage(self):
        rows = check_features(self._stats(range_share=0.45))
        row = next(r for r in rows if r["feature"] == "震荡市")
        self.assertEqual(row["verdict"], "覆盖")

    def test_limit_down_partial(self):
        rows = check_features(self._stats(max_limit_down_cnt=150))
        row = next(r for r in rows if r["feature"] == "千股跌停")
        self.assertEqual(row["verdict"], "部分")

    def test_cycles_partial(self):
        rows = check_features(self._stats(up_cycles=6))
        row = next(r for r in rows if r["feature"] == "多轮情绪周期")
        self.assertEqual(row["verdict"], "部分")

    def test_all_rows_present(self):
        rows = check_features(self._stats())
        self.assertEqual(len(rows), 8)
        for row in rows:
            self.assertIn(row["verdict"], ("覆盖", "部分", "缺失"))
            self.assertTrue(row["proxy_rule"] and row["hit_value"])


if __name__ == "__main__":
    unittest.main()
