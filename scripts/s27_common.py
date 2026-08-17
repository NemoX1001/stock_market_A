"""S2-7 BC1 线共享纯函数（信号 CSV 装载 / bc1 掩码）。

供未来的 run_s2_7_daily（每日编排）与 fill_s2_7_trades（trades 预填/回填）
共用，避免两工具互相导入造成循环依赖。全部为纯函数，可离线测试。
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

REQUIRED_COLUMNS = [
    "trade_date", "ts_code", "name", "layer", "board_streak",
    "theme_leader", "up_limit", "one_word_t_open", "excluded",
    "is_a1", "is_bc1", "theme_lead_share_delta", "lg_imb",
]
BOOL_COLUMNS = [
    "one_word_t_open", "excluded", "theme_leader", "is_a1", "is_bc1",
]


def load_bc1_signal_csv(path: Path) -> pd.DataFrame:
    """读取 s2_7_daily_signal 产出的信号 CSV（fmt 规范化单元格）。"""
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    missing = [column for column in REQUIRED_COLUMNS
               if column not in frame.columns]
    if missing:
        raise RuntimeError(f"信号 CSV 缺少列: {', '.join(missing)}")
    for column in BOOL_COLUMNS:
        frame[column] = frame[column].astype(str).eq("1")
    frame["up_limit"] = pd.to_numeric(frame["up_limit"], errors="coerce")
    return frame


def bc1_signal_mask(frame: pd.DataFrame) -> pd.Series:
    """BC1 判定线的可成交掩码（eligible ∧ bc1 ∧ 非一字板）。"""
    return (
        (~frame["excluded"].astype(bool))
        & frame["is_bc1"].astype(bool)
        & (~frame["one_word_t_open"].astype(bool))
    )
