"""离线可测的小本金首板评分 v1.4 计算模块（不连库、无 IO）。

设计依据：docs/FIRST_BOARD_SCORING_V1_4_DESIGN.md 与
schemas/first_board_scoring_v1_4.json。v1.4 = 评分维度重构（风险过滤 + 中性截断）：
- 段 1 风险过滤（D 收盘后，post_close）：过热过滤（当日最高板 max_board_height
  ≥ 7 → 全天空仓）+ 分散过滤（个股宽泛题材数 broad_u_concept_count ≥ 3 → 剔除；
  缺失不填充、不进过滤）。
- 段 2 中性截断（非信号）：过滤后合格池按 amount_yi 降序 + ts_code 升序确定性
  取每日 ≤2 只。v1.3 未发现任何正向排名证据（A 级 2 个均负向、B 级不并入、
  无证据 16 个移出），故 v1.4 不产出正向选股分数，排序不是信号。
共享 v1 模块（first_board_scoring.py）的哈希工具（canonical_text），只读引用，
不修改 v1 冻结件。输入为 v1 候选冻结产物（提交 449f626）的 candidates.csv.gz。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

import pandas as pd

from runtime import PROJECT_ROOT


CONTRACT_PATH = PROJECT_ROOT / "schemas" / "first_board_scoring_v1_4.json"


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        contract = json.load(stream)
    if contract.get("schema_version") != 1:
        raise RuntimeError("first_board_scoring v1.4 契约版本不是 1")
    return contract


def to_numeric(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce")


def prepare_frame(frame: pd.DataFrame, contract: Mapping[str, Any]) -> pd.DataFrame:
    """CSV 读回的字符串帧 → 布尔列转 bool（哈希口径与 v1 一致：bool→1/0）。"""
    out = frame.copy()
    for column in contract["bool_columns"]:
        if column in out.columns:
            out[column] = out[column].map({"True": True, "False": False})
    return out


def _join_reasons(existing: str, new_reasons: list[str]) -> str:
    parts = [part for part in [existing] + new_reasons if part]
    return ";".join(parts)


def apply_filters(
    frame: pd.DataFrame, contract: Mapping[str, Any]
) -> tuple[pd.DataFrame, dict[str, int]]:
    """段 1：过热/分散风险过滤（只作用于 v1 合格行，already-excluded 不变）。"""
    out = frame.copy()
    out["filter_overheat"] = False
    out["filter_dispersion"] = False
    eligible = out["excluded"] == False  # noqa: E712
    rules = {rule["id"]: rule for rule in contract["filters"]}
    mbh = to_numeric(out["max_board_height"])
    buc = to_numeric(out["broad_u_concept_count"])
    overheat = eligible & (mbh >= int(rules["overheat"]["threshold"]))
    dispersion = eligible & buc.notna() & (
        buc >= int(rules["dispersion"]["threshold"])
    )
    out.loc[overheat, "filter_overheat"] = True
    out.loc[dispersion, "filter_dispersion"] = True
    newly = overheat | dispersion
    for idx in out.index[newly]:
        parts: list[str] = []
        if overheat.loc[idx]:
            parts.append(rules["overheat"]["reason"])
        if dispersion.loc[idx]:
            parts.append(rules["dispersion"]["reason"])
        out.loc[idx, "excluded"] = True
        out.loc[idx, "exclude_reasons"] = _join_reasons(
            str(out.loc[idx, "exclude_reasons"]), parts
        )
    counts = {
        "pool_rows": int(len(frame)),
        "eligible_v1": int(eligible.sum()),
        "filter_overheat_rows": int(overheat.sum()),
        "filter_dispersion_rows": int(dispersion.sum()),
        "filtered_rows": int(newly.sum()),
        "eligible_final": int((~out["excluded"]).sum()),
    }
    return out, counts


def neutral_rank_and_cut(
    frame: pd.DataFrame, contract: Mapping[str, Any]
) -> pd.DataFrame:
    """段 2：过滤后合格池按中性确定性规则截断（非信号，见契约 selection.note）。"""
    out = frame.copy()
    out["rank_in_day"] = ""
    out["is_top2"] = False
    selection = contract["selection"]
    eligible = ~out["excluded"]
    if eligible.any():
        ranked = out.loc[eligible].copy()
        ranked["_amount"] = to_numeric(ranked["amount_yi"])
        sort_columns = [
            "_amount" if rule["column"] == "amount_yi" else rule["column"]
            for rule in selection["sort"]
        ]
        ascending = [bool(rule["ascending"]) for rule in selection["sort"]]
        ranked = ranked.sort_values(
            sort_columns, ascending=ascending,
            kind="mergesort", na_position="last",
        )
        ranked["rank_in_day"] = (
            ranked.groupby("trade_date").cumcount() + 1
        ).astype(str)
        ranked["is_top2"] = (
            ranked["rank_in_day"].astype(int)
            <= int(selection["max_candidates_per_day"])
        )
        out.loc[eligible, "rank_in_day"] = ranked["rank_in_day"]
        out.loc[eligible, "is_top2"] = ranked["is_top2"]
    return out


def _hash_text(
    frame: pd.DataFrame,
    columns: Sequence[str],
    bool_columns: set[str],
) -> pd.Series:
    """哈希规范化文本：bool→1/0（空/NaN→0）；数值列 %.10g（空→''）；非数值原样。"""
    out = frame[columns].copy()
    for column in columns:
        series = out[column]
        if column in bool_columns:
            # 空/NaN 布尔视为 0（非 True）：max_is_top3_u_member 缺失行按 False 哈希
            out[column] = series.map(
                lambda value: "0"
                if pd.isna(value) or value in ("", "False", False)
                else "1"
            )
            continue
        numeric = to_numeric(series)
        formatted = numeric.map(
            lambda value: "" if pd.isna(value) else f"{value:.10g}"
        )
        out[column] = formatted.mask(numeric.isna(), series)
    return out.agg("|".join, axis=1)


def append_row_hash(
    frame: pd.DataFrame, contract: Mapping[str, Any]
) -> pd.DataFrame:
    """行哈希 = 全部输出列（除 row_hash）规范化文本后 sha256。"""
    columns = contract["outputs"]["candidates.csv.gz"]["output_columns"]
    hash_columns = [column for column in columns if column != "row_hash"]
    out = frame.copy()
    out["row_hash"] = _hash_text(out, hash_columns, set(contract["bool_columns"])).map(
        lambda value: hashlib.sha256(value.encode("utf-8")).hexdigest()
    )
    return out


def build_candidates(
    input_frame: pd.DataFrame, contract: Mapping[str, Any]
) -> tuple[pd.DataFrame, dict[str, int]]:
    """v1 候选 CSV → v1.4 候选（过滤 + 中性截断 + 行哈希）。"""
    frame = prepare_frame(input_frame, contract)
    frame, filter_counts = apply_filters(frame, contract)
    frame = neutral_rank_and_cut(frame, contract)
    frame = append_row_hash(frame, contract)
    columns = contract["outputs"]["candidates.csv.gz"]["output_columns"]
    return frame[columns], filter_counts
