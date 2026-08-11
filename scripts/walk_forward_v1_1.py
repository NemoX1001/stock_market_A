"""离线可测的 first_board_scoring v1.1 walk-forward 计算模块（不连库、无 IO）。

设计依据：docs/WALK_FORWARD_V1_REPORT_DESIGN.md、docs/FIRST_BOARD_SCORING_V1_1_DESIGN.md
与 schemas/walk_forward_v1_1.json。与 v1（walk_forward.py）唯一差异：
候选含竞价分 score_auction 与概念缺失惩罚列，滚动窗口在 event/theme/fund/market
之外新增 auction 的均值与区分度（corr_auction）；其余撮合/熔断/门禁口径与 v1 完全一致。
共享 v1 模块工具函数，只读引用，不修改 v1 冻结件。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from runtime import PROJECT_ROOT
from walk_forward import (  # noqa: F401
    _mean_of,
    _median_of,
    _quantile_of,
    _safe_corr,
    calmar_ratio,
    compute_gates,
    group_performance,
    has_prices,
    hash_series,
    index_benchmark,
    mother_signal_returns,
    one_word_limit_down,
    one_word_limit_up,
    simulate_main_account,
    unresolved_corporate_action,
)


CONTRACT_PATH = PROJECT_ROOT / "schemas" / "walk_forward_v1_1.json"


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        contract = json.load(stream)
    if contract.get("schema_version") != 1:
        raise RuntimeError("walk_forward 契约版本不是 1")
    return contract


def rolling_windows(
    eligible: pd.DataFrame,
    mother: Mapping[tuple[str, str], dict[str, Any]],
    trades: list[dict[str, Any]],
    calendar: list[str],
    contract: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """滚动窗口稳定性（权重冻结，仅报告）；v1.1 增加竞价分均值与区分度。"""
    window_cfg = contract["window"]
    length = int(window_cfg["length_trading_days"])
    step = int(window_cfg["step_trading_days"])
    rows: list[dict[str, Any]] = []
    executable_by_date = {t["trade_date"] for t in trades if t["executable"]}
    for window_id, start in enumerate(range(0, len(calendar) - length + 1, step)):
        end = start + length
        days = set(calendar[start:end])
        win = eligible[eligible["trade_date"].isin(days)]
        n_eligible = int(len(win))
        n_top2 = int(win["is_top2"].sum())
        n_top1_executable = sum(
            1 for date in days if date in executable_by_date
        )
        mother_returns: list[float] = []
        for row in win.itertuples(index=False):
            value = mother.get((row.trade_date, row.ts_code), {}).get(
                "mother_net_return"
            )
            if value is not None:
                mother_returns.append(float(value))
        top2_returns = [
            float(value) for row in win.itertuples(index=False)
            if row.is_top2
            for value in [mother.get((row.trade_date, row.ts_code), {}).get(
                "mother_net_return")]
            if value is not None
        ]
        mean_mother = (
            sum(mother_returns) / len(mother_returns) if mother_returns else None
        )
        mean_top2 = sum(top2_returns) / len(top2_returns) if top2_returns else None
        corr: dict[str, float | None] = {
            "event": None, "theme": None, "fund": None,
            "market": None, "auction": None,
        }
        pairs = []
        for row in win.itertuples(index=False):
            value = mother.get((row.trade_date, row.ts_code), {}).get(
                "mother_net_return"
            )
            if value is not None:
                pairs.append((row.score_event, row.score_theme,
                              row.score_fund, row.score_market,
                              row.score_auction, float(value)))
        if len(pairs) >= 3:
            frame = pd.DataFrame(pairs, columns=[
                "score_event", "score_theme", "score_fund", "score_market",
                "score_auction", "mother_net_return",
            ])
            for name in ("event", "theme", "fund", "market", "auction"):
                corr[name] = _safe_corr(
                    frame[f"score_{name}"], frame["mother_net_return"]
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
            "mean_score_event": _mean_of(win["score_event"]),
            "mean_score_theme": _mean_of(win["score_theme"]),
            "mean_score_fund": _mean_of(win["score_fund"]),
            "mean_score_market": _mean_of(win["score_market"]),
            "mean_score_auction": _mean_of(win["score_auction"]),
            "total_score_p25": _quantile_of(win["total_score"], 0.25),
            "total_score_p50": _quantile_of(win["total_score"], 0.50),
            "total_score_p75": _quantile_of(win["total_score"], 0.75),
            "mother_mean_net": mean_mother,
            "mother_median_net": _median_of(mother_returns),
            "top2_mean_net": mean_top2,
            "discrimination_gap": (
                round(mean_top2 - mean_mother, 6)
                if mean_top2 is not None and mean_mother is not None else None
            ),
            "corr_event": corr["event"],
            "corr_theme": corr["theme"],
            "corr_fund": corr["fund"],
            "corr_market": corr["market"],
            "corr_auction": corr["auction"],
        })
    return rows
