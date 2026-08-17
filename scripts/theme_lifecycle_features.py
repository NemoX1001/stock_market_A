"""题材生命周期/轮动特征构建器（纯离线，不连库）。

在 board_ladder v2 冻结候选上，利用 kpl_concept_research v1 已落盘的
concept_day / concept_stock_day 资产，聚合以下 T 收盘可观测特征：
  - theme_lead_age_days           领涨题材已持续交易日数
  - theme_min_age_days            候选所有题材中的最小年龄
  - theme_new_concept_count       年龄<=2 的新题材数量
  - theme_lead_hot_rank_delta     领涨题材热度排名日变化（正=升温）
  - theme_lead_hot_num_mom        领涨题材 hot_num 日环比
  - theme_lead_share_delta        领涨题材涨停池份额日变化
  - theme_lead_ratio_delta        领涨题材成分涨停占比日变化
  - theme_accel_concept_count     热度排名上升的题材数量
"""
from __future__ import annotations

import argparse
import gzip
import math
from pathlib import Path
from typing import Any

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent

CANDIDATES_FROZEN = PROJECT_ROOT / "reports" / (
    "board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038"
    "/candidates.csv.gz"
)
CONCEPT_DIR = PROJECT_ROOT / (
    "reports/kpl_concept_research_dry_run_20241014_20260806_cd2c8dcfee0d_20260807_234604"
)
CONCEPT_DAY_CSV = CONCEPT_DIR / "concept_day.csv.gz"
CONCEPT_STOCK_DAY_CSV = CONCEPT_DIR / "concept_stock_day.csv.gz"

FEATURE_COLUMNS = [
    "theme_lead_age_days",
    "theme_min_age_days",
    "theme_new_concept_count",
    "theme_lead_hot_rank_delta",
    "theme_lead_hot_num_mom",
    "theme_lead_share_delta",
    "theme_lead_ratio_delta",
    "theme_accel_concept_count",
]


def load_candidates(path: Path = CANDIDATES_FROZEN) -> pd.DataFrame:
    return pd.read_csv(gzip.open(path, "rt", encoding="utf-8"), dtype=str,
                       keep_default_na=False)


def eligible_candidate_keys(candidates: pd.DataFrame) -> set[tuple[str, str]]:
    eligible = candidates[candidates["excluded"] == "False"]
    return set(zip(eligible["trade_date"], eligible["ts_code"]))


def load_concept_index(
    path: Path = CONCEPT_DAY_CSV,
) -> tuple[dict[str, pd.DataFrame], list[str]]:
    frame = pd.read_csv(gzip.open(path, "rt", encoding="utf-8"), dtype=str,
                        keep_default_na=False)
    frame["hot_num"] = pd.to_numeric(frame["hot_num"], errors="coerce")
    frame["hot_rank"] = pd.to_numeric(frame["hot_rank"], errors="coerce")
    frame["u_market_share"] = pd.to_numeric(frame["u_market_share"], errors="coerce")
    frame["u_member_ratio"] = pd.to_numeric(frame["u_member_ratio"], errors="coerce")
    calendar = sorted(frame["trade_date"].unique())
    index: dict[str, pd.DataFrame] = {}
    for code, sub in frame.groupby("concept_code", sort=False):
        sub = sub.sort_values("trade_date").set_index("trade_date")
        index[str(code)] = sub
    return index, calendar


def collect_concept_codes(
    keys: set[tuple[str, str]],
    path: Path = CONCEPT_STOCK_DAY_CSV,
    chunksize: int = 500_000,
) -> dict[tuple[str, str], list[str]]:
    """从 concept_stock_day 中抽取候选日期的股票-题材映射。"""
    date_set = {date for date, _ in keys}
    stock_set = {code for _, code in keys}
    mapping: dict[tuple[str, str], set[str]] = {}
    reader = pd.read_csv(gzip.open(path, "rt", encoding="utf-8"),
                         usecols=["trade_date", "stock_code", "concept_code"],
                         dtype=str, chunksize=chunksize)
    for chunk in reader:
        mask = (chunk["trade_date"].isin(date_set)
                & chunk["stock_code"].isin(stock_set))
        part = chunk.loc[mask]
        if part.empty:
            continue
        for trade_date, stock_code, concept_code in zip(
                part["trade_date"], part["stock_code"], part["concept_code"]):
            mapping.setdefault((trade_date, stock_code), set()).add(concept_code)
    return {key: sorted(values) for key, values in mapping.items()}


def previous_trade_date(calendar: list[str], date: str) -> str | None:
    pos = _date_positions.get(date)
    if pos is None or pos <= 0:
        return None
    return calendar[pos - 1]


_date_positions: dict[str, int] = {}


def _build_calendar_index(calendar: list[str]) -> None:
    _date_positions.clear()
    _date_positions.update({date: i for i, date in enumerate(calendar)})


def _value(row: pd.Series, column: str) -> float | None:
    if row is None or row.empty:
        return None
    value = row[column]
    if pd.isna(value):
        return None
    return float(value)


def concept_metrics(
    concept_code: str,
    date: str,
    concept_index: dict[str, pd.DataFrame],
    calendar: list[str],
) -> dict[str, Any] | None:
    history = concept_index.get(concept_code)
    if history is None or history.empty:
        return None
    if date not in history.index:
        return None
    current = history.loc[date]
    prior_date = previous_trade_date(calendar, date)
    prior = history.loc[prior_date] if prior_date in history.index else None
    hot_num = _value(current, "hot_num")
    hot_rank = _value(current, "hot_rank")
    share = _value(current, "u_market_share")
    ratio = _value(current, "u_member_ratio")
    prior_hot_num = _value(prior, "hot_num") if prior is not None else None
    prior_hot_rank = _value(prior, "hot_rank") if prior is not None else None
    prior_share = _value(prior, "u_market_share") if prior is not None else None
    prior_ratio = _value(prior, "u_member_ratio") if prior is not None else None

    age = None
    if history.index[0] in _date_positions:
        age = _date_positions[date] - _date_positions[history.index[0]] + 1
    hot_rank_delta = (hot_rank - prior_hot_rank
                      if hot_rank is not None and prior_hot_rank is not None
                      else None)
    hot_num_mom = (hot_num / prior_hot_num - 1.0
                   if hot_num is not None and prior_hot_num not in (None, 0)
                   else None)
    share_delta = (share - prior_share
                   if share is not None and prior_share is not None else None)
    ratio_delta = (ratio - prior_ratio
                   if ratio is not None and prior_ratio is not None else None)
    return {
        "age": age,
        "hot_num": hot_num,
        "hot_rank_delta": hot_rank_delta,
        "hot_num_mom": hot_num_mom,
        "share_delta": share_delta,
        "ratio_delta": ratio_delta,
    }


def candidate_features(
    key: tuple[str, str],
    concept_codes: list[str],
    concept_index: dict[str, pd.DataFrame],
    calendar: list[str],
) -> dict[str, Any]:
    metrics = []
    for code in concept_codes:
        metric = concept_metrics(code, key[0], concept_index, calendar)
        if metric is not None:
            metrics.append(metric)

    if not metrics:
        return {column: None for column in FEATURE_COLUMNS}

    lead = max(metrics, key=lambda m: (m["hot_num"] if m["hot_num"] is not None
                                       else float("-inf")))
    ages = [m["age"] for m in metrics if m["age"] is not None]
    rank_deltas = [m["hot_rank_delta"] for m in metrics
                   if m["hot_rank_delta"] is not None]
    return {
        "theme_lead_age_days": lead["age"],
        "theme_min_age_days": min(ages) if ages else None,
        "theme_new_concept_count": sum(1 for a in ages if a is not None and a <= 2),
        "theme_lead_hot_rank_delta": lead["hot_rank_delta"],
        "theme_lead_hot_num_mom": lead["hot_num_mom"],
        "theme_lead_share_delta": lead["share_delta"],
        "theme_lead_ratio_delta": lead["ratio_delta"],
        "theme_accel_concept_count": sum(1 for d in rank_deltas if d > 0),
    }


def build_features(
    candidates: pd.DataFrame,
    concept_index: dict[str, pd.DataFrame],
    calendar: list[str],
    concept_codes: dict[tuple[str, str], list[str]],
) -> pd.DataFrame:
    rows = []
    for key, _ in candidates.iterrows():
        row = candidates.loc[key].to_dict()
        features = candidate_features(
            (str(row["trade_date"]), str(row["ts_code"])),
            concept_codes.get((str(row["trade_date"]), str(row["ts_code"])), []),
            concept_index,
            calendar,
        )
        row.update(features)
        rows.append(row)
    return pd.DataFrame(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--min-date", default="20250116")
    parser.add_argument("--max-date", default="20260728")
    parser.add_argument("--max-candidates", type=int, default=None)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    candidates = load_candidates()
    candidates = candidates[
        (candidates["trade_date"] >= args.min_date)
        & (candidates["trade_date"] <= args.max_date)
        & (candidates["excluded"] == "False")
    ].copy()
    if args.max_candidates is not None:
        candidates = candidates.head(args.max_candidates)
    print(f"eligible candidates={len(candidates)}")

    concept_index, calendar = load_concept_index()
    _build_calendar_index(calendar)
    keys = set(zip(candidates["trade_date"], candidates["ts_code"]))
    print("collecting concept membership...")
    concept_codes = collect_concept_codes(keys)
    print(f"matched candidate-days={len(concept_codes)}")

    print("computing lifecycle features...")
    features = build_features(candidates, concept_index, calendar, concept_codes)
    matched = int(features["theme_lead_age_days"].notna().sum())
    print(f"feature rows={len(features)} with lead age={matched}")

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        features.to_csv(gzip.open(args.output, "wt", encoding="utf-8"),
                        index=False)
        print(f"features written: {args.output}")
    else:
        summary = features[FEATURE_COLUMNS].describe().transpose()
        print(summary[["count", "mean", "min", "max"]])


if __name__ == "__main__":
    main()
