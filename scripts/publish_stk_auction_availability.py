"""Publish the stk_auction availability backfill; default whole-transaction rollback."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text

from stk_auction_availability import (
    AVAILABLE_AT_SQL,
    LOCK_NAME,
    RAW_TABLE,
    RECEIPT_TYPE,
    RUN_TABLE,
    TARGET_QUALITY,
    atomic_write_json,
    engine_for_database,
    publication_script_hashes,
    read_verified_plan,
    receipt_path,
    require_clean_git,
    require_post_backfill_state,
    require_pre_backfill_state,
    target_state,
    verify_backup,
)


def require_apply_confirmation(
    *,
    apply: bool,
    target_database: str,
    expected_rows: int,
    confirm_target: str | None,
    confirm_rows: int | None,
) -> None:
    if not apply:
        return
    if confirm_target != target_database:
        raise RuntimeError("--confirm-target 必须与发布计划中的目标数据库完全一致")
    if confirm_rows != expected_rows:
        raise RuntimeError("--confirm-rows 必须与发布计划中的原始行数完全一致")


def _insert_run_record(
    conn,
    *,
    plan: dict,
    plan_sha: str,
    backup_sha: str,
) -> str:
    run_id = str(plan["publication_run_id"])
    now = datetime.now(timezone.utc)
    raw_rows = int(plan["raw_rows"])
    source_parameters = {
        "operation": plan["operation"],
        "from_quality": plan["from_quality"],
        "to_quality": plan["to_quality"],
        "available_at_time": plan["available_at_time"],
        "available_at_timezone": plan["available_at_timezone"],
        "plan_sha256": plan_sha,
        "backup_manifest_sha256": backup_sha,
    }
    quality_summary = {
        "rows_backfilled": raw_rows,
        "trade_dates": int(plan["trade_dates"]),
        "start_date": plan["start_date"],
        "end_date": plan["end_date"],
        "available_at_rule": f"{plan['available_at_time']} {plan['available_at_timezone']}",
        "verified_available_at": True,
    }
    conn.execute(text(f"""
        INSERT INTO {RUN_TABLE}
        (run_id, run_mode, source_endpoint, status, start_date, end_date,
         code_commit, git_dirty, script_sha256, manifest_sha256,
         source_parameters, quality_summary, request_count,
         received_row_count, written_row_count, published_partition_count,
         empty_partition_count, failed_partition_count, started_at, completed_at)
        VALUES
        (CAST(:run_id AS uuid), 'backfill', 'stk_auction', 'published',
         :start_date, :end_date, :code_commit, false, :script_sha, :manifest_sha,
         CAST(:source_parameters AS jsonb), CAST(:quality_summary AS jsonb),
         0, :raw_rows, :raw_rows, 0, 0, 0, :now, :now)
    """), {
        "run_id": run_id,
        "start_date": plan["start_date"],
        "end_date": plan["end_date"],
        "code_commit": plan["publication_git_commit"],
        "script_sha": plan["script_sha256"]["scripts/publish_stk_auction_availability.py"],
        "manifest_sha": plan_sha,
        "source_parameters": json.dumps(source_parameters, ensure_ascii=False),
        "quality_summary": json.dumps(quality_summary, ensure_ascii=False),
        "raw_rows": raw_rows,
        "now": now,
    })
    run_row = conn.execute(text(f"""
        SELECT status, written_row_count, source_endpoint, run_mode
        FROM {RUN_TABLE} WHERE run_id = CAST(:run_id AS uuid)
    """), {"run_id": run_id}).one()
    if (
        str(run_row[0]), int(run_row[1]), str(run_row[2]), str(run_row[3])
    ) != ("published", raw_rows, "stk_auction", "backfill"):
        raise RuntimeError("运行台账发布后无法与计划勾稽")
    return run_id


def main() -> None:
    parser = argparse.ArgumentParser(
        description="执行 stk_auction 竞价 available_at 回填；默认整事务回滚"
    )
    parser.add_argument("plan_json", type=Path)
    parser.add_argument("backup_manifest", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm-target")
    parser.add_argument("--confirm-rows", type=int)
    args = parser.parse_args()

    plan, plan_sha = read_verified_plan(args.plan_json)
    backup, backup_sha = verify_backup(
        args.backup_manifest, plan=plan, plan_sha256=plan_sha
    )
    require_apply_confirmation(
        apply=args.apply,
        target_database=plan["target_database"],
        expected_rows=int(plan["raw_rows"]),
        confirm_target=args.confirm_target,
        confirm_rows=args.confirm_rows,
    )
    require_clean_git(str(plan["publication_git_commit"]))
    if publication_script_hashes() != plan["script_sha256"]:
        raise RuntimeError("发布脚本在计划生成后发生变化")

    engine = engine_for_database(plan["target_database"])
    conn = engine.connect()
    transaction = conn.begin()
    committed = False
    try:
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:name))"),
            {"name": LOCK_NAME},
        )
        database = str(conn.execute(
            text("SELECT current_database()")
        ).scalar_one())
        if database != plan["target_database"] or database != backup["database"]:
            raise RuntimeError("实际数据库与计划或备份不一致")
        before = target_state(conn)
        require_pre_backfill_state(before, "目标区间")
        if before != plan["target_before"] or before != backup["target_state"]:
            raise RuntimeError("目标状态在计划或备份后发生变化")

        result = conn.execute(text(f"""
            UPDATE {RAW_TABLE}
            SET availability_quality = '{TARGET_QUALITY}',
                available_at = {AVAILABLE_AT_SQL},
                updated_at = now()
            WHERE availability_quality = 'unknown' AND available_at IS NULL
        """))
        updated = int(result.rowcount)
        if updated != int(plan["raw_rows"]):
            raise RuntimeError(
                f"回填行数 {updated} 与计划 {plan['raw_rows']} 不一致"
            )
        after = target_state(conn)
        require_post_backfill_state(after, int(plan["raw_rows"]), "回填后")

        run_id = _insert_run_record(
            conn, plan=plan, plan_sha=plan_sha, backup_sha=backup_sha
        )

        if args.apply:
            transaction.commit()
            committed = True
            status = "published"
        else:
            transaction.rollback()
            status = "rolled_back"
    except Exception:
        if transaction.is_active:
            transaction.rollback()
        raise
    finally:
        conn.close()

    receipt = {
        "schema_version": 1,
        "mode": RECEIPT_TYPE,
        "status": status,
        "transaction_committed": committed,
        "publication_run_id": run_id,
        "target_database": plan["target_database"],
        "expected_rows": int(plan["raw_rows"]),
        "plan_file": str(args.plan_json.resolve()),
        "plan_sha256": plan_sha,
        "backup_manifest": str(args.backup_manifest.resolve()),
        "backup_manifest_sha256": backup_sha,
        "start_date": plan["start_date"],
        "end_date": plan["end_date"],
        "trade_dates": int(plan["trade_dates"]),
        "committed_at": datetime.now(timezone.utc).isoformat(),
    }
    receipt_file = receipt_path(
        "stk_auction_availability", plan["target_database"], run_id
    )
    atomic_write_json(receipt_file, receipt)
    suffix = "并已回滚" if status == "rolled_back" else ""
    print(
        f"stk_auction 竞价 available_at 回填 {status}{suffix}："
        f"{receipt_file.resolve()}\n"
        f"  raw={int(plan['raw_rows'])} / trade_dates={plan['trade_dates']} "
        f"/ runs=1"
    )


if __name__ == "__main__":
    main()
