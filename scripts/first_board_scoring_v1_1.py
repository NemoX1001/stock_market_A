"""离线可测的小本金首板评分 v1.1 计算模块（不连库、无 IO）。

设计依据：docs/FIRST_BOARD_SCORING_V1_1_DESIGN.md 与
schemas/first_board_scoring_v1_1.json。v1.1 = 特征集版本：激活竞价分
（D+1 9:25 盘前，auction_scope=pre_open，w5=0.2）+ 概念缺失惩罚
（V1.1-D2，total_score 减冻结常量）。候选池新增 V1.1-D6 高开硬过滤
（d1_gap_pct ≥ max_d1_gap_pct 可观测时排除）。
共享 v1 模块（first_board_scoring.py）的候选池/断点评分/哈希工具函数，
只读引用，不修改 v1 冻结件。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from first_board_scoring import (  # noqa: E402
    _break_score,
    is_main_board,
    is_st_name,
    listed_days,
    market_metrics_day,
    rank_and_cut,
)
from runtime import PROJECT_ROOT


CONTRACT_PATH = PROJECT_ROOT / "schemas" / "first_board_scoring_v1_1.json"


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        contract = json.load(stream)
    if contract.get("schema_version") != 1:
        raise RuntimeError("first_board_scoring 契约版本不是 1")
    return contract


def candidate_pool_eligible(
    row: Mapping[str, Any], contract: Mapping[str, Any]
) -> tuple[bool, list[str]]:
    """候选池硬条件（v1 §3 + V1.1-D6 高开硬过滤）。返回 (是否合格, 排除原因列表)。"""
    pool = contract["candidate_pool"]
    reasons: list[str] = []

    if str(row.get("event_type", "")) != pool["event_type"]:
        reasons.append("event_type_not_U")
    ll_limit_times = row.get("ll_limit_times")
    if ll_limit_times is None or (
        isinstance(ll_limit_times, float) and pd.isna(ll_limit_times)
    ) or int(ll_limit_times) != pool["limit_times"]:
        reasons.append("not_first_board")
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
    if days is None or days < pool["min_listed_days"]:
        reasons.append("listed_below_60_days")
    amount_yi = row.get("amount_yi")
    min_amount = pool["min_amount_yi"]
    if amount_yi is None or pd.isna(amount_yi) or amount_yi <= min_amount:
        reasons.append("amount_below_5_yi")
    first_time = row.get("ll_first_time")
    zero_sentinel = bool(row.get("ll_zero_time_sentinel"))
    if not pool["non_one_word_board"]:
        pass
    elif first_time is None or (
        isinstance(first_time, float) and pd.isna(first_time)
    ) or zero_sentinel:
        reasons.append("first_limit_time_unreliable")
    elif float(first_time) <= pool["first_limit_time_min"]:
        reasons.append("one_word_board_open_instant")
    gap = row.get("d1_gap_pct")
    if pool.get("non_one_word_open_gap"):
        max_gap = pool.get("max_d1_gap_pct")
        if gap is not None and not (
            isinstance(gap, float) and pd.isna(gap)
        ) and max_gap is not None and float(gap) >= float(max_gap):
            reasons.append("one_word_open_gap_risk")
    return not reasons, reasons


def _component(
    features: Mapping[str, Any], keys: list[str], specs: list[Mapping[str, Any]],
    labels: list[str], missing: list[str],
) -> float:
    scores: list[float] = []
    for key, spec, label in zip(keys, specs, labels):
        score = _break_score(features.get(key), spec)
        if score is None:
            missing.append(label)
            scores.append(0.0)
        else:
            scores.append(score)
    return round(sum(scores) / len(scores), 6)


def score_components(
    features: Mapping[str, Any], contract: Mapping[str, Any]
) -> tuple[dict[str, float], list[str], bool]:
    """分项评分（0-1）+ 缺失原因 + 概念缺失标记。竞价分生效（w5=0.2，pre_open）。"""
    breaks = contract["scoring"]["component_breaks"]
    missing: list[str] = []

    score_event = _component(
        features,
        ["primary_source", "ll_open_times", "ll_first_time", "limit_amount_ratio"],
        [
            {
                "limit_list_d": 1.0, "kpl_list_fallback": 0.5,
                "kpl_list_unconfirmed": 0.5, "unresolved": 0.0,
                "default": 0.5,
            },
            breaks["event_open_times"],
            breaks["event_first_time"],
            breaks["event_limit_amount_ratio"],
        ],
        ["missing_primary_source", "missing_open_times",
         "missing_first_time", "missing_limit_amount_ratio"],
        missing,
    )
    concept_keys = [
        "max_u_market_share", "max_hot_num",
        "broad_u_concept_count", "max_is_top3_u_member",
    ]
    score_theme = _component(
        features,
        concept_keys,
        [
            breaks["theme_u_market_share"], breaks["theme_hot_num"],
            breaks["theme_broad_u_concept_count"], breaks["theme_is_top3"],
        ],
        ["missing_u_market_share", "missing_hot_num",
         "missing_broad_u_concept_count", "missing_is_top3"],
        missing,
    )
    score_fund = _component(
        features,
        ["amount_yi", "circ_mv_yi", "vol_ratio", "turnover_rate",
         "top_list_event_count"],
        [
            breaks["fund_amount_yi"], breaks["fund_circ_mv_yi"],
            breaks["fund_vol_ratio"], breaks["fund_turnover_rate"],
            {"yes": breaks["fund_top_list"]["listed"],
             "no": breaks["fund_top_list"]["not_listed"]},
        ],
        ["missing_amount_yi", "missing_circ_mv_yi", "missing_vol_ratio",
         "missing_turnover_rate", "missing_top_list"],
        missing,
    )
    score_market = _component(
        features,
        ["promotion_rate", "broken_rate", "market_amount_yi", "sh_index_pct"],
        [
            breaks["market_promotion_rate"], breaks["market_broken_rate"],
            breaks["market_amount_yi"], breaks["market_index_pct"],
        ],
        ["missing_promotion_rate", "missing_broken_rate",
         "missing_market_amount_yi", "missing_sh_index_pct"],
        missing,
    )
    score_auction = _component(
        features,
        ["d1_gap_pct", "d1_amount_rank", "d1_volume_ratio",
         "d1_gap_positive_ratio"],
        [
            breaks["auction_gap_pct"], breaks["auction_amount_rank"],
            breaks["auction_volume_ratio"], breaks["auction_gap_positive_ratio"],
        ],
        ["missing_d1_gap_pct", "missing_d1_amount_rank",
         "missing_d1_volume_ratio", "missing_d1_gap_positive_ratio"],
        missing,
    )
    concept_missing = all(
        features.get(key) is None
        or (isinstance(features.get(key), float) and pd.isna(features.get(key)))
        for key in concept_keys
    )
    return {
        "score_event": score_event,
        "score_theme": score_theme,
        "score_fund": score_fund,
        "score_market": score_market,
        "score_auction": score_auction,
    }, sorted(set(missing)), concept_missing


def total_score(
    components: Mapping[str, float], contract: Mapping[str, Any],
    concept_missing: bool = False,
) -> float:
    """等权 5 分项合计，减去概念缺失惩罚（V1.1-D2）。"""
    weights = contract["scoring"]["weights"]
    total = (
        weights["event"] * components["score_event"]
        + weights["theme"] * components["score_theme"]
        + weights["fund"] * components["score_fund"]
        + weights["market"] * components["score_market"]
        + weights["auction"] * components["score_auction"]
    )
    if concept_missing:
        total -= float(contract["scoring"].get("concept_missing_penalty", 0.0))
    return round(total, 6)
