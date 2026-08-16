"""S2-6 A 线共享纯函数（信号 CSV 装载 / a1 掩码 / 并行记账计数）。

供 run_s2_6_daily（每日编排）与 fill_s2_6_trades（trades 预填/回填）共用，
避免两工具互相导入造成循环依赖。全部为纯函数，可离线测试。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

REQUIRED_COLUMNS = [
    "trade_date", "ts_code", "name", "layer", "board_streak",
    "theme_leader", "up_limit", "one_word_t_open", "excluded",
    "market_state", "sentiment", "seal_med", "max_board_height",
    "is_a1", "is_a2", "is_a3", "is_a4", "is_b1",
]
BOOL_COLUMNS = [
    "one_word_t_open", "excluded", "theme_leader",
    "is_a1", "is_a2", "is_a3", "is_a4", "is_b1",
]


def load_a_line_signal_csv(path: Path) -> pd.DataFrame:
    """读取 s2_6_daily_signal 产出的信号 CSV（fmt 规范化单元格）。"""
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    missing = [column for column in REQUIRED_COLUMNS
               if column not in frame.columns]
    if missing:
        raise RuntimeError(f"信号 CSV 缺少列: {', '.join(missing)}")
    for column in BOOL_COLUMNS:
        frame[column] = frame[column].astype(str).eq("1")
    frame["up_limit"] = pd.to_numeric(frame["up_limit"], errors="coerce")
    return frame


def a1_signal_mask(frame: pd.DataFrame) -> pd.Series:
    """A 线判定线 a1 的可成交掩码（eligible ∧ a1 ∧ 非一字板，与 S2-5 一致）。"""
    return (
        (~frame["excluded"].astype(bool))
        & frame["is_a1"].astype(bool)
        & (~frame["one_word_t_open"].astype(bool))
    )


def parallel_counts(frame: pd.DataFrame) -> dict[str, int]:
    """并行记账线当日计数（a1 全量含一字板；可成交口径另有 is_signal）。"""
    return {
        "a1": int(frame["is_a1"].sum()),
        "a2": int(frame["is_a2"].sum()),
        "a3": int(frame["is_a3"].sum()),
        "a4": int(frame["is_a4"].sum()),
        "b1": int(frame["is_b1"].sum()),
    }


def first_value(frame: pd.DataFrame, column: str) -> Any:
    """取 CSV 首行的列值（空帧返回空串）。"""
    return str(frame[column].iloc[0]) if len(frame) else ""
