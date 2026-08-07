"""Shared validation and safety helpers for publishing audited kpl_concept_cons data."""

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

import pandas as pd
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Connection, Engine, make_url

from backfill_kpl_concept_cons_dry_run import (
    BUSINESS_KEY,
    SOURCE_FIELDS,
    file_sha256,
    load_partition_metadata,
)
from runtime import PROJECT_ROOT, required_setting


SCHEMA_VERSION = 1
SOURCE_ENDPOINT = "kpl_concept_cons"
RAW_TABLE = "raw_kpl_concept_cons"
RUN_TABLE = "limit_event_ingest_runs"
PARTITION_TABLE = "limit_event_partitions"
REQUIRED_TABLES = (RUN_TABLE, PARTITION_TABLE, RAW_TABLE)
DATABASE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
HISTORY_QUALITY = "documented_history"
AVAILABILITY_QUALITY = "unknown"
PUBLICATION_SCRIPTS = (
    "scripts/kpl_concept_cons_publication.py",
    "scripts/prepare_kpl_concept_cons_publication.py",
    "scripts/backup_kpl_concept_cons_target.py",
    "scripts/publish_kpl_concept_cons.py",
    "scripts/rollback_kpl_concept_cons_publication.py",
    "sql/validate_kpl_concept_cons_publication.sql",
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
            f"当前 Git 提交 {commit} 与发布计划 {expected_commit} 不一致"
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


def _required(payload: dict[str, Any], names: Iterable[str], label: str) -> None:
    missing = sorted(set(names) - set(payload))
    if missing:
        raise RuntimeError(f"{label} 缺少字段: {missing}")


def load_verified_run(
    run_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    run_dir = run_dir.resolve()
    config_path = run_dir / "run.json"
    manifest_path = run_dir / "manifest.json"
    summary_path = run_dir / "summary.csv"
    for path in (config_path, manifest_path, summary_path):
        if not path.is_file():
            raise RuntimeError(f"dry-run 缺少文件: {path}")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    _required(
        manifest,
        (
            "status", "trade_dates_total", "trade_dates_completed",
            "trade_dates_remaining", "rows", "unique_keys", "sessions",
            "request_count_total", "partition_request_count_total",
            "git_commit", "script", "script_sha256", "summary_sha256",
            "database_rows_modified", "history_quality",
        ),
        "dry-run manifest",
    )
    if manifest["status"] != "complete":
        raise RuntimeError(f"dry-run 未完成: status={manifest['status']}")
    total = int(manifest["trade_dates_total"])
    if (
        int(manifest["trade_dates_completed"]) != total
        or int(manifest["trade_dates_remaining"]) != 0
    ):
        raise RuntimeError("dry-run 交易日完成数无法勾稽")
    if int(manifest["database_rows_modified"]) != 0:
        raise RuntimeError("dry-run 清单报告数据库发生过写入")
    if manifest["history_quality"] != HISTORY_QUALITY:
        raise RuntimeError(
            f"kpl_concept_cons 历史质量标记不是 {HISTORY_QUALITY}"
        )
    source_script = PROJECT_ROOT / str(manifest["script"])
    if not source_script.is_file() or sha256(source_script) != manifest["script_sha256"]:
        raise RuntimeError("下载脚本 SHA-256 与 dry-run 清单不一致")
    if config.get("git_commit") != manifest["git_commit"]:
        raise RuntimeError("run.json 与 manifest.json 的冻结提交不一致")
    if config.get("script_sha256") != manifest["script_sha256"]:
        raise RuntimeError("run.json 与 manifest.json 的脚本哈希不一致")
    if config.get("source_fields") != SOURCE_FIELDS:
        raise RuntimeError("run.json 源字段与当前冻结契约不一致")
    if config.get("business_key") != BUSINESS_KEY:
        raise RuntimeError("run.json 业务键与当前冻结契约不一致")
    if file_sha256(summary_path) != manifest["summary_sha256"]:
        raise RuntimeError("summary.csv SHA-256 与清单不一致")

    partitions = load_partition_metadata(run_dir)
    if len(partitions) != total:
        raise RuntimeError(f"分区数 {len(partitions)} 与清单 {total} 不一致")
    dates = [str(item["trade_date"]) for item in partitions]
    if dates != sorted(set(dates)):
        raise RuntimeError("分区日期不唯一或未严格升序")
    if dates[0] != str(config["start_date"]) or dates[-1] != str(config["end_date"]):
        raise RuntimeError("分区日期边界与 run.json 不一致")
    if sum(int(item["rows"]) for item in partitions) != int(manifest["rows"]):
        raise RuntimeError("分区行数合计与清单不一致")
    if sum(int(item["unique_keys"]) for item in partitions) != int(manifest["unique_keys"]):
        raise RuntimeError("分区唯一键合计与清单不一致")
    if int(manifest["rows"]) != int(manifest["unique_keys"]):
        raise RuntimeError("dry-run 总行数与唯一业务键数不一致")
    if sum(int(item["request_count"]) for item in partitions) != int(
        manifest["partition_request_count_total"]
    ):
        raise RuntimeError("分区请求数合计与清单不一致")
    if sum(int(item.get("request_count", 0)) for item in manifest["sessions"]) != int(
        manifest["request_count_total"]
    ):
        raise RuntimeError("会话请求数合计与清单不一致")

    summary = pd.read_csv(summary_path, dtype=str, keep_default_na=False)
    if len(summary) != total or summary["trade_date"].tolist() != dates:
        raise RuntimeError("summary.csv 日期与分区不一致")
    by_date = {row["trade_date"]: row for row in summary.to_dict("records")}
    for item in partitions:
        row = by_date[str(item["trade_date"])]
        if (
            int(row["rows"]) != int(item["rows"])
            or int(row["unique_keys"]) != int(item["unique_keys"])
            or int(row["request_count"]) != int(item["request_count"])
            or row["file_sha256"] != item["file_sha256"]
        ):
            raise RuntimeError(f"summary.csv 与 {item['trade_date']} 侧车不一致")
    if list(run_dir.rglob("*.partial")):
        raise RuntimeError("dry-run 目录仍存在临时文件")
    return config, manifest, partitions


def require_read_only(conn: Connection) -> tuple[str, str]:
    conn.execute(text("SET TRANSACTION READ ONLY"))
    read_only = str(conn.execute(text("SHOW transaction_read_only")).scalar_one())
    if read_only != "on":
        raise RuntimeError(
            f"数据库事务未进入只读状态: transaction_read_only={read_only}"
        )
    database = str(conn.execute(text("SELECT current_database()" )).scalar_one())
    user = str(conn.execute(text("SELECT current_user" )).scalar_one())
    return database, user


def require_tables(conn: Connection) -> None:
    missing = [name for name in REQUIRED_TABLES if not inspect(conn).has_table(name)]
    if missing:
        raise RuntimeError(f"目标数据库缺少发布表: {missing}")


def target_state(
    conn: Connection,
    *,
    start_date: str,
    end_date: str,
    manifest_sha256: str,
    publication_run_id: str,
) -> dict[str, int]:
    require_tables(conn)
    values = {
        "start_date": start_date,
        "end_date": end_date,
        "endpoint": SOURCE_ENDPOINT,
        "manifest_sha": manifest_sha256,
        "run_id": publication_run_id,
    }
    return {
        "raw_rows": int(conn.execute(text(
            "SELECT count(*) FROM raw_kpl_concept_cons "
            "WHERE trade_date BETWEEN :start_date AND :end_date"
        ), values).scalar_one()),
        "raw_trade_dates": int(conn.execute(text(
            "SELECT count(DISTINCT trade_date) FROM raw_kpl_concept_cons "
            "WHERE trade_date BETWEEN :start_date AND :end_date"
        ), values).scalar_one()),
        "partition_rows": int(conn.execute(text(
            "SELECT count(*) FROM limit_event_partitions "
            "WHERE source_endpoint=:endpoint "
            "AND trade_date BETWEEN :start_date AND :end_date"
        ), values).scalar_one()),
        "overlapping_run_rows": int(conn.execute(text(
            "SELECT count(*) FROM limit_event_ingest_runs "
            "WHERE source_endpoint=:endpoint "
            "AND start_date <= :end_date AND end_date >= :start_date"
        ), values).scalar_one()),
        "same_manifest_rows": int(conn.execute(text(
            "SELECT count(*) FROM limit_event_ingest_runs "
            "WHERE manifest_sha256=:manifest_sha"
        ), values).scalar_one()),
        "same_run_id_rows": int(conn.execute(text(
            "SELECT count(*) FROM limit_event_ingest_runs WHERE run_id=CAST(:run_id AS uuid)"
        ), values).scalar_one()),
    }


def require_initial_target_empty(state: dict[str, int]) -> None:
    nonzero = {key: int(value) for key, value in state.items() if int(value) != 0}
    if nonzero:
        raise RuntimeError(
            "首轮 kpl_concept_cons 发布只允许完全空的目标区间: "
            + json.dumps(nonzero, ensure_ascii=False, sort_keys=True)
        )


def read_plan(
    path: Path,
    *,
    verify_environment: bool = True,
) -> tuple[dict[str, Any], str, dict[str, Any], list[dict[str, Any]]]:
    path = path.resolve()
    plan = json.loads(path.read_text(encoding="utf-8"))
    _required(
        plan,
        (
            "schema_version", "mode", "status", "created_at", "target_database",
            "publication_run_id", "publication_git_commit", "script_sha256",
            "run_dir", "dry_run_manifest_sha256", "dry_run_summary_sha256",
            "dry_run_git_commit", "start_date", "end_date", "trade_dates",
            "raw_rows", "unique_keys", "partition_request_count",
            "session_request_count", "expected_database_writes", "target_before",
        ),
        "发布计划",
    )
    if plan["schema_version"] != SCHEMA_VERSION or plan["mode"] != "kpl_concept_cons_publication_plan":
        raise RuntimeError("发布计划版本或模式不受支持")
    if plan["status"] != "validated" or plan["target_database"] == "":
        raise RuntimeError("发布计划未通过验证")
    validate_database_name(str(plan["target_database"]))
    plan_sha = sha256(path)
    config, manifest, partitions = load_verified_run(Path(plan["run_dir"]))
    manifest_path = Path(plan["run_dir"]) / "manifest.json"
    if sha256(manifest_path) != plan["dry_run_manifest_sha256"]:
        raise RuntimeError("dry-run manifest 已在计划生成后变化")
    expected = {
        "dry_run_summary_sha256": manifest["summary_sha256"],
        "dry_run_git_commit": manifest["git_commit"],
        "start_date": config["start_date"],
        "end_date": config["end_date"],
        "trade_dates": int(manifest["trade_dates_total"]),
        "raw_rows": int(manifest["rows"]),
        "unique_keys": int(manifest["unique_keys"]),
        "partition_request_count": int(manifest["partition_request_count_total"]),
        "session_request_count": int(manifest["request_count_total"]),
    }
    mismatches = {
        key: {"expected": value, "actual": plan.get(key)}
        for key, value in expected.items() if plan.get(key) != value
    }
    if mismatches:
        raise RuntimeError(
            "发布计划与 dry-run 不一致: "
            + json.dumps(mismatches, ensure_ascii=False, sort_keys=True)
        )
    expected_writes = {
        "limit_event_ingest_runs": 1,
        "limit_event_partitions": int(manifest["trade_dates_total"]),
        "raw_kpl_concept_cons": int(manifest["rows"]),
        "total_rows": 1 + int(manifest["trade_dates_total"]) + int(manifest["rows"]),
    }
    if plan["expected_database_writes"] != expected_writes:
        raise RuntimeError("发布计划预计写入行数无法勾稽")
    require_initial_target_empty(plan["target_before"])
    if verify_environment:
        require_clean_git(str(plan["publication_git_commit"]))
        if publication_script_hashes() != plan["script_sha256"]:
            raise RuntimeError("发布脚本在计划生成后发生变化")
    return plan, plan_sha, manifest, partitions


def write_empty_gzip_csv(path: Path, columns: list[str]) -> None:
    with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerow(columns)
    os.chmod(path, 0o600)


def count_gzip_csv(path: Path) -> tuple[list[str], int]:
    with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream)
        header = next(reader, None)
        rows = sum(1 for _ in reader)
    if header is None:
        raise RuntimeError(f"备份 CSV 没有表头: {path}")
    return header, rows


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
            "transaction_read_only", "plan_sha256", "publication_run_id",
            "start_date", "end_date", "target_state", "files",
            "database_rows_modified",
        ),
        "目标备份清单",
    )
    if backup["schema_version"] != SCHEMA_VERSION:
        raise RuntimeError("目标备份版本不受支持")
    if backup["backup_type"] != "empty_kpl_concept_cons_publication_target":
        raise RuntimeError("目标备份类型不受支持")
    checks = {
        "database": plan["target_database"],
        "plan_sha256": plan_sha256,
        "publication_run_id": plan["publication_run_id"],
        "start_date": plan["start_date"],
        "end_date": plan["end_date"],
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
    require_initial_target_empty(backup["target_state"])
    if set(backup["files"]) != {RAW_TABLE, PARTITION_TABLE, RUN_TABLE}:
        raise RuntimeError("目标备份没有完整覆盖原始表和两张控制表")
    for label, details in backup["files"].items():
        data_path = path.parent / details["file"]
        if sha256(data_path) != details["sha256"]:
            raise RuntimeError(f"{label} 备份文件 SHA-256 不一致")
        header, rows = count_gzip_csv(data_path)
        if header != details["columns"] or rows != int(details["row_count"]):
            raise RuntimeError(f"{label} 备份表头或行数与清单不一致")
        if rows != 0:
            raise RuntimeError("首轮发布的目标备份必须证明目标区间为空")
    return backup, sha256(path)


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
