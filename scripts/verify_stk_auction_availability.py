"""Independent read-only verifier for the stk_auction availability backfill.

Recomputes per-row expectations from the backup CSV and the live table without
trusting any manifest claim. Design basis:
docs/STK_AUCTION_AVAILABILITY_BACKFILL_DESIGN.md §8.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from runtime import required_setting
from stk_auction_availability import (
    AVAILABLE_AT_TZ,
    RAW_TABLE,
    RUN_TABLE,
    expected_available_at,
    publication_script_hashes,
    read_verified_plan,
    require_clean_git,
    verify_backup,
)


BACKUP_KEY_INDEX = 0  # trade_date
BACKUP_TS_INDEX = 1  # ts_code
BACKUP_HASH_INDEX = 6  # source_row_hash


def verify_run(
    plan: dict,
    backup: dict,
    run_id: str,
    engine,
    manifest_path: Path,
) -> dict[str, int]:
    expected_rows = int(plan["raw_rows"])
    csv_path = Path(backup["files"][RAW_TABLE]["file"])
    if not csv_path.is_absolute():
        csv_path = manifest_path.parent / csv_path
    results: dict[str, int] = {"rows": 0, "keys": 0, "hash_matches": 0}

    with engine.connect() as conn:
        with conn.begin():
            readonly = str(conn.execute(text(
                "SELECT current_setting('transaction_read_only')"
            )).scalar_one())
            if readonly != "on":
                raise RuntimeError("验收必须在只读事务中执行")

            run_row = conn.execute(text(f"""
                SELECT status, written_row_count, source_endpoint, run_mode
                FROM {RUN_TABLE} WHERE run_id = CAST(:run_id AS uuid)
            """), {"run_id": run_id}).one_or_none()
            if run_row is None or (
                str(run_row[0]) != "published"
                or int(run_row[1]) != expected_rows
                or str(run_row[2]) != "stk_auction"
                or str(run_row[3]) != "backfill"
            ):
                raise RuntimeError("运行台账与计划无法勾稽")

            db_iter = conn.execution_options(stream_results=True).execute(text(f"""
                SELECT trade_date, ts_code, source_row_hash,
                       availability_quality, available_at
                FROM {RAW_TABLE}
                ORDER BY trade_date, ts_code
            """))

            with gzip.open(csv_path, "rt", encoding="utf-8", newline="") as stream:
                reader = csv.reader(stream)
                header = next(reader, None)
                if header != backup["files"][RAW_TABLE]["columns"]:
                    raise RuntimeError("备份 CSV 表头与清单不一致")
                rows = 0
                for db_row in db_iter:
                    try:
                        csv_row = next(reader)
                    except StopIteration:
                        raise RuntimeError("备份 CSV 行数少于库表")
                    if (
                        str(db_row[0]) != csv_row[BACKUP_KEY_INDEX]
                        or str(db_row[1]) != csv_row[BACKUP_TS_INDEX]
                    ):
                        raise RuntimeError(
                            f"库表与备份业务键顺序不一致: {db_row[0]}/{db_row[1]}"
                        )
                    if str(db_row[2]) != csv_row[BACKUP_HASH_INDEX]:
                        raise RuntimeError(
                            f"source_row_hash 与备份不一致: {db_row[0]}/{db_row[1]}"
                        )
                    if str(db_row[3]) != "documented":
                        raise RuntimeError(
                            f"availability_quality 非 documented: {db_row[0]}/{db_row[1]}"
                        )
                    want = expected_available_at(str(db_row[0]))
                    if db_row[4] is None or db_row[4] != want:
                        raise RuntimeError(
                            f"available_at 与规则不一致: {db_row[0]}/{db_row[1]} "
                            f"got={db_row[4]} want={want}"
                        )
                    rows += 1
                    results["hash_matches"] += 1
                if next(reader, None) is not None:
                    raise RuntimeError("备份 CSV 行数多于库表")
            results["rows"] = rows
            results["keys"] = rows

            mismatch = int(conn.execute(text(f"""
                SELECT count(*) FROM {RAW_TABLE}
                WHERE availability_quality <> 'documented'
                   OR available_at IS NULL
            """)).scalar_one())
            if mismatch:
                raise RuntimeError(f"存在 {mismatch} 行未回填或 available_at 为空")
    return results


def main() -> None:
    parser = argparse.ArgumentParser(
        description="独立只读验收 stk_auction 竞价 available_at 回填；数据库写入 0"
    )
    parser.add_argument("plan_json", type=Path)
    parser.add_argument("backup_manifest", type=Path)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()

    plan, plan_sha = read_verified_plan(args.plan_json)
    backup, backup_sha = verify_backup(
        args.backup_manifest, plan=plan, plan_sha256=plan_sha
    )
    require_clean_git(str(plan["publication_git_commit"]))
    if publication_script_hashes() != plan["script_sha256"]:
        raise RuntimeError("发布脚本在计划生成后发生变化")

    read_only_url = make_url(required_setting("STOCK_DB_URL")).set(
        database=plan["target_database"]
    )
    engine = create_engine(
        read_only_url,
        connect_args={"options": "-c default_transaction_read_only=on"},
        pool_pre_ping=True,
    )
    results = verify_run(
        plan, backup, args.run_id, engine, args.backup_manifest.resolve()
    )

    print("stk_auction 竞价 available_at 回填独立只读验收通过")
    print(
        f"  run_id={args.run_id} / rows={results['rows']} / "
        f"keys={results['keys']} / hash_matches={results['hash_matches']}"
    )
    print(
        f"  available_at 规则={plan['available_at_time']} {AVAILABLE_AT_TZ} "
        f"/ quality=documented / 库表=backup 逐行一致"
    )
    print(f"  plan_sha256={plan_sha} / backup_sha256={backup_sha}")
    print("  数据库写入=0 / transaction_read_only=on")


if __name__ == "__main__":
    main()
