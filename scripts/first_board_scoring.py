"""离线可测的小本金首板评分 v1 计算模块（不连库、无 IO）。

设计依据：docs/FIRST_BOARD_SCORING_V1_DESIGN.md 与
schemas/first_board_scoring_v1.json。所有特征按决策时点隔离：D 日收盘后组参与评分，
竞价组（D+1 盘前）与 D+1 行情组（事后）仅诊断输出，w5=0（D6=A）。
"""

from __future__ import annotations

import hashlib
import json
import numbers
import re
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from runtime import PROJECT_ROOT


CONTRACT_PATH = PROJECT_ROOT / "schemas" / "first_board_scoring_v1.json"

MAIN_BOARD_PREFIXES = {"600", "601", "603", "605", "000", "001", "002"}


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        contract = json.load(stream)
    if contract.get("schema_version") != 1:
        raise RuntimeError("first_board_scoring 契约版本不是 1")
    return contract


def _fmt(value: Any) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    if isinstance(value, float):
        return f"{value:.10g}"
    if isinstance(value, (int, str)):
        return str(value)
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


def _canonical_hash(payload: Mapping[str, Any]) -> str:
    canonical = "|".join(
        f"{key}={_fmt(value)}" for key, value in sorted(payload.items())
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def row_hash(row: Mapping[str, Any], columns: list[str]) -> str:
    return _canonical_hash({column: row.get(column) for column in columns})


def _escape_one(match: re.Match[str]) -> str:
    return "\\" + match.group(0)


def canonical_text(frame: pd.DataFrame, columns: list[str]) -> pd.Series:
    out = pd.DataFrame(index=frame.index)
    for column in columns:
        series = frame[column]
        if pd.api.types.is_bool_dtype(series):
            out[column] = series.map(lambda value: "1" if value else "0")
        elif pd.api.types.is_float_dtype(series):
            out[column] = series.map(lambda value: "" if pd.isna(value)
                                     else f"{value:.10g}")
        else:
            out[column] = series.astype(str).map(
                lambda value: value.replace("\\", "\\\\").replace("|", "\\|")
            )
    return out.agg("|".join, axis=1)


def format_frame(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    return frame[columns].copy()


def _append_row_hash(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    out = frame.copy()
    out["row_hash"] = canonical_text(out, columns).map(
        lambda value: hashlib.sha256(value.encode("utf-8")).hexdigest()
    )
    return out


def ts_code_prefix(ts_code: Any) -> str:
    text = str(ts_code)
    return text[:3] if len(text) >= 3 else text


def market_of(ts_code: Any) -> str:
    text = str(ts_code)
    return text.split(".")[-1] if "." in text else ""


def is_main_board(ts_code: Any, contract: Mapping[str, Any]) -> bool:
    allowed = set(contract["candidate_pool"]["allowed_markets"])
    return ts_code_prefix(ts_code) in allowed and market_of(ts_code) in {"SH", "SZ"}


def is_st_name(name: Any) -> bool:
    return isinstance(name, str) and "ST" in name.upper()


def listed_days(trade_date: str, list_date: Any) -> int | None:
    if list_date is None or (isinstance(list_date, float) and pd.isna(list_date)):
        return None
    text = str(list_date)
    if len(text) < 8:
        return None
    try:
        return (pd.Timestamp(trade_date) - pd.Timestamp(text[:8])).days
    except (ValueError, TypeError):
        return None


def candidate_pool_eligible(
    row: Mapping[str, Any], contract: Mapping[str, Any]
) -> tuple[bool, list[str]]:
    """候选池硬条件（v1 §3）。返回 (是否合格, 排除原因列表)。"""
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
    return not reasons, reasons


def market_metrics_day(
    events_day: pd.DataFrame,
    prev_first_board_codes: set[str],
    promotion_count: int,
    contract: Mapping[str, Any],
) -> dict[str, Any]:
    """D 日市场情绪（收盘后可知）。events_day 为 D 日全部事件行。"""
    if events_day.empty:
        return {
            "prev_first_board_count": len(prev_first_board_codes),
            "broken_count": 0, "broken_rate": None,
            "max_board_height": 0, "promotion_rate": None,
        }
    up = events_day["event_type"] == "U"
    broken = events_day["event_type"] == "Z"
    up_count = int(up.sum())
    broken_count = int(broken.sum())
    broken_rate = None
    if up_count + broken_count > 0:
        broken_rate = round(broken_count / (up_count + broken_count), 6)
    max_height = int(events_day.loc[up, "ll_limit_times"].max()
                     if up.any() else 0)
    promotion_rate = None
    if prev_first_board_codes:
        promotion_rate = round(promotion_count / len(prev_first_board_codes), 6)
    return {
        "prev_first_board_count": len(prev_first_board_codes),
        "broken_count": broken_count, "broken_rate": broken_rate,
        "max_board_height": max_height, "promotion_rate": promotion_rate,
    }


def _break_score(value: Any, spec: Mapping[str, Any]) -> float:
    if value is None:
        return None
    try:
        if bool(pd.isna(value)):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, bool) or "yes" in spec or "no" in spec:
        return spec["yes"] if value else spec["no"]
    enum_key: Any = value
    if isinstance(value, str):
        enum_key = value
    elif isinstance(value, numbers.Real):
        enum_key = str(int(value)) if float(value).is_integer() else str(value)
    if isinstance(enum_key, str) and enum_key in spec:
        return spec[enum_key]
    if "in_band" in spec:
        low, high = spec["band_min"], spec["band_max"]
        if low <= value <= high:
            return spec["in_band"]
    if "low" in spec:
        if value <= spec["low_threshold"]:
            return spec["low_score"]
        if "mid" in spec and value <= spec["mid_threshold"]:
            return spec["mid"]
    if "high" in spec:
        if value >= spec["high_threshold"]:
            return spec["high"]
        if "mid" in spec and value >= spec["mid_threshold"]:
            return spec["mid"]
    if "default" in spec:
        return spec["default"]
    raise RuntimeError(f"无法识别的断点规格: {spec}")


def score_components(
    features: Mapping[str, Any], contract: Mapping[str, Any]
) -> tuple[dict[str, float], list[str]]:
    """分项评分（0-1）+ 缺失原因。竞价分恒为 0（D6=A，w5=0）。"""
    breaks = contract["scoring"]["component_breaks"]
    missing: list[str] = []

    def component(keys: list[str], specs: list[Mapping[str, Any]],
                  labels: list[str]) -> float:
        scores: list[float] = []
        for key, spec, label in zip(keys, specs, labels):
            score = _break_score(features.get(key), spec)
            if score is None:
                missing.append(label)
                scores.append(0.0)
            else:
                scores.append(score)
        return round(sum(scores) / len(scores), 6)

    score_event = component(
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
    )
    score_theme = component(
        ["max_u_market_share", "max_hot_num",
         "broad_u_concept_count", "max_is_top3_u_member"],
        [
            breaks["theme_u_market_share"], breaks["theme_hot_num"],
            breaks["theme_broad_u_concept_count"], breaks["theme_is_top3"],
        ],
        ["missing_u_market_share", "missing_hot_num",
         "missing_broad_u_concept_count", "missing_is_top3"],
    )
    score_fund = component(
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
    )
    score_market = component(
        ["promotion_rate", "broken_rate", "market_amount_yi", "sh_index_pct"],
        [
            breaks["market_promotion_rate"], breaks["market_broken_rate"],
            breaks["market_amount_yi"], breaks["market_index_pct"],
        ],
        ["missing_promotion_rate", "missing_broken_rate",
         "missing_market_amount_yi", "missing_sh_index_pct"],
    )
    return {
        "score_event": score_event,
        "score_theme": score_theme,
        "score_fund": score_fund,
        "score_market": score_market,
        "score_auction": 0.0,
    }, sorted(set(missing))


def total_score(components: Mapping[str, float],
                contract: Mapping[str, Any]) -> float:
    weights = contract["scoring"]["weights"]
    return round(
        weights["event"] * components["score_event"]
        + weights["theme"] * components["score_theme"]
        + weights["fund"] * components["score_fund"]
        + weights["market"] * components["score_market"]
        + weights["auction"] * components["score_auction"],
        6,
    )


def rank_and_cut(frame: pd.DataFrame, contract: Mapping[str, Any]) -> pd.DataFrame:
    """按日排名：合格候选按 total_score 降序，取 ≤ max_candidates_per_day。
    被排除行不参与排名。"""
    out = frame.copy()
    out["rank_in_day"] = pd.NA
    out["is_top2"] = False
    scoring = contract["scoring"]
    eligible = out["excluded"] == False  # noqa: E712
    if eligible.any():
        ranked = out.loc[eligible].copy()
        ranked["rank_in_day"] = ranked["total_score"].rank(
            method="first", ascending=False
        ).astype("Int64")
        ranked["is_top2"] = (
            (ranked["total_score"] >= scoring["min_total_score"])
            & (ranked["rank_in_day"] <= scoring["max_candidates_per_day"])
        )
        out.loc[eligible, "rank_in_day"] = ranked["rank_in_day"]
        out.loc[eligible, "is_top2"] = ranked["is_top2"]
    return out
