"""trend_main_wave_precheck 离线纯函数测试（0 连库）。"""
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

from trend_main_wave_precheck import (  # noqa: E402
    FEATURE_COLUMNS,
    assign_pool,
    build_summary,
    compute_stock_features,
    label_anchors,
    quantile_bucket_table,
)

INFO = {"name": "测试股", "market": "主板", "list_date": "20200101"}


def make_frame(p: list[float] | np.ndarray, amount: float = 1000000.0) -> pd.DataFrame:
    n = len(p)
    dates = pd.date_range("2020-01-01", periods=n, freq="B").strftime("%Y%m%d").tolist()
    return pd.DataFrame({
        "trade_date": dates,
        "close": np.asarray(p, dtype="float64"),
        "adj_factor": np.ones(n, dtype="float64"),
        "amount": np.full(n, amount, dtype="float64"),
    })


class LabelAnchorsTest(unittest.TestCase):
    def test_true_false_interior(self) -> None:
        waves = pd.DataFrame([
            {"ts_code": "000001.SZ", "t0": "20200101"},
            {"ts_code": "000002.SZ", "t0": "20200301"},
        ])
        attempts = pd.DataFrame([
            {"ts_code": "000001.SZ", "t0": "20200101", "inside_wave": False},
            {"ts_code": "000001.SZ", "t0": "20200102", "inside_wave": True},
            {"ts_code": "000003.SZ", "t0": "20200401", "inside_wave": False},
        ])
        labeled = label_anchors(waves, attempts)
        self.assertEqual(labeled["label"].tolist(), ["true", "interior", "false"])


class AssignPoolTest(unittest.TestCase):
    def test_thresholds(self) -> None:
        self.assertEqual(assign_pool(None), "P0")
        self.assertEqual(assign_pool(6.0), "P2")
        self.assertEqual(assign_pool(3.0), "P1")
        self.assertEqual(assign_pool(1.0), "P3")


class ComputeStockFeaturesTest(unittest.TestCase):
    def test_features_on_flat_base_then_rise(self) -> None:
        n = 400
        p = np.full(n, 10.0)
        for i in range(260, n):
            p[i] = 10.0 * (1.02 ** (i - 260))
        frame = make_frame(p)
        t0 = frame["trade_date"].iloc[260]
        rows = compute_stock_features(
            "000001.SZ", frame, [t0], {}, INFO, "有色金属",
            {(t0, "有色金属"): (0.05, 0.10)},
            {("000001.SZ", t0): {"turnover_rate": 3.0, "volume_ratio": 1.5, "circ_mv_yi": 80.0}},
        )
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertAlmostEqual(row["ret20"], 0.0, places=6)
        self.assertAlmostEqual(row["ma20_bias"], 0.0, places=6)
        self.assertEqual(row["ma_align"], 0)
        self.assertEqual(row["prior_base_days"], 250)
        self.assertAlmostEqual(row["amount_ma20_yi"], 10.0, places=6)
        self.assertAlmostEqual(row["amount_ratio"], 1.0, places=6)
        self.assertEqual(row["industry"], "有色金属")
        self.assertAlmostEqual(row["industry_ret20_spread"], -0.05, places=6)
        self.assertAlmostEqual(row["fwd_ret_20"], 1.02 ** 20 - 1.0, places=6)
        self.assertAlmostEqual(row["turnover_rate"], 3.0, places=6)
        self.assertAlmostEqual(row["circ_mv_yi"], 80.0, places=6)


class QuantileBucketTableTest(unittest.TestCase):
    def test_top_bucket_has_higher_true_rate(self) -> None:
        n = 100
        df = pd.DataFrame({
            "label": ["true" if i >= 75 else "false" for i in range(n)],
            "feature": list(range(n)),
            "fwd_ret_60": np.linspace(-0.1, 0.3, n),
        })
        rows = quantile_bucket_table(df, "feature")
        self.assertEqual(len(rows), 4)
        self.assertEqual(sum(r["n"] for r in rows), n)
        self.assertAlmostEqual(rows[-1]["true_rate"], 1.0, places=6)
        self.assertAlmostEqual(rows[-1]["lift"], 4.0, places=6)


class BuildSummaryTest(unittest.TestCase):
    def test_empty(self) -> None:
        features = pd.DataFrame(columns=FEATURE_COLUMNS)
        summary = build_summary(features, ["P1"], ["ret20"], {})
        self.assertEqual(summary["pools"]["P1"]["n_anchors"], 0)
        self.assertEqual(summary["pools"]["P1"]["base_rate"], 0.0)

    def test_one_true_one_false(self) -> None:
        features = pd.DataFrame([
            {
                "ts_code": "000001.SZ", "name": "", "market": "", "industry": "",
                "t0": "20200101", "label": "true", "amount_ma20_yi": 3.0,
                "pool": "P1", "market_state": "up",
                "ret20": 0.1, "ret60": 0.2, "ret120": 0.3, "ret250": 0.4,
                "ma20_bias": 0.01, "ma60_bias": 0.02, "ma120_bias": 0.03,
                "ma250_bias": 0.04, "ma_align": 2, "prior_base_days": 30,
                "amount_ratio": 1.2, "turnover_rate": 2.0, "volume_ratio": 1.1,
                "circ_mv_yi": 100.0, "industry_ret20_median": 0.05,
                "industry_ret60_median": 0.06, "industry_ret20_spread": 0.05,
                "fwd_ret_20": 0.1, "fwd_ret_40": 0.2, "fwd_ret_60": 0.3,
                "fwd_ret_120": 0.4,
            },
            {
                "ts_code": "000002.SZ", "name": "", "market": "", "industry": "",
                "t0": "20200201", "label": "false", "amount_ma20_yi": 4.0,
                "pool": "P1", "market_state": "range",
                "ret20": -0.1, "ret60": -0.2, "ret120": -0.3, "ret250": -0.4,
                "ma20_bias": -0.01, "ma60_bias": -0.02, "ma120_bias": -0.03,
                "ma250_bias": -0.04, "ma_align": 0, "prior_base_days": 10,
                "amount_ratio": 0.8, "turnover_rate": 1.0, "volume_ratio": 0.9,
                "circ_mv_yi": 90.0, "industry_ret20_median": 0.05,
                "industry_ret60_median": 0.06, "industry_ret20_spread": -0.15,
                "fwd_ret_20": -0.1, "fwd_ret_40": -0.2, "fwd_ret_60": -0.3,
                "fwd_ret_120": -0.4,
            },
        ], columns=FEATURE_COLUMNS)
        summary = build_summary(features, ["P1"], ["ret20"], {})
        self.assertEqual(summary["pools"]["P1"]["n_anchors"], 2)
        self.assertEqual(summary["pools"]["P1"]["n_true"], 1)
        self.assertAlmostEqual(summary["pools"]["P1"]["base_rate"], 0.5, places=6)


if __name__ == "__main__":
    unittest.main()
