"""Delete exactly one kpl_concept_cons publication run and restore the proven empty target."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

from sqlalchemy import text

from kpl_concept_cons_publication import (
    atomic_write_json,
    engine_for_database,
    read_plan,
    receipt_path,
    require_initial_target_empty,
    sha256,
    target_state,
    verify_backup,
)
from publish_kpl_concept_cons import LOCK_NAME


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
        description="按 run_id 回滚一次 kpl_concept_cons 首发；默认整事务回滚"
    )
    parser.add_argument("publication_receipt", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm-target")
    parser.add_argument("--confirm-run-id")
    args = parser.parse_args()

    receipt_path_input = args.publication_receipt.resolve()
    receipt = json.loads(receipt_path_input.read_text(encoding="utf-8"))
    if (
        receipt.get("mode") != "kpl_concept_cons_publication_receipt"
        or receipt.get("status") != "published"
        or receipt.get("transaction_committed") is not True
    ):
        raise RuntimeError("只有已提交的 kpl_concept_cons 发布回执可以用于回滚")
    plan_path = Path(receipt["plan_file"])
    plan, plan_sha, _, _ = read_plan(plan_path)
    if sha256(plan_path) != receipt["plan_sha256"] or plan_sha != receipt["plan_sha256"]:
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

    engine = engine_for_database(plan["target_database"])
    conn = engine.connect()
    transaction = conn.begin()
    committed = False
    try:
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:name))"), {"name": LOCK_NAME})
        database = str(conn.execute(text("SELECT current_database()" )).scalar_one())
        if database != plan["target_database"] or database != backup["database"]:
            raise RuntimeError("实际回滚数据库与计划或备份不一致")
        run = conn.execute(text("""
            SELECT source_endpoint, status, start_date, end_date,
                   manifest_sha256, written_row_count, published_partition_count,
                   empty_partition_count
            FROM limit_event_ingest_runs
            WHERE run_id=CAST(:run_id AS uuid)
            FOR UPDATE
        """), {"run_id": run_id}).one_or_none()
        if run is None:
            raise RuntimeError("目标发布 run_id 不存在")
        actual_run = (
            str(run[0]), str(run[1]), str(run[2]), str(run[3]), str(run[4]),
            int(run[5]), int(run[6]), int(run[7]),
        )
        expected_run = (
            "kpl_concept_cons", "published", plan["start_date"], plan["end_date"],
            plan["dry_run_manifest_sha256"], int(plan["raw_rows"]),
            int(plan["trade_dates"]) - int(plan["empty_partition_count"]),
            int(plan["empty_partition_count"]),
        )
        if actual_run != expected_run:
            raise RuntimeError(f"发布运行与回执不一致: {actual_run} != {expected_run}")
        raw_count = int(conn.execute(text(
            "SELECT count(*) FROM raw_kpl_concept_cons "
            "WHERE ingest_run_id=CAST(:run_id AS uuid)"
        ), {"run_id": run_id}).scalar_one())
        partition_count = int(conn.execute(text(
            "SELECT count(*) FROM limit_event_partitions "
            "WHERE run_id=CAST(:run_id AS uuid)"
        ), {"run_id": run_id}).scalar_one())
        foreign_raw = int(conn.execute(text("""
            SELECT count(*) FROM raw_kpl_concept_cons
            WHERE trade_date BETWEEN :start_date AND :end_date
              AND ingest_run_id <> CAST(:run_id AS uuid)
        """), {
            "run_id": run_id,
            "start_date": plan["start_date"],
            "end_date": plan["end_date"],
        }).scalar_one())
        if (
            raw_count != int(plan["raw_rows"])
            or partition_count != int(plan["trade_dates"])
            or foreign_raw != 0
        ):
            raise RuntimeError(
                "回滚前行数不符合发布回执: "
                f"raw={raw_count}, partitions={partition_count}, foreign_raw={foreign_raw}"
            )
        conn.execute(text(
            "DELETE FROM raw_kpl_concept_cons "
            "WHERE ingest_run_id=CAST(:run_id AS uuid)"
        ), {"run_id": run_id})
        conn.execute(text(
            "DELETE FROM limit_event_partitions WHERE run_id=CAST(:run_id AS uuid)"
        ), {"run_id": run_id})
        conn.execute(text(
            "DELETE FROM limit_event_ingest_runs WHERE run_id=CAST(:run_id AS uuid)"
        ), {"run_id": run_id})
        after = target_state(
            conn,
            start_date=plan["start_date"],
            end_date=plan["end_date"],
            manifest_sha256=plan["dry_run_manifest_sha256"],
            publication_run_id=run_id,
        )
        require_initial_target_empty(after)
        if after != backup["target_state"]:
            raise RuntimeError("回滚后目标状态与发布前备份不一致")
        if args.apply:
            transaction.commit()
            committed = True
        else:
            transaction.rollback()
    except Exception:
        if transaction.is_active:
            transaction.rollback()
        raise
    finally:
        conn.close()
        engine.dispose()

    rollback_receipt = {
        "schema_version": 1,
        "mode": "kpl_concept_cons_rollback_receipt",
        "status": "rolled_back" if committed else "dry_run_rolled_back",
        "created_at": datetime.now().astimezone().isoformat(),
        "target_database": plan["target_database"],
        "publication_run_id": run_id,
        "publication_receipt": str(receipt_path_input),
        "publication_receipt_sha256": sha256(receipt_path_input),
        "restored_target_state": backup["target_state"],
        "transaction_committed": committed,
        "database_rows_deleted": (
            int(plan["raw_rows"]) + int(plan["trade_dates"]) + 1
            if committed else 0
        ),
    }
    output = receipt_path(
        "kpl_concept_cons_rollback", plan["target_database"], run_id
    )
    atomic_write_json(output, rollback_receipt)
    if committed:
        print(f"kpl_concept_cons 发布已回滚：{output}")
    else:
        print(f"kpl_concept_cons 回滚 dry-run 通过并已撤销删除：{output}")


if __name__ == "__main__":
    main()
