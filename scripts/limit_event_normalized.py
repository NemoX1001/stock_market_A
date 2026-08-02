"""Pure normalization rules for limit_event_normalized schema v1."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable, Mapping

import pandas as pd

from runtime import PROJECT_ROOT, validate_trade_date


SCHEMA_VERSION = 1
CONTRACT_PATH = PROJECT_ROOT / "schemas" / "limit_event_normalized_v1.json"
SOURCE_SQL_PATH = PROJECT_ROOT / "sql" / "limit_event_normalized_v1_source.sql"
MUTATING_SQL = re.compile(
    r"\b(insert|update|delete|merge|create|alter|drop|truncate|copy|grant|revoke|vacuum|reindex)\b",
    re.IGNORECASE,
)


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    contract = json.loads(path.read_text(encoding="utf-8"))
    if contract.get("schema_version") != SCHEMA_VERSION:
        raise RuntimeError("limit_event_normalized 契约版本不受支持")
    if contract.get("grain") != ["trade_date", "ts_code"]:
        raise RuntimeError("limit_event_normalized v1 粒度必须为 trade_date + ts_code")
    columns = contract.get("output_columns")
    if not isinstance(columns, list) or len(columns) != len(set(columns)):
        raise RuntimeError("规范化输出字段缺失或重复")
    if columns[-1] != "normalized_row_hash":
        raise RuntimeError("规范化行哈希必须是最后一个输出字段")
    boolean_columns = contract.get("boolean_columns")
    if not isinstance(boolean_columns, list) or len(boolean_columns) != len(
        set(boolean_columns)
    ):
        raise RuntimeError("规范化布尔字段契约缺失或重复")
    if not set(boolean_columns) < set(columns[:-1]):
        raise RuntimeError("规范化布尔字段必须属于非哈希输出字段")
    return contract


def load_read_only_sql(path: Path = SOURCE_SQL_PATH) -> str:
    sql = path.read_text(encoding="utf-8").strip()
    sql_without_comments = re.sub(r"--[^\n]*", "", sql)
    if MUTATING_SQL.search(sql_without_comments):
        raise RuntimeError("规范化源 SQL 包含写入或结构变更语句")
    if ";" in sql:
        raise RuntimeError("规范化源 SQL 必须是单条无分号 SELECT")
    if not re.search(r"\bselect\b", sql_without_comments, re.IGNORECASE):
        raise RuntimeError("规范化源 SQL 缺少 SELECT")
    return sql


def validate_range(start_date: str, end_date: str) -> tuple[str, str]:
    start_date = validate_trade_date(start_date)
    end_date = validate_trade_date(end_date)
    if start_date > end_date:
        raise ValueError("起始日期不得晚于结束日期")
    return start_date, end_date


def _missing(value: Any) -> bool:
    return value is None or (isinstance(value, float) and math.isnan(value))


def scalar_text(value: Any) -> str:
    if _missing(value):
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def string_values(value: Any) -> list[str]:
    if _missing(value):
        return []
    if isinstance(value, (list, tuple, set)):
        values = [scalar_text(item) for item in value]
    else:
        values = [scalar_text(value)]
    return sorted({item for item in values if item != ""})


def json_values(values: Iterable[Any]) -> str:
    normalized = {scalar_text(value) for value in values}
    return json.dumps(
        sorted(value for value in normalized if value != ""),
        ensure_ascii=False,
        separators=(",", ":"),
    )


def decimal_value(value: Any) -> Decimal | None:
    text_value = scalar_text(value).strip()
    if text_value == "":
        return None
    try:
        return Decimal(text_value)
    except InvalidOperation as exc:
        raise ValueError(f"非法数值: {value!r}") from exc


def parse_source_time(value: Any) -> int | None:
    raw = scalar_text(value).strip()
    if raw in ("", "0"):
        return None
    compact = raw.replace(":", "")
    if not compact.isdigit() or len(compact) not in (5, 6):
        return None
    compact = compact.zfill(6)
    hour, minute, second = int(compact[:2]), int(compact[2:4]), int(compact[4:])
    if hour > 23 or minute > 59 or second > 59:
        return None
    return hour * 10000 + minute * 100 + second


def is_zero_market_placeholder(row: Mapping[str, Any]) -> bool:
    close = decimal_value(row.get("ll_close"))
    pct_chg = decimal_value(row.get("ll_pct_chg"))
    if close != Decimal("0") or pct_chg != Decimal("-100"):
        return False
    for field in (
        "ll_amount", "ll_limit_amount", "ll_float_mv", "ll_total_mv",
        "ll_turnover_ratio", "ll_fd_amount",
    ):
        value = decimal_value(row.get(field))
        if value not in (None, Decimal("0")):
            return False
    return True


def kpl_event_types(tags: Iterable[str], contract: Mapping[str, Any]) -> list[str]:
    mapping = contract["kpl_tag_mapping"]
    return sorted({mapping[tag] for tag in tags if tag in mapping})


def normalized_name(value: str) -> str:
    return re.sub(r"\s+", "", value or "")


def material_pct_difference(
    ll_value: Any, kpl_values: Iterable[str], threshold: Decimal
) -> bool:
    ll_number = decimal_value(ll_value)
    numbers = [
        value for value in (decimal_value(item) for item in kpl_values)
        if value is not None
    ]
    return bool(
        ll_number is not None
        and numbers
        and any(abs(ll_number - value) > threshold for value in numbers)
    )


def material_amount_difference(
    ll_value: Any,
    kpl_values: Iterable[str],
    *,
    absolute_threshold: Decimal,
    relative_threshold: Decimal,
) -> bool:
    ll_number = decimal_value(ll_value)
    numbers = [
        value for value in (decimal_value(item) for item in kpl_values)
        if value is not None
    ]
    if ll_number is None or ll_number <= 0 or not numbers:
        return False
    return any(
        abs(ll_number - value) > absolute_threshold
        and abs(ll_number - value) / ll_number > relative_threshold
        for value in numbers
    )


def _canonical_hash(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=scalar_text,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _contract_boolean(value: Any, field: str) -> bool:
    if isinstance(value, bool):
        return value
    normalized = scalar_text(value).strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise ValueError(f"布尔字段 {field} 只能是 true/false，实际为 {value!r}")


def normalized_row_payload(
    row: Mapping[str, Any], contract: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Return the canonical typed payload used by the persisted row hash."""
    contract = contract or load_contract()
    boolean_columns = set(contract["boolean_columns"])
    payload: dict[str, Any] = {}
    for field in contract["output_columns"][:-1]:
        if field not in row:
            raise ValueError(f"规范化行缺少字段: {field}")
        value = row[field]
        payload[field] = (
            _contract_boolean(value, field)
            if field in boolean_columns
            else scalar_text(value)
        )
    return payload


def normalized_row_hash(
    row: Mapping[str, Any], contract: Mapping[str, Any] | None = None
) -> str:
    return _canonical_hash(normalized_row_payload(row, contract))


def verify_normalized_row_hash(
    row: Mapping[str, Any], contract: Mapping[str, Any] | None = None
) -> bool:
    expected = scalar_text(row.get("normalized_row_hash")).strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        return False
    return hmac.compare_digest(expected, normalized_row_hash(row, contract))


def normalize_record(
    source: Mapping[str, Any], contract: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    contract = contract or load_contract()
    trade_date = validate_trade_date(scalar_text(source.get("trade_date")))
    ts_code = scalar_text(source.get("ts_code"))
    if not re.fullmatch(r"[0-9A-Z.]{6,20}", ts_code):
        raise ValueError(f"非法证券代码: {ts_code!r}")

    ll_limit = scalar_text(source.get("ll_limit"))
    ll_present = ll_limit in {"U", "D", "Z"}
    tags = string_values(source.get("kpl_tags"))
    kpl_present = bool(tags)
    event_types = kpl_event_types(tags, contract)
    internal_conflict = len(event_types) > 1
    authoritative_start = str(contract["authoritative_start_date"])

    exclusion_reasons: list[str] = []
    if ll_present:
        event_type = ll_limit
        primary_source = "limit_list_d"
    elif internal_conflict:
        event_type = "UNRESOLVED"
        primary_source = "unresolved"
        exclusion_reasons.append(
            "kpl_internal_event_conflict_without_authoritative_source"
        )
    elif len(event_types) == 1 and trade_date < authoritative_start:
        event_type = event_types[0]
        primary_source = "kpl_list_fallback"
    elif len(event_types) == 1:
        event_type = event_types[0]
        primary_source = "kpl_list_unconfirmed"
        exclusion_reasons.append("missing_authoritative_limit_list_d")
    else:
        event_type = "UNRESOLVED"
        primary_source = "unresolved"
        exclusion_reasons.append("missing_event_classification")

    placeholder = ll_present and is_zero_market_placeholder(source)
    if placeholder:
        exclusion_reasons.append("zero_market_placeholder")

    event_disagreement = bool(
        ll_present and event_types and ll_limit not in set(event_types)
    )
    conflict_reasons: list[str] = []
    if internal_conflict:
        conflict_reasons.append("kpl_internal_event_conflict")
    if event_disagreement:
        conflict_reasons.append("event_type_disagreement")

    thresholds = contract["numeric_conflict_thresholds"]
    kpl_pct_values = string_values(source.get("kpl_pct_chg_values"))
    pct_difference = bool(
        ll_present
        and material_pct_difference(
            source.get("ll_pct_chg"),
            kpl_pct_values,
            Decimal(str(thresholds["pct_chg_absolute"])),
        )
    )
    if pct_difference:
        conflict_reasons.append("pct_chg_material_difference")

    kpl_amount_values = string_values(source.get("kpl_amount_values"))
    amount_difference = bool(
        ll_present
        and material_amount_difference(
            source.get("ll_amount"),
            kpl_amount_values,
            absolute_threshold=Decimal(str(thresholds["amount_absolute_yuan"])),
            relative_threshold=Decimal(str(thresholds["amount_relative"])),
        )
    )
    if amount_difference:
        conflict_reasons.append("amount_material_difference")

    kpl_names = string_values(source.get("kpl_names"))
    ll_name = scalar_text(source.get("ll_name"))
    name_variant = bool(
        ll_name
        and kpl_names
        and normalized_name(ll_name) not in {normalized_name(name) for name in kpl_names}
    )

    first_raw = scalar_text(source.get("ll_first_time"))
    last_raw = scalar_text(source.get("ll_last_time"))
    zero_time = first_raw == "0" or last_raw == "0"
    first_time = parse_source_time(first_raw)
    last_time = parse_source_time(last_raw)
    first_after_last = bool(
        first_time is not None and last_time is not None and first_time > last_time
    )

    source_presence = (
        "both" if ll_present and kpl_present
        else "limit_only" if ll_present
        else "kpl_only"
    )
    source_gap = source_presence != "both"
    eligible_post_close = not exclusion_reasons

    ll_availability = scalar_text(source.get("ll_availability_quality"))
    ll_history = scalar_text(source.get("ll_history_quality"))
    kpl_availability = string_values(source.get("kpl_availability_qualities"))
    kpl_history = string_values(source.get("kpl_history_qualities"))
    if primary_source == "limit_list_d":
        primary_availability = ll_availability
        primary_history = ll_history
        primary_observed = (
            ll_availability == "observed" and ll_history == "observed_forward"
        )
    else:
        primary_availability = kpl_availability[0] if len(kpl_availability) == 1 else "mixed"
        primary_history = kpl_history[0] if len(kpl_history) == 1 else "mixed"
        primary_observed = bool(source.get("kpl_all_observed_forward"))

    row = {
        "trade_date": trade_date,
        "ts_code": ts_code,
        "event_type": event_type,
        "primary_source": primary_source,
        "primary_name": ll_name or (kpl_names[0] if kpl_names else ""),
        "industry": scalar_text(source.get("ll_industry")),
        "source_presence": source_presence,
        "limit_list_d_present": ll_present,
        "kpl_list_present": kpl_present,
        "source_gap": source_gap,
        "kpl_tags_json": json_values(tags),
        "kpl_event_types_json": json_values(event_types),
        "kpl_has_auction": "竞价" in tags,
        "kpl_internal_event_conflict": internal_conflict,
        "event_type_disagreement": event_disagreement,
        "event_conflict": internal_conflict or event_disagreement,
        "pct_chg_material_difference": pct_difference,
        "amount_material_difference": amount_difference,
        "attribute_conflict": pct_difference or amount_difference,
        "name_variant": name_variant,
        "conflict_reasons_json": json_values(conflict_reasons),
        "research_eligible_post_close": eligible_post_close,
        "research_exclusion_reasons_json": json_values(exclusion_reasons),
        "decision_time_scope": "post_close_only",
        "eligible_pre_open": False,
        "eligible_intraday": False,
        "eligible_post_close": eligible_post_close,
        "pit_safe_historical_claim": eligible_post_close and primary_observed,
        "primary_availability_quality": primary_availability or "unknown",
        "primary_history_quality": primary_history or "availability_unknown",
        "supplemental_availability_quality": (
            kpl_availability[0] if len(kpl_availability) == 1 else
            "none" if not kpl_availability else "mixed"
        ),
        "supplemental_history_quality": (
            kpl_history[0] if len(kpl_history) == 1 else
            "none" if not kpl_history else "mixed"
        ),
        "ll_ingest_run_id": scalar_text(source.get("ll_ingest_run_id")),
        "ll_source_row_hash": scalar_text(source.get("ll_source_row_hash")),
        "ll_fetched_at": scalar_text(source.get("ll_fetched_at")),
        "kpl_ingest_run_ids_json": json_values(string_values(source.get("kpl_ingest_run_ids"))),
        "kpl_source_row_hashes_json": json_values(string_values(source.get("kpl_source_row_hashes"))),
        "kpl_fetched_at_min": scalar_text(source.get("kpl_fetched_at_min")),
        "kpl_fetched_at_max": scalar_text(source.get("kpl_fetched_at_max")),
        "ll_limit": ll_limit,
        "ll_name": ll_name,
        "ll_close": scalar_text(source.get("ll_close")),
        "ll_pct_chg": scalar_text(source.get("ll_pct_chg")),
        "ll_amount": scalar_text(source.get("ll_amount")),
        "ll_limit_amount": scalar_text(source.get("ll_limit_amount")),
        "ll_float_mv": scalar_text(source.get("ll_float_mv")),
        "ll_total_mv": scalar_text(source.get("ll_total_mv")),
        "ll_turnover_ratio": scalar_text(source.get("ll_turnover_ratio")),
        "ll_fd_amount": scalar_text(source.get("ll_fd_amount")),
        "ll_first_time": first_raw,
        "ll_last_time": last_raw,
        "ll_open_times": scalar_text(source.get("ll_open_times")),
        "ll_up_stat": scalar_text(source.get("ll_up_stat")),
        "ll_limit_times": scalar_text(source.get("ll_limit_times")),
        "ll_zero_market_placeholder": placeholder,
        "ll_zero_time_sentinel": zero_time,
        "ll_first_time_after_last_time": first_after_last,
        "kpl_names_json": json_values(kpl_names),
        "kpl_themes_json": json_values(string_values(source.get("kpl_themes"))),
        "kpl_lu_descs_json": json_values(string_values(source.get("kpl_lu_descs"))),
        "kpl_statuses_json": json_values(string_values(source.get("kpl_statuses"))),
        "kpl_lu_times_json": json_values(string_values(source.get("kpl_lu_times"))),
        "kpl_ld_times_json": json_values(string_values(source.get("kpl_ld_times"))),
        "kpl_open_times_json": json_values(string_values(source.get("kpl_open_times"))),
        "kpl_last_times_json": json_values(string_values(source.get("kpl_last_times"))),
        "kpl_pct_chg_values_json": json_values(kpl_pct_values),
        "kpl_amount_values_json": json_values(kpl_amount_values),
        "kpl_turnover_rate_values_json": json_values(
            string_values(source.get("kpl_turnover_rate_values"))
        ),
    }
    expected_without_hash = contract["output_columns"][:-1]
    if list(row) != expected_without_hash:
        raise RuntimeError("规范化实现与字段契约顺序不一致")
    row["normalized_row_hash"] = normalized_row_hash(row, contract)
    return row


def normalize_frame(
    source: pd.DataFrame, contract: Mapping[str, Any] | None = None
) -> pd.DataFrame:
    contract = contract or load_contract()
    records = [normalize_record(row, contract) for row in source.to_dict("records")]
    return pd.DataFrame(records, columns=contract["output_columns"])
