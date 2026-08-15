"""离线可测的 walk-forward S2+选择层计算模块（不连库、无 IO）。

设计依据：docs/WALK_FORWARD_S2_1_DESIGN.md、docs/S2_INTERACTION_U1_EVIDENCE.md
（A 级 5 特征）与 schemas/walk_forward_s2_1.json。本模块是 walk_forward_s2.py 的
薄扩展：池/执行/门禁/对照线全部复用 S2（题材领涨 + T 日 up_limit 买入 → T+1 卖
+ v1.2 纪律 + 弹性门禁 e1-e6），新增 U1 A 级特征选择层（单变量纪律）：

- main       = S2 主口径复现基线（题材领涨 + 过热空仓）
- sel_f6     = main + limit_amount_ratio >= 冻结中位（U1 F6 封单强）
- sel_f4     = main + ll_first_time <= 冻结中位（U1 F4 首封早）
- sel_f2     = 退化线不实现：冻结候选 theme_leader 合格行 334/334 全为 top3
               （题材领涨蕴含 top3），与基线重合（契约 selection_layers 登记）
- no_overheat / t1_open_exit = S2 描述性对照线复现（不判门禁）

阈值锚点 = 冻结 v2 候选合格行（excluded=False，n=6,085）中位，可在冻结
candidates.csv.gz 上复现（无需数据库）；验收器会从冻结 CSV 重算中位并与契约
交叉核对。数据质量红线（U13 对称 adj）与 S2 完全一致。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from runtime import PROJECT_ROOT
from walk_forward_s2 import (  # noqa: F401  (re-export 复用全部 S2 函数)
    DESCRIPTIVE_LINES as DESCRIPTIVE_LINES,
    LAYERS as LAYERS,
    SKIP_REASON_MARKET_STATE as SKIP_REASON_MARKET_STATE,
    _adj_pair,
    _simulate_s2_account_v1,
    apply_overheat_filter,
    compute_gates_elastic,
    elastic_stats,
    line_stats_row_s2,
    load_contract as _load_contract_s2,
    mark_selection,
    s2_mother_map,
    simulate_s2_account,
    to_numeric,
)


CONTRACT_PATH = PROJECT_ROOT / "schemas" / "walk_forward_s2_1.json"

# 门禁线 = S2 基线 + U1 选择层；描述线 = S2 对照线复现
GATE_LINES = ("main", "sel_f6", "sel_f4")
DESCRIPTIVE_LINES = ("no_overheat", "t1_open_exit")
ALL_LINES = GATE_LINES + DESCRIPTIVE_LINES
SELECTION_LINES = ("sel_f6", "sel_f4")


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    contract = _load_contract_s2(path)
    if contract.get("dataset") != "walk_forward_s2_1":
        raise RuntimeError("契约 dataset 不是 walk_forward_s2_1")
    return contract


def apply_selection(
    frame: pd.DataFrame, contract: Mapping[str, Any]
) -> pd.DataFrame:
    """按契约 selection_layers 冻结阈值写 sel_f6/sel_f4 布尔列（全池行）。

    sel_f6 = limit_amount_ratio >= 冻结中位；sel_f4 = ll_first_time <= 冻结中位；
    缺失值一律 False（不进选择线候选，计数在池走查可见）。
    """
    out = frame.copy()
    layers = contract["selection_layers"]
    med_lr = float(layers["medians_anchor"]["limit_amount_ratio_median"])
    med_ft = float(layers["medians_anchor"]["ll_first_time_median"])
    lr = to_numeric(out["limit_amount_ratio"])
    ft = to_numeric(out["ll_first_time"])
    out["sel_f6"] = lr.notna() & (lr >= med_lr)
    out["sel_f4"] = ft.notna() & (ft <= med_ft)
    return out


def line_candidates(frame: pd.DataFrame, line: str) -> pd.DataFrame:
    """线候选：main/t1_open_exit = 合格且不过热；no_overheat = 仅合格；
    sel_f6/sel_f4 = 合格且不过热且命中选择层。"""
    eligible = ~frame["excluded"]
    if line == "no_overheat":
        mask = eligible
    else:
        mask = eligible & ~frame["filter_overheat"]
        if line == "sel_f6":
            mask = mask & frame["sel_f6"]
        elif line == "sel_f4":
            mask = mask & frame["sel_f4"]
    return frame[mask].reset_index(drop=True)


def hypothesis_lines_stats_s2_1(
    trades_by_line: Mapping[tuple[str, str], list[dict[str, Any]]],
    equity_by_line: Mapping[tuple[str, str], list[dict[str, Any]]],
    contract: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """每层 × 线弹性统计：main/sel_f6/sel_f4 判 e1-e6；对照线仅描述。"""
    min_executable = int(contract["gates"]["elastic"]
                         ["e5_min_executable_trades"]["threshold"])
    rows: list[dict[str, Any]] = []
    for layer in LAYERS:
        for line in ALL_LINES:
            trades = trades_by_line.get((layer, line), [])
            equity = equity_by_line.get((layer, line), [])
            if line == "main":
                note = "S2 主口径基线（判弹性门禁 e1-e6）"
            elif line == "sel_f6":
                note = "U1 选择层：+封单强（limit_amount_ratio>=冻结中位，判弹性门禁 e1-e6）"
            elif line == "sel_f4":
                note = "U1 选择层：+首封早（ll_first_time<=冻结中位，判弹性门禁 e1-e6）"
            elif line == "no_overheat":
                note = "描述性对照线（无过热过滤，隔离过热效应，不判门禁）"
            else:
                note = "描述性对照线（S2-B：T+1 开盘卖，无盘中止损，不判门禁）"
            if line in GATE_LINES:
                if len([t for t in trades if t["executable"]]) < min_executable:
                    note += "；成交不足 30 笔仅描述"
            rows.append(line_stats_row_s2(layer, line, trades, equity,
                                          contract, note=note))
    return rows
