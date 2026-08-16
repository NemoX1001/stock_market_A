"""S2-6 验收器离线测试（不连库）。

覆盖：列契约（S2-6 A 线契约）、业务键唯一、行哈希复算、布尔列合法性、
is_a1..is_b1 / is_signal / sentiment 语义检查。
"""
from __future__ import annotations

import io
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

from m6_daily_signal import fmt, hash_series  # noqa: E402
from s2_6_daily_signal import (  # noqa: E402
    BOOL_COLUMNS,
    SIGNAL_COLUMNS,
    add_a_line_markers,
    apply_selection,
)
from verify_s2_6_daily_signal import (  # noqa: E402
    check_schema,
    check_semantics,
    rebuild_row_hash,
)


def build_valid_frame(selection: str = "a1") -> pd.DataFrame:
    base = {column: None for column in SIGNAL_COLUMNS}
    rows = [
        dict(base, trade_date="20260101", ts_code="C", excluded=False,
             limit_amount_ratio=0.4, is_sel_f4=True,
             theme_diffusion_ge3=True, theme_leader=True, layer="L1",
             market_state="up", one_word_t_open=False, max_board_height=5,
             board_streak=1, name="测试", up_limit=10.0),
        dict(base, trade_date="20260101", ts_code="D", excluded=False,
             limit_amount_ratio=0.3, is_sel_f4=False,
             theme_diffusion_ge3=True, theme_leader=False, layer="L1",
             market_state="up", one_word_t_open=False, max_board_height=5,
             board_streak=1, name="测试2", up_limit=10.0),
    ]
    frame = pd.DataFrame(rows)
    for column in BOOL_COLUMNS:
        frame[column] = [bool(v) if v is not None else False
                         for v in frame[column]]
    frame = add_a_line_markers(frame)
    frame = apply_selection(frame, selection)
    for column in BOOL_COLUMNS:
        frame[column] = frame[column].astype(bool)
    frame["row_hash"] = hash_series(
        frame, [c for c in SIGNAL_COLUMNS if c != "row_hash"])
    return frame[SIGNAL_COLUMNS + ["row_hash"]]


class SchemaTest(unittest.TestCase):
    def test_valid_frame_passes(self) -> None:
        frame = build_valid_frame("a1")
        check_schema(frame)
        check_semantics(frame, "a1")

    def test_wrong_column_order_raises(self) -> None:
        frame = build_valid_frame("a1")
        frame = frame[["row_hash"] + [c for c in frame.columns if c != "row_hash"]]
        with self.assertRaises(RuntimeError):
            check_schema(frame)

    def test_duplicate_business_key_raises(self) -> None:
        frame = build_valid_frame("a1")
        dup = pd.concat([frame, frame.iloc[[0]]], ignore_index=True)
        with self.assertRaises(RuntimeError):
            check_schema(dup)

    def test_tampered_hash_raises(self) -> None:
        frame = build_valid_frame("a1")
        frame.loc[0, "limit_amount_ratio"] = 0.99
        with self.assertRaises(RuntimeError):
            check_schema(frame)

    def test_bad_boolean_raises(self) -> None:
        frame = build_valid_frame("a1")
        frame.loc[0, "is_a1"] = "yes"
        with self.assertRaises(RuntimeError):
            check_schema(frame)

    def test_signal_semantics_wrong_selection_raises(self) -> None:
        frame = build_valid_frame("a1")
        with self.assertRaises(RuntimeError):
            check_semantics(frame, "b1")  # 用错选择线 → is_signal 语义不匹配

    def test_csv_roundtrip_hash(self) -> None:
        # fmt 规范化 CSV 往返：读回为 str 后哈希必须复算一致（2026-08-16 修复点）
        frame = build_valid_frame("a1")
        export = pd.DataFrame(
            {column: [fmt(value) for value in frame[column]]
             for column in frame.columns}
        )
        csv_frame = pd.read_csv(
            io.StringIO(export.to_csv(index=False)),
            dtype=str, keep_default_na=False,
        )
        rebuilt = rebuild_row_hash(csv_frame)
        self.assertTrue((rebuilt == csv_frame["row_hash"]).all())


if __name__ == "__main__":
    unittest.main()
