"""Resumable, read-only historical download for Tushare limit_list_d."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import shutil
import time
import uuid
from copy import deepcopy
from datetime import datetime
from numbers import Integral, Real
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

from probe_limit_event_sources import (
    ApiReader,
    KEY_COLUMNS,
    LIMIT_TYPES,
    REQUIRED_COLUMNS,
    fetch_trade_dates,
    file_sha256,
    validate_partition,
)
from runtime import PROJECT_ROOT, get_engine, get_tushare_pro, validate_trade_date
from git_repro import (
    publication_git_state, publication_git_metadata, publication_block_message,
)


SCRIPT_PATH = Path(__file__).resolve()
DEPENDENCY_PATHS = (
    PROJECT_ROOT / "scripts" / "probe_limit_event_sources.py",
    PROJECT_ROOT / "scripts" / "runtime.py",
)
SOURCE_ENDPOINT = "limit_list_d"
SOURCE_START_DATE = "20191128"
DOCUMENTED_START_DATE = "20200101"
SOURCE_FIELDS = REQUIRED_COLUMNS[SOURCE_ENDPOINT]
BUSINESS_KEY = KEY_COLUMNS[SOURCE_ENDPOINT]
MAX_ROWS_PER_TYPE = 2500
EXCHANGE_FALLBACKS = ("SH", "SZ", "BJ")
DEFAULT_REQUESTS_PER_MINUTE = 120
DEFAULT_REQUEST_BUDGET = 9000
DEFAULT_MAX_ATTEMPTS = 3
SCHEMA_VERSION = 5
LEGACY_SEED_SCHEMA_VERSION = 4
LEGACY_SOURCE_QUALITY_RULES = {
    "first_time_after_last_time": "preserve_source_and_count",
    "zero_time_sentinel": (
        "preserve_source_count_and_exclude_from_time_comparison"
    ),
    "zero_market_placeholder": (
        "preserve_source_count_and_exclude_from_research"
    ),
}
NONNEGATIVE_FIELDS = (
    "amount",
    "limit_amount",
    "float_mv",
    "total_mv",
    "fd_amount",
    "open_times",
    "limit_times",
)
INTEGER_FIELDS = ("open_times", "limit_times")
TIME_FIELDS = ("first_time", "last_time")
SOURCE_QUALITY_RULES = {
    "first_time_after_last_time": "preserve_source_and_count",
    "zero_time_sentinel": (
        "preserve_source_count_and_exclude_from_time_comparison"
    ),
    "zero_market_placeholder": (
        "preserve_source_count_and_exclude_from_research_allow_blank_auxiliary"
    ),
}
ZERO_MARKET_FIELDS = (
    "close",
    "amount",
    "limit_amount",
    "float_mv",
    "total_mv",
    "turnover_ratio",
    "fd_amount",
)


def validate_parameters(
    *,
    requests_per_minute: int,
    request_budget: int,
    max_attempts: int,
    max_trade_dates: int | None,
) -> None:
    if not 1 <= requests_per_minute <= 200:
        raise ValueError("requests_per_minute 必须在 1–200 之间")
    if request_budget < len(LIMIT_TYPES) + 1:
        raise ValueError("request_budget 至少覆盖 1 次交易日历和 1 个完整交易日")
    if max_attempts <= 0:
        raise ValueError("max_attempts 必须大于 0")
    if max_trade_dates is not None and max_trade_dates <= 0:
        raise ValueError("max_trade_dates 必须大于 0")


def canonical_value(value: Any) -> str:
    if value is None or bool(pd.isna(value)):
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Integral):
        return str(int(value))
    if isinstance(value, Real):
        return format(float(value), ".15g")
    if isinstance(value, (datetime, pd.Timestamp)):
        return value.isoformat()
    return str(value)


def normalize_source_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """Freeze source values to the exact UTF-8 CSV representation we hash."""
    return frame[SOURCE_FIELDS].apply(
        lambda column: column.map(canonical_value)
    )


def source_row_hash(row: pd.Series) -> str:
    payload = [canonical_value(row[field]) for field in SOURCE_FIELDS]
    encoded = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def history_quality_for_date(trade_date: str) -> str:
    return (
        "pre_documented_history"
        if trade_date < DOCUMENTED_START_DATE
        else "documented_history"
    )


def parse_source_time(value: Any) -> int | None:
    normalized = canonical_value(value)
    if normalized in ("", "0"):
        return None
    if len(normalized) == 8 and normalized[2] == ":" and normalized[5] == ":":
        compact = normalized.replace(":", "")
    elif normalized.isdigit() and len(normalized) in (5, 6):
        # Pandas may infer a numeric source column and remove the leading zero
        # from morning times (for example 093436 -> 93436).  Pad only the
        # validation copy; normalize_source_frame still preserves the observed
        # source representation for CSV output and row hashing.
        compact = normalized.zfill(6)
    else:
        raise ValueError(f"不支持的时间文本: {normalized!r}")
    if not compact.isdigit():
        raise ValueError(f"不支持的时间文本: {normalized!r}")
    hour, minute, second = (
        int(compact[0:2]),
        int(compact[2:4]),
        int(compact[4:6]),
    )
    if hour > 23 or minute > 59 or second > 59:
        raise ValueError(f"非法时间文本: {normalized!r}")
    return hour * 3600 + minute * 60 + second


def _zero_market_placeholder_rows(
    normalized: pd.DataFrame, *, allow_blank_auxiliary: bool
) -> int:
    zero_market = normalized[list(ZERO_MARKET_FIELDS)].apply(
        pd.to_numeric, errors="coerce"
    )
    auxiliary = zero_market.drop(columns=["close"])
    if allow_blank_auxiliary:
        auxiliary_fields = auxiliary.columns.tolist()
        auxiliary_matches = (
            auxiliary.eq(0)
            | normalized[auxiliary_fields].eq("")
        ).all(axis=1)
    else:
        auxiliary_matches = (
            auxiliary.notna().all(axis=1)
            & auxiliary.eq(0).all(axis=1)
        )
    return int(
        (
            zero_market["close"].eq(0)
            & auxiliary_matches
            & pd.to_numeric(
                normalized["pct_chg"], errors="coerce"
            ).eq(-100)
        ).sum()
    )


def validate_source_values(
    frame: pd.DataFrame, trade_date: str
) -> dict[str, int]:
    for field in NONNEGATIVE_FIELDS:
        raw = frame[field]
        present = raw.notna() & raw.astype(str).str.strip().ne("")
        numeric = pd.to_numeric(raw, errors="coerce")
        if bool((present & numeric.isna()).any()):
            raise RuntimeError(
                f"limit_list_d/{trade_date}/{field} 存在非数值内容"
            )
        if bool((numeric.dropna() < 0).any()):
            raise RuntimeError(
                f"limit_list_d/{trade_date}/{field} 存在负数"
            )
        if field in INTEGER_FIELDS:
            values = numeric.dropna()
            if bool(((values % 1).abs() > 1e-12).any()):
                raise RuntimeError(
                    f"limit_list_d/{trade_date}/{field} 存在非整数"
                )

    normalized = normalize_source_frame(frame)
    zero_time_rows = int(
        normalized[list(TIME_FIELDS)].eq("0").any(axis=1).sum()
    )
    zero_market_rows = _zero_market_placeholder_rows(
        normalized, allow_blank_auxiliary=True
    )
    parsed_times: dict[str, pd.Series] = {}
    for field in TIME_FIELDS:
        try:
            parsed_times[field] = normalized[field].map(parse_source_time)
        except ValueError as exc:
            raise RuntimeError(
                f"limit_list_d/{trade_date}/{field} 存在非法时间文本"
            ) from exc
    first_times = parsed_times["first_time"]
    last_times = parsed_times["last_time"]
    both = first_times.notna() & last_times.notna()
    # Tushare history contains observed source anomalies where first_time is
    # later than last_time.  Preserve both source values and count the anomaly;
    # never swap or silently normalize them.  Filtering before comparison also
    # avoids object-dtype int > None errors on rows with a missing time.
    reversed_time_rows = int(
        (first_times[both] > last_times[both]).sum()
    )
    return {
        "first_time_after_last_time_rows": reversed_time_rows,
        "zero_time_sentinel_rows": zero_time_rows,
        "zero_market_placeholder_rows": zero_market_rows,
    }


def source_quality_counts_v4(
    frame: pd.DataFrame, trade_date: str
) -> dict[str, int]:
    normalized = normalize_source_frame(frame)
    current = validate_source_values(frame, trade_date)
    current["zero_market_placeholder_rows"] = (
        _zero_market_placeholder_rows(
            normalized, allow_blank_auxiliary=False
        )
    )
    return current


def fetch_limit_trade_date(
    pro,
    reader: ApiReader,
    trade_date: str,
) -> tuple[pd.DataFrame, dict[str, int], dict[str, dict[str, Any]]]:
    records: list[dict[str, Any]] = []
    type_rows: dict[str, int] = {}
    fetch_details: dict[str, dict[str, Any]] = {}
    fields = ",".join(SOURCE_FIELDS)
    for limit_type in LIMIT_TYPES:
        request_before = reader.request_count
        raw = reader.call(
            f"limit_list_d {trade_date} {limit_type}",
            lambda limit_type=limit_type: pro.limit_list_d(
                trade_date=trade_date,
                limit_type=limit_type,
                limit=MAX_ROWS_PER_TYPE,
                fields=fields,
            ),
        )
        unpartitioned_request_count = reader.request_count - request_before
        frame = validate_partition(
            raw,
            endpoint=SOURCE_ENDPOINT,
            trade_date=trade_date,
            allow_empty=True,
        )
        if not frame.empty:
            actual_types = set(frame["limit"].astype(str))
            if actual_types != {limit_type}:
                raise RuntimeError(
                    f"limit_list_d/{trade_date}/{limit_type} 返回其他类型: "
                    f"{sorted(actual_types)}"
                )

        if len(frame) >= MAX_ROWS_PER_TYPE:
            exchange_frames: list[pd.DataFrame] = []
            exchange_rows: dict[str, int] = {}
            exchange_request_counts: dict[str, int] = {}
            for exchange in EXCHANGE_FALLBACKS:
                exchange_request_before = reader.request_count
                exchange_raw = reader.call(
                    (
                        f"limit_list_d {trade_date} {limit_type} "
                        f"exchange={exchange}"
                    ),
                    lambda exchange=exchange, limit_type=limit_type: (
                        pro.limit_list_d(
                            trade_date=trade_date,
                            limit_type=limit_type,
                            exchange=exchange,
                            limit=MAX_ROWS_PER_TYPE,
                            fields=fields,
                        )
                    ),
                )
                exchange_request_counts[exchange] = (
                    reader.request_count - exchange_request_before
                )
                exchange_frame = validate_partition(
                    exchange_raw,
                    endpoint=SOURCE_ENDPOINT,
                    trade_date=trade_date,
                    allow_empty=True,
                )
                if len(exchange_frame) >= MAX_ROWS_PER_TYPE:
                    raise RuntimeError(
                        f"limit_list_d/{trade_date}/{limit_type}/"
                        f"{exchange} 命中 {MAX_ROWS_PER_TYPE} 行上限"
                    )
                if not exchange_frame.empty:
                    actual_types = set(exchange_frame["limit"].astype(str))
                    if actual_types != {limit_type}:
                        raise RuntimeError(
                            f"limit_list_d/{trade_date}/{limit_type}/"
                            f"{exchange} 返回其他类型: {sorted(actual_types)}"
                        )
                    wrong_exchange = ~exchange_frame["ts_code"].astype(
                        str
                    ).str.endswith(f".{exchange}")
                    if bool(wrong_exchange.any()):
                        raise RuntimeError(
                            f"limit_list_d/{trade_date}/{limit_type}/"
                            f"{exchange} 返回其他交易所代码"
                        )
                    validate_source_values(exchange_frame, trade_date)
                    exchange_frames.append(exchange_frame)
                exchange_rows[exchange] = int(len(exchange_frame))

            frame = (
                pd.concat(exchange_frames, ignore_index=True)
                if exchange_frames
                else pd.DataFrame(columns=SOURCE_FIELDS)
            )
            if frame.empty:
                raise RuntimeError(
                    f"limit_list_d/{trade_date}/{limit_type} "
                    "初始响应命中上限但交易所回退全空"
                )
            if len(frame) < len(raw):
                raise RuntimeError(
                    f"limit_list_d/{trade_date}/{limit_type} 交易所回退仅返回"
                    f" {len(frame)} 行，少于未分片的 {len(raw)} 行"
                )
            duplicate_count = int(frame.duplicated(BUSINESS_KEY).sum())
            if duplicate_count:
                raise RuntimeError(
                    f"limit_list_d/{trade_date}/{limit_type} 交易所分片"
                    f"存在 {duplicate_count} 条重复业务键"
                )
            fetch_details[limit_type] = {
                "mode": "exchange_fallback",
                "request_count": (
                    unpartitioned_request_count
                    + sum(exchange_request_counts.values())
                ),
                "unpartitioned_rows": int(len(raw)),
                "unpartitioned_request_count": unpartitioned_request_count,
                "exchange_rows": exchange_rows,
                "exchange_request_counts": exchange_request_counts,
            }
        else:
            if not frame.empty:
                validate_source_values(frame, trade_date)
            fetch_details[limit_type] = {
                "mode": "single",
                "request_count": unpartitioned_request_count,
                "unpartitioned_rows": int(len(frame)),
                "unpartitioned_request_count": unpartitioned_request_count,
                "exchange_rows": {},
                "exchange_request_counts": {},
            }

        if not frame.empty:
            records.extend(frame.to_dict(orient="records"))
        type_rows[limit_type] = int(len(frame))

    if not records:
        raise RuntimeError(
            f"limit_list_d/{trade_date} U/D/Z 全部为空，"
            "拒绝静默标记正常空分区"
        )

    combined = pd.DataFrame.from_records(records, columns=SOURCE_FIELDS)
    duplicate_count = int(combined.duplicated(BUSINESS_KEY).sum())
    if duplicate_count:
        raise RuntimeError(
            f"limit_list_d/{trade_date} 跨类型存在 "
            f"{duplicate_count} 条重复业务键"
        )
    combined = combined.sort_values(
        BUSINESS_KEY, kind="mergesort"
    ).reset_index(drop=True)
    combined = normalize_source_frame(combined)
    combined["source_row_hash"] = combined.apply(source_row_hash, axis=1)
    return combined, type_rows, fetch_details


def validate_fetch_details(
    *,
    trade_date: str,
    frame: pd.DataFrame,
    type_rows: dict[str, int],
    fetch_details: dict[str, dict[str, Any]],
    request_count: int,
) -> None:
    if set(fetch_details) != set(LIMIT_TYPES):
        raise RuntimeError(f"{trade_date} 抓取详情缺少 U/D/Z")
    detail_request_total = 0
    for limit_type in LIMIT_TYPES:
        detail = fetch_details[limit_type]
        mode = detail.get("mode")
        unpartitioned_rows = int(detail.get("unpartitioned_rows", -1))
        unpartitioned_requests = int(
            detail.get("unpartitioned_request_count", -1)
        )
        detail_requests = int(detail.get("request_count", -1))
        exchange_rows = detail.get("exchange_rows")
        exchange_requests = detail.get("exchange_request_counts")
        if unpartitioned_requests < 1:
            raise RuntimeError(f"{trade_date}/{limit_type} 初始请求计数非法")
        if mode == "single":
            if (
                unpartitioned_rows != int(type_rows[limit_type])
                or exchange_rows != {}
                or exchange_requests != {}
                or detail_requests != unpartitioned_requests
            ):
                raise RuntimeError(
                    f"{trade_date}/{limit_type} 单次抓取详情不一致"
                )
        elif mode == "exchange_fallback":
            if unpartitioned_rows < MAX_ROWS_PER_TYPE:
                raise RuntimeError(
                    f"{trade_date}/{limit_type} 未命中上限却标记交易所回退"
                )
            if (
                not isinstance(exchange_rows, dict)
                or set(exchange_rows) != set(EXCHANGE_FALLBACKS)
                or not isinstance(exchange_requests, dict)
                or set(exchange_requests) != set(EXCHANGE_FALLBACKS)
            ):
                raise RuntimeError(
                    f"{trade_date}/{limit_type} 交易所回退详情不完整"
                )
            expected_rows = {
                exchange: int(
                    frame.loc[
                        (frame["limit"] == limit_type)
                        & frame["ts_code"].str.endswith(f".{exchange}")
                    ].shape[0]
                )
                for exchange in EXCHANGE_FALLBACKS
            }
            actual_exchange_rows = {
                exchange: int(exchange_rows[exchange])
                for exchange in EXCHANGE_FALLBACKS
            }
            actual_exchange_requests = {
                exchange: int(exchange_requests[exchange])
                for exchange in EXCHANGE_FALLBACKS
            }
            if actual_exchange_rows != expected_rows:
                raise RuntimeError(
                    f"{trade_date}/{limit_type} 交易所分片行数不一致"
                )
            if any(
                rows >= MAX_ROWS_PER_TYPE
                for rows in actual_exchange_rows.values()
            ):
                raise RuntimeError(
                    f"{trade_date}/{limit_type} 交易所分片命中行数上限"
                )
            if any(
                attempts < 1
                for attempts in actual_exchange_requests.values()
            ):
                raise RuntimeError(
                    f"{trade_date}/{limit_type} 交易所分片请求计数非法"
                )
            if sum(actual_exchange_rows.values()) != int(type_rows[limit_type]):
                raise RuntimeError(
                    f"{trade_date}/{limit_type} 交易所分片总行数不一致"
                )
            if detail_requests != (
                unpartitioned_requests + sum(actual_exchange_requests.values())
            ):
                raise RuntimeError(
                    f"{trade_date}/{limit_type} 回退请求总数不一致"
                )
        else:
            raise RuntimeError(
                f"{trade_date}/{limit_type} 未知抓取模式: {mode!r}"
            )
        detail_request_total += detail_requests
    if detail_request_total != request_count:
        raise RuntimeError(f"{trade_date} 分区请求总数与抓取详情不一致")


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    partial = path.with_suffix(path.suffix + ".partial")
    partial.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    os.chmod(partial, 0o600)
    partial.replace(path)


def atomic_write_csv(path: Path, frame: pd.DataFrame) -> None:
    partial = path.with_suffix(path.suffix + ".partial")
    frame.to_csv(partial, index=False)
    os.chmod(partial, 0o600)
    partial.replace(path)


def write_deterministic_gzip_csv(path: Path, frame: pd.DataFrame) -> None:
    partial = path.with_suffix(path.suffix + ".partial")
    with partial.open("wb") as raw_stream:
        with gzip.GzipFile(
            filename="", mode="wb", fileobj=raw_stream, mtime=0
        ) as gzip_stream:
            with io.TextIOWrapper(
                gzip_stream, encoding="utf-8", newline=""
            ) as text_stream:
                frame.to_csv(text_stream, index=False)
    os.chmod(partial, 0o600)
    partial.replace(path)


def request_parameters(trade_date: str) -> dict[str, Any]:
    return {
        "trade_date": trade_date,
        "limit_types": list(LIMIT_TYPES),
        "limit": MAX_ROWS_PER_TYPE,
        "fields": SOURCE_FIELDS,
        "on_type_cap": "discard_and_split_by_exchange",
        "exchange_fallbacks": list(EXCHANGE_FALLBACKS),
    }


def request_parameters_sha256(parameters: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(
            parameters,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def write_partition(
    run_dir: Path,
    *,
    trade_date: str,
    frame: pd.DataFrame,
    type_rows: dict[str, int],
    fetch_details: dict[str, dict[str, Any]],
    fetched_at: str,
    request_count: int,
) -> dict[str, Any]:
    if frame.columns.tolist() != SOURCE_FIELDS + ["source_row_hash"]:
        raise RuntimeError(f"{trade_date} 待写分区字段与冻结契约不一致")
    persisted = normalize_source_frame(frame)
    expected_hashes = persisted.apply(source_row_hash, axis=1)
    if not expected_hashes.equals(frame["source_row_hash"]):
        raise RuntimeError(f"{trade_date} 待写分区源行哈希不一致")
    persisted["source_row_hash"] = expected_hashes
    source_quality_counts = validate_source_values(persisted, trade_date)
    validate_fetch_details(
        trade_date=trade_date,
        frame=persisted,
        type_rows=type_rows,
        fetch_details=fetch_details,
        request_count=request_count,
    )

    partition_dir = run_dir / "partitions"
    partition_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(partition_dir, 0o700)
    data_path = partition_dir / f"{trade_date}.csv.gz"
    metadata_path = partition_dir / f"{trade_date}.json"
    if data_path.exists() or metadata_path.exists():
        raise RuntimeError(f"{trade_date} 分区文件已存在，拒绝覆盖")

    write_deterministic_gzip_csv(data_path, persisted)
    parameters = request_parameters(trade_date)
    metadata = {
        "source_endpoint": SOURCE_ENDPOINT,
        "trade_date": trade_date,
        "partition_key": "all_limit_types",
        "request_parameters": parameters,
        "request_parameters_sha256": request_parameters_sha256(parameters),
        "file": data_path.name,
        "file_sha256": file_sha256(data_path),
        "rows": int(len(persisted)),
        "unique_keys": int(len(persisted.drop_duplicates(BUSINESS_KEY))),
        "duplicate_keys": int(persisted.duplicated(BUSINESS_KEY).sum()),
        "type_rows": {item: int(type_rows[item]) for item in LIMIT_TYPES},
        "fetch_details": fetch_details,
        "request_count": request_count,
        "fetched_at": fetched_at,
        "availability_quality": "unknown",
        "history_quality": history_quality_for_date(trade_date),
        "source_quality_counts": source_quality_counts,
        "database_rows_modified": 0,
    }
    atomic_write_json(metadata_path, metadata)
    return metadata


def recover_or_reject_partial_files(run_dir: Path) -> None:
    partition_dir = run_dir / "partitions"
    if not partition_dir.exists():
        return
    actual_mode = partition_dir.stat().st_mode & 0o777
    if actual_mode != 0o700:
        raise RuntimeError(
            f"分区目录权限必须为 0700，实际为 {actual_mode:04o}: "
            f"{partition_dir}"
        )
    for metadata_partial in partition_dir.glob("*.json.partial"):
        metadata = json.loads(metadata_partial.read_text(encoding="utf-8"))
        data_path = partition_dir / str(metadata["file"])
        if (
            data_path.exists()
            and file_sha256(data_path) == metadata["file_sha256"]
        ):
            metadata_partial.replace(metadata_partial.with_suffix(""))
        else:
            raise RuntimeError(
                f"发现无法恢复的元数据临时文件: {metadata_partial}"
            )
    unfinished = sorted(partition_dir.glob("*.csv.gz.partial"))
    if unfinished:
        raise RuntimeError(
            "发现未完成的数据临时文件，拒绝自动删除: "
            + ", ".join(path.name for path in unfinished)
        )
    metadata_dates = {path.stem for path in partition_dir.glob("*.json")}
    orphan_data = [
        path
        for path in partition_dir.glob("*.csv.gz")
        if path.name.removesuffix(".csv.gz") not in metadata_dates
    ]
    if orphan_data:
        raise RuntimeError(
            "发现没有审计元数据的数据文件: "
            + ", ".join(path.name for path in orphan_data)
        )


def load_partition_metadata(
    run_dir: Path,
    *,
    legacy_schema_version: int | None = None,
) -> list[dict[str, Any]]:
    recover_or_reject_partial_files(run_dir)
    partition_dir = run_dir / "partitions"
    if not partition_dir.exists():
        return []
    result: list[dict[str, Any]] = []
    for metadata_path in sorted(partition_dir.glob("*.json")):
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        trade_date = validate_trade_date(str(metadata["trade_date"]))
        data_path = partition_dir / f"{trade_date}.csv.gz"
        expected_parameters = request_parameters(trade_date)
        checks = {
            "元数据日期与文件名": metadata_path.stem == trade_date,
            "来源": metadata.get("source_endpoint") == SOURCE_ENDPOINT,
            "分区键": metadata.get("partition_key") == "all_limit_types",
            "数据文件名": metadata.get("file") == data_path.name,
            "请求参数": metadata.get("request_parameters")
            == expected_parameters,
            "请求参数哈希": metadata.get("request_parameters_sha256")
            == request_parameters_sha256(expected_parameters),
            "可得性质量": metadata.get("availability_quality") == "unknown",
            "历史质量": metadata.get("history_quality")
            == history_quality_for_date(trade_date),
        }
        failed = [name for name, passed in checks.items() if not passed]
        if failed:
            raise RuntimeError(
                f"分区侧车与冻结契约不一致: {metadata_path}: {failed}"
            )
        if not data_path.is_file():
            raise RuntimeError(f"分区数据文件不存在: {data_path}")
        if file_sha256(data_path) != metadata.get("file_sha256"):
            raise RuntimeError(f"分区文件哈希不一致: {data_path}")
        if int(metadata.get("duplicate_keys", -1)) != 0:
            raise RuntimeError(f"分区元数据报告重复键: {trade_date}")

        frame = pd.read_csv(data_path, dtype=str, keep_default_na=False)
        if frame.columns.tolist() != SOURCE_FIELDS + ["source_row_hash"]:
            raise RuntimeError(f"分区文件字段不一致: {data_path}")
        if len(frame) != int(metadata["rows"]):
            raise RuntimeError(f"分区文件行数不一致: {data_path}")
        if int(metadata["unique_keys"]) != len(frame):
            raise RuntimeError(f"分区元数据唯一键计数不一致: {data_path}")
        if int(frame.duplicated(BUSINESS_KEY).sum()) != 0:
            raise RuntimeError(f"分区文件业务键重复: {data_path}")
        if set(frame["trade_date"]) != {trade_date}:
            raise RuntimeError(f"分区文件包含其他日期: {data_path}")
        actual_type_rows = {
            item: int((frame["limit"] == item).sum())
            for item in LIMIT_TYPES
        }
        if actual_type_rows != metadata.get("type_rows"):
            raise RuntimeError(f"分区文件类型计数不一致: {data_path}")
        validate_fetch_details(
            trade_date=trade_date,
            frame=frame,
            type_rows=actual_type_rows,
            fetch_details=metadata.get("fetch_details", {}),
            request_count=int(metadata.get("request_count", -1)),
        )
        if not frame["source_row_hash"].str.fullmatch(
            r"[0-9a-f]{64}"
        ).all():
            raise RuntimeError(f"分区文件存在非法行哈希: {data_path}")
        recomputed = frame.apply(source_row_hash, axis=1)
        if not recomputed.equals(frame["source_row_hash"]):
            mismatch_count = int(
                (recomputed != frame["source_row_hash"]).sum()
            )
            raise RuntimeError(
                f"分区文件有 {mismatch_count} 条源行哈希不一致: {data_path}"
            )
        actual_quality_counts = validate_source_values(frame, trade_date)
        recorded_quality_counts = metadata.get("source_quality_counts")
        legacy_compatible = False
        if legacy_schema_version == 4:
            legacy_compatible = (
                recorded_quality_counts
                == source_quality_counts_v4(frame, trade_date)
            )
        if (
            recorded_quality_counts != actual_quality_counts
            and not legacy_compatible
        ):
            raise RuntimeError(
                f"分区源质量计数不一致: {data_path}"
            )
        result.append(metadata)
    return result


def _require_mode(path: Path, expected_mode: int) -> None:
    actual_mode = path.stat().st_mode & 0o777
    if actual_mode != expected_mode:
        raise RuntimeError(
            f"继承来源权限必须为 {expected_mode:04o}，"
            f"实际为 {actual_mode:04o}: {path}"
        )


def validate_seed_run(
    seed_run_dir: Path,
    *,
    start_date: str,
    end_date: str,
    trade_dates: list[str],
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    seed_run_dir = seed_run_dir.resolve()
    if not seed_run_dir.is_dir():
        raise RuntimeError(f"继承来源目录不存在: {seed_run_dir}")
    _require_mode(seed_run_dir, 0o700)
    config_path = seed_run_dir / "run.json"
    manifest_path = seed_run_dir / "manifest.json"
    summary_path = seed_run_dir / "summary.csv"
    for path in (config_path, manifest_path, summary_path):
        if not path.is_file():
            raise RuntimeError(f"继承来源缺少文件: {path}")
        _require_mode(path, 0o600)

    config = json.loads(config_path.read_text(encoding="utf-8"))
    expected = {
        "schema_version": LEGACY_SEED_SCHEMA_VERSION,
        "mode": "limit_list_d_backfill_dry_run",
        "source_endpoint": SOURCE_ENDPOINT,
        "start_date": start_date,
        "end_date": end_date,
        "source_start_date": SOURCE_START_DATE,
        "documented_start_date": DOCUMENTED_START_DATE,
        "limit_types": list(LIMIT_TYPES),
        "source_fields": SOURCE_FIELDS,
        "business_key": BUSINESS_KEY,
        "max_rows_per_type": MAX_ROWS_PER_TYPE,
        "exchange_fallbacks": list(EXCHANGE_FALLBACKS),
        "source_quality_rules": LEGACY_SOURCE_QUALITY_RULES,
        "git_dirty": False,
    }
    mismatches = {
        key: {"expected": value, "actual": config.get(key)}
        for key, value in expected.items()
        if config.get(key) != value
    }
    if mismatches:
        raise RuntimeError(
            "继承来源配置不兼容: "
            + json.dumps(mismatches, ensure_ascii=False, default=str)
        )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("run_id") != config.get("run_id"):
        raise RuntimeError("继承来源 run_id 不一致")
    if manifest.get("git_commit") != config.get("git_commit"):
        raise RuntimeError("继承来源 Git 提交不一致")
    if manifest.get("script_sha256") != config.get("script_sha256"):
        raise RuntimeError("继承来源脚本哈希不一致")
    if int(manifest.get("database_rows_modified", -1)) != 0:
        raise RuntimeError("继承来源报告数据库写入，拒绝继承")
    if manifest.get("status") != "complete":
        raise RuntimeError("schema v5 只接受状态为 complete 的 schema v4 来源")
    if manifest.get("summary_sha256") != file_sha256(summary_path):
        raise RuntimeError("继承来源 summary.csv 哈希不一致")

    partitions = load_partition_metadata(
        seed_run_dir, legacy_schema_version=LEGACY_SEED_SCHEMA_VERSION
    )
    completed_dates = [str(item["trade_date"]) for item in partitions]
    if completed_dates != trade_dates[: len(completed_dates)]:
        raise RuntimeError("继承来源分区不是请求交易日区间的连续前缀")
    if len(completed_dates) != len(trade_dates):
        raise RuntimeError("schema v5 只接受覆盖全部目标交易日的 schema v4 来源")
    manifest_checks = {
        "trade_dates_completed": len(partitions),
        "rows": sum(int(item["rows"]) for item in partitions),
        "unique_keys": sum(
            int(item["unique_keys"]) for item in partitions
        ),
        "partition_request_count_total": sum(
            int(item["request_count"]) for item in partitions
        ),
    }
    manifest_mismatches = {
        key: {"expected": value, "actual": manifest.get(key)}
        for key, value in manifest_checks.items()
        if int(manifest.get(key, -1)) != value
    }
    if manifest_mismatches:
        raise RuntimeError(
            "继承来源清单与分区不一致: "
            + json.dumps(manifest_mismatches, ensure_ascii=False)
        )
    return config, manifest, partitions


def inherit_seed_partitions(
    seed_run_dir: Path,
    run_dir: Path,
    *,
    seed_config: dict[str, Any],
    seed_manifest: dict[str, Any],
    seed_partitions: list[dict[str, Any]],
) -> dict[str, Any]:
    seed_run_dir = seed_run_dir.resolve()
    run_dir = run_dir.resolve()
    if seed_run_dir == run_dir:
        raise RuntimeError("继承来源目录不能与新运行目录相同")
    partition_dir = run_dir / "partitions"
    partition_dir.mkdir(parents=True, exist_ok=False)
    os.chmod(partition_dir, 0o700)

    for legacy_metadata in seed_partitions:
        trade_date = str(legacy_metadata["trade_date"])
        source_data_path = (
            seed_run_dir / "partitions" / f"{trade_date}.csv.gz"
        )
        source_metadata_path = (
            seed_run_dir / "partitions" / f"{trade_date}.json"
        )
        _require_mode(source_data_path, 0o600)
        _require_mode(source_metadata_path, 0o600)
        target_data_path = partition_dir / source_data_path.name
        if target_data_path.exists():
            raise RuntimeError(f"继承目标已存在: {target_data_path}")
        shutil.copyfile(source_data_path, target_data_path)
        os.chmod(target_data_path, 0o600)

        frame = pd.read_csv(
            target_data_path, dtype=str, keep_default_na=False
        )
        metadata = deepcopy(legacy_metadata)
        metadata["source_quality_counts"] = validate_source_values(
            frame, trade_date
        )
        metadata["inherited_from"] = {
            "run_id": seed_config["run_id"],
            "schema_version": seed_config["schema_version"],
            "git_commit": seed_config["git_commit"],
            "source_manifest_sha256": file_sha256(
                seed_run_dir / "manifest.json"
            ),
            "source_metadata_sha256": file_sha256(source_metadata_path),
            "source_file_sha256": legacy_metadata["file_sha256"],
        }
        atomic_write_json(
            partition_dir / f"{trade_date}.json", metadata
        )

    inherited = load_partition_metadata(run_dir)
    if len(inherited) != len(seed_partitions):
        raise RuntimeError("继承完成后的分区数量不一致")
    return seed_inheritance_metadata(
        seed_run_dir,
        seed_config=seed_config,
        seed_manifest=seed_manifest,
        seed_partitions=inherited,
    )


def seed_inheritance_metadata(
    seed_run_dir: Path,
    *,
    seed_config: dict[str, Any],
    seed_manifest: dict[str, Any],
    seed_partitions: list[dict[str, Any]],
) -> dict[str, Any]:
    seed_run_dir = seed_run_dir.resolve()
    return {
        "source_run_dir": str(seed_run_dir),
        "source_run_id": seed_config["run_id"],
        "source_schema_version": seed_config["schema_version"],
        "source_git_commit": seed_config["git_commit"],
        "source_manifest_sha256": file_sha256(
            seed_run_dir / "manifest.json"
        ),
        "source_status": seed_manifest.get("status"),
        "inherited_partitions": len(seed_partitions),
        "inherited_rows": sum(
            int(item["rows"]) for item in seed_partitions
        ),
        "database_rows_modified": 0,
    }


def dependency_sha256() -> dict[str, str]:
    return {
        str(path.relative_to(PROJECT_ROOT)): file_sha256(path)
        for path in DEPENDENCY_PATHS
    }


def database_state(start_date: str, end_date: str) -> dict[str, Any]:
    engine = get_engine()
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            conn.execute(text("SET TRANSACTION READ ONLY"))
            read_only = str(
                conn.execute(text("SHOW transaction_read_only")).scalar_one()
            )
            database = str(
                conn.execute(text("SELECT current_database()")).scalar_one()
            )
            target_rows = int(
                conn.execute(
                    text("SELECT count(*) FROM raw_limit_list_d "
                    "WHERE trade_date BETWEEN :start_date AND :end_date"),
                {
                    "start_date": start_date,
                    "end_date": end_date,
                },
            ).scalar_one()
            )
            transaction.rollback()
        if read_only != "on":
            raise RuntimeError(
                "数据库事务未进入只读状态: "
                f"transaction_read_only={read_only}"
            )
        if target_rows != 0:
            raise RuntimeError(
                f"raw_limit_list_d 目标区间 {start_date}..{end_date} "
                f"已有 {target_rows} 行，拒绝重复 dry-run"
            )
        return {
            "database": database,
            "database_access": "read_only_transaction",
            "transaction_read_only": read_only,
            "target_rows_before": target_rows,
            "database_rows_modified": 0,
        }
    finally:
        engine.dispose()


def create_run_config(
    *,
    start_date: str,
    end_date: str,
    commit: str,
    script_hash: str,
    dependencies: dict[str, str],
    database: dict[str, Any],
    inheritance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    config = {
        "schema_version": SCHEMA_VERSION,
        "run_id": str(uuid.uuid4()),
        "mode": "limit_list_d_backfill_dry_run",
        "source_endpoint": SOURCE_ENDPOINT,
        "start_date": start_date,
        "end_date": end_date,
        "source_start_date": SOURCE_START_DATE,
        "documented_start_date": DOCUMENTED_START_DATE,
        "limit_types": list(LIMIT_TYPES),
        "source_fields": SOURCE_FIELDS,
        "business_key": BUSINESS_KEY,
        "max_rows_per_type": MAX_ROWS_PER_TYPE,
        "exchange_fallbacks": list(EXCHANGE_FALLBACKS),
        "git_commit": commit,
        "git_dirty": False,
        "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
        "script_sha256": script_hash,
        "dependency_sha256": dependencies,
        "created_at": datetime.now().astimezone().isoformat(),
        "availability_quality": "unknown",
        "history_quality_rule": {
            f"{SOURCE_START_DATE}–20191231": "pre_documented_history",
            f"{DOCUMENTED_START_DATE} onward": "documented_history",
        },
        "source_quality_rules": SOURCE_QUALITY_RULES,
        "database": database,
    }
    if inheritance is not None:
        config["inheritance"] = inheritance
    return config


def load_and_validate_config(
    run_dir: Path,
    *,
    start_date: str,
    end_date: str,
    commit: str,
    script_hash: str,
    dependencies: dict[str, str],
) -> dict[str, Any]:
    config_path = run_dir / "run.json"
    if not config_path.is_file():
        raise RuntimeError(f"续跑目录缺少 run.json: {run_dir}")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    expected = {
        "schema_version": SCHEMA_VERSION,
        "mode": "limit_list_d_backfill_dry_run",
        "source_endpoint": SOURCE_ENDPOINT,
        "start_date": start_date,
        "end_date": end_date,
        "source_start_date": SOURCE_START_DATE,
        "documented_start_date": DOCUMENTED_START_DATE,
        "git_commit": commit,
        "script_sha256": script_hash,
        "dependency_sha256": dependencies,
        "limit_types": list(LIMIT_TYPES),
        "source_fields": SOURCE_FIELDS,
        "business_key": BUSINESS_KEY,
        "max_rows_per_type": MAX_ROWS_PER_TYPE,
        "exchange_fallbacks": list(EXCHANGE_FALLBACKS),
        "source_quality_rules": SOURCE_QUALITY_RULES,
    }
    mismatches = {
        key: {"expected": value, "actual": config.get(key)}
        for key, value in expected.items()
        if config.get(key) != value
    }
    if mismatches:
        raise RuntimeError(
            "续跑配置与当前代码、依赖或参数不一致: "
            + json.dumps(mismatches, ensure_ascii=False, default=str)
        )
    return config


def build_manifest(
    *,
    config: dict[str, Any],
    trade_dates: list[str],
    partitions: list[dict[str, Any]],
    sessions: list[dict[str, Any]],
    database: dict[str, Any],
    status: str,
    error: dict[str, str] | None = None,
) -> tuple[dict[str, Any], pd.DataFrame]:
    ordered = sorted(partitions, key=lambda item: item["trade_date"])
    completed_dates = [str(item["trade_date"]) for item in ordered]
    completed_set = set(completed_dates)
    remaining_dates = [
        item for item in trade_dates if item not in completed_set
    ]
    summary = pd.DataFrame(
        [
            {
                "trade_date": item["trade_date"],
                "rows": item["rows"],
                "unique_keys": item["unique_keys"],
                "request_count": item["request_count"],
                **{
                    f"limit_{limit_type}": item["type_rows"].get(
                        limit_type, 0
                    )
                    for limit_type in LIMIT_TYPES
                },
                "history_quality": item["history_quality"],
                "first_time_after_last_time_rows": item[
                    "source_quality_counts"
                ]["first_time_after_last_time_rows"],
                "zero_time_sentinel_rows": item[
                    "source_quality_counts"
                ]["zero_time_sentinel_rows"],
                "zero_market_placeholder_rows": item[
                    "source_quality_counts"
                ]["zero_market_placeholder_rows"],
                "inherited": "inherited_from" in item,
                "file": item["file"],
                "file_sha256": item["file_sha256"],
            }
            for item in ordered
        ]
    )
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "run_id": config["run_id"],
        "mode": config["mode"],
        "source_endpoint": SOURCE_ENDPOINT,
        "status": status,
        "generated_at": datetime.now().astimezone().isoformat(),
        "start_date": config["start_date"],
        "end_date": config["end_date"],
        "trade_dates_total": len(trade_dates),
        "trade_dates_completed": len(completed_dates),
        "trade_dates_remaining": len(remaining_dates),
        "next_trade_date": remaining_dates[0] if remaining_dates else None,
        "completed_min_date": completed_dates[0] if completed_dates else None,
        "completed_max_date": completed_dates[-1] if completed_dates else None,
        "rows": sum(int(item["rows"]) for item in ordered),
        "unique_keys": sum(int(item["unique_keys"]) for item in ordered),
        "estimated_remaining_requests": (
            len(remaining_dates) * len(LIMIT_TYPES)
        ),
        "sessions": sessions,
        "request_count_total": sum(
            int(session.get("request_count", 0)) for session in sessions
        ),
        "partition_request_count_total": sum(
            int(item.get("request_count", 0)) for item in ordered
        ),
        "git_commit": config["git_commit"],
        "git_dirty": False,
        "script": config["script"],
        "script_sha256": config["script_sha256"],
        "dependency_sha256": config["dependency_sha256"],
        "source_fields": SOURCE_FIELDS,
        "business_key": BUSINESS_KEY,
        "availability_quality": "unknown",
        "history_quality_rule": config["history_quality_rule"],
        "source_quality_rules": config["source_quality_rules"],
        "source_quality_counts": {
            quality_key: sum(
                int(item["source_quality_counts"][quality_key])
                for item in ordered
            )
            for quality_key in (
                "first_time_after_last_time_rows",
                "zero_time_sentinel_rows",
                "zero_market_placeholder_rows",
            )
        },
        "inheritance": config.get("inheritance"),
        "inherited_partition_count": sum(
            int("inherited_from" in item) for item in ordered
        ),
        "inherited_rows": sum(
            int(item["rows"])
            for item in ordered
            if "inherited_from" in item
        ),
        "database": database,
        "database_rows_modified": 0,
        "partitions_directory": "partitions",
        "summary_csv": "summary.csv",
        "error": error,
        "warnings": [
            "历史记录的实际可得时间未知，发布时 availability_quality 必须为 unknown",
            "2019 分区早于官方文档历史范围，必须保留 pre_documented_history",
            "first_time 晚于 last_time 的源记录保持原值并显式计数，不交换字段",
            "时间值 0 和零行情占位记录保持原值并显式计数，研究层必须排除",
            "继承分区逐文件重验哈希、行哈希、业务键和源质量后复制，不计入本次请求",
            "request_budget 只限制本次进程，不代表账户当天全局剩余额度",
            "该工具没有 --apply 参数，不会写入数据库",
        ],
    }
    manifest["git_dirty"] = config.get("git_dirty", False)
    for key in ("git_dirty_scope", "git_worktree"):
        if key in config:
            manifest[key] = config[key]
    return manifest, summary


def persist_manifest(
    run_dir: Path,
    manifest: dict[str, Any],
    summary: pd.DataFrame,
) -> None:
    summary_path = run_dir / "summary.csv"
    atomic_write_csv(summary_path, summary)
    payload = dict(manifest)
    payload["summary_sha256"] = file_sha256(summary_path)
    atomic_write_json(run_dir / "manifest.json", payload)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "分日下载并校验 limit_list_d 历史 U/D/Z 数据，"
            "生成可续跑本地 dry-run；不写数据库"
        )
    )
    parser.add_argument("start_date", help="开始交易日 YYYYMMDD")
    parser.add_argument("end_date", help="结束交易日 YYYYMMDD")
    output_group = parser.add_mutually_exclusive_group()
    output_group.add_argument("--output-dir", type=Path)
    output_group.add_argument("--resume", type=Path)
    parser.add_argument(
        "--seed-run",
        type=Path,
        help=(
            "仅新建运行时使用：从已完整验真的 schema v4 完整运行继承全部分区"
        ),
    )
    parser.add_argument(
        "--requests-per-minute",
        type=int,
        default=DEFAULT_REQUESTS_PER_MINUTE,
    )
    parser.add_argument(
        "--request-budget",
        type=int,
        default=DEFAULT_REQUEST_BUDGET,
        help="本次进程最多计划使用的请求数；不是账户全局额度",
    )
    parser.add_argument(
        "--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS
    )
    parser.add_argument(
        "--max-trade-dates",
        type=int,
        help="仅处理本次运行的前 N 个未完成交易日，用于 smoke test",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    start_date = validate_trade_date(args.start_date)
    end_date = validate_trade_date(args.end_date)
    if start_date < SOURCE_START_DATE:
        raise ValueError(
            f"limit_list_d 回补起点不得早于 {SOURCE_START_DATE}"
        )
    if start_date > end_date:
        raise ValueError("开始日期不能晚于结束日期")
    if args.resume and args.seed_run:
        raise ValueError("--resume 与 --seed-run 不能同时使用")
    validate_parameters(
        requests_per_minute=args.requests_per_minute,
        request_budget=args.request_budget,
        max_attempts=args.max_attempts,
        max_trade_dates=args.max_trade_dates,
    )

    commit, dirty = publication_git_state(PROJECT_ROOT)
    if dirty:
        raise RuntimeError(publication_block_message(PROJECT_ROOT))
    script_hash = file_sha256(SCRIPT_PATH)
    dependencies = dependency_sha256()
    db_state = database_state(start_date, end_date)
    pro = get_tushare_pro()
    reader = ApiReader(
        minimum_interval=60.0 / args.requests_per_minute,
        max_attempts=args.max_attempts,
        max_requests=args.request_budget,
    )
    trade_dates = fetch_trade_dates(
        pro, reader, start_date, end_date
    )

    if args.resume:
        run_dir = args.resume.resolve()
        config = load_and_validate_config(
            run_dir,
            start_date=start_date,
            end_date=end_date,
            commit=commit,
            script_hash=script_hash,
            dependencies=dependencies,
        )
    else:
        seed_context: tuple[
            dict[str, Any], dict[str, Any], list[dict[str, Any]]
        ] | None = None
        inheritance: dict[str, Any] | None = None
        if args.seed_run:
            seed_context = validate_seed_run(
                args.seed_run,
                start_date=start_date,
                end_date=end_date,
                trade_dates=trade_dates,
            )
            seed_config, seed_manifest, seed_partitions = seed_context
            inheritance = seed_inheritance_metadata(
                args.seed_run,
                seed_config=seed_config,
                seed_manifest=seed_manifest,
                seed_partitions=seed_partitions,
            )
        run_dir = (
            args.output_dir
            or (
                PROJECT_ROOT
                / "reports"
                / (
                    "limit_list_d_backfill_dry_run_"
                    f"{start_date}_{end_date}_{commit[:12]}"
                )
            )
        ).resolve()
        run_dir.mkdir(parents=True, exist_ok=False)
        os.chmod(run_dir, 0o700)
        config = create_run_config(
            start_date=start_date,
            end_date=end_date,
            commit=commit,
            script_hash=script_hash,
            dependencies=dependencies,
            database=db_state,
            inheritance=inheritance,
        )
        config.update(publication_git_metadata(PROJECT_ROOT, commit))
        atomic_write_json(run_dir / "run.json", config)
        if seed_context is not None:
            seed_config, seed_manifest, seed_partitions = seed_context
            inherited = inherit_seed_partitions(
                args.seed_run,
                run_dir,
                seed_config=seed_config,
                seed_manifest=seed_manifest,
                seed_partitions=seed_partitions,
            )
            if inherited != inheritance:
                raise RuntimeError("继承完成后的来源清单与运行配置不一致")

    partitions = load_partition_metadata(run_dir)
    completed_set = {
        str(item["trade_date"]) for item in partitions
    }
    unexpected_dates = completed_set - set(trade_dates)
    if unexpected_dates:
        raise RuntimeError(
            f"续跑目录包含区间外日期: {sorted(unexpected_dates)}"
        )
    pending_dates = [
        item for item in trade_dates if item not in completed_set
    ]
    previous_manifest_path = run_dir / "manifest.json"
    sessions: list[dict[str, Any]] = []
    if previous_manifest_path.is_file():
        previous_manifest = json.loads(
            previous_manifest_path.read_text(encoding="utf-8")
        )
        sessions = list(previous_manifest.get("sessions", []))
        for previous_session in sessions:
            if previous_session.get("status") == "running":
                previous_session["status"] = "interrupted"
                previous_session["recovered_at"] = (
                    datetime.now().astimezone().isoformat()
                )

    session = {
        "session_id": str(uuid.uuid4()),
        "started_at": datetime.now().astimezone().isoformat(),
        "requests_per_minute": args.requests_per_minute,
        "request_budget": args.request_budget,
        "max_attempts": args.max_attempts,
        "max_trade_dates": args.max_trade_dates,
        "request_count": reader.request_count,
        "trade_dates_completed": 0,
        "status": "running",
    }
    session.update(publication_git_metadata(PROJECT_ROOT, commit))
    sessions.append(session)
    started = time.monotonic()
    processed_this_session = 0
    status = "failed"
    try:
        for trade_date in pending_dates:
            if (
                reader.request_count + len(LIMIT_TYPES)
                > args.request_budget
            ):
                break
            if (
                args.max_trade_dates is not None
                and processed_this_session >= args.max_trade_dates
            ):
                break
            request_before = reader.request_count
            fetched_at = datetime.now().astimezone().isoformat()
            frame, type_rows, fetch_details = fetch_limit_trade_date(
                pro, reader, trade_date
            )
            metadata = write_partition(
                run_dir,
                trade_date=trade_date,
                frame=frame,
                type_rows=type_rows,
                fetch_details=fetch_details,
                fetched_at=fetched_at,
                request_count=reader.request_count - request_before,
            )
            partitions.append(metadata)
            processed_this_session += 1
            session["request_count"] = reader.request_count
            session["trade_dates_completed"] = processed_this_session
            manifest, summary = build_manifest(
                config=config,
                trade_dates=trade_dates,
                partitions=partitions,
                sessions=sessions,
                database=db_state,
                status="running",
            )
            persist_manifest(run_dir, manifest, summary)
            print(
                f"{trade_date}: {len(frame)} 行 / "
                f"{reader.request_count} 次累计请求"
            )

        remaining = len(trade_dates) - len(partitions)
        session["request_count"] = reader.request_count
        session["trade_dates_completed"] = processed_this_session
        session["completed_at"] = datetime.now().astimezone().isoformat()
        session["elapsed_seconds"] = round(
            time.monotonic() - started, 3
        )
        session["status"] = "complete" if remaining == 0 else "partial"
        status = session["status"]
        manifest, summary = build_manifest(
            config=config,
            trade_dates=trade_dates,
            partitions=partitions,
            sessions=sessions,
            database=db_state,
            status=status,
        )
        persist_manifest(run_dir, manifest, summary)
    except Exception as exc:
        session["request_count"] = reader.request_count
        session["trade_dates_completed"] = processed_this_session
        session["completed_at"] = datetime.now().astimezone().isoformat()
        session["elapsed_seconds"] = round(
            time.monotonic() - started, 3
        )
        session["status"] = "failed"
        error = {
            "type": type(exc).__name__,
            "message": str(exc)[:500],
        }
        session["error"] = error
        manifest, summary = build_manifest(
            config=config,
            trade_dates=trade_dates,
            partitions=partitions,
            sessions=sessions,
            database=db_state,
            status="failed",
            error=error,
        )
        persist_manifest(run_dir, manifest, summary)
        raise

    print(f"dry-run 状态：{status}")
    print(f"已完成：{len(partitions)}/{len(trade_dates)} 个交易日")
    print(f"本次请求：{reader.request_count} 次")


if __name__ == "__main__":
    main()
