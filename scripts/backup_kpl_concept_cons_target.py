"""Create a local, read-only proof that the initial kpl_concept_cons target range is empty."""

from __future__ import annotations

import argparse
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from kpl_concept_cons_publication import (
    PARTITION_TABLE,
    RAW_TABLE,
    RUN_TABLE,
    SCHEMA_VERSION,
    atomic_write_json,
    database_columns,
    engine_for_database,
    read_plan,
    require_initial_target_empty,
    require_read_only,
    sha256,
    target_state,
    write_empty_gzip_csv,
)
from runtime import PROJECT_ROOT


def main() -> None:
    parser = argparse.ArgumentParser(
        description="只读备份 kpl_concept_cons 首次发布前的空目标区间"
    )
    parser.add_argument("plan_json", type=Path)
    args = parser.parse_args()
    plan, plan_sha, _, _ = read_plan(args.plan_json)

    backup_root = PROJECT_ROOT / "backups"
    backup_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    final_dir = backup_root / (
        f"before_kpl_concept_cons_publish_{plan['target_database']}_"
        f"{plan['start_date']}_{plan['end_date']}_{stamp}"
    )
    temporary_dir = Path(tempfile.mkdtemp(
        prefix=".kpl_concept_cons_publish_", dir=backup_root
    ))
    os.chmod(temporary_dir, 0o700)

    engine = engine_for_database(plan["target_database"])
    previous_umask = os.umask(0o077)
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            database, database_user = require_read_only(conn)
            if database != plan["target_database"]:
                raise RuntimeError("备份实际数据库与发布计划不一致")
            state = target_state(
                conn,
                start_date=plan["start_date"],
                end_date=plan["end_date"],
                manifest_sha256=plan["dry_run_manifest_sha256"],
                publication_run_id=plan["publication_run_id"],
            )
            require_initial_target_empty(state)
            if state != plan["target_before"]:
                raise RuntimeError("目标数据库状态在计划生成后发生变化")
            columns = {
                RAW_TABLE: database_columns(conn, RAW_TABLE),
                PARTITION_TABLE: database_columns(conn, PARTITION_TABLE),
                RUN_TABLE: database_columns(conn, RUN_TABLE),
            }
            transaction.rollback()

        files = {}
        for table_name, table_columns in columns.items():
            path = temporary_dir / f"{table_name}.csv.gz"
            write_empty_gzip_csv(path, table_columns)
            files[table_name] = {
                "file": path.name,
                "columns": table_columns,
                "row_count": 0,
                "sha256": sha256(path),
            }
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "backup_type": "empty_kpl_concept_cons_publication_target",
            "created_at": datetime.now().astimezone().isoformat(),
            "database": database,
            "database_user": database_user,
            "transaction_read_only": "on",
            "plan_file": str(args.plan_json.resolve()),
            "plan_sha256": plan_sha,
            "publication_run_id": plan["publication_run_id"],
            "start_date": plan["start_date"],
            "end_date": plan["end_date"],
            "target_state": state,
            "files": files,
            "restore_mode": "delete_publication_run_to_return_to_empty_target",
            "database_rows_modified": 0,
        }
        atomic_write_json(temporary_dir / "manifest.json", manifest)
        temporary_dir.replace(final_dir)
    except Exception:
        if temporary_dir.exists():
            shutil.rmtree(temporary_dir)
        raise
    finally:
        os.umask(previous_umask)
        engine.dispose()
    print(f"kpl_concept_cons 发布前目标备份完成：{final_dir}")
    print("  目标区间、分区日志和重叠运行均为 0 行")
    print("  数据库写入：0 行")


if __name__ == "__main__":
    main()
