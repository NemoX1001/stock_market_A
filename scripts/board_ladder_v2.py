"""离线可测的小本金主板连板梯队策略 v2 计算模块（不连库、无 IO）。

设计依据：docs/BOARD_LADDER_V2_DESIGN.md 与
schemas/board_ladder_v2.json。v2 = 前提扩展（候选池板高扩展 + 题材联合维度）：
- 候选池：U 事件按 kpl 状态/涨停统计解析连续连板数 N ∈ [1,4]，分层
  L1（首板）/ L2（二板）/ L3（三板+四板合并）；5 板及以上与无法解析的事件不进
  候选（审计计数）；其余硬条件复用 v1（主板/非 ST/上市≥60 日/成交额≥5 亿/非一字）。
- 题材联合：D 收盘后可知的题材强度/扩散/地位/高度差特征，仅诊断输出（B2-D4），
  不参与排序；排序沿用 v1.4 中性截断（非信号），按 (trade_date, layer) 分组
  每日每层 ≤2 只。
共享 v1 模块（first_board_scoring.py）的哈希与主板/ST/上市天数工具，只读引用。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from first_board_scoring import (
    is_main_board,
    is_st_name,
    listed_days,
)
from runtime import PROJECT_ROOT


CONTRACT_PATH = PROJECT_ROOT / "schemas" / "board_ladder_v2.json"

_STREAK_RE = re.compile(r"(\d+)连板")
_DAY_BOARD_RE = re.compile(r"(\d+)天(\d+)板")
_UP_STAT_RE = re.compile(r"^(\d+)/(\d+)$")


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        contract = json.load(stream)
    if contract.get("schema_version") != 1:
        raise RuntimeError("board_ladder_v2 契约版本不是 1")
    return contract


def parse_statuses(value: Any) -> list[str]:
    """kpl_statuses_json 列 → 状态字符串列表；空/NaN → []。"""
    if not isinstance(value, str):
        return []
    try:
        parsed = json.loads(value)
    except (ValueError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed]


def board_streak_from_event(row: Mapping[str, Any]) -> int | None:
    """连续连板数：N连板→N / 首板→1 / N天M板(N==M)→N；空时回退 ll_up_stat
    'N/M'(N==M)→N；其余（非连续 N天M板、无法解析）→ None。"""
    best: int | None = None
    for status in parse_statuses(row.get("kpl_statuses_json")):
        match = _STREAK_RE.search(status)
        if match:
            best = max(best or 0, int(match.group(1)))
            continue
        if "首板" in status:
            best = max(best or 0, 1)
            continue
        match = _DAY_BOARD_RE.search(status)
        if match and int(match.group(1)) == int(match.group(2)):
            best = max(best or 0, int(match.group(2)))
    if best is None:
        raw = row.get("ll_up_stat")
        if isinstance(raw, str):
            match = _UP_STAT_RE.match(raw)
            if match and int(match.group(1)) == int(match.group(2)):
                best = int(match.group(1))
    return best


def layer_of(streak: Any, contract: Mapping[str, Any]) -> str | None:
    if streak is None or (isinstance(streak, float) and pd.isna(streak)):
        return None
    value = int(streak)
    for layer in contract["board_streak"]["layers"]:
        if layer["min_streak"] <= value <= layer["max_streak"]:
            return str(layer["id"])
    return None


def candidate_pool_eligible_v2(
    row: Mapping[str, Any], contract: Mapping[str, Any]
) -> tuple[bool, list[str]]:
    """v2 候选池硬条件。返回 (是否合格, 排除原因列表)。

    行级事件必须已解析出连续连板数 N ∈ [1,4]（构建器只对 N∈[1,4] 生成行；
    本函数仍校验以防越界）。其余条件与 v1 完全一致。
    """
    pool = contract["candidate_pool"]
    reasons: list[str] = []

    if str(row.get("event_type", "")) != pool["event_type"]:
        reasons.append("event_type_not_U")
    streak = row.get("board_streak")
    if streak is None or (isinstance(streak, float) and pd.isna(streak)):
        reasons.append("board_streak_unparsed")
    else:
        value = int(streak)
        if value < int(pool["min_streak"]):
            reasons.append("board_streak_below_1")
        if value > int(pool["max_streak"]):
            reasons.append("board_streak_gt_4")
    if not bool(row.get("research_eligible_post_close")):
        reasons.append("not_research_eligible_post_close")
    if bool(row.get("event_conflict")):
        reasons.append("event_conflict")
    if bool(row.get("source_gap")):
        reasons.append("source_gap")
    if not is_main_board(row.get("ts_code"), contract):
        reasons.append("not_main_board")
    if is_st_name(row.get("name")):
        reasons.append("st_excluded")
    days = listed_days(str(row.get("trade_date", "")), row.get("list_date"))
    if days is None or days < int(pool["min_listed_days"]):
        reasons.append("listed_below_60_days")
    amount_yi = row.get("amount_yi")
    min_amount = float(pool["min_amount_yi"])
    if amount_yi is None or pd.isna(amount_yi) or float(amount_yi) <= min_amount:
        reasons.append("amount_below_5_yi")
    first_time = row.get("ll_first_time")
    zero_sentinel = bool(row.get("ll_zero_time_sentinel"))
    if not pool["non_one_word_board"]:
        pass
    elif first_time is None or (
        isinstance(first_time, float) and pd.isna(first_time)
    ) or zero_sentinel:
        reasons.append("first_limit_time_unreliable")
    elif float(first_time) <= float(pool["first_limit_time_min"]):
        reasons.append("one_word_board_open_instant")
    return not reasons, reasons


def rank_and_cut_per_layer(
    frame: pd.DataFrame, contract: Mapping[str, Any]
) -> pd.DataFrame:
    """非信号中性截断：按 (trade_date, layer) 分组，amount_yi 降序 + ts_code
    升序确定性排序，每日每层 ≤2 只（契约 selection.max_candidates_per_day_per_layer）。"""
    out = frame.copy()
    out["rank_in_day"] = ""
    out["is_top2"] = False
    selection = contract["selection"]
    eligible = ~out["excluded"]
    if not eligible.any():
        return out
    ranked = out.loc[eligible].copy()
    ranked["_amount"] = pd.to_numeric(ranked["amount_yi"], errors="coerce")
    sort_columns = [
        "_amount" if rule["column"] == "amount_yi" else str(rule["column"])
        for rule in selection["sort"]
    ]
    ascending = [bool(rule["ascending"]) for rule in selection["sort"]]
    ranked = ranked.sort_values(
        sort_columns, ascending=ascending, kind="mergesort", na_position="last",
    )
    ranked["rank_in_day"] = (
        ranked.groupby(["trade_date", "layer"], sort=False).cumcount() + 1
    ).astype(str)
    ranked["is_top2"] = (
        ranked["rank_in_day"].astype(int)
        <= int(selection["max_candidates_per_day_per_layer"])
    )
    out.loc[ranked.index, "rank_in_day"] = ranked["rank_in_day"]
    out.loc[ranked.index, "is_top2"] = ranked["is_top2"]
    return out
