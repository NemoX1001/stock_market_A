"""Resumable, read-only historical download for Tushare kpl_list."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import time
import uuid
from datetime import datetime
from numbers import Integral, Real
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

from probe_limit_event_sources import (
    ApiReader,
    KEY_COLUMNS,
    KPL_TAGS,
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
SOURCE_ENDPOINT = "kpl_list"
SOURCE_START_DATE = "20180102"
SOURCE_FIELDS = REQUIRED_COLUMNS[SOURCE_ENDPOINT]
BUSINESS_KEY = KEY_COLUMNS[SOURCE_ENDPOINT]
MAX_ROWS_PER_TAG = 8000
DEFAULT_REQUESTS_PER_MINUTE = 120
DEFAULT_REQUEST_BUDGET = 9000
DEFAULT_MAX_ATTEMPTS = 3
SCHEMA_VERSION = 1


def validate_parameters(
    *, requests_per_minute: int, request_budget: int, max_attempts: int,
    max_trade_dates: int | None,
) -> None:
    if not 1 <= requests_per_minute <= 200:
        raise ValueError("requests_per_minute 必须在 1–200 之间")
    if request_budget < len(KPL_TAGS) + 1:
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


def fetch_kpl_trade_date(
    pro, reader: ApiReader, trade_date: str,
) -> tuple[pd.DataFrame, dict[str, int]]:
    records: list[dict[str, Any]] = []
    tag_rows: dict[str, int] = {}
    fields = ",".join(SOURCE_FIELDS)
    for tag in KPL_TAGS:
        raw = reader.call(
            f"kpl_list {trade_date} {tag}",
            lambda tag=tag: pro.kpl_list(
                trade_date=trade_date,
                tag=tag,
                limit=MAX_ROWS_PER_TAG,
                fields=fields,
            ),
        )
        frame = validate_partition(
            raw,
            endpoint=SOURCE_ENDPOINT,
            trade_date=trade_date,
            allow_empty=True,
        )
        if len(frame) >= MAX_ROWS_PER_TAG:
            raise RuntimeError(
                f"kpl_list/{trade_date}/{tag} 命中 {MAX_ROWS_PER_TAG} 行上限"
            )
        if not frame.empty:
            actual_tags = set(frame["tag"].astype(str))
            if actual_tags != {tag}:
                raise RuntimeError(
                    f"kpl_list/{trade_date}/{tag} 返回其他标签: "
                    f"{sorted(actual_tags)}"
                )
            records.extend(frame.to_dict(orient="records"))
        tag_rows[tag] = int(len(frame))

    if not records:
        raise RuntimeError(
            f"kpl_list/{trade_date} 五个标签全部为空，拒绝静默标记正常空分区"
        )

    combined = pd.DataFrame.from_records(records, columns=SOURCE_FIELDS)
    duplicate_count = int(combined.duplicated(BUSINESS_KEY).sum())
    if duplicate_count:
        raise RuntimeError(
            f"kpl_list/{trade_date} 跨标签存在 {duplicate_count} 条重复业务键"
        )
    combined = combined.sort_values(BUSINESS_KEY, kind="mergesort").reset_index(
        drop=True
    )
    combined = normalize_source_frame(combined)
    combined["source_row_hash"] = combined.apply(source_row_hash, axis=1)
    return combined, tag_rows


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


def write_partition(
    run_dir: Path,
    *,
    trade_date: str,
    frame: pd.DataFrame,
    tag_rows: dict[str, int],
    fetched_at: str,
    request_count: int,
) -> dict[str, Any]:
    if frame.columns.tolist() != SOURCE_FIELDS + ["source_row_hash"]:
        raise RuntimeError(f"{trade_date} 待写分区字段与冻结契约不一致")
    persisted_frame = normalize_source_frame(frame)
    expected_hashes = persisted_frame.apply(source_row_hash, axis=1)
    if not expected_hashes.equals(frame["source_row_hash"]):
        raise RuntimeError(f"{trade_date} 待写分区源行哈希不一致")
    persisted_frame["source_row_hash"] = expected_hashes
    frame = persisted_frame

    partition_dir = run_dir / "partitions"
    partition_dir.mkdir(parents=True, exist_ok=True)
    data_path = partition_dir / f"{trade_date}.csv.gz"
    metadata_path = partition_dir / f"{trade_date}.json"
    if data_path.exists() or metadata_path.exists():
        raise RuntimeError(f"{trade_date} 分区文件已存在，拒绝覆盖")

    write_deterministic_gzip_csv(data_path, frame)
    request_parameters = {
        "trade_date": trade_date,
        "tags": list(KPL_TAGS),
        "limit": MAX_ROWS_PER_TAG,
        "fields": SOURCE_FIELDS,
    }
    request_parameters_sha256 = hashlib.sha256(
        json.dumps(
            request_parameters,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    metadata = {
        "source_endpoint": SOURCE_ENDPOINT,
        "trade_date": trade_date,
        "request_parameters": request_parameters,
        "request_parameters_sha256": request_parameters_sha256,
        "file": data_path.name,
        "file_sha256": file_sha256(data_path),
        "rows": int(len(frame)),
        "unique_keys": int(len(frame.drop_duplicates(BUSINESS_KEY))),
        "duplicate_keys": int(frame.duplicated(BUSINESS_KEY).sum()),
        "tag_rows": tag_rows,
        "request_count": request_count,
        "fetched_at": fetched_at,
        "history_quality": "availability_unknown",
        "database_rows_modified": 0,
    }
    atomic_write_json(metadata_path, metadata)
    return metadata


def recover_or_reject_partial_files(run_dir: Path) -> None:
    partition_dir = run_dir / "partitions"
    if not partition_dir.exists():
        return
    for metadata_partial in partition_dir.glob("*.json.partial"):
        metadata = json.loads(metadata_partial.read_text(encoding="utf-8"))
        data_path = partition_dir / str(metadata["file"])
        if data_path.exists() and file_sha256(data_path) == metadata["file_sha256"]:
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
        path for path in partition_dir.glob("*.csv.gz")
        if path.name.removesuffix(".csv.gz") not in metadata_dates
    ]
    if orphan_data:
        raise RuntimeError(
            "发现没有审计元数据的数据文件: "
            + ", ".join(path.name for path in orphan_data)
        )


def load_partition_metadata(run_dir: Path) -> list[dict[str, Any]]:
    recover_or_reject_partial_files(run_dir)
    partition_dir = run_dir / "partitions"
    if not partition_dir.exists():
        return []
    result: list[dict[str, Any]] = []
    for metadata_path in sorted(partition_dir.glob("*.json")):
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        trade_date = validate_trade_date(str(metadata["trade_date"]))
        if metadata_path.stem != trade_date:
            raise RuntimeError(f"分区元数据日期与文件名不符: {metadata_path}")
        expected_file = f"{trade_date}.csv.gz"
        if metadata.get("source_endpoint") != SOURCE_ENDPOINT:
            raise RuntimeError(f"分区来源错误: {metadata_path}")
        if metadata.get("file") != expected_file:
            raise RuntimeError(f"分区数据文件名错误: {metadata_path}")
        request_parameters = metadata.get("request_parameters")
        expected_request_parameters = {
            "trade_date": trade_date,
            "tags": list(KPL_TAGS),
            "limit": MAX_ROWS_PER_TAG,
            "fields": SOURCE_FIELDS,
        }
        if request_parameters != expected_request_parameters:
            raise RuntimeError(f"分区请求参数与冻结契约不一致: {metadata_path}")
        expected_request_hash = hashlib.sha256(
            json.dumps(
                request_parameters,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        if expected_request_hash != metadata.get("request_parameters_sha256"):
            raise RuntimeError(f"分区请求参数哈希不一致: {metadata_path}")
        data_path = partition_dir / expected_file
        if not data_path.is_file():
            raise RuntimeError(f"分区数据文件不存在: {data_path}")
        actual_hash = file_sha256(data_path)
        if actual_hash != metadata["file_sha256"]:
            raise RuntimeError(f"分区文件哈希不一致: {data_path}")
        if metadata["duplicate_keys"] != 0:
            raise RuntimeError(f"分区元数据报告重复键: {trade_date}")
        frame = pd.read_csv(data_path, dtype=str, keep_default_na=False)
        expected_columns = SOURCE_FIELDS + ["source_row_hash"]
        if frame.columns.tolist() != expected_columns:
            raise RuntimeError(f"分区文件字段不一致: {data_path}")
        if len(frame) != int(metadata["rows"]):
            raise RuntimeError(f"分区文件行数不一致: {data_path}")
        if int(metadata["unique_keys"]) != len(frame):
            raise RuntimeError(f"分区元数据唯一键计数不一致: {data_path}")
        if int(frame.duplicated(BUSINESS_KEY).sum()) != 0:
            raise RuntimeError(f"分区文件业务键重复: {data_path}")
        if set(frame["trade_date"]) != {trade_date}:
            raise RuntimeError(f"分区文件包含其他日期: {data_path}")
        actual_tag_rows = {
            tag: int((frame["tag"] == tag).sum()) for tag in KPL_TAGS
        }
        if actual_tag_rows != metadata["tag_rows"]:
            raise RuntimeError(f"分区文件标签计数不一致: {data_path}")
        if not frame["source_row_hash"].str.fullmatch(r"[0-9a-f]{64}").all():
            raise RuntimeError(f"分区文件存在非法行哈希: {data_path}")
        recomputed_hashes = frame.apply(source_row_hash, axis=1)
        if not recomputed_hashes.equals(frame["source_row_hash"]):
            mismatch_count = int(
                (recomputed_hashes != frame["source_row_hash"]).sum()
            )
            raise RuntimeError(
                f"分区文件有 {mismatch_count} 条源行哈希不一致: {data_path}"
            )
        result.append(metadata)
    return result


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
                conn.execute(text(
                    "SELECT count(*) FROM raw_kpl_list "
                    "WHERE trade_date BETWEEN :start_date AND :end_date"
                ), {
                    "start_date": start_date,
                    "end_date": end_date,
                }).scalar_one()
            )
            transaction.rollback()
        if read_only != "on":
            raise RuntimeError(
                f"数据库事务未进入只读状态: transaction_read_only={read_only}"
            )
        if target_rows != 0:
            raise RuntimeError(
                f"raw_kpl_list 目标区间 {start_date}..{end_date} "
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
    *, start_date: str, end_date: str, commit: str, script_hash: str,
    database: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": str(uuid.uuid4()),
        "mode": "kpl_list_backfill_dry_run",
        "source_endpoint": SOURCE_ENDPOINT,
        "start_date": start_date,
        "end_date": end_date,
        "source_start_date": SOURCE_START_DATE,
        "tags": list(KPL_TAGS),
        "source_fields": SOURCE_FIELDS,
        "business_key": BUSINESS_KEY,
        "max_rows_per_tag": MAX_ROWS_PER_TAG,
        "git_commit": commit,
        "git_dirty": False,
        "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
        "script_sha256": script_hash,
        "created_at": datetime.now().astimezone().isoformat(),
        "history_quality": "availability_unknown",
        "database": database,
    }


def load_and_validate_config(
    run_dir: Path, *, start_date: str, end_date: str, commit: str,
    script_hash: str,
) -> dict[str, Any]:
    config_path = run_dir / "run.json"
    if not config_path.is_file():
        raise RuntimeError(f"续跑目录缺少 run.json: {run_dir}")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    expected = {
        "schema_version": SCHEMA_VERSION,
        "mode": "kpl_list_backfill_dry_run",
        "source_endpoint": SOURCE_ENDPOINT,
        "start_date": start_date,
        "end_date": end_date,
        "git_commit": commit,
        "script_sha256": script_hash,
        "tags": list(KPL_TAGS),
        "source_fields": SOURCE_FIELDS,
        "business_key": BUSINESS_KEY,
    }
    mismatches = {
        key: {"expected": value, "actual": config.get(key)}
        for key, value in expected.items()
        if config.get(key) != value
    }
    if mismatches:
        raise RuntimeError(
            "续跑配置与当前代码或参数不一致: "
            + json.dumps(mismatches, ensure_ascii=False, default=str)
        )
    return config


def build_manifest(
    *, config: dict[str, Any], trade_dates: list[str],
    partitions: list[dict[str, Any]], sessions: list[dict[str, Any]],
    database: dict[str, Any], status: str, error: dict[str, str] | None = None,
) -> tuple[dict[str, Any], pd.DataFrame]:
    ordered = sorted(partitions, key=lambda item: item["trade_date"])
    completed_dates = [str(item["trade_date"]) for item in ordered]
    completed_set = set(completed_dates)
    remaining_dates = [date for date in trade_dates if date not in completed_set]
    summary = pd.DataFrame([
        {
            "trade_date": item["trade_date"],
            "rows": item["rows"],
            "unique_keys": item["unique_keys"],
            "request_count": item["request_count"],
            **{f"tag_{tag}": item["tag_rows"].get(tag, 0) for tag in KPL_TAGS},
            "file": item["file"],
            "file_sha256": item["file_sha256"],
        }
        for item in ordered
    ])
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
        "estimated_remaining_requests": len(remaining_dates) * len(KPL_TAGS),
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
        "source_fields": SOURCE_FIELDS,
        "business_key": BUSINESS_KEY,
        "history_quality": config["history_quality"],
        "database": database,
        "database_rows_modified": 0,
        "partitions_directory": "partitions",
        "summary_csv": "summary.csv",
        "error": error,
        "warnings": [
            "历史题材和原因的当时可用时间未知，发布时必须使用 availability_unknown",
            "request_budget 只限制本次进程，不代表 Tushare 账户当天的全局剩余额度",
            "该工具没有 --apply 参数，不会写入数据库",
        ],
    }
    manifest["git_dirty"] = config.get("git_dirty", False)
    for key in ("git_dirty_scope", "git_worktree"):
        if key in config:
            manifest[key] = config[key]
    return manifest, summary


def persist_manifest(
    run_dir: Path, manifest: dict[str, Any], summary: pd.DataFrame,
) -> None:
    summary_path = run_dir / "summary.csv"
    atomic_write_csv(summary_path, summary)
    manifest = dict(manifest)
    manifest["summary_sha256"] = file_sha256(summary_path)
    atomic_write_json(run_dir / "manifest.json", manifest)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "分日下载并校验 kpl_list 历史数据，生成可续跑的本地 dry-run；不写数据库"
        )
    )
    parser.add_argument("start_date", help="开始交易日 YYYYMMDD")
    parser.add_argument("end_date", help="结束交易日 YYYYMMDD")
    output_group = parser.add_mutually_exclusive_group()
    output_group.add_argument("--output-dir", type=Path)
    output_group.add_argument("--resume", type=Path)
    parser.add_argument(
        "--requests-per-minute", type=int,
        default=DEFAULT_REQUESTS_PER_MINUTE,
    )
    parser.add_argument(
        "--request-budget", type=int, default=DEFAULT_REQUEST_BUDGET,
        help="本次进程最多计划使用的请求数；不是账户全局额度",
    )
    parser.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    parser.add_argument(
        "--max-trade-dates", type=int,
        help="仅处理本次运行的前 N 个未完成交易日，用于 smoke test",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    start_date = validate_trade_date(args.start_date)
    end_date = validate_trade_date(args.end_date)
    if start_date < SOURCE_START_DATE:
        raise ValueError(f"kpl_list 回补起点不得早于 {SOURCE_START_DATE}")
    if start_date > end_date:
        raise ValueError("开始日期不能晚于结束日期")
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
    db_state = database_state(start_date, end_date)
    pro = get_tushare_pro()
    reader = ApiReader(
        minimum_interval=60.0 / args.requests_per_minute,
        max_attempts=args.max_attempts,
        max_requests=args.request_budget,
    )
    trade_dates = fetch_trade_dates(pro, reader, start_date, end_date)

    if args.resume:
        run_dir = args.resume.resolve()
        config = load_and_validate_config(
            run_dir,
            start_date=start_date,
            end_date=end_date,
            commit=commit,
            script_hash=script_hash,
        )
    else:
        run_dir = (args.output_dir or (
            PROJECT_ROOT / "reports" /
            f"kpl_list_backfill_dry_run_{start_date}_{end_date}_{commit[:12]}"
        )).resolve()
        run_dir.mkdir(parents=True, exist_ok=False)
        os.chmod(run_dir, 0o700)
        config = create_run_config(
            start_date=start_date,
            end_date=end_date,
            commit=commit,
            script_hash=script_hash,
            database=db_state,
        )
        config.update(publication_git_metadata(PROJECT_ROOT, commit))
        atomic_write_json(run_dir / "run.json", config)

    partitions = load_partition_metadata(run_dir)
    completed_set = {str(item["trade_date"]) for item in partitions}
    unexpected_dates = completed_set - set(trade_dates)
    if unexpected_dates:
        raise RuntimeError(f"续跑目录包含区间外日期: {sorted(unexpected_dates)}")
    pending_dates = [date for date in trade_dates if date not in completed_set]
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
    try:
        for trade_date in pending_dates:
            if reader.request_count + len(KPL_TAGS) > args.request_budget:
                break
            if (
                args.max_trade_dates is not None
                and processed_this_session >= args.max_trade_dates
            ):
                break
            request_before = reader.request_count
            fetched_at = datetime.now().astimezone().isoformat()
            frame, tag_rows = fetch_kpl_trade_date(pro, reader, trade_date)
            metadata = write_partition(
                run_dir,
                trade_date=trade_date,
                frame=frame,
                tag_rows=tag_rows,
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
                f"{trade_date}: {len(frame)} 行 / {reader.request_count} 次累计请求"
            )

        remaining = len(trade_dates) - len(partitions)
        session["request_count"] = reader.request_count
        session["trade_dates_completed"] = processed_this_session
        session["completed_at"] = datetime.now().astimezone().isoformat()
        session["elapsed_seconds"] = round(time.monotonic() - started, 3)
        session["status"] = "complete" if remaining == 0 else "partial"
        status = "complete" if remaining == 0 else "partial"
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
        session["elapsed_seconds"] = round(time.monotonic() - started, 3)
        session["status"] = "failed"
        session["error"] = {
            "type": type(exc).__name__, "message": str(exc)[:500]
        }
        manifest, summary = build_manifest(
            config=config,
            trade_dates=trade_dates,
            partitions=partitions,
            sessions=sessions,
            database=db_state,
            status="failed",
            error={"type": type(exc).__name__, "message": str(exc)[:500]},
        )
        persist_manifest(run_dir, manifest, summary)
        raise

    print(f"dry-run 状态：{status}")
    print(f"已完成：{len(partitions)}/{len(trade_dates)} 个交易日")
    print(f"本次请求：{reader.request_count} 次")
    print(f"数据库写入：0 行")
    print(f"运行目录：{run_dir}")


if __name__ == "__main__":
    main()
