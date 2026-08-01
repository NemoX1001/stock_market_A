"""Publish a hash-verified limit_list_d schema v5 run; rollback by default."""

from __future__ import annotations

import argparse
import gzip
import json
import uuid
from datetime import datetime
from pathlib import Path

from sqlalchemy import text

from backfill_limit_list_d_dry_run import LIMIT_TYPES, SOURCE_FIELDS
from limit_list_d_publication import (
    RAW_TABLE,
    atomic_write_json,
    engine_for_database,
    partition_retry_count,
    read_plan,
    receipt_path,
    require_initial_target_empty,
    target_state,
    verify_backup,
)


LOCK_NAME = "stock_data:limit_list_d_publication"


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


def _quoted(columns: list[str]) -> str:
    return ", ".join(f'"{name}"' for name in columns)


def _copy_partitions(cursor, run_dir: Path, partitions: list[dict]) -> None:
    columns = SOURCE_FIELDS + ["source_row_hash"]
    column_sql = _quoted(columns)
    cursor.execute(
        f"CREATE TEMP TABLE limit_list_d_stage ON COMMIT DROP AS "
        f"SELECT {column_sql} FROM {RAW_TABLE} WITH NO DATA"
    )
    copy_sql = (
        f"COPY limit_list_d_stage ({column_sql}) FROM STDIN "
        "WITH (FORMAT CSV, HEADER TRUE, NULL '')"
    )
    partition_dir = run_dir / "partitions"
    for item in partitions:
        path = partition_dir / str(item["file"])
        with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
            cursor.copy_expert(copy_sql, stream)


def _load_partition_metadata(cursor, run_id: str, partitions: list[dict]) -> None:
    cursor.execute("""
        CREATE TEMP TABLE limit_list_d_partition_stage (
            partition_id UUID PRIMARY KEY,
            trade_date VARCHAR(8) UNIQUE NOT NULL,
            request_parameters_sha256 CHAR(64) NOT NULL,
            row_count INTEGER NOT NULL,
            hit_source_limit BOOLEAN NOT NULL,
            retry_count INTEGER NOT NULL,
            partition_sha256 CHAR(64) NOT NULL,
            fetched_at TIMESTAMPTZ NOT NULL,
            history_quality VARCHAR(32) NOT NULL
        ) ON COMMIT DROP
    """)
    namespace = uuid.UUID(run_id)
    rows = [
        (
            str(uuid.uuid5(namespace, str(item["trade_date"]))),
            str(item["trade_date"]),
            str(item["request_parameters_sha256"]),
            int(item["rows"]),
            any(
                details["mode"] == "exchange_fallback"
                for details in item["fetch_details"].values()
            ),
            partition_retry_count(item),
            str(item["file_sha256"]),
            str(item["fetched_at"]),
            str(item["history_quality"]),
        )
        for item in partitions
    ]
    cursor.executemany(
        """
        INSERT INTO limit_list_d_partition_stage
        (partition_id, trade_date, request_parameters_sha256, row_count,
         hit_source_limit, retry_count, partition_sha256, fetched_at,
         history_quality)
        VALUES (%s::uuid, %s, %s, %s, %s, %s, %s, %s::timestamptz, %s)
        """,
        rows,
    )


def _validate_staging(conn, expected_rows: int, expected_dates: int) -> None:
    row = conn.execute(text("""
        SELECT count(*)::bigint,
               count(DISTINCT trade_date)::bigint,
               count(DISTINCT (trade_date, ts_code, "limit"))::bigint,
               count(*) FILTER (
                   WHERE source_row_hash !~ '^[0-9a-f]{64}$'
               )::bigint,
               count(*) FILTER (WHERE "limit" NOT IN ('U', 'D', 'Z'))::bigint
        FROM limit_list_d_stage
    """)).one()
    actual = tuple(int(value) for value in row)
    wanted = (expected_rows, expected_dates, expected_rows, 0, 0)
    if actual != wanted:
        raise RuntimeError(f"暂存数据验收失败: {actual} != {wanted}")
    mismatch = int(conn.execute(text("""
        SELECT count(*)
        FROM (
            SELECT trade_date, count(*)::integer AS row_count
            FROM limit_list_d_stage GROUP BY trade_date
        ) AS actual
        FULL JOIN limit_list_d_partition_stage AS expected USING (trade_date)
        WHERE actual.row_count IS DISTINCT FROM expected.row_count
    """)).scalar_one())
    if mismatch:
        raise RuntimeError(f"暂存数据有 {mismatch} 个交易日与侧车行数不一致")
    bad_history = int(conn.execute(text("""
        SELECT count(*)
        FROM limit_list_d_stage AS s
        JOIN limit_list_d_partition_stage AS p USING (trade_date)
        WHERE p.history_quality IS DISTINCT FROM
              CASE WHEN s.trade_date < '20200101'
                   THEN 'pre_documented_history'
                   ELSE 'documented_history' END
    """)).scalar_one())
    if bad_history:
        raise RuntimeError(f"暂存数据有 {bad_history} 行历史质量标记错误")


def _insert_publication(
    conn,
    *,
    plan: dict,
    plan_sha: str,
    backup_sha: str,
    partitions: list[dict],
) -> None:
    run_id = plan["publication_run_id"]
    now = datetime.now().astimezone()
    source_parameters = {
        "dry_run_manifest_sha256": plan["dry_run_manifest_sha256"],
        "dry_run_summary_sha256": plan["dry_run_summary_sha256"],
        "dry_run_git_commit": plan["dry_run_git_commit"],
        "plan_sha256": plan_sha,
        "backup_manifest_sha256": backup_sha,
        "limit_types": list(LIMIT_TYPES),
        "partition_request_count": int(plan["partition_request_count"]),
        "publication_session_request_count": int(plan["session_request_count"]),
    }
    quality_summary = {
        "trade_dates": plan["trade_dates"],
        "unique_keys": plan["unique_keys"],
        "availability_quality": "unknown",
        "history_quality_rule": {
            "20191128–20191231": "pre_documented_history",
            "20200101 onward": "documented_history",
        },
        "source_quality_counts": plan["source_quality_counts"],
        "zero_market_placeholder_excluded_from_research": True,
        "all_partition_and_row_hashes_verified": True,
    }
    conn.execute(text("""
        INSERT INTO limit_event_ingest_runs
        (run_id, run_mode, source_endpoint, status, start_date, end_date,
         code_commit, git_dirty, script_sha256, manifest_sha256,
         source_parameters, quality_summary, request_count,
         received_row_count, written_row_count, published_partition_count,
         empty_partition_count, failed_partition_count, started_at)
        VALUES
        (CAST(:run_id AS uuid), 'backfill', 'limit_list_d', 'running',
         :start_date, :end_date, :code_commit, false, :script_sha,
         :manifest_sha, CAST(:source_parameters AS jsonb),
         CAST(:quality_summary AS jsonb), :request_count, :received_rows,
         0, 0, 0, 0, :started_at)
    """), {
        "run_id": run_id,
        "start_date": plan["start_date"],
        "end_date": plan["end_date"],
        "code_commit": plan["publication_git_commit"],
        "script_sha": plan["script_sha256"]["scripts/publish_limit_list_d.py"],
        "manifest_sha": plan["dry_run_manifest_sha256"],
        "source_parameters": json.dumps(source_parameters, ensure_ascii=False),
        "quality_summary": json.dumps(quality_summary, ensure_ascii=False),
        "request_count": int(plan["partition_request_count"]),
        "received_rows": int(plan["raw_rows"]),
        "started_at": now,
    })

    source_sql = ", ".join(f's."{name}"' for name in SOURCE_FIELDS)
    target_sql = _quoted(SOURCE_FIELDS)
    conn.execute(text(f"""
        INSERT INTO {RAW_TABLE}
        ({target_sql}, ingest_run_id, fetched_at, available_at,
         availability_quality, history_quality, source_endpoint,
         source_row_hash)
        SELECT {source_sql}, CAST(:run_id AS uuid), p.fetched_at, NULL,
               'unknown', p.history_quality, 'limit_list_d',
               s.source_row_hash
        FROM limit_list_d_stage AS s
        JOIN limit_list_d_partition_stage AS p USING (trade_date)
    """), {"run_id": run_id})

    conn.execute(text("""
        INSERT INTO limit_event_partitions
        (partition_id, run_id, source_endpoint, trade_date, partition_key,
         status, request_parameters_sha256, raw_row_count,
         validated_row_count, hit_source_limit, retry_count,
         previous_partition_sha256, partition_sha256, started_at, completed_at)
        SELECT partition_id, CAST(:run_id AS uuid), 'limit_list_d', trade_date,
               'all_limit_types', 'published', request_parameters_sha256,
               row_count, row_count, hit_source_limit, retry_count, NULL,
               partition_sha256, fetched_at, fetched_at
        FROM limit_list_d_partition_stage
        ORDER BY trade_date
    """), {"run_id": run_id})

    raw_count = int(conn.execute(text(
        "SELECT count(*) FROM raw_limit_list_d "
        "WHERE ingest_run_id=CAST(:run_id AS uuid)"
    ), {"run_id": run_id}).scalar_one())
    partition_count = int(conn.execute(text(
        "SELECT count(*) FROM limit_event_partitions "
        "WHERE run_id=CAST(:run_id AS uuid)"
    ), {"run_id": run_id}).scalar_one())
    if raw_count != int(plan["raw_rows"]) or partition_count != len(partitions):
        raise RuntimeError(
            f"写入后行数不一致: raw={raw_count}, partitions={partition_count}"
        )
    conn.execute(text("""
        UPDATE limit_event_ingest_runs
        SET status='published', written_row_count=:raw_rows,
            published_partition_count=:partitions, completed_at=:completed_at
        WHERE run_id=CAST(:run_id AS uuid) AND status='running'
    """), {
        "run_id": run_id,
        "raw_rows": raw_count,
        "partitions": partition_count,
        "completed_at": datetime.now().astimezone(),
    })
    run_row = conn.execute(text("""
        SELECT status, written_row_count, published_partition_count
        FROM limit_event_ingest_runs WHERE run_id=CAST(:run_id AS uuid)
    """), {"run_id": run_id}).one()
    if (str(run_row[0]), int(run_row[1]), int(run_row[2])) != (
        "published", int(plan["raw_rows"]), int(plan["trade_dates"])
    ):
        raise RuntimeError("运行台账发布后无法与计划勾稽")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="发布已审计 limit_list_d schema v5；默认整事务回滚"
    )
    parser.add_argument("plan_json", type=Path)
    parser.add_argument("backup_manifest", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm-target")
    parser.add_argument("--confirm-rows", type=int)
    args = parser.parse_args()

    plan, plan_sha, _, partitions = read_plan(args.plan_json)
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

    engine = engine_for_database(plan["target_database"])
    conn = engine.connect()
    transaction = conn.begin()
    committed = False
    try:
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:name))"),
            {"name": LOCK_NAME},
        )
        database = str(conn.execute(text("SELECT current_database()")).scalar_one())
        if database != plan["target_database"] or database != backup["database"]:
            raise RuntimeError("实际数据库与计划或备份不一致")
        before = target_state(
            conn,
            start_date=plan["start_date"],
            end_date=plan["end_date"],
            manifest_sha256=plan["dry_run_manifest_sha256"],
            publication_run_id=plan["publication_run_id"],
        )
        require_initial_target_empty(before)
        if before != plan["target_before"] or before != backup["target_state"]:
            raise RuntimeError("目标状态在计划或备份后发生变化")

        cursor = conn.connection.cursor()
        _copy_partitions(cursor, Path(plan["run_dir"]), partitions)
        _load_partition_metadata(cursor, plan["publication_run_id"], partitions)
        _validate_staging(conn, int(plan["raw_rows"]), int(plan["trade_dates"]))
        _insert_publication(
            conn,
            plan=plan,
            plan_sha=plan_sha,
            backup_sha=backup_sha,
            partitions=partitions,
        )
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

    receipt = {
        "schema_version": 1,
        "mode": "limit_list_d_publication_receipt",
        "status": "published" if committed else "dry_run_rolled_back",
        "created_at": datetime.now().astimezone().isoformat(),
        "target_database": plan["target_database"],
        "publication_run_id": plan["publication_run_id"],
        "start_date": plan["start_date"],
        "end_date": plan["end_date"],
        "raw_rows": int(plan["raw_rows"]),
        "partition_rows": int(plan["trade_dates"]),
        "run_rows": 1,
        "source_quality_counts": plan["source_quality_counts"],
        "plan_file": str(args.plan_json.resolve()),
        "plan_sha256": plan_sha,
        "backup_manifest": str(args.backup_manifest.resolve()),
        "backup_manifest_sha256": backup_sha,
        "dry_run_manifest_sha256": plan["dry_run_manifest_sha256"],
        "transaction_committed": committed,
        "database_rows_modified": (
            int(plan["raw_rows"]) + int(plan["trade_dates"]) + 1
            if committed else 0
        ),
    }
    output = receipt_path(
        "limit_list_d_publication",
        plan["target_database"],
        plan["publication_run_id"],
    )
    atomic_write_json(output, receipt)
    if committed:
        print(f"limit_list_d 发布完成：{output}")
    else:
        print(f"limit_list_d 发布 dry-run 通过并已回滚：{output}")
    print(
        f"  raw={receipt['raw_rows']} / "
        f"partitions={receipt['partition_rows']} / runs=1"
    )


if __name__ == "__main__":
    main()
