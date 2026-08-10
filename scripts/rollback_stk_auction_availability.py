"""Roll back exactly one published stk_auction availability backfill by run_id."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text

from stk_auction_availability import (
    LOCK_NAME,
    RAW_TABLE,
    ROLLBACK_RECEIPT_TYPE,
    RUN_TABLE,
    SOURCE_QUALITY,
    atomic_write_json,
    engine_for_database,
    read_verified_plan,
    receipt_path,
    require_clean_git,
    require_post_backfill_state,
    require_pre_backfill_state,
    target_state,
    verify_backup,
)


def require_rollback_confirmation(
    *,
    apply: bool,
    target_database: str,
    run_id: str,
    confirm_target: str | None,
    confirm_run_id: str | None,
) -> None:
    if not apply:
        return
    if confirm_target != target_database:
        raise RuntimeError("--confirm-target 必须与回滚目标数据库完全一致")
    if confirm_run_id != run_id:
        raise RuntimeError("--confirm-run-id 必须与发布回执中的 run_id 完全一致")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="按 run_id 回滚一次 stk_auction 竞价 available_at 回填；默认整事务回滚"
    )
    parser.add_argument("publication_receipt", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm-target")
    parser.add_argument("--confirm-run-id")
    args = parser.parse_args()

    receipt_path_input = args.publication_receipt.resolve()
    receipt = json.loads(receipt_path_input.read_text(encoding="utf-8"))
    if (
        receipt.get("mode") != "stk_auction_availability_receipt"
        or receipt.get("status") != "published"
        or receipt.get("transaction_committed") is not True
    ):
        raise RuntimeError("只有已提交的 stk_auction 回填发布回执可以用于回滚")
    plan_path = Path(receipt["plan_file"])
    plan, plan_sha = read_verified_plan(plan_path)
    if plan_sha != receipt["plan_sha256"]:
        raise RuntimeError("发布计划 SHA-256 与回执不一致")
    backup_path = Path(receipt["backup_manifest"])
    backup, backup_sha = verify_backup(
        backup_path, plan=plan, plan_sha256=plan_sha
    )
    if backup_sha != receipt["backup_manifest_sha256"]:
        raise RuntimeError("备份清单 SHA-256 与发布回执不一致")
    run_id = str(receipt["publication_run_id"])
    require_rollback_confirmation(
        apply=args.apply,
        target_database=plan["target_database"],
        run_id=run_id,
        confirm_target=args.confirm_target,
        confirm_run_id=args.confirm_run_id,
    )
    require_clean_git(str(plan["publication_git_commit"]))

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
        current = target_state(conn)
        require_post_backfill_state(
            current, int(plan["raw_rows"]), "回滚前"
        )
        run_row = conn.execute(text(f"""
            SELECT status, written_row_count
            FROM {RUN_TABLE} WHERE run_id = CAST(:run_id AS uuid)
        """), {"run_id": run_id}).one_or_none()
        if run_row is None or (
            str(run_row[0]) != "published"
            or int(run_row[1]) != int(plan["raw_rows"])
        ):
            raise RuntimeError("发布回执 run_id 的运行台账与计划不一致")

        result = conn.execute(text(f"""
            UPDATE {RAW_TABLE}
            SET availability_quality = '{SOURCE_QUALITY}',
                available_at = NULL,
                updated_at = now()
            WHERE availability_quality = 'documented'
              AND available_at IS NOT NULL
        """))
        updated = int(result.rowcount)
        if updated != int(plan["raw_rows"]):
            raise RuntimeError(
                f"回滚行数 {updated} 与计划 {plan['raw_rows']} 不一致"
            )
        restored = target_state(conn)
        require_pre_backfill_state(restored, "回滚后")
        deleted = conn.execute(text(f"""
            DELETE FROM {RUN_TABLE}
            WHERE run_id = CAST(:run_id AS uuid)
              AND source_endpoint = 'stk_auction'
        """), {"run_id": run_id})
        if int(deleted.rowcount) != 1:
            raise RuntimeError(
                f"运行台账删除行数 {deleted.rowcount} 应为 1"
            )

        if args.apply:
            transaction.commit()
            committed = True
            status = "rolled_back"
        else:
            transaction.rollback()
            status = "dry_run"
    except Exception:
        if transaction.is_active:
            transaction.rollback()
        raise
    finally:
        conn.close()

    receipt_out = {
        "schema_version": 1,
        "mode": ROLLBACK_RECEIPT_TYPE,
        "status": status,
        "transaction_committed": committed,
        "publication_run_id": run_id,
        "target_database": plan["target_database"],
        "expected_rows": int(plan["raw_rows"]),
        "plan_file": str(plan_path),
        "plan_sha256": plan_sha,
        "backup_manifest": str(backup_path),
        "backup_manifest_sha256": backup_sha,
        "committed_at": datetime.now(timezone.utc).isoformat(),
    }
    receipt_file = receipt_path(
        "stk_auction_availability_rollback", plan["target_database"], run_id
    )
    atomic_write_json(receipt_file, receipt_out)
    suffix = "" if status == "rolled_back" else "（未提交）"
    print(
        f"stk_auction 竞价 available_at 回填已按 run_id {run_id} 回滚{suffix}："
        f"{receipt_file.resolve()}\n"
        f"  raw={int(plan['raw_rows'])} 恢复为 unknown/NULL"
    )


if __name__ == "__main__":
    main()
