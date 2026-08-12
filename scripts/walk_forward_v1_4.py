"""离线可测的 first_board_scoring v1.4 walk-forward 计算模块（不连库、无 IO）。

设计依据：docs/WALK_FORWARD_V1_4_DESIGN.md、docs/FIRST_BOARD_SCORING_V1_4_DESIGN.md
与 schemas/walk_forward_v1_4.json。候选基线为 v1.4 冻结件（eb33675，风险过滤 +
中性截断）：`excluded` 已含过热/分散过滤结果，`is_top2` 为中性确定性截断（每日
≤2，非信号）。执行层沿用 v1.2（市场状态空仓 market_state_skip=["up"]）；止损/
熔断/双槽/成本参数与 v1 一致。v1.4 无评分，故滚动窗口去掉评分区分度列，改为
过滤作用面（n_filter_*）与中性截断键 `amount_yi` 的窗口 Spearman 相关检验。
共享 v1 模块撮合/熔断/门禁/基准函数与 v1.2 模块主账户回放，只读引用，不修改
v1/v1.2 冻结件。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from runtime import PROJECT_ROOT
from walk_forward import (  # noqa: F401
    _mean_of,
    _median_of,
    calmar_ratio,
    compute_gates,
    group_performance,
    has_prices,
    hash_series,
    index_benchmark,
    market_state,
    mother_signal_returns,
    next_n_days,
    one_word_limit_down,
    one_word_limit_up,
    unresolved_corporate_action,
)
from walk_forward_v1_2 import simulate_main_account  # noqa: F401


CONTRACT_PATH = PROJECT_ROOT / "schemas" / "walk_forward_v1_4.json"


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        contract = json.load(stream)
    if contract.get("schema_version") != 1:
        raise RuntimeError("walk_forward 契约版本不是 1")
    return contract


def _safe_spearman(x: pd.Series, y: pd.Series) -> float | None:
    """Spearman 相关（秩相关，无 scipy 依赖）；样本 <3 或任一方差为 0 时返回 None。"""
    xx = pd.to_numeric(x, errors="coerce")
    yy = pd.to_numeric(y, errors="coerce")
    mask = xx.notna() & yy.notna()
    xx, yy = xx[mask], yy[mask]
    if len(xx) < 3 or xx.nunique() < 2 or yy.nunique() < 2:
        return None
    value = xx.rank().corr(yy.rank())
    return None if value is None or math.isnan(value) else round(value, 6)


def rolling_windows(
    cands: pd.DataFrame,
    eligible: pd.DataFrame,
    mother: Mapping[tuple[str, str], dict[str, Any]],
    trades: list[dict[str, Any]],
    calendar: list[str],
    contract: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """v1.4 滚动窗口：过滤作用面 + 母样本/中性 top2 净收益 + 截断键相关性。

    `cands` 为全候选（含已过滤行，用于 n_filter_*）；`eligible` 为 eligible_final
    （母样本统计只对合格行有值）；`corr_amount_yi` 检验中性截断键 `amount_yi`
    在窗口内是否与母样本净收益相关（v1.3 诊断为无证据，预期 ≈ 0）。
    """
    window_cfg = contract["window"]
    length = int(window_cfg["length_trading_days"])
    step = int(window_cfg["step_trading_days"])
    rows: list[dict[str, Any]] = []
    executable_by_date = {t["trade_date"] for t in trades if t["executable"]}
    for window_id, start in enumerate(
            range(0, len(calendar) - length + 1, step)):
        end = start + length
        days = set(calendar[start:end])
        win_full = cands[cands["trade_date"].isin(days)]
        win_elig = eligible[eligible["trade_date"].isin(days)]
        n_eligible = int(len(win_elig))
        n_top2 = int(win_elig["is_top2"].sum())
        n_top1_executable = sum(
            1 for date in days if date in executable_by_date
        )
        mother_returns: list[float] = []
        for row in win_elig.itertuples(index=False):
            value = mother.get((row.trade_date, row.ts_code), {}).get(
                "mother_net_return"
            )
            if value is not None:
                mother_returns.append(float(value))
        top2_returns = [
            float(value) for row in win_elig.itertuples(index=False)
            if row.is_top2
            for value in [mother.get((row.trade_date, row.ts_code), {}).get(
                "mother_net_return")]
            if value is not None
        ]
        mean_mother = (
            sum(mother_returns) / len(mother_returns) if mother_returns else None
        )
        mean_top2 = sum(top2_returns) / len(top2_returns) if top2_returns else None
        corr_amount = None
        if len(win_elig) >= 3:
            corr_amount = _safe_spearman(
                win_elig["amount_yi"],
                win_elig.apply(
                    lambda row: mother.get(
                        (row.trade_date, row.ts_code), {}
                    ).get("mother_net_return"),
                    axis=1,
                ),
            )
        rows.append({
            "window_id": window_id,
            "start_date": calendar[start],
            "end_date": calendar[end - 1],
            "n_trading_days": length,
            "n_eligible": n_eligible,
            "n_top2": n_top2,
            "n_mother_executable": len(mother_returns),
            "n_top1_executable": n_top1_executable,
            "n_filter_overheat": int(win_full["filter_overheat"].sum()),
            "n_filter_dispersion": int(win_full["filter_dispersion"].sum()),
            "n_filtered": int(
                (win_full["filter_overheat"] | win_full["filter_dispersion"])
                .sum()
            ),
            "mother_mean_net": mean_mother,
            "mother_median_net": _median_of(mother_returns),
            "top2_mean_net": mean_top2,
            "discrimination_gap": (
                round(mean_top2 - mean_mother, 6)
                if mean_top2 is not None and mean_mother is not None else None
            ),
            "corr_amount_yi": corr_amount,
        })
    return rows
