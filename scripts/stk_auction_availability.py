"""Shared validation and safety helpers for the stk_auction availability backfill.

Design basis: docs/STK_AUCTION_AVAILABILITY_BACKFILL_DESIGN.md. The backfill is a
metadata-only UPDATE of raw_stk_auction provenance columns (availability_quality ->
'documented', available_at -> trade_date 09:29:00 Asia/Shanghai) for the published
historical rows. All tools are read-only unless --apply is given; publish and
rollback run inside one transaction and require triple confirmation.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine, make_url

from runtime import PROJECT_ROOT, required_setting


SCHEMA_VERSION = 1
RAW_TABLE = "raw_stk_auction"
RUN_TABLE = "limit_event_ingest_runs"
LOCK_NAME = "stock_data:stk_auction_availability_backfill"
SOURCE_QUALITY = "unknown"
TARGET_QUALITY = "documented"
AVAILABLE_AT_TIME = "09:29:00"
AVAILABLE_AT_TZ = "Asia/Shanghai"
DATABASE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PLAN_TYPE = "stk_auction_availability_plan"
BACKUP_TYPE = "stk_auction_availability_target"
RECEIPT_TYPE = "stk_auction_availability_receipt"
ROLLBACK_RECEIPT_TYPE = "stk_auction_availability_rollback_receipt"
BACKUP_COLUMNS = [
    "trade_date", "ts_code", "ingest_run_id", "availability_quality",
    "available_at", "history_quality", "source_row_hash",
]
PUBLICATION_SCRIPTS = (
    "scripts/stk_auction_availability.py",
    "scripts/prepare_stk_auction_availability_plan.py",
    "scripts/backup_stk_auction_availability_target.py",
    "scripts/publish_stk_auction_availability.py",
    "scripts/rollback_stk_auction_availability.py",
    "scripts/verify_stk_auction_availability.py",
    "sql/validate_stk_auction_availability.sql",
)

# (to_date('YYYYMMDD') + TIME '09:29:00') AT TIME ZONE 'Asia/Shanghai' -> timestamptz
AVAILABLE_AT_SQL = (
    "(to_date(trade_date, 'YYYYMMDD') + TIME '09:29:00') "
    "AT TIME ZONE 'Asia/Shanghai'"
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".partial", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def validate_database_name(value: str) -> str:
    if not DATABASE_NAME.fullmatch(value):
        raise ValueError(f"非法数据库名: {value!r}")
    return value


def engine_for_database(database: str) -> Engine:
    database = validate_database_name(database)
    url = make_url(required_setting("STOCK_DB_URL")).set(database=database)
    return create_engine(url, pool_pre_ping=True)


def git_state() -> tuple[str, bool]:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    dirty = bool(subprocess.run(
        ["git", "status", "--porcelain"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip())
    return commit, dirty


def require_clean_git(expected_commit: str | None = None) -> str:
    commit, dirty = git_state()
    if dirty:
        raise RuntimeError("工作树不干净，拒绝生成或执行不可复现的发布")
    if expected_commit is not None and commit != expected_commit:
        raise RuntimeError(
            f"当前 Git 提交 {commit} 与冻结提交 {expected_commit} 不一致"
        )
    return commit


def publication_script_hashes() -> dict[str, str]:
    result: dict[str, str] = {}
    for relative in PUBLICATION_SCRIPTS:
        path = PROJECT_ROOT / relative
        if not path.is_file():
            raise RuntimeError(f"发布资产不存在: {relative}")
        result[relative] = sha256(path)
    return result


def expected_available_at(trade_date: str) -> datetime:
    if not re.fullmatch(r"\d{8}", trade_date):
        raise ValueError(f"非法交易日: {trade_date!r}")
    return datetime.strptime(
        trade_date + " " + AVAILABLE_AT_TIME, "%Y%m%d %H:%M:%S"
    ).replace(tzinfo=ZoneInfo(AVAILABLE_AT_TZ))


def _required(payload: dict[str, Any], names: Iterable[str], label: str) -> None:
    missing = sorted(set(names) - set(payload))
    if missing:
        raise RuntimeError(f"{label} 缺少字段: {missing}")


def target_state(conn: Connection) -> dict[str, Any]:
    row = conn.execute(text(f"""
        SELECT count(*)::bigint,
               count(DISTINCT trade_date)::bigint,
               min(trade_date),
               max(trade_date),
               count(*) FILTER (
                   WHERE availability_quality = '{SOURCE_QUALITY}'
                     AND available_at IS NULL
               )::bigint,
               count(*) FILTER (
                   WHERE availability_quality = '{TARGET_QUALITY}'
               )::bigint,
               count(*) FILTER (
                   WHERE availability_quality = '{TARGET_QUALITY}'
                     AND available_at IS DISTINCT FROM ({AVAILABLE_AT_SQL})
               )::bigint
        FROM {RAW_TABLE}
    """)).one()
    return {
        "total": int(row[0]),
        "trade_dates": int(row[1]),
        "start_date": str(row[2]),
        "end_date": str(row[3]),
        "unknown_null": int(row[4]),
        "documented": int(row[5]),
        "documented_wrong_available_at": int(row[6]),
    }


def require_pre_backfill_state(state: dict[str, Any], label: str) -> None:
    if (
        state["total"] <= 0
        or state["unknown_null"] != state["total"]
        or state["documented"] != 0
        or state["documented_wrong_available_at"] != 0
    ):
        raise RuntimeError(
            f"{label} 状态不是全表 unknown/NULL: {state}"
        )


def require_post_backfill_state(
    state: dict[str, Any], expected_rows: int, label: str,
) -> None:
    if (
        state["total"] != expected_rows
        or state["documented"] != expected_rows
        or state["unknown_null"] != 0
        or state["documented_wrong_available_at"] != 0
    ):
        raise RuntimeError(f"{label} 状态不是全表 documented/09:29: {state}")


def read_verified_plan(path: Path) -> tuple[dict[str, Any], str]:
    path = path.resolve()
    plan = json.loads(path.read_text(encoding="utf-8"))
    _required(
        plan,
        (
            "schema_version", "plan_type", "generated_at", "target_database",
            "publication_git_commit", "git_dirty", "script_sha256",
            "operation", "from_quality", "to_quality",
            "available_at_time", "available_at_timezone",
            "start_date", "end_date", "trade_dates", "raw_rows",
            "expected_database_writes", "target_before",
        ),
        "发布计划",
    )
    if plan["schema_version"] != SCHEMA_VERSION:
        raise RuntimeError("发布计划版本不受支持")
    if plan["plan_type"] != PLAN_TYPE:
        raise RuntimeError("发布计划类型不受支持")
    if plan["git_dirty"] is not False:
        raise RuntimeError("发布计划必须在干净工作树生成")
    if (
        plan["operation"] != "availability_quality_backfill"
        or plan["from_quality"] != SOURCE_QUALITY
        or plan["to_quality"] != TARGET_QUALITY
        or plan["available_at_time"] != AVAILABLE_AT_TIME
        or plan["available_at_timezone"] != AVAILABLE_AT_TZ
    ):
        raise RuntimeError("发布计划口径与当前工具不一致")
    return plan, sha256(path)


def verify_backup(
    path: Path,
    *,
    plan: dict[str, Any],
    plan_sha256: str,
) -> tuple[dict[str, Any], str]:
    path = path.resolve()
    backup = json.loads(path.read_text(encoding="utf-8"))
    _required(
        backup,
        (
            "schema_version", "backup_type", "created_at", "database",
            "transaction_read_only", "plan_sha256", "start_date", "end_date",
            "rows", "target_state", "database_rows_modified", "files",
        ),
        "目标备份清单",
    )
    if backup["schema_version"] != SCHEMA_VERSION:
        raise RuntimeError("目标备份版本不受支持")
    if backup["backup_type"] != BACKUP_TYPE:
        raise RuntimeError("目标备份类型不受支持")
    checks = {
        "database": plan["target_database"],
        "plan_sha256": plan_sha256,
        "start_date": plan["start_date"],
        "end_date": plan["end_date"],
        "rows": int(plan["raw_rows"]),
        "transaction_read_only": "on",
        "database_rows_modified": 0,
    }
    mismatches = {
        key: {"expected": value, "actual": backup.get(key)}
        for key, value in checks.items() if backup.get(key) != value
    }
    if mismatches:
        raise RuntimeError(
            "目标备份与发布计划不一致: "
            + json.dumps(mismatches, ensure_ascii=False, sort_keys=True)
        )
    if set(backup["files"]) != {RAW_TABLE}:
        raise RuntimeError("目标备份必须恰好覆盖原始表")
    for label, details in backup["files"].items():
        data_path = path.parent / details["file"]
        if sha256(data_path) != details["sha256"]:
            raise RuntimeError(f"{label} 备份文件 SHA-256 不一致")
        header, rows = count_gzip_csv(data_path)
        if header != details["columns"] or rows != int(details["row_count"]):
            raise RuntimeError(f"{label} 备份表头或行数与清单不一致")
        if header != BACKUP_COLUMNS:
            raise RuntimeError(f"{label} 备份列顺序与契约不一致")
        if rows != int(plan["raw_rows"]):
            raise RuntimeError(f"{label} 备份行数与发布计划不一致")
    return backup, sha256(path)


def count_gzip_csv(path: Path) -> tuple[list[str], int]:
    with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream)
        header = next(reader, None)
        rows = sum(1 for _ in reader)
    if header is None:
        raise RuntimeError(f"备份 CSV 没有表头: {path}")
    return header, rows


def database_columns(conn: Connection, table_name: str) -> list[str]:
    return [
        str(row[0]) for row in conn.execute(text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name=:table_name "
            "ORDER BY ordinal_position"
        ), {"table_name": table_name})
    ]


def receipt_path(prefix: str, database: str, run_id: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_run = run_id.replace("-", "")[:12]
    return PROJECT_ROOT / "reports" / f"{prefix}_{database}_{safe_run}_{stamp}.json"


def render_backup_csv(path: Path, rows: Iterable[tuple[Any, ...]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".partial", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as raw:
            with gzip.open(raw, "wt", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(BACKUP_COLUMNS)
                for row in rows:
                    writer.writerow(row)
        os.chmod(temporary, 0o600)
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
