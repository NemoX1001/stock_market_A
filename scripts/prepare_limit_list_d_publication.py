"""Build a read-only, hash-bound publication plan for limit_list_d."""

from __future__ import annotations

import argparse
import os
import uuid
from datetime import datetime
from pathlib import Path

from limit_list_d_publication import (
    PARTITION_TABLE,
    RAW_TABLE,
    RUN_TABLE,
    SCHEMA_VERSION,
    atomic_write_json,
    engine_for_database,
    git_state,
    load_verified_run,
    partition_publication_totals,
    publication_mode,
    publication_script_hashes,
    require_incremental_append,
    require_initial_target_empty,
    require_read_only,
    sha256,
    target_state,
    validate_database_name,
)
from runtime import PROJECT_ROOT
from git_repro import publication_git_metadata, publication_block_message


SCRIPT_PATH = Path(__file__).resolve()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="只读验证完整 limit_list_d schema v5，并生成预计发布清单"
    )
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--target-database", required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    target_database = validate_database_name(args.target_database)

    commit, dirty = git_state()
    if dirty:
        raise RuntimeError(publication_block_message(PROJECT_ROOT))
    config, manifest, partitions = load_verified_run(args.run_dir)
    mode = publication_mode(manifest)
    manifest_path = args.run_dir.resolve() / "manifest.json"
    manifest_sha = sha256(manifest_path)
    publication_run_id = str(uuid.uuid4())
    partition_totals = partition_publication_totals(partitions)

    engine = engine_for_database(target_database)
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            database, database_user = require_read_only(conn)
            if database != target_database:
                raise RuntimeError(
                    f"实际数据库 {database} 与目标 {target_database} 不一致"
                )
            before = target_state(
                conn,
                start_date=str(config["start_date"]),
                end_date=str(config["end_date"]),
                manifest_sha256=manifest_sha,
                publication_run_id=publication_run_id,
            )
            require_initial_target_empty(before)
            if mode == "incremental":
                require_incremental_append(
                    before, str(config["start_date"])
                )
            transaction.rollback()
    finally:
        engine.dispose()

    output = args.output or (
        PROJECT_ROOT / "reports" /
        f"limit_list_d_publication_plan_{target_database}_{publication_run_id}.json"
    )
    plan = {
        "schema_version": SCHEMA_VERSION,
        "mode": "limit_list_d_publication_plan",
        "status": "validated",
        "created_at": datetime.now().astimezone().isoformat(),
        "target_database": target_database,
        "database_user": database_user,
        "transaction_read_only": "on",
        "publication_mode": mode,
        "publication_run_id": publication_run_id,
        "publication_git_commit": commit,
        "git_dirty": False,
        **publication_git_metadata(PROJECT_ROOT, commit),
        "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
        "script_sha256": publication_script_hashes(),
        "run_dir": str(args.run_dir.resolve()),
        "dry_run_manifest": str(manifest_path),
        "dry_run_manifest_sha256": manifest_sha,
        "dry_run_summary_sha256": manifest["summary_sha256"],
        "dry_run_git_commit": manifest["git_commit"],
        "dry_run_script_sha256": manifest["script_sha256"],
        "start_date": str(config["start_date"]),
        "end_date": str(config["end_date"]),
        "trade_dates": int(manifest["trade_dates_total"]),
        "raw_rows": int(manifest["rows"]),
        "unique_keys": int(manifest["unique_keys"]),
        "partition_request_count": int(manifest["partition_request_count_total"]),
        "session_request_count": int(manifest["request_count_total"]),
        "source_quality_counts": manifest["source_quality_counts"],
        **partition_totals,
        "expected_database_writes": {
            RUN_TABLE: 1,
            PARTITION_TABLE: len(partitions),
            RAW_TABLE: int(manifest["rows"]),
            "total_rows": 1 + len(partitions) + int(manifest["rows"]),
        },
        "target_before": before,
        "history_quality_rule": manifest["history_quality_rule"],
        "availability_quality": "unknown",
        "backup_required": True,
        "production_apply_requires_separate_authorization": True,
        "database_rows_modified": 0,
    }
    previous_umask = os.umask(0o077)
    try:
        atomic_write_json(output.resolve(), plan)
    finally:
        os.umask(previous_umask)
    print(f"发布计划已生成：{output.resolve()}")
    print(
        f"  发布模式={mode} / 预计写入 {plan['raw_rows']} 条原始行、"
        f"{plan['trade_dates']} 条分区日志、1 条运行日志"
    )
    print("  数据库写入：0 行")


if __name__ == "__main__":
    main()
