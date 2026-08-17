"""fund_flow_shape_precheck 离线测试（不连库）。"""
from __future__ import annotations

import math
import os
import sys
import unittest
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")

from fund_flow_shape_precheck import (  # noqa: E402
    a1_markers,
    flow_features,
    gates,
    max_drawdown,
    stats,
)


def candidate_frame() -> pd.DataFrame:
    return pd.DataFrame([
        {"trade_date": "20260101", "ts_code": "A", "excluded": "False",
         "limit_amount_ratio": "0.20", "ll_first_time": "100000",
         "theme_diffusion_ge3": "True", "theme_leader": "True",
         "max_board_height": "4", "layer": "L1", "amount_yi": "2.0"},
        {"trade_date": "20260101", "ts_code": "B", "excluded": "False",
         "limit_amount_ratio": "0.10", "ll_first_time": "110000",
         "theme_diffusion_ge3": "False", "theme_leader": "False",
         "max_board_height": "4", "layer": "L1", "amount_yi": "3.0"},
        {"trade_date": "20260102", "ts_code": "C", "excluded": "False",
         "limit_amount_ratio": "0.30", "ll_first_time": "90000",
         "theme_diffusion_ge3": "True", "theme_leader": "True",
         "max_board_height": "5", "layer": "L1", "amount_yi": "4.0"},
    ])


class A1MarkerTest(unittest.TestCase):
    def test_a1_semantics(self) -> None:
        frame = a1_markers(candidate_frame())
        self.assertTrue(bool(frame.iloc[0]["is_a1"]))
        self.assertFalse(bool(frame.iloc[1]["is_a1"]))
        self.assertTrue(bool(frame.iloc[2]["is_a1"]))


class FlowFeaturesTest(unittest.TestCase):
    def test_ratio_and_imbalance(self) -> None:
        flow = pd.DataFrame([
            {"trade_date": "20260101", "ts_code": "A", "net_mf_amount": 20000.0,
             "buy_lg_amount": 100.0, "sell_lg_amount": 300.0,
             "buy_elg_amount": 50.0, "sell_elg_amount": 50.0,
             "net_mf_prev": 10000.0, "net_mf_3d": 50000.0, "net_mf_5d": 70000.0},
        ])
        out = flow_features(flow, candidate_frame())
        row = out[out["ts_code"] == "A"].iloc[0]
        self.assertAlmostEqual(row["net_mf_ratio"], 1.0)
        self.assertAlmostEqual(row["lg_imb"], -0.5)
        self.assertEqual(row["elg_imb"], 0.0)
        self.assertEqual(row["net_mf_accel"], 10000.0)


class StatsGateTest(unittest.TestCase):
    def test_gate_pass(self) -> None:
        rows = []
        for i in range(29):
            rows.append({"trade_date": "20260101", "ts_code": f"{i}", "net": 0.01})
        rows.append({"trade_date": "20260101", "ts_code": "last", "net": -0.01})
        st = stats(pd.Series([r["net"] for r in rows]))
        st["max_drawdown"] = max_drawdown(rows, "net")
        self.assertTrue(all(gates(st, 45)))


if __name__ == "__main__":
    unittest.main()
