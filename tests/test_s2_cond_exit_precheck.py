"""s2_cond_exit_precheck 离线测试（不连库）。"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")

from s2_cond_exit_precheck import cond_exit_nets  # noqa: E402
from s2_exit_precheck import simulate_rows  # noqa: E402


def cand(trade_date: str, ts_code: str, layer: str = "L1",
         mbh: str = "4", theme_leader: str = "True",
         ll_first_time: str = "100000") -> dict:
    return {"trade_date": trade_date, "ts_code": ts_code, "excluded": "False",
            "layer": layer, "max_board_height": mbh,
            "theme_leader": theme_leader, "ll_first_time": ll_first_time}


def price(open_px: float, close_px: float, up_limit: float,
          adj: float | None = 1.0, pre_close: float | None = None) -> dict:
    return {"open": open_px, "close": close_px, "up_limit": up_limit,
            "adj_factor": adj,
            "pre_close": pre_close if pre_close is not None else open_px}


CALENDAR = [f"2026010{i}" for i in range(1, 7)]


def base_day_map(adj_t1: float | None = 1.0, adj_t2: float | None = 1.0,
                 t1_open: float = 10.50) -> dict:
    return {
        ("20260101", "A"): price(9.50, 10.00, 10.00),
        ("20260102", "A"): price(t1_open, 10.60, 11.00, adj=adj_t1,
                                 pre_close=10.00),
        ("20260103", "A"): price(11.00, 11.20, 12.00, adj=adj_t2,
                                 pre_close=10.60),
        ("20260104", "A"): price(11.30, 11.10, 12.00),
        ("20260105", "A"): price(11.00, 10.90, 12.00),
        ("20260106", "A"): price(10.80, 10.70, 12.00),
    }


class CondExitNetsTest(unittest.TestCase):
    def test_gap_threshold_hold(self) -> None:
        rows = [{"t1_open": 0.048, "t1_open_pct": 0.05,
                 "t1_at_limit": False, "t2_open": 0.098}]
        nets, n_held = cond_exit_nets(rows, 0.02, False)
        self.assertEqual(nets, [0.098])
        self.assertEqual(n_held, 1)
        nets, n_held = cond_exit_nets(rows, 0.06, False)
        self.assertEqual(nets, [0.048])
        self.assertEqual(n_held, 0)

    def test_limit_hold(self) -> None:
        rows = [{"t1_open": 0.098, "t1_open_pct": 0.10,
                 "t1_at_limit": True, "t2_open": 0.150}]
        nets, n_held = cond_exit_nets(rows, None, True)
        self.assertEqual(nets, [0.150])
        self.assertEqual(n_held, 1)
        # 非开盘即涨停：V2 不持有
        rows[0]["t1_at_limit"] = False
        nets, n_held = cond_exit_nets(rows, None, True)
        self.assertEqual(nets, [0.098])
        self.assertEqual(n_held, 0)

    def test_union_v3(self) -> None:
        rows = [{"t1_open": 0.048, "t1_open_pct": 0.05,
                 "t1_at_limit": True, "t2_open": 0.098}]
        nets, n_held = cond_exit_nets(rows, 0.02, True)
        self.assertEqual(nets, [0.098])
        self.assertEqual(n_held, 1)

    def test_fallback_when_t2_missing(self) -> None:
        rows = [{"t1_open": 0.048, "t1_open_pct": 0.05,
                 "t1_at_limit": False, "t2_open": None}]
        nets, n_held = cond_exit_nets(rows, 0.02, False)
        self.assertEqual(nets, [0.048])
        self.assertEqual(n_held, 0)

    def test_t1_missing_skipped(self) -> None:
        rows = [{"t1_open": None, "t1_open_pct": None,
                 "t1_at_limit": False, "t2_open": None}]
        nets, n_held = cond_exit_nets(rows, 0.02, True)
        self.assertEqual(nets, [])
        self.assertEqual(n_held, 0)


class SimulateRowsCondFieldsTest(unittest.TestCase):
    def _run(self, day_map: dict) -> tuple[list[dict], dict]:
        frame = pd.DataFrame([cand("20260101", "A")])
        return simulate_rows(frame, day_map, CALENDAR)

    def test_basic_fields(self) -> None:
        rows, stats = self._run(base_day_map())
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertAlmostEqual(r["t1_open"], 10.50 / 10.00 - 1 - 0.002)
        self.assertAlmostEqual(r["t1_open_pct"], 0.05)
        self.assertFalse(r["t1_at_limit"])
        self.assertAlmostEqual(r["t2_open"], 11.00 / 10.00 - 1 - 0.002)
        self.assertEqual(stats["adj_symmetric_raw"], 0)
        self.assertEqual(stats["hold_adj_incomplete"], 0)

    def test_open_at_limit_flag(self) -> None:
        rows, _ = self._run(base_day_map(t1_open=11.00))
        self.assertTrue(rows[0]["t1_at_limit"])
        self.assertAlmostEqual(rows[0]["t1_open_pct"], 0.10)

    def test_u13_single_leg_missing_adj_raw_fallback(self) -> None:
        rows, stats = self._run(base_day_map(adj_t1=None))
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(stats["adj_symmetric_raw"], 1)
        # 任一侧缺失 → 两侧按原始价：数值与全 adj 场景一致
        self.assertAlmostEqual(r["t1_open_pct"], 0.05)
        self.assertAlmostEqual(r["t1_open"], 10.50 / 10.00 - 1 - 0.002)

    def test_u13_multi_day_missing_adj_truncated(self) -> None:
        rows, stats = self._run(base_day_map(adj_t2=None))
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(stats["hold_adj_incomplete"], 1)
        self.assertIsNone(r["t2_open"])
        self.assertIsNone(r["t5_close"])
        self.assertIsNotNone(r["t1_open"])

    def test_legacy_exit_keys_still_present(self) -> None:
        rows, _ = self._run(base_day_map())
        for key in ("t1_open", "t1_close", "t2_close", "t5_close",
                    "break_next_open", "trail10", "half_split"):
            self.assertIn(key, rows[0])

    def test_cond_exit_on_simulated_rows(self) -> None:
        rows, _ = self._run(base_day_map())
        nets, n_held = cond_exit_nets(rows, 0.02, False)
        self.assertEqual(n_held, 1)
        self.assertAlmostEqual(nets[0], 11.00 / 10.00 - 1 - 0.002)
        nets, n_held = cond_exit_nets(rows, 0.06, False)
        self.assertEqual(n_held, 0)
        self.assertAlmostEqual(nets[0], 10.50 / 10.00 - 1 - 0.002)


if __name__ == "__main__":
    unittest.main()
