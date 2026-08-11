"""离线可测的 first_board_scoring v1.2 walk-forward 计算模块（不连库、无 IO）。

设计依据：docs/WALK_FORWARD_V1_REPORT_DESIGN.md、docs/FIRST_BOARD_SCORING_V1_2_DESIGN.md
与 schemas/walk_forward_v1_2.json。与 v1（walk_forward.py）唯一差异：执行层新增
市场状态空仓纪律（V1.1-D3 激活）——D+1 盘前按信号日 D 收盘口径的 SH 20 日累计
收益判定市场状态，命中的状态（契约 execution.market_state_skip，v1.2 = ["up"]）
当日不买入并记 `market_state_skip` 标记（非熔断，统计为按纪律空仓）。
候选基线为 v1 冻结件（449f626）；评分骨架、止损/熔断/双槽/成本参数与 v1 一致。
共享 v1 模块撮合/熔断/门禁/基准函数，只读引用，不修改 v1 冻结件。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from runtime import PROJECT_ROOT
from walk_forward import (  # noqa: F401
    _trade_record,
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
    rolling_windows,
    simulate_main_account as _simulate_main_account_v1,
    unresolved_corporate_action,
)


CONTRACT_PATH = PROJECT_ROOT / "schemas" / "walk_forward_v1_2.json"


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        contract = json.load(stream)
    if contract.get("schema_version") != 1:
        raise RuntimeError("walk_forward 契约版本不是 1")
    return contract


def simulate_main_account(
    candidates: pd.DataFrame,
    day_map: Mapping[tuple[str, str], Mapping[str, Any]],
    calendar: list[str],
    contract: Mapping[str, Any],
    sh_cum20: Mapping[str, float | None] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """主账户 Top1 双槽回放；v1.2 在市场状态命中的信号日跳过买入。

    市场状态按信号日 D 收盘口径判定（`sh_cum20[D]`，含 D 当日 SH 收益），
    D+1 9:29 决策前完全可观测；命中 `execution.market_state_skip` 的候选生成
    `market_state_skip=True` 记录（executable=False，skipped_reason=market_state_up），
    不进入撮合，也不触发熔断计数。其余逻辑与 v1 完全一致。
    """
    candidates = candidates[
        (~candidates["excluded"]) & candidates["is_top2"]
        & (candidates["rank_in_day"] == 1)
    ].reset_index(drop=True)
    skip_states = set(contract["execution"].get("market_state_skip") or [])
    if not skip_states or sh_cum20 is None:
        trades, equity = _simulate_main_account_v1(
            candidates, day_map, calendar, contract
        )
        for trade in trades:
            trade.setdefault("market_state_skip", False)
        return trades, equity

    date_index = {date: index for index, date in enumerate(calendar)}
    skip_records: list[dict[str, Any]] = []
    keep_mask: list[bool] = []
    for row in candidates.itertuples(index=False):
        state = market_state(sh_cum20.get(str(row.trade_date)), contract)
        if state in skip_states:
            d1_date = next_n_days(
                calendar, date_index, str(row.trade_date), 1
            )
            record = _trade_record({
                "trade_date": row.trade_date,
                "ts_code": row.ts_code,
                "name": row.name,
                "rank_in_day": row.rank_in_day,
                "total_score": row.total_score,
                "circ_mv_yi": row.circ_mv_yi,
                "d1_trade_date": d1_date,
            }, contract)
            record["market_state_skip"] = True
            record["skipped_reason"] = "market_state_up"
            skip_records.append(record)
            keep_mask.append(False)
        else:
            keep_mask.append(True)
    keep = candidates[keep_mask].reset_index(drop=True)
    trades, equity = _simulate_main_account_v1(
        keep, day_map, calendar, contract
    )
    for trade in trades:
        trade.setdefault("market_state_skip", False)
    trades = sorted(
        trades + skip_records,
        key=lambda trade: (str(trade["trade_date"]), str(trade["ts_code"])),
    )
    return trades, equity
