"""Generate a read-only publication plan for the stk_auction availability backfill."""

from __future__ import annotations

import argparse
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from runtime import required_setting
from stk_auction_availability import (
    RAW_TABLE,
    RUN_TABLE,
    SCHEMA_VERSION,
    PLAN_TYPE,
    TARGET_QUALITY,
    SOURCE_QUALITY,
    AVAILABLE_AT_TIME,
    AVAILABLE_AT_TZ,
    atomic_write_json,
    publication_script_hashes,
    require_clean_git,
    require_pre_backfill_state,
    target_state,
    validate_database_name,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="只读生成 stk_auction 竞价 available_at 回填发布计划；数据库写入 0"
    )
    parser.add_argument("--target-database", default="stock_db")
    args = parser.parse_args()

    target_database = validate_database_name(args.target_database)
    commit = require_clean_git()

    read_only_url = make_url(
        required_setting("STOCK_DB_URL")
    ).set(database=target_database)
    engine = create_engine(
        read_only_url,
        connect_args={"options": "-c default_transaction_read_only=on"},
        pool_pre_ping=True,
    )
    with engine.connect() as conn:
        with conn.begin():
            for table in (RUN_TABLE, RAW_TABLE):
                exists = conn.execute(text(
                    "SELECT to_regclass(:table)"
                ), {"table": table}).scalar_one()
                if exists is None:
                    raise RuntimeError(f"目标数据库缺少表: {table}")
            before = target_state(conn)
            require_pre_backfill_state(before, "目标区间")

    plan = {
        "schema_version": SCHEMA_VERSION,
        "plan_type": PLAN_TYPE,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "target_database": target_database,
        "publication_run_id": str(uuid.uuid4()),
        "publication_git_commit": commit,
        "git_dirty": False,
        "script_sha256": publication_script_hashes(),
        "operation": "availability_quality_backfill",
        "from_quality": SOURCE_QUALITY,
        "to_quality": TARGET_QUALITY,
        "available_at_time": AVAILABLE_AT_TIME,
        "available_at_timezone": AVAILABLE_AT_TZ,
        "start_date": before["start_date"],
        "end_date": before["end_date"],
        "trade_dates": before["trade_dates"],
        "raw_rows": before["total"],
        "expected_database_writes": {
            RAW_TABLE: before["total"],
            RUN_TABLE: 1,
            "total_rows": before["total"] + 1,
        },
        "target_before": before,
    }

    path = Path("reports") / (
        f"stk_auction_availability_plan_{target_database}_"
        f"{plan['publication_run_id']}.json"
    )
    atomic_write_json(path, plan)
    print(
        f"回填发布计划已生成：{path.resolve()}\n"
        f"  预计更新 {before['total']} 行原始行、{before['trade_dates']} 个交易日、"
        f"1 条运行日志\n"
        f"  目标值：{TARGET_QUALITY} / {AVAILABLE_AT_TIME} {AVAILABLE_AT_TZ}\n"
        f"  数据库写入：0 行"
    )


if __name__ == "__main__":
    main()
