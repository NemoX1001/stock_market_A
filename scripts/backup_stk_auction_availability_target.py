"""Read-only backup of the stk_auction availability backfill target before publish."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from runtime import required_setting
from stk_auction_availability import (
    BACKUP_COLUMNS,
    BACKUP_TYPE,
    RAW_TABLE,
    SCHEMA_VERSION,
    atomic_write_json,
    publication_script_hashes,
    read_verified_plan,
    render_backup_csv,
    require_clean_git,
    require_pre_backfill_state,
    sha256,
    target_state,
    validate_database_name,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="stk_auction 回填发布前只读备份目标区间；数据库写入 0"
    )
    parser.add_argument("plan_json", type=Path)
    args = parser.parse_args()

    plan, plan_sha256 = read_verified_plan(args.plan_json)
    commit = require_clean_git(str(plan["publication_git_commit"]))
    if publication_script_hashes() != plan["script_sha256"]:
        raise RuntimeError("发布脚本在计划生成后发生变化")
    target_database = validate_database_name(plan["target_database"])

    read_only_url = make_url(required_setting("STOCK_DB_URL")).set(
        database=target_database
    )
    engine = create_engine(
        read_only_url,
        connect_args={"options": "-c default_transaction_read_only=on"},
        pool_pre_ping=True,
    )
    with engine.connect() as conn:
        with conn.begin():
            before = target_state(conn)
            require_pre_backfill_state(before, "目标区间")
            if before != plan["target_before"]:
                raise RuntimeError("目标状态与发布计划不一致")

            select_sql = f"""
                SELECT trade_date, ts_code, ingest_run_id,
                       availability_quality, available_at, history_quality,
                       source_row_hash
                FROM {RAW_TABLE}
                ORDER BY trade_date, ts_code
            """
            rows = conn.execute(text(select_sql))
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_dir = Path("backups") / (
                f"before_stk_auction_availability_{target_database}_"
                f"{plan['start_date']}_{plan['end_date']}_{stamp}"
            )
            csv_path = backup_dir / "raw_stk_auction.csv.gz"
            render_backup_csv(csv_path, rows)

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "backup_type": BACKUP_TYPE,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "database": target_database,
        "transaction_read_only": "on",
        "plan_sha256": plan_sha256,
        "start_date": plan["start_date"],
        "end_date": plan["end_date"],
        "rows": int(plan["raw_rows"]),
        "target_state": before,
        "database_rows_modified": 0,
        "files": {
            RAW_TABLE: {
                "file": csv_path.name,
                "sha256": sha256(csv_path),
                "columns": BACKUP_COLUMNS,
                "row_count": int(plan["raw_rows"]),
            }
        },
    }
    manifest_path = backup_dir / "manifest.json"
    atomic_write_json(manifest_path, manifest)
    print(
        f"stk_auction 回填发布前目标备份完成：{manifest_path.resolve()}\n"
        f"  目标区间 {plan['start_date']}–{plan['end_date']} 共 "
        f"{before['total']} 行，全部为 {before['unknown_null']} 行 "
        f"unknown/NULL\n"
        f"  数据库写入：0 行"
    )


if __name__ == "__main__":
    main()
