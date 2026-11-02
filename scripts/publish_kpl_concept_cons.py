"""Publish a hash-verified kpl_concept_cons dry-run into the isolated raw tables."""

from __future__ import annotations

import argparse
import gzip
import json
import uuid
from datetime import datetime
from pathlib import Path

from sqlalchemy import text

from backfill_kpl_concept_cons_dry_run import SOURCE_FIELDS
from kpl_concept_cons_publication import (
    AVAILABILITY_QUALITY,
    HISTORY_QUALITY,
    RAW_TABLE,
    atomic_write_json,
    engine_for_database,
    read_plan,
    receipt_path,
    require_initial_target_empty,
    target_state,
    verify_backup,
)


LOCK_NAME = "stock_data:kpl_concept_cons_publication"
QUOTED_COLUMNS = [f'"{name}"' for name in SOURCE_FIELDS]
QUOTED_COLUMNS.append('"source_row_hash"')
COLUMN_SQL = ", ".join(QUOTED_COLUMNS)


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


def _copy_partitions(cursor, run_dir: Path, partitions: list[dict]) -> None:
    cursor.execute(
        f"CREATE TEMP TABLE kpl_concept_stage ON COMMIT DROP AS "
        f"SELECT {COLUMN_SQL} FROM {RAW_TABLE} WITH NO DATA"
    )
    copy_sql = (
        f"COPY kpl_concept_stage ({COLUMN_SQL}) FROM STDIN "
        "WITH (FORMAT CSV, HEADER TRUE, NULL '')"
    )
    partition_dir = run_dir / "partitions"
    for item in partitions:
        path = partition_dir / str(item["file"])
        with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
            cursor.copy_expert(copy_sql, stream)


def _load_partition_metadata(cursor, run_id: str, partitions: list[dict]) -> None:
    cursor.execute("""
        CREATE TEMP TABLE kpl_concept_partition_stage (
            partition_id UUID PRIMARY KEY,
            trade_date VARCHAR(8) UNIQUE NOT NULL,
            request_parameters_sha256 CHAR(64) NOT NULL,
            row_count INTEGER NOT NULL,
            empty BOOLEAN NOT NULL,
            retry_count INTEGER NOT NULL,
            partition_sha256 CHAR(64) NOT NULL,
            fetched_at TIMESTAMPTZ NOT NULL
        ) ON COMMIT DROP
    """)
    namespace = uuid.UUID(run_id)
    rows = [
        (
            str(uuid.uuid5(namespace, str(item["trade_date"]))),
            str(item["trade_date"]),
            str(item["request_parameters_sha256"]),
            int(item["rows"]),
            bool(item["empty"]),
            0,
            str(item["file_sha256"]),
            str(item["fetched_at"]),
        )
        for item in partitions
    ]
    cursor.executemany(
        """
        INSERT INTO kpl_concept_partition_stage
        (partition_id, trade_date, request_parameters_sha256, row_count,
         empty, retry_count, partition_sha256, fetched_at)
        VALUES (%s::uuid, %s, %s, %s, %s, %s, %s, %s::timestamptz)
        """,
        rows,
    )


def _validate_staging(
    conn, expected_rows: int, expected_dates: int, expected_empty: int,
) -> None:
    row = conn.execute(text("""
        SELECT count(*)::bigint,
               count(DISTINCT trade_date)::bigint,
               count(DISTINCT (trade_date, ts_code, con_code))::bigint,
               count(*) FILTER (WHERE source_row_hash !~ '^[0-9a-f]{64}$')::bigint
        FROM kpl_concept_stage
    """)).one()
    actual = tuple(int(value) for value in row)
    wanted = (expected_rows, expected_dates, expected_rows, 0)
    if actual != wanted:
        raise RuntimeError(f"暂存数据验收失败: {actual} != {wanted}")
    mismatch = int(conn.execute(text("""
        SELECT count(*)
        FROM (
            SELECT trade_date, count(*)::integer AS row_count
            FROM kpl_concept_stage GROUP BY trade_date
        ) AS actual
        FULL JOIN kpl_concept_partition_stage AS expected USING (trade_date)
        WHERE COALESCE(actual.row_count, 0) IS DISTINCT FROM expected.row_count
          OR expected.empty <> (COALESCE(actual.row_count, 0) = 0)
    """)).scalar_one())
    if mismatch:
        raise RuntimeError(f"暂存数据有 {mismatch} 个交易日与侧车行数/空标记不一致")
    empty_staged = int(conn.execute(text("""
        SELECT count(*) FROM kpl_concept_partition_stage WHERE empty
    """)).scalar_one())
    if empty_staged != expected_empty:
        raise RuntimeError(
            f"空日分区数 {empty_staged} 与计划 {expected_empty} 不一致"
        )


def _insert_publication(
    conn,
    *,
    plan: dict,
    plan_sha: str,
    backup_sha: str,
    partitions: list[dict],
    publisher_script: str = "scripts/publish_kpl_concept_cons.py",
    source_parameters_extra: dict | None = None,
    quality_summary_extra: dict | None = None,
) -> None:
    run_id = plan["publication_run_id"]
    now = datetime.now().astimezone()
    published_count = sum(1 for item in partitions if not bool(item["empty"]))
    empty_count = int(plan["empty_partition_count"])
    source_parameters = {
        "dry_run_manifest_sha256": plan["dry_run_manifest_sha256"],
        "dry_run_summary_sha256": plan["dry_run_summary_sha256"],
        "dry_run_git_commit": plan["dry_run_git_commit"],
        "plan_sha256": plan_sha,
        "backup_manifest_sha256": backup_sha,
    }
    quality_summary = {
        "trade_dates": plan["trade_dates"],
        "unique_keys": plan["unique_keys"],
        "history_quality": HISTORY_QUALITY,
        "empty_partition_count": empty_count,
        "all_partition_and_row_hashes_verified": True,
    }
    for target, extra in ((source_parameters, source_parameters_extra),
                          (quality_summary, quality_summary_extra)):
        if extra:
            if set(target) & set(extra):
                raise ValueError("provenance extension overwrites reserved fields")
            target.update(extra)
    conn.execute(text("""
        INSERT INTO limit_event_ingest_runs
        (run_id, run_mode, source_endpoint, status, start_date, end_date,
         code_commit, git_dirty, script_sha256, manifest_sha256,
         source_parameters, quality_summary, request_count,
         received_row_count, written_row_count, published_partition_count,
         empty_partition_count, failed_partition_count, started_at)
        VALUES
        (CAST(:run_id AS uuid), 'backfill', 'kpl_concept_cons', 'running',
         :start_date, :end_date, :code_commit, false, :script_sha, :manifest_sha,
         CAST(:source_parameters AS jsonb), CAST(:quality_summary AS jsonb),
         :request_count, :received_rows, 0, 0, 0, 0, :started_at)
    """), {
        "run_id": run_id,
        "start_date": plan["start_date"],
        "end_date": plan["end_date"],
        "code_commit": plan["publication_git_commit"],
        "script_sha": plan["script_sha256"][publisher_script],
        "manifest_sha": plan["dry_run_manifest_sha256"],
        "source_parameters": json.dumps(source_parameters, ensure_ascii=False),
        "quality_summary": json.dumps(quality_summary, ensure_ascii=False),
        "request_count": int(plan["session_request_count"]),
        "received_rows": int(plan["raw_rows"]),
        "started_at": now,
    })

    source_sql = ", ".join(f"s.\"{name}\"" for name in SOURCE_FIELDS)
    target_sql = ", ".join(f"\"{name}\"" for name in SOURCE_FIELDS)
    conn.execute(text(f"""
        INSERT INTO {RAW_TABLE}
        ({target_sql}, ingest_run_id, fetched_at, available_at,
         availability_quality, history_quality, source_endpoint, source_row_hash)
        SELECT {source_sql}, CAST(:run_id AS uuid), p.fetched_at, NULL,
               :availability_quality, :history_quality, 'kpl_concept_cons',
               s.source_row_hash
        FROM kpl_concept_stage AS s
        JOIN kpl_concept_partition_stage AS p USING (trade_date)
    """), {
        "run_id": run_id,
        "availability_quality": AVAILABILITY_QUALITY,
        "history_quality": HISTORY_QUALITY,
    })

    conn.execute(text("""
        INSERT INTO limit_event_partitions
        (partition_id, run_id, source_endpoint, trade_date, partition_key,
         status, request_parameters_sha256, raw_row_count,
         validated_row_count, hit_source_limit, retry_count,
         previous_partition_sha256, partition_sha256, started_at, completed_at)
        SELECT partition_id, CAST(:run_id AS uuid), 'kpl_concept_cons', trade_date,
               'all_concepts',
               CASE WHEN empty THEN 'empty' ELSE 'published' END,
               request_parameters_sha256, row_count, row_count, false,
               retry_count, NULL, partition_sha256, fetched_at, fetched_at
        FROM kpl_concept_partition_stage
        ORDER BY trade_date
    """), {"run_id": run_id})

    raw_count = int(conn.execute(text(
        "SELECT count(*) FROM raw_kpl_concept_cons "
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
            published_partition_count=:published_count,
            empty_partition_count=:empty_count, completed_at=:completed_at
        WHERE run_id=CAST(:run_id AS uuid) AND status='running'
    """), {
        "run_id": run_id,
        "raw_rows": raw_count,
        "published_count": published_count,
        "empty_count": empty_count,
        "completed_at": datetime.now().astimezone(),
    })
    run_row = conn.execute(text("""
        SELECT status, written_row_count, published_partition_count,
               empty_partition_count
        FROM limit_event_ingest_runs WHERE run_id=CAST(:run_id AS uuid)
    """), {"run_id": run_id}).one()
    if (
        str(run_row[0]), int(run_row[1]), int(run_row[2]), int(run_row[3])
    ) != (
        "published", int(plan["raw_rows"]), published_count, empty_count
    ):
        raise RuntimeError("运行台账发布后无法与计划勾稽")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="将已审计 kpl_concept_cons dry-run 发布到隔离原始表；默认整事务回滚"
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
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:name))"), {"name": LOCK_NAME})
        database = str(conn.execute(text("SELECT current_database()" )).scalar_one())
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
        _validate_staging(
            conn,
            int(plan["raw_rows"]),
            int(plan["trade_dates"]) - int(plan["empty_partition_count"]),
            int(plan["empty_partition_count"]),
        )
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
        "mode": "kpl_concept_cons_publication_receipt",
        "status": "published" if committed else "dry_run_rolled_back",
        "created_at": datetime.now().astimezone().isoformat(),
        "target_database": plan["target_database"],
        "publication_run_id": plan["publication_run_id"],
        "start_date": plan["start_date"],
        "end_date": plan["end_date"],
        "raw_rows": int(plan["raw_rows"]),
        "partition_rows": int(plan["trade_dates"]),
        "empty_partition_count": int(plan["empty_partition_count"]),
        "run_rows": 1,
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
        "kpl_concept_cons_publication",
        plan["target_database"],
        plan["publication_run_id"],
    )
    atomic_write_json(output, receipt)
    if committed:
        print(f"kpl_concept_cons 发布完成：{output}")
    else:
        print(f"kpl_concept_cons 发布 dry-run 通过并已回滚：{output}")
    print(
        f"  raw={receipt['raw_rows']} / partitions={receipt['partition_rows']} / runs=1"
    )


if __name__ == "__main__":
    main()
