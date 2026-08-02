"""Build local-only limit_event_normalized v1 artifacts from read-only SQL."""

from __future__ import annotations

import argparse
import gzip
import os
import shutil
import subprocess
import tempfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

from limit_event_normalized import (
    CONTRACT_PATH,
    SOURCE_SQL_PATH,
    load_contract,
    load_read_only_sql,
    normalize_frame,
    validate_range,
)
from limit_list_d_publication import (
    atomic_write_json,
    engine_for_database,
    require_read_only,
    sha256,
    validate_database_name,
)
from runtime import PROJECT_ROOT


SCRIPT_PATH = Path(__file__).resolve()
VERIFIER_PATH = PROJECT_ROOT / "scripts" / "verify_limit_event_normalized_dry_run.py"
RUN_DAILY_PATH = PROJECT_ROOT / "run_daily.py"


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


def update_counts(counter: Counter[str], frame: pd.DataFrame) -> None:
    counter["normalized_rows"] += len(frame)
    for event_type, value in frame["event_type"].value_counts().items():
        counter[f"event_type_{event_type}"] += int(value)
    for source, value in frame["primary_source"].value_counts().items():
        counter[f"primary_source_{source}"] += int(value)
    for presence, value in frame["source_presence"].value_counts().items():
        counter[f"source_presence_{presence}"] += int(value)
    for field in (
        "source_gap", "event_conflict", "attribute_conflict", "name_variant",
        "research_eligible_post_close", "pit_safe_historical_claim",
        "eligible_pre_open", "eligible_intraday", "ll_zero_market_placeholder",
        "ll_zero_time_sentinel", "ll_first_time_after_last_time",
    ):
        counter[field] += int(frame[field].astype(bool).sum())


def update_daily(
    daily: dict[str, Counter[str]], frame: pd.DataFrame
) -> None:
    for trade_date, group in frame.groupby("trade_date", sort=False):
        values = daily[str(trade_date)]
        values["normalized_rows"] += len(group)
        for event_type, count in group["event_type"].value_counts().items():
            values[f"event_type_{event_type}"] += int(count)
        for field in (
            "research_eligible_post_close", "source_gap", "event_conflict",
            "attribute_conflict", "ll_zero_market_placeholder",
        ):
            values[field] += int(group[field].astype(bool).sum())


def file_record(path: Path, rows: int) -> dict[str, Any]:
    return {"file": path.name, "rows": rows, "sha256": sha256(path)}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="只读生成 limit_event_normalized v1 本地审计资产；没有写库入口"
    )
    parser.add_argument("start_date")
    parser.add_argument("end_date")
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--chunk-size", type=int, default=10000)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    start_date, end_date = validate_range(args.start_date, args.end_date)
    database_name = validate_database_name(args.database)
    if args.chunk_size < 100 or args.chunk_size > 100000:
        raise ValueError("chunk-size 必须在 100–100000 之间")

    commit, dirty = git_state()
    if dirty:
        raise RuntimeError("工作树不干净，拒绝生成不可复现的规范化 dry-run")
    contract = load_contract()
    source_sql = load_read_only_sql()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = args.output_dir or (
        PROJECT_ROOT / "reports" /
        f"limit_event_normalized_v1_{start_date}_{end_date}_{commit[:12]}_{stamp}"
    )
    output_dir = output_dir.resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if output_dir.parent != reports_root:
        raise RuntimeError("dry-run 输出目录必须直接位于项目 reports/ 下")
    if output_dir.exists():
        raise RuntimeError(f"输出目录已存在，拒绝覆盖: {output_dir}")

    reports_root.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(
        prefix=".limit_event_normalized_v1_", dir=reports_root
    ))
    os.chmod(temporary, 0o700)
    normalized_path = temporary / "normalized.csv.gz"
    conflicts_path = temporary / "conflicts.csv.gz"
    daily_path = temporary / "daily_summary.csv"
    summary_path = temporary / "summary.json"
    manifest_path = temporary / "manifest.json"
    started_at = datetime.now().astimezone()
    counts: Counter[str] = Counter()
    daily: dict[str, Counter[str]] = defaultdict(Counter)
    normalized_rows = 0
    conflict_rows = 0
    previous_key: tuple[str, str] | None = None
    source_counts: dict[str, int] = {}

    engine = engine_for_database(database_name)
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            actual_database, database_user = require_read_only(conn)
            if actual_database != database_name:
                raise RuntimeError("实际数据库与 dry-run 目标不一致")
            source_counts = {
                "raw_limit_list_d": int(conn.execute(text(
                    "SELECT count(*) FROM raw_limit_list_d "
                    "WHERE trade_date BETWEEN :start_date AND :end_date"
                ), {"start_date": start_date, "end_date": end_date}).scalar_one()),
                "raw_kpl_list": int(conn.execute(text(
                    "SELECT count(*) FROM raw_kpl_list "
                    "WHERE trade_date BETWEEN :start_date AND :end_date"
                ), {"start_date": start_date, "end_date": end_date}).scalar_one()),
            }
            chunks = pd.read_sql_query(
                text(source_sql), conn,
                params={"start_date": start_date, "end_date": end_date},
                chunksize=args.chunk_size,
            )
            with gzip.open(normalized_path, "wt", encoding="utf-8", newline="") as normalized_stream, \
                 gzip.open(conflicts_path, "wt", encoding="utf-8", newline="") as conflict_stream:
                first_normalized = True
                first_conflict = True
                for source_chunk in chunks:
                    normalized = normalize_frame(source_chunk, contract)
                    if normalized.empty:
                        continue
                    keys = list(zip(normalized["trade_date"], normalized["ts_code"]))
                    if len(keys) != len(set(keys)):
                        raise RuntimeError("规范化 chunk 出现重复业务键")
                    if previous_key is not None and keys[0] <= previous_key:
                        raise RuntimeError("规范化查询未保持严格业务键顺序")
                    if any(left >= right for left, right in zip(keys, keys[1:])):
                        raise RuntimeError("规范化查询出现乱序或重复业务键")
                    previous_key = keys[-1]
                    update_counts(counts, normalized)
                    update_daily(daily, normalized)
                    normalized.to_csv(
                        normalized_stream, index=False, header=first_normalized
                    )
                    first_normalized = False
                    normalized_rows += len(normalized)
                    conflict_mask = (
                        normalized["source_gap"].astype(bool)
                        | normalized["event_conflict"].astype(bool)
                        | normalized["attribute_conflict"].astype(bool)
                        | ~normalized["research_eligible_post_close"].astype(bool)
                    )
                    conflict_chunk = normalized.loc[conflict_mask]
                    if not conflict_chunk.empty:
                        conflict_chunk.to_csv(
                            conflict_stream, index=False, header=first_conflict
                        )
                        first_conflict = False
                        conflict_rows += len(conflict_chunk)
                if first_normalized:
                    pd.DataFrame(columns=contract["output_columns"]).to_csv(
                        normalized_stream, index=False
                    )
                if first_conflict:
                    pd.DataFrame(columns=contract["output_columns"]).to_csv(
                        conflict_stream, index=False
                    )
            transaction.rollback()
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    finally:
        engine.dispose()

    if normalized_rows == 0:
        shutil.rmtree(temporary, ignore_errors=True)
        raise RuntimeError("规范化 dry-run 没有生成任何事件")
    if counts["eligible_pre_open"] != 0 or counts["eligible_intraday"] != 0:
        shutil.rmtree(temporary, ignore_errors=True)
        raise RuntimeError("未来信息隔离失败：历史数据被错误允许用于盘前或盘中")

    daily_rows = []
    for trade_date in sorted(daily):
        value = daily[trade_date]
        daily_rows.append({
            "trade_date": trade_date,
            "normalized_rows": value["normalized_rows"],
            "event_type_U": value["event_type_U"],
            "event_type_D": value["event_type_D"],
            "event_type_Z": value["event_type_Z"],
            "event_type_UNRESOLVED": value["event_type_UNRESOLVED"],
            "research_eligible_post_close": value["research_eligible_post_close"],
            "source_gap": value["source_gap"],
            "event_conflict": value["event_conflict"],
            "attribute_conflict": value["attribute_conflict"],
            "zero_market_placeholder": value["ll_zero_market_placeholder"],
        })
    pd.DataFrame(daily_rows).to_csv(daily_path, index=False)

    completed_at = datetime.now().astimezone()
    summary = {
        "schema_version": 1,
        "dataset": "limit_event_normalized",
        "status": "complete",
        "start_date": start_date,
        "end_date": end_date,
        "trade_dates": len(daily),
        "source_counts": source_counts,
        "counts": dict(sorted(counts.items())),
        "conflict_report_rows": conflict_rows,
        "future_information_gate": {
            "eligible_pre_open": counts["eligible_pre_open"],
            "eligible_intraday": counts["eligible_intraday"],
            "pit_safe_historical_claim": counts["pit_safe_historical_claim"],
        },
        "database_rows_modified": 0,
    }
    atomic_write_json(summary_path, summary)
    for path in (normalized_path, conflicts_path, daily_path, summary_path):
        os.chmod(path, 0o600)

    manifest = {
        "schema_version": 1,
        "mode": "limit_event_normalized_v1_dry_run",
        "status": "complete",
        "started_at": started_at.isoformat(),
        "completed_at": completed_at.isoformat(),
        "database": database_name,
        "database_user": database_user,
        "transaction_read_only": "on",
        "start_date": start_date,
        "end_date": end_date,
        "git_commit": commit,
        "git_dirty": False,
        "contract": str(CONTRACT_PATH.relative_to(PROJECT_ROOT)),
        "contract_sha256": sha256(CONTRACT_PATH),
        "source_sql": str(SOURCE_SQL_PATH.relative_to(PROJECT_ROOT)),
        "source_sql_sha256": sha256(SOURCE_SQL_PATH),
        "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
        "script_sha256": sha256(SCRIPT_PATH),
        "normalizer_sha256": sha256(PROJECT_ROOT / "scripts" / "limit_event_normalized.py"),
        "verifier": str(VERIFIER_PATH.relative_to(PROJECT_ROOT)),
        "verifier_sha256": sha256(VERIFIER_PATH),
        "run_daily_sha256": sha256(RUN_DAILY_PATH),
        "parameters": {"chunk_size": args.chunk_size},
        "summary": summary,
        "files": {
            "normalized": file_record(normalized_path, normalized_rows),
            "conflicts": file_record(conflicts_path, conflict_rows),
            "daily_summary": file_record(daily_path, len(daily_rows)),
            "summary": file_record(summary_path, 1),
        },
        "database_rows_modified": 0,
        "strategy_rows_modified": 0,
        "run_daily_modified": False,
    }
    atomic_write_json(manifest_path, manifest)
    os.chmod(manifest_path, 0o600)
    temporary.replace(output_dir)
    print(f"limit_event_normalized v1 dry-run 完成：{output_dir}")
    print(
        f"  normalized={normalized_rows} / conflicts={conflict_rows} / "
        f"trade_dates={len(daily_rows)}"
    )
    print("  eligible_pre_open=0 / eligible_intraday=0")
    print("  数据库写入=0 / 策略写入=0 / run_daily 修改=false")


if __name__ == "__main__":
    main()
