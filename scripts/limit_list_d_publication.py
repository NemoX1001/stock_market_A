"""Shared validation and safety helpers for publishing audited limit_list_d data."""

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

from backfill_limit_list_d_dry_run import (
    BUSINESS_KEY,
    LIMIT_TYPES,
    SCHEMA_VERSION as DRY_RUN_SCHEMA_VERSION,
    SOURCE_FIELDS,
    SOURCE_QUALITY_RULES,
    file_sha256,
    load_partition_metadata,
)
from runtime import PROJECT_ROOT, required_setting


SCHEMA_VERSION = 1
SOURCE_ENDPOINT = "limit_list_d"
RAW_TABLE = "raw_limit_list_d"
RUN_TABLE = "limit_event_ingest_runs"
PARTITION_TABLE = "limit_event_partitions"
REQUIRED_TABLES = (RUN_TABLE, PARTITION_TABLE, RAW_TABLE)
DATABASE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
QUALITY_COUNT_KEYS = (
    "first_time_after_last_time_rows",
    "zero_time_sentinel_rows",
    "zero_market_placeholder_rows",
)
PUBLICATION_SCRIPTS = (
    "scripts/limit_list_d_publication.py",
    "scripts/prepare_limit_list_d_publication.py",
    "scripts/backup_limit_list_d_target.py",
    "scripts/publish_limit_list_d.py",
    "scripts/rollback_limit_list_d_publication.py",
    "sql/validate_limit_list_d_publication.sql",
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


def _require_mode(path: Path, expected: int) -> None:
    actual = path.stat().st_mode & 0o777
    if actual != expected:
        raise RuntimeError(
            f"发布来源权限必须为 {expected:04o}，实际为 {actual:04o}: {path}"
        )


def _quality_totals(partitions: list[dict[str, Any]]) -> dict[str, int]:
    return {
        key: sum(
            int(item["source_quality_counts"][key])
            for item in partitions
        )
        for key in QUALITY_COUNT_KEYS
    }


def partition_retry_count(item: dict[str, Any]) -> int:
    expected_requests = 0
    for details in item["fetch_details"].values():
        mode = details["mode"]
        if mode == "single":
            expected_requests += 1
        elif mode == "exchange_fallback":
            expected_requests += 1 + len(details["exchange_request_counts"])
        else:
            raise RuntimeError(f"未知抓取模式: {mode}")
    retries = int(item["request_count"]) - expected_requests
    if retries < 0:
        raise RuntimeError("分区请求数小于冻结抓取模式的基础请求数")
    return retries


def publication_mode(manifest: dict[str, Any]) -> str:
    """首轮全量（带 schema v4 继承证明）或每日增量（无继承）发布模式。"""
    return "initial" if isinstance(manifest.get("inheritance"), dict) else "incremental"


def partition_publication_totals(
    partitions: list[dict[str, Any]],
) -> dict[str, int]:
    return {
        "exchange_fallback_partitions": sum(
            any(
                details["mode"] == "exchange_fallback"
                for details in item["fetch_details"].values()
            )
            for item in partitions
        ),
        "retry_count": sum(partition_retry_count(item) for item in partitions),
    }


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
    _require_mode(run_dir, 0o700)
    _require_mode(run_dir / "partitions", 0o700)
    for path in (config_path, manifest_path, summary_path):
        _require_mode(path, 0o600)
    config = json.loads(config_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    _required(
        manifest,
        (
            "schema_version", "run_id", "mode", "source_endpoint",
            "status", "start_date", "end_date", "git_dirty",
            "trade_dates_total",
            "trade_dates_completed", "trade_dates_remaining", "rows",
            "unique_keys", "sessions", "request_count_total",
            "partition_request_count_total", "git_commit", "script",
            "script_sha256", "summary_sha256", "database_rows_modified",
            "availability_quality", "source_quality_rules",
            "source_quality_counts", "inheritance",
            "inherited_partition_count", "inherited_rows",
        ),
        "dry-run manifest",
    )
    if int(manifest["schema_version"]) != DRY_RUN_SCHEMA_VERSION:
        raise RuntimeError("只允许发布 schema v5 limit_list_d dry-run")
    if (
        manifest["mode"] != "limit_list_d_backfill_dry_run"
        or manifest["source_endpoint"] != SOURCE_ENDPOINT
        or manifest["git_dirty"] is not False
    ):
        raise RuntimeError("dry-run 模式、来源或 Git 状态不受支持")
    if manifest["status"] != "complete":
        raise RuntimeError(f"dry-run 未完成: status={manifest['status']}")
    total = int(manifest["trade_dates_total"])
    rows = int(manifest["rows"])
    if (
        int(manifest["trade_dates_completed"]) != total
        or int(manifest["trade_dates_remaining"]) != 0
    ):
        raise RuntimeError("dry-run 交易日完成数无法勾稽")
    if int(manifest["database_rows_modified"]) != 0:
        raise RuntimeError("dry-run 清单报告数据库发生过写入")
    if manifest["availability_quality"] != "unknown":
        raise RuntimeError("limit_list_d 可得性质量必须为 unknown")
    if manifest["source_quality_rules"] != SOURCE_QUALITY_RULES:
        raise RuntimeError("dry-run 源质量规则不是当前 schema v5 契约")
    mode = publication_mode(manifest)
    inheritance = manifest["inheritance"]
    if mode == "initial":
        if not isinstance(inheritance, dict):
            raise RuntimeError("首轮发布只接受带完整继承证明的 schema v5 运行")
        inheritance_expected = {
            "source_schema_version": 4,
            "source_status": "complete",
            "inherited_partitions": total,
            "inherited_rows": rows,
            "database_rows_modified": 0,
        }
        inheritance_mismatches = {
            key: {"expected": value, "actual": inheritance.get(key)}
            for key, value in inheritance_expected.items()
            if inheritance.get(key) != value
        }
        if inheritance_mismatches:
            raise RuntimeError(
                "schema v5 继承证明不完整: "
                + json.dumps(inheritance_mismatches, ensure_ascii=False)
            )
        if (
            int(manifest["inherited_partition_count"]) != total
            or int(manifest["inherited_rows"]) != rows
        ):
            raise RuntimeError("schema v5 清单继承计数无法勾稽")
        source_manifest_sha = str(inheritance.get("source_manifest_sha256", ""))
        if not re.fullmatch(r"[0-9a-f]{64}", source_manifest_sha):
            raise RuntimeError("schema v4 来源 manifest SHA-256 非法")
    else:
        if (
            int(manifest["inherited_partition_count"]) != 0
            or int(manifest["inherited_rows"]) != 0
        ):
            raise RuntimeError("增量发布不接受继承分区")
        source_manifest_sha = ""
    source_script = PROJECT_ROOT / str(manifest["script"])
    if (
        not source_script.is_file()
        or sha256(source_script) != manifest["script_sha256"]
    ):
        raise RuntimeError("下载脚本 SHA-256 与 dry-run 清单不一致")
    if config.get("schema_version") != DRY_RUN_SCHEMA_VERSION:
        raise RuntimeError("run.json 不是 schema v5")
    if (
        config.get("run_id") != manifest["run_id"]
        or config.get("mode") != "limit_list_d_backfill_dry_run"
        or config.get("source_endpoint") != SOURCE_ENDPOINT
        or config.get("start_date") != manifest["start_date"]
        or config.get("end_date") != manifest["end_date"]
        or config.get("git_dirty") is not False
    ):
        raise RuntimeError("run.json 与 manifest 的运行身份不一致")
    if config.get("git_commit") != manifest["git_commit"]:
        raise RuntimeError("run.json 与 manifest.json 的冻结提交不一致")
    if config.get("script_sha256") != manifest["script_sha256"]:
        raise RuntimeError("run.json 与 manifest.json 的脚本哈希不一致")
    if config.get("source_fields") != SOURCE_FIELDS:
        raise RuntimeError("run.json 源字段与当前冻结契约不一致")
    if config.get("business_key") != BUSINESS_KEY:
        raise RuntimeError("run.json 业务键与当前冻结契约不一致")
    if config.get("limit_types") != list(LIMIT_TYPES):
        raise RuntimeError("run.json U/D/Z 类型与当前冻结契约不一致")
    if config.get("source_quality_rules") != SOURCE_QUALITY_RULES:
        raise RuntimeError("run.json 源质量规则与当前冻结契约不一致")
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
    if sum(int(item["rows"]) for item in partitions) != rows:
        raise RuntimeError("分区行数合计与清单不一致")
    if sum(int(item["unique_keys"]) for item in partitions) != int(
        manifest["unique_keys"]
    ):
        raise RuntimeError("分区唯一键合计与清单不一致")
    if rows != int(manifest["unique_keys"]):
        raise RuntimeError("dry-run 总行数与唯一业务键数不一致")
    if sum(int(item["request_count"]) for item in partitions) != int(
        manifest["partition_request_count_total"]
    ):
        raise RuntimeError("分区请求数合计与清单不一致")
    if sum(int(item.get("request_count", 0)) for item in manifest["sessions"]) != int(
        manifest["request_count_total"]
    ):
        raise RuntimeError("会话请求数合计与清单不一致")
    if _quality_totals(partitions) != manifest["source_quality_counts"]:
        raise RuntimeError("分区源质量计数合计与清单不一致")
    for item in partitions:
        date = str(item["trade_date"])
        inherited = item.get("inherited_from")
        if mode == "initial":
            if not isinstance(inherited, dict):
                raise RuntimeError(f"{date} 缺少逐分区继承证明")
            expected_provenance = {
                "run_id": inheritance.get("source_run_id"),
                "schema_version": 4,
                "git_commit": inheritance.get("source_git_commit"),
                "source_manifest_sha256": source_manifest_sha,
                "source_file_sha256": item["file_sha256"],
            }
            mismatches = {
                key: {"expected": value, "actual": inherited.get(key)}
                for key, value in expected_provenance.items()
                if inherited.get(key) != value
            }
            if mismatches:
                raise RuntimeError(
                    f"{date} 继承证明与根清单不一致: "
                    + json.dumps(mismatches, ensure_ascii=False)
                )
            if not re.fullmatch(
                r"[0-9a-f]{64}",
                str(inherited.get("source_metadata_sha256", "")),
            ):
                raise RuntimeError(f"{date} 来源侧车 SHA-256 非法")
        elif inherited is not None:
            raise RuntimeError(
                f"{date} 增量运行不得携带逐分区继承证明"
            )
        _require_mode(
            run_dir / "partitions" / str(item["file"]), 0o600
        )
        _require_mode(run_dir / "partitions" / f"{date}.json", 0o600)

    summary = pd.read_csv(summary_path, dtype=str, keep_default_na=False)
    if len(summary) != total or summary["trade_date"].tolist() != dates:
        raise RuntimeError("summary.csv 日期与分区不一致")
    by_date = {row["trade_date"]: row for row in summary.to_dict("records")}
    for item in partitions:
        date = str(item["trade_date"])
        row = by_date[date]
        expected_inherited = "True" if mode == "initial" else "False"
        checks = (
            int(row["rows"]) == int(item["rows"]),
            int(row["unique_keys"]) == int(item["unique_keys"]),
            int(row["request_count"]) == int(item["request_count"]),
            row["file_sha256"] == item["file_sha256"],
            row["history_quality"] == item["history_quality"],
            row["inherited"] == expected_inherited,
            all(
                int(row[key]) == int(item["source_quality_counts"][key])
                for key in QUALITY_COUNT_KEYS
            ),
        )
        if not all(checks):
            raise RuntimeError(f"summary.csv 与 {date} 侧车不一致")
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
    database = str(conn.execute(text("SELECT current_database()")).scalar_one())
    user = str(conn.execute(text("SELECT current_user")).scalar_one())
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
            "SELECT count(*) FROM raw_limit_list_d "
            "WHERE trade_date BETWEEN :start_date AND :end_date"
        ), values).scalar_one()),
        "raw_trade_dates": int(conn.execute(text(
            "SELECT count(DISTINCT trade_date) FROM raw_limit_list_d "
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
            "SELECT count(*) FROM limit_event_ingest_runs "
            "WHERE run_id=CAST(:run_id AS uuid)"
        ), values).scalar_one()),
        "published_max_trade_date": conn.execute(text(
            "SELECT max(trade_date) FROM raw_limit_list_d"
        )).scalar_one(),
    }


def require_initial_target_empty(state: dict[str, int]) -> None:
    nonzero = {
        key: value
        for key, value in state.items()
        if key != "published_max_trade_date"
        and value is not None
        and int(value) != 0
    }
    if nonzero:
        raise RuntimeError(
            "limit_list_d 发布只允许完全空的目标区间: "
            + json.dumps(nonzero, ensure_ascii=False, sort_keys=True)
        )


def require_incremental_append(state: dict[str, Any], start_date: str) -> None:
    published_max = state.get("published_max_trade_date")
    if published_max is not None and start_date <= str(published_max):
        raise RuntimeError(
            "增量发布只允许追加到已发布区间之后: "
            f"run start_date={start_date} 不晚于已发布 max={published_max}"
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
            "schema_version", "mode", "status", "created_at",
            "target_database", "publication_run_id",
            "publication_git_commit", "script_sha256", "run_dir",
            "dry_run_manifest_sha256", "dry_run_summary_sha256",
            "dry_run_git_commit", "start_date", "end_date", "trade_dates",
            "raw_rows", "unique_keys", "partition_request_count",
            "session_request_count", "source_quality_counts",
            "exchange_fallback_partitions", "retry_count",
            "expected_database_writes", "target_before",
        ),
        "发布计划",
    )
    if (
        plan["schema_version"] != SCHEMA_VERSION
        or plan["mode"] != "limit_list_d_publication_plan"
    ):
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
        "source_quality_counts": manifest["source_quality_counts"],
        **partition_publication_totals(partitions),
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
        RUN_TABLE: 1,
        PARTITION_TABLE: int(manifest["trade_dates_total"]),
        RAW_TABLE: int(manifest["rows"]),
        "total_rows": 1 + int(manifest["trade_dates_total"]) + int(manifest["rows"]),
    }
    if plan["expected_database_writes"] != expected_writes:
        raise RuntimeError("发布计划预计写入行数无法勾稽")
    require_initial_target_empty(plan["target_before"])
    mode = publication_mode(manifest)
    planned_mode = plan.get("publication_mode")
    if planned_mode is not None and planned_mode != mode:
        raise RuntimeError(
            f"发布计划模式 {planned_mode} 与 dry-run 清单 {mode} 不一致"
        )
    if mode == "incremental":
        require_incremental_append(
            plan["target_before"], str(plan["start_date"])
        )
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
    if backup["backup_type"] != "empty_limit_list_d_publication_target":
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
            raise RuntimeError("发布前目标备份必须证明目标区间为空")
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
