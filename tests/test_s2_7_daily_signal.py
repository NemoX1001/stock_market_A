"""S2-7 每日信号工具离线测试（不连库）。

覆盖 BC1 纯函数：bc1_mask 阈值语义、add_bc1_markers 标记追加、
apply_selection_bc1 可成交口径、concept_share_delta_map 小样本口径、
load_lg_imbalance 的 lg_imb=(buy-sell)/(buy+sell) 计算。
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from s2_7_daily_signal import (  # noqa: E402
    B_SHARE_THRESHOLD,
    add_bc1_markers,
    apply_selection_bc1,
    bc1_mask,
    concept_share_delta_map,
    load_lg_imbalance,
)


def signal_frame() -> pd.DataFrame:
    """单日 3 只候选：A/C 为 A1，B 非 A1；不含一字板。"""
    rows = [
        {"trade_date": "20260101", "ts_code": "A", "excluded": False,
         "limit_amount_ratio": 0.2, "is_sel_f4": True,
         "theme_diffusion_ge3": True, "theme_leader": True, "layer": "L1",
         "market_state": "up", "one_word_t_open": False, "max_board_height": 5},
        {"trade_date": "20260101", "ts_code": "B", "excluded": False,
         "limit_amount_ratio": 0.1, "is_sel_f4": False,
         "theme_diffusion_ge3": True, "theme_leader": False, "layer": "L1",
         "market_state": "up", "one_word_t_open": False, "max_board_height": 5},
        {"trade_date": "20260101", "ts_code": "C", "excluded": False,
         "limit_amount_ratio": 0.2, "is_sel_f4": True,
         "theme_diffusion_ge3": True, "theme_leader": False, "layer": "L1",
         "market_state": "up", "one_word_t_open": False, "max_board_height": 5},
    ]
    frame = pd.DataFrame(rows)
    for column in ("excluded", "is_sel_f4", "theme_diffusion_ge3",
                   "theme_leader", "one_word_t_open"):
        frame[column] = frame[column].astype(bool)
    return frame


class Bc1MaskTest(unittest.TestCase):
    def test_all_true_only(self) -> None:
        mask = bc1_mask(
            pd.Series([True, True, True, True, False]),
            pd.Series([B_SHARE_THRESHOLD, B_SHARE_THRESHOLD + 0.01, -0.1,
                       float("nan"), B_SHARE_THRESHOLD]),
            pd.Series([0.0, -0.1, 0.0, 0.0, 0.0]),
        )
        self.assertEqual(mask.tolist(), [True, True, False, False, False])

    def test_share_threshold_boundaries(self) -> None:
        base_a1 = pd.Series([True, True, True])
        base_lg = pd.Series([0.0, 0.0, 0.0])
        mask = bc1_mask(
            base_a1,
            pd.Series([B_SHARE_THRESHOLD - 1e-6,
                       B_SHARE_THRESHOLD, B_SHARE_THRESHOLD + 1e-6]),
            base_lg,
        )
        self.assertEqual(mask.tolist(), [False, True, True])

    def test_lg_boundary(self) -> None:
        mask = bc1_mask(
            pd.Series([True, True, True, True]),
            pd.Series([B_SHARE_THRESHOLD] * 4),
            pd.Series([0.0, 1e-8, -1e-8, float("nan")]),
        )
        self.assertEqual(mask.tolist(), [True, False, True, False])


class AddBc1MarkersTest(unittest.TestCase):
    def test_markers_and_selection(self) -> None:
        frame = add_bc1_markers(
            signal_frame(),
            {("20260101", "A"): 0.02, ("20260101", "B"): 0.03,
             ("20260101", "C"): -0.1},
            {"A": -0.1, "B": 0.2, "C": 0.0},
        )
        self.assertAlmostEqual(frame.set_index("ts_code").loc["A",
            "theme_lead_share_delta"], 0.02)
        self.assertAlmostEqual(frame.set_index("ts_code").loc["A", "lg_imb"], -0.1)
        by_code = frame.set_index("ts_code")
        self.assertTrue(by_code.loc["A", "is_a1"])
        self.assertFalse(by_code.loc["B", "is_a1"])
        self.assertTrue(by_code.loc["C", "is_a1"])
        self.assertEqual(by_code["is_bc1"].astype(bool).tolist(),
                         [True, False, False])

    def test_missing_feature_is_false(self) -> None:
        frame = add_bc1_markers(signal_frame(), {}, {"A": -0.1, "C": 0.0})
        self.assertFalse(frame["is_bc1"].any())

    def test_apply_selection_excludes_one_word(self) -> None:
        frame = add_bc1_markers(
            signal_frame(),
            {("20260101", "A"): 0.02, ("20260101", "C"): 0.02},
            {"A": -0.1, "C": 0.0},
        )
        frame.loc[frame["ts_code"] == "A", "one_word_t_open"] = True
        frame = apply_selection_bc1(frame)
        by_code = frame.set_index("ts_code")
        self.assertFalse(by_code.loc["A", "is_signal"])
        self.assertTrue(by_code.loc["C", "is_signal"])


class ConceptShareDeltaMapTest(unittest.TestCase):
    @staticmethod
    def _concept_frame(date: str, hot: dict[tuple[str, str], int]) -> pd.DataFrame:
        rows = []
        for (concept, stock), value in hot.items():
            rows.append({"trade_date": date, "ts_code": concept,
                         "name": f"概念{concept}", "con_code": stock,
                         "hot_num": value})
        return pd.DataFrame(rows)

    @staticmethod
    def _event_frame(date: str, tags: dict[str, str]) -> pd.DataFrame:
        rows = [{"trade_date": date, "ts_code": stock, "tag": tag,
                 "lu_time": "093000", "bid_amount": 1.0, "status": "首板",
                 "limit_order": 1.0, "lu_limit_order": 1.0}
                for stock, tag in tags.items()]
        return pd.DataFrame(rows)

    def test_lead_concept_share_delta(self) -> None:
        current = self._concept_frame("20260101", {
            ("C1", "A"): 5, ("C2", "A"): 9, ("C1", "B"): 5,
            ("C2", "C"): 9, ("C3", "D"): 4,
        })
        prev = self._concept_frame("20251231", {
            ("C1", "A"): 5, ("C2", "A"): 7, ("C1", "B"): 5,
            ("C2", "C"): 7,
        })
        current_events = self._event_frame("20260101", {
            "A": "涨停", "B": "涨停", "C": "涨停", "D": "炸板",
        })
        prev_events = self._event_frame("20251231", {
            "A": "涨停", "B": "涨停", "C": "跌停",
        })
        out = concept_share_delta_map(
            current, current_events, prev, prev_events
        )
        self.assertAlmostEqual(out[("20260101", "A")], 0.166667, places=6)
        self.assertAlmostEqual(out[("20260101", "B")], -0.333333, places=6)
        self.assertAlmostEqual(out[("20260101", "C")], 0.166667, places=6)
        self.assertIsNone(out[("20260101", "D")])


class LoadLgImbalanceTest(unittest.TestCase):
    def test_imbalance_formula(self) -> None:
        rows = [
            SimpleNamespace(ts_code="A", buy_lg_amount=100.0, sell_lg_amount=0.0),
            SimpleNamespace(ts_code="B", buy_lg_amount=0.0, sell_lg_amount=100.0),
            SimpleNamespace(ts_code="C", buy_lg_amount=50.0, sell_lg_amount=50.0),
            SimpleNamespace(ts_code="D", buy_lg_amount=0.0, sell_lg_amount=0.0),
            SimpleNamespace(ts_code="E", buy_lg_amount=None, sell_lg_amount=100.0),
        ]
        calls: list[tuple[str, dict]] = []

        class FakeConnection:
            def execute(self, query, params):
                calls.append((str(query), params))
                return SimpleNamespace(fetchall=lambda: rows)

        out = load_lg_imbalance(
            FakeConnection(), "20260101", ["A", "B", "C", "D", "E"]
        )
        self.assertEqual(len(calls), 1)
        self.assertAlmostEqual(out["A"], 1.0)
        self.assertAlmostEqual(out["B"], -1.0)
        self.assertAlmostEqual(out["C"], 0.0)
        self.assertIsNone(out["D"])
        self.assertAlmostEqual(out["E"], -1.0)


if __name__ == "__main__":
    unittest.main()
