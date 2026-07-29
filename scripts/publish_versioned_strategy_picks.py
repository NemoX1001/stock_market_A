"""Publish audited recalculation results into the separate versioned table."""

from __future__ import annotations

import argparse
import csv
import gzip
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
    required_metadata = {
        "result_csv", "result_sha256", "trade_dates", "start_date", "end_date",
        "old_count", "new_count", "added_count", "removed_count",
        "strategy_sha256", "git_commit", "git_dirty",
    }
    missing_metadata = sorted(required_metadata - set(metadata))
    if missing_metadata:
        raise RuntimeError(f"dry-run JSON 缺少字段: {missing_metadata}")
    if metadata["git_dirty"]:
        raise RuntimeError("dry-run 来自不干净工作树，拒绝发布")
    csv_path = path.parent / metadata["result_csv"]
    digest = file_sha256(csv_path)
    if digest != metadata["result_sha256"]:
        raise RuntimeError("dry-run CSV 的 SHA-256 与 JSON 不一致")
    frame = pd.read_csv(csv_path, dtype={"trade_date": str})
    required_columns = {
        "trade_date", "old_count", "new_count", "added_count", "removed_count"
    }
    missing_columns = sorted(required_columns - set(frame.columns))
    if missing_columns:
        raise RuntimeError(f"dry-run CSV 缺少字段: {missing_columns}")
    if len(frame) != metadata["trade_dates"] or frame["trade_date"].duplicated().any():
        raise RuntimeError("dry-run 日期行数或唯一性异常")
    if frame.empty or frame["trade_date"].min() != metadata["start_date"] or frame["trade_date"].max() != metadata["end_date"]:
        raise RuntimeError("dry-run 日期范围与 JSON 不一致")
    for column, metadata_key in (
        ("old_count", "old_count"),
        ("new_count", "new_count"),
        ("added_count", "added_count"),
        ("removed_count", "removed_count"),
    ):
        if (frame[column] < 0).any() or int(frame[column].sum()) != int(metadata[metadata_key]):
            raise RuntimeError(f"dry-run {column} 汇总与 JSON 不一致")
    reconciled = frame["old_count"] + frame["added_count"] - frame["removed_count"]
    if not frame["new_count"].equals(reconciled):
        raise RuntimeError("dry-run 每日新旧数量无法勾稽")
    return metadata, frame, hashlib.sha256(path.read_bytes()).hexdigest()


def verify_backup(
    path: Path,
    start_date: str,
    end_date: str,
    expected_rows: int,
    expected_dates: int,
) -> dict:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    data_path = path.parent / manifest["file"]
    if manifest["start_date"] != start_date or manifest["end_date"] != end_date:
        raise RuntimeError("备份日期范围与 dry-run 不一致")
    if int(manifest["row_count"]) != expected_rows:
        raise RuntimeError("备份行数与 dry-run 旧策略总数不一致")
    if int(manifest["trade_date_count"]) != expected_dates:
        raise RuntimeError("备份交易日数与 dry-run 不一致")
    if file_sha256(data_path) != manifest["sha256"]:
        raise RuntimeError("策略备份 SHA-256 校验失败")
    with gzip.open(data_path, "rt", encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream)
        header = next(reader, None)
        row_count = sum(1 for _ in reader)
    if header != ["trade_date", "strategy_name", "ts_code", "stock_name", "buy_price"]:
        raise RuntimeError("策略备份 CSV 表头异常")
    if row_count != expected_rows:
        raise RuntimeError("策略备份实际行数与清单不一致")
    return manifest


def ensure_version_range_is_empty(existing_rows: int) -> None:
    if existing_rows:
        raise RuntimeError(f"该版本和区间已存在 {existing_rows} 行，拒绝覆盖")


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
    backup = verify_backup(
        args.backup_manifest,
        start_date,
        end_date,
        int(expected.old_count.sum()),
        int(metadata["trade_dates"]),
    )

    engine = get_engine()
    all_frames = []
    started = time.monotonic()
    with engine.connect() as conn:
        transaction = conn.begin()
        conn.execute(text("SET TRANSACTION READ ONLY"))
        if not inspect(conn).has_table("strategy_picks_versioned"):
            raise RuntimeError("缺少 strategy_picks_versioned，请先执行迁移 006")
        database = conn.execute(text("SELECT current_database()" )).scalar_one()
        if backup.get("database") != database:
            raise RuntimeError("策略备份数据库名与发布目标不一致")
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
        ensure_version_range_is_empty(int(existing))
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
