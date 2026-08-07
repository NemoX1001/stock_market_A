"""Testable kpl_concept_cons research layer v1 compute functions."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping

import pandas as pd

from runtime import PROJECT_ROOT


CONTRACT_PATH = PROJECT_ROOT / "schemas" / "kpl_concept_research_v1.json"
SCHEMA_VERSION = 1

EVENT_TAG_MAPPING = {"涨停": "U", "自然涨停": "U", "跌停": "D", "炸板": "Z"}
NON_EVENT_TAGS = {"竞价"}
U_TAG_PRIORITY = ["自然涨停", "涨停"]

DECISION_FIELDS = (
    "decision_time_scope", "eligible_pre_open", "eligible_intraday",
    "eligible_post_close", "pit_safe_historical_claim",
)
DECISION_VALUES = {
    "decision_time_scope": "post_close_only",
    "eligible_pre_open": False,
    "eligible_intraday": False,
    "eligible_post_close": True,
    "pit_safe_historical_claim": False,
}

BOARD_STREAK_PATTERN = re.compile(r"^(\d+)连板$")
MUTATING_SQL = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|grant|copy|merge)\b",
    re.IGNORECASE,
)


def scalar_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def event_types_for_tags(tags: Iterable[str]) -> set[str]:
    types: set[str] = set()
    for tag in tags:
        event = EVENT_TAG_MAPPING.get(str(tag).strip())
        if event is not None:
            types.add(event)
    return types


def parse_board_streak(status: Any) -> tuple[int | None, bool]:
    """Return (streak, unparsed). 首板 -> (1, False); N连板 -> (N, False);
    empty/None -> (None, False); other -> (None, True)."""
    if status is None:
        return None, False
    text = str(status).strip()
    if not text:
        return None, False
    if text == "首板":
        return 1, False
    match = BOARD_STREAK_PATTERN.fullmatch(text)
    if match is not None:
        return int(match.group(1)), False
    return None, True


def _norm_float(value: Any) -> str:
    if value is None or (isinstance(value, float) and value != value):
        return ""
    return scalar_text(value)


def _canonical_hash(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=scalar_text,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _fmt(value: Any) -> str:
    """Canonical text form shared by CSV output and row hash."""
    if value is None or value is pd.NA:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if value != value:  # NaN
            return ""
        if value.is_integer():
            return str(int(value))
        return str(value)
    if isinstance(value, int):
        return str(value)
    return str(value)


def row_hash(row: Mapping[str, Any], columns: list[str]) -> str:
    payload = {field: _fmt(row[field]) for field in columns if field != "row_hash"}
    return _canonical_hash(payload)


def format_frame(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    """Convert every output cell to canonical text for deterministic CSV + hash."""
    out = frame.copy()
    for field in columns:
        if field == "row_hash":
            continue
        out[field] = out[field].map(_fmt)
    return out


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    contract = json.loads(path.read_text(encoding="utf-8"))
    if contract.get("schema_version") != SCHEMA_VERSION:
        raise RuntimeError("kpl_concept_research 契约版本不受支持")
    outputs = contract.get("outputs")
    if not isinstance(outputs, dict) or set(outputs) != {
        "concept_day", "concept_stock_day", "stock_concept_day",
    }:
        raise RuntimeError("kpl_concept_research 契约输出集合不合规")
    for name, spec in outputs.items():
        columns = spec.get("output_columns")
        if not isinstance(columns, list) or len(columns) != len(set(columns)):
            raise RuntimeError(f"输出字段缺失或重复: {name}")
        if columns[-1] != "row_hash":
            raise RuntimeError(f"行哈希必须是最后一个输出字段: {name}")
        boolean_columns = spec.get("boolean_columns", [])
        if not set(boolean_columns) < set(columns[:-1]):
            raise RuntimeError(f"布尔字段必须属于非哈希输出字段: {name}")
    return contract


def apply_decision_fields(
    frame: pd.DataFrame, contract: Mapping[str, Any]
) -> pd.DataFrame:
    for field in DECISION_FIELDS:
        frame[field] = DECISION_VALUES[field]
    return frame


def stock_event_day(
    event_rows: Iterable[Mapping[str, Any]],
) -> pd.DataFrame:
    """Aggregate raw_kpl_list rows to (trade_date, stock_code) event facts."""
    records: list[dict[str, Any]] = []
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in event_rows:
        key = (str(row["trade_date"]), str(row["ts_code"]))
        grouped.setdefault(key, []).append(row)
    for (trade_date, ts_code), rows in grouped.items():
        types = event_types_for_tags(str(r["tag"]) for r in rows)
        u_rows = [r for r in rows if EVENT_TAG_MAPPING.get(str(r["tag"]).strip()) == "U"]
        u_rows.sort(key=lambda r: U_TAG_PRIORITY.index(str(r["tag"]).strip())
                    if str(r["tag"]).strip() in U_TAG_PRIORITY else len(U_TAG_PRIORITY))
        u_row = u_rows[0] if u_rows else None
        streak, unparsed = (None, False)
        if u_row is not None:
            streak, unparsed = parse_board_streak(u_row.get("status"))
        records.append({
            "trade_date": trade_date,
            "ts_code": ts_code,
            "has_u": "U" in types,
            "has_d": "D" in types,
            "has_z": "Z" in types,
            "board_streak": streak,
            "board_streak_unparsed": unparsed,
            "lu_time": (u_row or {}).get("lu_time") if u_row else None,
            "bid_amount": (u_row or {}).get("bid_amount") if u_row else None,
            "lu_limit_order": (u_row or {}).get("lu_limit_order") if u_row else None,
            "limit_order": (u_row or {}).get("limit_order") if u_row else None,
        })
    return pd.DataFrame.from_records(
        records,
        columns=[
            "trade_date", "ts_code", "has_u", "has_d", "has_z",
            "board_streak", "board_streak_unparsed", "lu_time",
            "bid_amount", "lu_limit_order", "limit_order",
        ],
    )


def concept_day_metrics(
    concept_rows: Iterable[Mapping[str, Any]],
    stock_day: pd.DataFrame,
) -> pd.DataFrame:
    """Numeric (trade_date, concept_code) metrics; shared by outputs."""
    events = stock_day
    if not events.empty:
        market_u_by_day = (
            events[events["has_u"]]
            .groupby("trade_date")["ts_code"].nunique()
            .rename("market_u_count")
        )
    else:
        market_u_by_day = pd.Series(dtype="int64", name="market_u_count")
    members = pd.DataFrame.from_records(
        concept_rows,
        columns=["trade_date", "ts_code", "name", "con_code", "hot_num"],
    )
    members["concept_code"] = members["ts_code"].astype(str)
    members["stock_code"] = members["con_code"].astype(str)
    joined = members.merge(
        events,
        left_on=["trade_date", "stock_code"],
        right_on=["trade_date", "ts_code"],
        how="left",
        suffixes=("", "_event"),
    )
    joined["has_u"] = joined["has_u"].eq(True)
    joined["has_d"] = joined["has_d"].eq(True)
    joined["has_z"] = joined["has_z"].eq(True)
    metrics = joined.groupby(
        ["trade_date", "concept_code"], sort=True
    ).agg(
        concept_name=("name", "first"),
        hot_num=("hot_num", "first"),
        member_count=("stock_code", "nunique"),
        u_member_count=("has_u", "sum"),
        d_member_count=("has_d", "sum"),
        z_member_count=("has_z", "sum"),
    ).reset_index()
    metrics["u_member_count"] = metrics["u_member_count"].astype(int)
    metrics["d_member_count"] = metrics["d_member_count"].astype(int)
    metrics["z_member_count"] = metrics["z_member_count"].astype(int)
    metrics["u_member_ratio"] = (
        metrics["u_member_count"] / metrics["member_count"]
    ).round(6)
    metrics["market_u_count"] = metrics["trade_date"].map(
        market_u_by_day
    ).fillna(0).astype(int)
    metrics["u_market_share"] = [
        (float(u) / float(m)) if m > 0 else None
        for u, m in zip(metrics["u_member_count"], metrics["market_u_count"])
    ]
    metrics["u_market_share"] = (
        pd.Series(metrics["u_market_share"], index=metrics.index).round(6)
    )
    metrics["hot_num"] = metrics["hot_num"].fillna(0)
    metrics["hot_rank"] = (
        metrics.groupby("trade_date")["hot_num"]
        .rank(method="min", ascending=False).astype(int)
    )
    metrics["kpl_events_missing"] = ~metrics["trade_date"].isin(
        market_u_by_day.index
    )
    metrics = metrics.sort_values(
        ["trade_date", "concept_code"], kind="stable"
    ).reset_index(drop=True)
    return metrics


def compute_concept_day(
    concept_rows: Iterable[Mapping[str, Any]],
    stock_day: pd.DataFrame,
    contract: Mapping[str, Any],
) -> pd.DataFrame:
    metrics = concept_day_metrics(concept_rows, stock_day)
    columns = contract["outputs"]["concept_day"]["output_columns"]
    frame = apply_decision_fields(metrics.copy(), contract)
    frame = frame[columns[:-1]]
    frame = _append_row_hash(frame, columns)
    return frame


def compute_concept_stock_day(
    concept_rows: Iterable[Mapping[str, Any]],
    stock_day: pd.DataFrame,
    contract: Mapping[str, Any],
) -> pd.DataFrame:
    members = pd.DataFrame.from_records(
        concept_rows,
        columns=["trade_date", "ts_code", "name", "con_code", "hot_num"],
    )
    members["concept_code"] = members["ts_code"].astype(str)
    members["stock_code"] = members["con_code"].astype(str)
    frame = members.merge(
        stock_day,
        left_on=["trade_date", "stock_code"],
        right_on=["trade_date", "ts_code"],
        how="left",
        suffixes=("", "_event"),
    )
    for field in ("has_u", "has_d", "has_z", "board_streak_unparsed"):
        frame[field] = frame[field].eq(True)
    for field in ("board_streak", "lu_time", "bid_amount", "lu_limit_order", "limit_order"):
        frame[field] = frame[field].where(frame["has_u"], None)
    frame = frame.sort_values(
        ["trade_date", "concept_code", "stock_code"], kind="stable"
    ).reset_index(drop=True)
    u_mask = frame["has_u"].astype(bool)
    frame["concept_u_rank"] = 0
    frame.loc[u_mask, "concept_u_rank"] = (
        frame.loc[u_mask].groupby(
            ["trade_date", "concept_code"], sort=True
        )["board_streak"].rank(
            method="min", ascending=False, na_option="bottom"
        ).astype(int)
    )
    frame["is_top3_u_member"] = u_mask & (frame["concept_u_rank"] <= 3)
    frame = frame.rename(columns={"name": "concept_name"})
    columns = contract["outputs"]["concept_stock_day"]["output_columns"]
    frame = apply_decision_fields(frame, contract)
    frame = frame[columns[:-1]]
    frame = _append_row_hash(frame, columns)
    return frame


def compute_stock_concept_day(
    concept_stock_day: pd.DataFrame,
    concept_day_metrics: pd.DataFrame,
    contract: Mapping[str, Any],
) -> pd.DataFrame:
    columns = contract["outputs"]["stock_concept_day"]["output_columns"]
    if concept_stock_day.empty or concept_day_metrics.empty:
        return pd.DataFrame(columns=columns[:-1])
    per_concept = concept_day_metrics.set_index(["trade_date", "concept_code"])
    base = concept_stock_day[["trade_date", "stock_code", "concept_code"]].drop_duplicates()
    metrics = base.join(
        per_concept,
        on=["trade_date", "concept_code"],
        how="left",
        lsuffix="_base",
    )
    grouped = metrics.groupby(["trade_date", "stock_code"], sort=True)
    out = grouped.agg(
        concept_count=("concept_code", "nunique"),
        u_concept_count=("u_member_count", lambda s: int((s.fillna(0) >= 1).sum())),
        broad_u_concept_count=("u_member_count", lambda s: int((s.fillna(0) >= 3).sum())),
        max_hot_num=("hot_num", "max"),
        mean_hot_num=("hot_num", "mean"),
        max_u_member_count=("u_member_count", "max"),
        mean_u_member_ratio=("u_member_ratio", "mean"),
    ).reset_index()
    out["mean_hot_num"] = out["mean_hot_num"].round(6)
    out["mean_u_member_ratio"] = out["mean_u_member_ratio"].round(6)
    out = out.sort_values(["trade_date", "stock_code"], kind="stable").reset_index(drop=True)
    out = apply_decision_fields(out, contract)
    out = out[columns[:-1]]
    out = _append_row_hash(out, columns)
    return out


def _append_row_hash(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    frame = format_frame(frame, columns)
    frame["row_hash"] = frame.apply(
        lambda row: row_hash(row.to_dict(), columns), axis=1
    )
    frame = frame[columns]
    return frame


def load_read_only_sql(path: Path) -> str:
    sql = path.read_text(encoding="utf-8").strip()
    if MUTATING_SQL.search(sql):
        raise RuntimeError("源 SQL 包含写入或结构变更语句")
    return sql
