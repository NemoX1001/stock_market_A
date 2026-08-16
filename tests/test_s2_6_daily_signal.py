"""S2-6 每日信号工具离线测试（不连库）。

覆盖 A 线标记纯函数：情绪档锚点（冷≤11/热≥20）、封单中位（当日 eligible 池、
排除 excluded 行）、is_a1..is_b1 语义、按选择线覆盖 is_signal（可成交=非一字板）。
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
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from s2_6_daily_signal import (  # noqa: E402
    BOOL_COLUMNS,
    add_a_line_markers,
    apply_selection,
    sentiment_of,
)


def base_rows() -> list[dict]:
    """两日合成帧：day1 4 只 eligible（中位 0.25），day2 2 只（中位 0.65）。"""
    rows: list[dict] = []
    spec = [
        # day1 20260101（eligible=4 → 冷）
        ("A", "20260101", 0.1, True, True, True, "L1", "up", False, False),
        ("B", "20260101", 0.2, True, True, False, "L1", "up", False, False),
        ("C", "20260101", 0.3, True, True, True, "L1", "up", False, False),
        ("D", "20260101", 0.4, False, True, False, "L1", "up", False, False),
        ("G", "20260101", 0.9, True, True, True, "L1", "up", False, True),  # excluded
        # day2 20260102（eligible=2 → 冷）
        ("E", "20260102", 0.6, True, True, True, "L1", "range", True, False),
        ("F", "20260102", 0.7, True, True, False, "L1", "down", False, False),
    ]
    for code, date, ratio, early, diff, leader, layer, state, one_word, excluded in spec:
        rows.append({
            "trade_date": date, "ts_code": code,
            "excluded": excluded,
            "limit_amount_ratio": ratio,
            "is_sel_f4": early,
            "theme_diffusion_ge3": diff,
            "theme_leader": leader,
            "layer": layer,
            "market_state": state,
            "one_word_t_open": one_word,
            "max_board_height": 5,
        })
    return rows


def frame_of(rows: list[dict]) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    for column in ("excluded", "is_sel_f4", "theme_diffusion_ge3",
                   "theme_leader", "one_word_t_open"):
        frame[column] = frame[column].astype(bool)
    return frame


class SentimentAnchorTest(unittest.TestCase):
    def test_cold_boundary(self) -> None:
        self.assertEqual(sentiment_of(0), "冷")
        self.assertEqual(sentiment_of(11), "冷")

    def test_mid_band(self) -> None:
        self.assertEqual(sentiment_of(12), "中")
        self.assertEqual(sentiment_of(19), "中")

    def test_hot_boundary(self) -> None:
        self.assertEqual(sentiment_of(20), "热")
        self.assertEqual(sentiment_of(49), "热")


class MarkerTest(unittest.TestCase):
    def test_seal_median_excludes_excluded(self) -> None:
        frame = add_a_line_markers(frame_of(base_rows()))
        day1 = frame[frame["trade_date"] == "20260101"]
        self.assertAlmostEqual(day1["seal_med"].iloc[0], 0.25)  # [0.1,0.2,0.3,0.4]，排除 G
        day2 = frame[frame["trade_date"] == "20260102"]
        self.assertAlmostEqual(day2["seal_med"].iloc[0], 0.65)  # [0.6,0.7]

    def test_sentiment_mapping(self) -> None:
        frame = add_a_line_markers(frame_of(base_rows()))
        self.assertTrue((frame["sentiment"] == "冷").all())  # 4 与 2 均 ≤11

    def test_a1_semantics(self) -> None:
        frame = add_a_line_markers(frame_of(base_rows()))
        expect = {
            "A": False, "B": False, "C": True, "D": False, "G": False,
            "E": False, "F": True,
        }
        got = dict(zip(frame["ts_code"], frame["is_a1"].astype(bool)))
        for code, value in expect.items():
            self.assertEqual(got[code], value, f"{code} is_a1")

    def test_a2_a4_b1(self) -> None:
        frame = add_a_line_markers(frame_of(base_rows()))
        by_code = frame.set_index("ts_code")
        self.assertTrue(by_code.loc["C", "is_a2"])   # a1 ∧ leader
        self.assertFalse(by_code.loc["C", "is_a3"])  # 冷
        self.assertTrue(by_code.loc["C", "is_a4"])   # up
        self.assertFalse(by_code.loc["C", "is_b1"])  # up 非弱市
        self.assertTrue(by_code.loc["F", "is_b1"])   # down ∧ L1 ∧ 早封 ∧ 封单强
        self.assertFalse(by_code.loc["E", "is_b1"])  # 封单弱（0.6<0.65）

    def test_hot_day_all_a3(self) -> None:
        rows = base_rows()
        for i in range(20):  # day3 20 只 eligible → 热
            rows.append({
                "trade_date": "20260103", "ts_code": f"H{i:03d}",
                "excluded": False, "limit_amount_ratio": 2.0,
                "is_sel_f4": True, "theme_diffusion_ge3": True,
                "theme_leader": True, "layer": "L1", "market_state": "up",
                "one_word_t_open": False, "max_board_height": 5,
            })
        frame = add_a_line_markers(frame_of(rows))
        day3 = frame[frame["trade_date"] == "20260103"]
        self.assertTrue((day3["sentiment"] == "热").all())
        self.assertTrue((day3["is_a1"]).all())
        self.assertTrue((day3["is_a2"]).all())
        self.assertTrue((day3["is_a3"]).all())
        self.assertTrue((day3["is_a4"]).all())
        self.assertFalse(day3["is_b1"].any())

    def test_apply_selection_signal(self) -> None:
        frame = add_a_line_markers(frame_of(base_rows()))
        frame = apply_selection(frame, "a1")
        expect = {
            "A": False, "B": False, "C": True, "D": False, "G": False,
            "E": False, "F": True,
        }
        got = dict(zip(frame["ts_code"], frame["is_signal"].astype(bool)))
        for code, value in expect.items():
            self.assertEqual(got[code], value, f"{code} is_signal(a1)")

    def test_one_word_not_fillable(self) -> None:
        frame = add_a_line_markers(frame_of(base_rows()))
        frame = apply_selection(frame, "b1")
        by_code = frame.set_index("ts_code")
        self.assertTrue(by_code.loc["F", "is_signal"])  # b1 且非一字板
        # E：a1=False（封单弱）故 b1 False；构造一字板 a1 行验证排除
        rows = base_rows()
        rows.append({
            "trade_date": "20260103", "ts_code": "H000",
            "excluded": False, "limit_amount_ratio": 2.0,
            "is_sel_f4": True, "theme_diffusion_ge3": True,
            "theme_leader": False, "layer": "L1", "market_state": "down",
            "one_word_t_open": True, "max_board_height": 5,
        })
        f2 = apply_selection(add_a_line_markers(frame_of(rows)), "b1")
        self.assertFalse(f2.set_index("ts_code").loc["H000", "is_signal"])


if __name__ == "__main__":
    unittest.main()
