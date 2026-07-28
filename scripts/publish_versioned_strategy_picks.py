"""Publish audited recalculation results into the separate versioned table."""

from __future__ import annotations

import argparse
import hashlib
import json
import time
import uuid
from pathlib import Path

import pandas as pd
from sqlalchemy import inspect, text

from backfill_strategy_picks import (
    REPORT_SCRIPT,
    audited_dates,
    calculate_rows,
    existing_keys,
    file_sha256,
    git_state,
    load_main_force_cache,
)
from runtime import get_engine


def read_and_verify_manifest(path: Path) -> tuple[dict, pd.DataFrame, str]:
    metadata = json.loads(path.read_text(encoding="utf-8"))
    csv_path = path.parent / metadata["result_csv"]
    digest = file_sha256(csv_path)
    if digest != metadata["result_sha256"]:
        raise RuntimeError("dry-run CSV 的 SHA-256 与 JSON 不一致")
    frame = pd.read_csv(csv_path, dtype={"trade_date": str})
    if len(frame) != metadata["trade_dates"] or frame["trade_date"].duplicated().any():
        raise RuntimeError("dry-run 日期行数或唯一性异常")
    return metadata, frame, hashlib.sha256(path.read_bytes()).hexdigest()


def verify_backup(path: Path, start_date: str, end_date: str, expected_rows: int) -> None:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    data_path = path.parent / manifest["file"]
    if manifest["start_date"] != start_date or manifest["end_date"] != end_date:
        raise RuntimeError("备份日期范围与 dry-run 不一致")
    if int(manifest["row_count"]) != expected_rows:
        raise RuntimeError("备份行数与 dry-run 旧策略总数不一致")
    if file_sha256(data_path) != manifest["sha256"]:
        raise RuntimeError("策略备份 SHA-256 校验失败")


def main() -> None:
    parser = argparse.ArgumentParser(description="发布已审计的版本化策略结果")
    parser.add_argument("dry_run_json", type=Path)
    parser.add_argument("backup_manifest", type=Path)
    args = parser.parse_args()

    metadata, expected, dry_run_manifest_sha = read_and_verify_manifest(args.dry_run_json)
    start_date = metadata["start_date"]
    end_date = metadata["end_date"]
    strategy_version = file_sha256(REPORT_SCRIPT)
    if strategy_version != metadata["strategy_sha256"]:
        raise RuntimeError("当前策略文件与 dry-run 版本不一致")
    commit, dirty = git_state()
    if dirty:
        raise RuntimeError("工作树不干净，拒绝发布不可复现结果")
    verify_backup(args.backup_manifest, start_date, end_date, int(expected.old_count.sum()))

    engine = get_engine()
    all_frames = []
    started = time.monotonic()
    with engine.connect() as conn:
        transaction = conn.begin()
        conn.execute(text("SET TRANSACTION READ ONLY"))
        if not inspect(conn).has_table("strategy_picks_versioned"):
            raise RuntimeError("缺少 strategy_picks_versioned，请先执行迁移 006")
        dates = audited_dates(conn, start_date, end_date)
        old_keys_by_date = existing_keys(conn, dates)
        history, basic = load_main_force_cache(conn, dates[0], dates[-1])
        expected_by_date = expected.set_index("trade_date")
        for index, trade_date in enumerate(dates, start=1):
            rows, _, _, _, _ = calculate_rows(
                conn, trade_date, history, basic, quiet=True
            )
            new_keys = set(zip(rows["strategy_name"], rows["ts_code"]))
            old_keys = old_keys_by_date[trade_date]
            audit = expected_by_date.loc[trade_date]
            actual = (len(old_keys), len(new_keys), len(new_keys-old_keys), len(old_keys-new_keys))
            wanted = tuple(int(audit[name]) for name in ("old_count","new_count","added_count","removed_count"))
            if actual != wanted:
                raise RuntimeError(f"{trade_date} 与 dry-run 不一致: {actual} != {wanted}")
            all_frames.append(rows)
            print(f"[{index}/{len(dates)}] {trade_date}: verified {len(rows)}")
        transaction.rollback()

    result = pd.concat(all_frames, ignore_index=True)
    if result.duplicated(["trade_date","strategy_name","ts_code"]).any():
        raise RuntimeError("重算结果存在重复业务键")
    expected_total = int(expected.new_count.sum())
    if len(result) != expected_total:
        raise RuntimeError(f"总行数不一致: {len(result)} != {expected_total}")

    run_id = str(uuid.uuid4())
    result.insert(0, "run_id", run_id)
    result.insert(0, "strategy_version", strategy_version)
    with engine.begin() as conn:
        existing = conn.execute(text("SELECT count(*) FROM strategy_picks_versioned WHERE strategy_version=:version AND trade_date BETWEEN :start AND :end"), {"version": strategy_version, "start": start_date, "end": end_date}).scalar_one()
        if existing:
            raise RuntimeError(f"该版本和区间已存在 {existing} 行，拒绝覆盖")
        conn.execute(text("""
            INSERT INTO strategy_backfill_runs
            (run_id,strategy_version,code_commit,dry_run_commit,dry_run_manifest_sha256,
             start_date,end_date,trade_date_count,previous_pick_count,pick_count,added_count,removed_count)
            VALUES (:run_id,:version,:commit,:dry_commit,:manifest_sha,:start,:end,:dates,:old,:new,:added,:removed)
        """), {"run_id":run_id,"version":strategy_version,"commit":commit,
                 "dry_commit":metadata["git_commit"],"manifest_sha":dry_run_manifest_sha,
                 "start":start_date,"end":end_date,"dates":len(dates),
                 "old":int(expected.old_count.sum()),"new":expected_total,
                 "added":int(expected.added_count.sum()),"removed":int(expected.removed_count.sum())})
        result.to_sql("strategy_picks_versioned", conn, index=False, if_exists="append", method="multi", chunksize=1000)
        published = conn.execute(text("SELECT count(*) FROM strategy_picks_versioned WHERE run_id=:run_id"), {"run_id":run_id}).scalar_one()
        if int(published) != expected_total:
            raise RuntimeError("版本化写入后行数校验失败")
    engine.dispose()
    print(f"版本化发布完成：run_id={run_id}，{expected_total} 行，耗时 {(time.monotonic()-started)/60:.1f} 分钟")


if __name__ == "__main__":
    main()
