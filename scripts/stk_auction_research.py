"""Testable stk_auction research layer v1 compute functions.

设计依据：docs/STK_AUCTION_RESEARCH_V1.md。输入为 raw_stk_auction 原始竞价值；
输出两个本地研究资产：auction_stock_day（个股竞价指标）与 auction_market_day
（全市场竞价概况）。D6 已拍板：历史回填行按 9:26–9:29 可得回填 available_at，
所有历史行输出决策时点默认 pre_open。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from runtime import PROJECT_ROOT


CONTRACT_PATH = PROJECT_ROOT / "schemas" / "stk_auction_research_v1.json"
SCHEMA_VERSION = 1

SOURCE_COLUMNS = [
    "trade_date", "ts_code", "vol", "price", "amount", "pre_close",
    "turnover_rate", "volume_ratio", "float_share",
]

DECISION_FIELDS = (
    "decision_time_scope", "eligible_pre_open", "eligible_intraday",
    "eligible_post_close", "pit_safe_historical_claim",
)
DECISION_VALUES = {
    "decision_time_scope": "pre_open",
    "eligible_pre_open": True,
    "eligible_intraday": False,
    "eligible_post_close": True,
    "pit_safe_historical_claim": True,
}

GAP_SIGN_POSITIVE = "positive"
GAP_SIGN_ZERO = "zero"
GAP_SIGN_NEGATIVE = "negative"
GAP_SIGN_UNKNOWN = "unknown"

MUTATING_SQL = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|grant|copy|merge)\b",
    re.IGNORECASE,
)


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


def _canonical_hash(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=_fmt,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def row_hash(row: Mapping[str, Any], columns: list[str]) -> str:
    payload = {field: _fmt(row[field]) for field in columns if field != "row_hash"}
    return _canonical_hash(payload)


def format_frame(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    """Convert every output cell to canonical text for deterministic CSV + hash."""
    out = frame.copy()
    for field in columns:
        if field == "row_hash":
            continue
        column = out[field]
        if column.dtype == object and not column.isna().any():
            continue  # already canonical text
        out[field] = column.map(_fmt)
    return out


_JSON_SPECIAL = re.compile(r'[\\"\x00-\x1f]')


def _escape_one(match: re.Match[str]) -> str:
    char = match.group(0)
    if char == "\\":
        return "\\\\"
    if char == '"':
        return '\\"'
    return {
        "\n": "\\n", "\r": "\\r", "\t": "\\t",
        "\b": "\\b", "\f": "\\f",
    }.get(char, "\\u%04x" % ord(char))


def _json_escape_series(series: pd.Series) -> pd.Series:
    if not series.str.contains(_JSON_SPECIAL, regex=True, na=False).any():
        return series
    return series.str.replace(_JSON_SPECIAL, _escape_one, regex=True)


def canonical_text(frame: pd.DataFrame, columns: list[str]) -> pd.Series:
    """Vectorized canonical JSON-text rows, byte-identical to json.dumps
    (ensure_ascii=False, sort_keys=True, separators=(",", ":"))."""
    fields = sorted(field for field in columns if field != "row_hash")
    out = frame[fields].astype(str).apply(_json_escape_series)
    canon = '"' + fields[0] + '":"' + out[fields[0]] + '"'
    for field in fields[1:]:
        canon = canon + "," + '"' + field + '":"' + out[field] + '"'
    return "{" + canon + "}"


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    contract = json.loads(path.read_text(encoding="utf-8"))
    if contract.get("schema_version") != SCHEMA_VERSION:
        raise RuntimeError("stk_auction 研究层契约版本不受支持")
    outputs = contract.get("outputs")
    if not isinstance(outputs, dict) or set(outputs) != {
        "auction_stock_day", "auction_market_day",
    }:
        raise RuntimeError("stk_auction 研究层契约输出集合不合规")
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


def gap_pct_series(price: pd.Series, pre_close: pd.Series) -> pd.Series:
    """(price / pre_close - 1) × 100；任一缺失或非正时为空。"""
    price = pd.to_numeric(price, errors="coerce")
    pre_close = pd.to_numeric(pre_close, errors="coerce")
    computable = price.notna() & (price > 0) & pre_close.notna() & (pre_close > 0)
    out = pd.Series(pd.NA, index=price.index, dtype="Float64")
    out.loc[computable] = ((price[computable] / pre_close[computable]) - 1) * 100
    return out.round(6)


def gap_sign_series(gap_pct: pd.Series) -> pd.Series:
    out = pd.Series(GAP_SIGN_UNKNOWN, index=gap_pct.index, dtype="object")
    known = gap_pct.notna()
    out[known & (gap_pct > 0)] = GAP_SIGN_POSITIVE
    out[known & (gap_pct == 0)] = GAP_SIGN_ZERO
    out[known & (gap_pct < 0)] = GAP_SIGN_NEGATIVE
    return out


def auction_stock_day(
    auction_frame: pd.DataFrame, contract: Mapping[str, Any]
) -> pd.DataFrame:
    """个股日级竞价指标；业务键 (trade_date, ts_code)。"""
    frame = auction_frame[SOURCE_COLUMNS].copy()
    frame["price"] = pd.to_numeric(frame["price"], errors="coerce")
    frame["pre_close"] = pd.to_numeric(frame["pre_close"], errors="coerce")
    frame["auction_vol"] = pd.to_numeric(frame["vol"], errors="coerce")
    frame["auction_amount"] = pd.to_numeric(frame["amount"], errors="coerce")
    frame["turnover_rate"] = pd.to_numeric(frame["turnover_rate"], errors="coerce")
    frame["volume_ratio"] = pd.to_numeric(frame["volume_ratio"], errors="coerce")
    frame["float_share"] = pd.to_numeric(frame["float_share"], errors="coerce")
    frame["gap_pct"] = gap_pct_series(frame["price"], frame["pre_close"])
    frame["gap_sign"] = gap_sign_series(frame["gap_pct"])
    frame["amount_rank"] = frame.groupby("trade_date", sort=True)[
        "auction_amount"
    ].rank(method="min", ascending=False, na_option="bottom").astype("Int64")
    frame["auction_symbol_count"] = frame.groupby(
        "trade_date", sort=True
    )["ts_code"].transform("count")
    frame = frame.sort_values(
        ["trade_date", "ts_code"], kind="stable"
    ).reset_index(drop=True)
    columns = contract["outputs"]["auction_stock_day"]["output_columns"]
    frame = apply_decision_fields(frame, contract)
    frame = frame[columns[:-1]]
    frame = _append_row_hash(frame, columns)
    return frame


def auction_market_day(
    auction_frame: pd.DataFrame, contract: Mapping[str, Any]
) -> pd.DataFrame:
    """全市场日级竞价概况；业务键 (trade_date)。无数据日不输出行。"""
    columns = contract["outputs"]["auction_market_day"]["output_columns"]
    if auction_frame.empty:
        return pd.DataFrame(columns=columns[:-1])
    frame = auction_frame[SOURCE_COLUMNS].copy()
    frame["price"] = pd.to_numeric(frame["price"], errors="coerce")
    frame["pre_close"] = pd.to_numeric(frame["pre_close"], errors="coerce")
    frame["auction_amount"] = pd.to_numeric(frame["amount"], errors="coerce")
    frame["gap_pct"] = gap_pct_series(frame["price"], frame["pre_close"])
    grouped = frame.groupby("trade_date", sort=True)
    out = grouped.agg(
        symbol_count=("ts_code", "size"),
        amount_total=("auction_amount", "sum"),
        gap_positive_count=("gap_pct", lambda s: int((s > 0).sum())),
        gap_negative_count=("gap_pct", lambda s: int((s < 0).sum())),
        gap_zero_count=("gap_pct", lambda s: int((s == 0).sum())),
        gap_computable=("gap_pct", "count"),
        mean_gap_pct=("gap_pct", "mean"),
        max_gap_pct=("gap_pct", "max"),
        mean_amount=("auction_amount", "mean"),
    ).reset_index()
    out["amount_total"] = out["amount_total"].round(2)
    out["mean_amount"] = out["mean_amount"].round(2)
    out["gap_positive_ratio"] = (
        out["gap_positive_count"] / out["gap_computable"]
    ).where(out["gap_computable"] > 0).round(6)
    out["mean_gap_pct"] = out["mean_gap_pct"].round(6)
    out = out.drop(columns=["gap_computable"])
    out = out.sort_values("trade_date", kind="stable").reset_index(drop=True)
    out = apply_decision_fields(out, contract)
    out = out[columns[:-1]]
    out = _append_row_hash(out, columns)
    return out


def _append_row_hash(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    frame = format_frame(frame, columns)
    frame["row_hash"] = canonical_text(frame, columns).map(
        lambda text: hashlib.sha256(text.encode("utf-8")).hexdigest()
    )
    frame = frame[columns]
    return frame


def load_read_only_sql(path: Path) -> str:
    sql = path.read_text(encoding="utf-8").strip()
    if MUTATING_SQL.search(sql):
        raise RuntimeError("源 SQL 包含写入或结构变更语句")
    return sql
