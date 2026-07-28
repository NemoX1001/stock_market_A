"""Read-only historical strategy recalculation and old/new key comparison."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import subprocess
import time
from contextlib import nullcontext, redirect_stdout
from datetime import datetime
from pathlib import Path

import pandas as pd
from sqlalchemy import bindparam, text

from export_report import (
    get_main_force_picks,
    get_strategy_picks,
    prepare_strategy_rows,
)
from runtime import PROJECT_ROOT, get_engine, validate_trade_date


REPORT_SCRIPT = PROJECT_ROOT / "scripts" / "export_report.py"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_state() -> tuple[str, bool]:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=PROJECT_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    dirty = bool(
        subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=PROJECT_ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    )
    return commit, dirty


def date_values(conn, sql: str, start_date: str, end_date: str) -> set[str]:
    return {
        str(value)
        for value in conn.execute(
            text(sql), {"start_date": start_date, "end_date": end_date}
        ).scalars()
    }


def audited_dates(conn, start_date: str, end_date: str) -> list[str]:
    dates = sorted(
        date_values(
            conn,
            """
            SELECT DISTINCT trade_date FROM daily_price
            WHERE trade_date BETWEEN :start_date AND :end_date
            """,
            start_date,
            end_date,
        )
    )
    if not dates:
        raise RuntimeError("指定区间没有 daily_price 交易日")

    coverage_queries = {
        "daily_basic": """
            SELECT DISTINCT trade_date FROM daily_basic
            WHERE trade_date BETWEEN :start_date AND :end_date
        """,
        "stock_moneyflow": """
            SELECT DISTINCT trade_date FROM stock_moneyflow
            WHERE trade_date BETWEEN :start_date AND :end_date
        """,
        "index_daily/000001.SH": """
            SELECT DISTINCT trade_date FROM index_daily
            WHERE trade_date BETWEEN :start_date AND :end_date
              AND ts_code = '000001.SH'
        """,
    }
    required = set(dates)
    for source_name, sql in coverage_queries.items():
        available = date_values(conn, sql, start_date, end_date)
        missing = sorted(required - available)
        if missing:
            raise RuntimeError(f"{source_name} 缺少日期: {missing}")
    return dates


def existing_keys(conn, dates: list[str]) -> dict[str, set[tuple[str, str]]]:
    statement = text(
        "SELECT trade_date, strategy_name, ts_code FROM strategy_picks "
        "WHERE trade_date IN :dates"
    ).bindparams(bindparam("dates", expanding=True))
    result = {date: set() for date in dates}
    for trade_date, strategy_name, ts_code in conn.execute(statement, {"dates": dates}):
        result[str(trade_date)].add((str(strategy_name), str(ts_code)))
    return result


def load_main_force_cache(conn, start_date: str, end_date: str):
    warmup_start = conn.execute(
        text(
            "SELECT DISTINCT trade_date FROM daily_price "
            "WHERE trade_date <= :start_date "
            "ORDER BY trade_date DESC OFFSET 400 LIMIT 1"
        ),
        {"start_date": start_date},
    ).scalar() or "20220101"
    print(f"预加载主力控盘行情缓存：{warmup_start}–{end_date}")
    history = pd.read_sql(
        text(
            """
            SELECT ts_code, trade_date, close, open, high, low, vol, pct_chg,
                   amount/100000 AS amount, up_limit
            FROM daily_price
            WHERE trade_date BETWEEN :warmup_start AND :end_date
            """
        ),
        conn,
        params={"warmup_start": warmup_start, "end_date": end_date},
    )
    if history.empty:
        raise RuntimeError("主力控盘历史行情缓存为空")
    history["trade_date"] = pd.to_datetime(history["trade_date"])
    history = history.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    basic_info = pd.read_sql(
        text("SELECT ts_code, name, industry, market FROM stock_basic"), conn
    )
    print(f"主力控盘缓存完成：行情 {len(history)} 行，基础信息 {len(basic_info)} 行")
    return history, basic_info


def calculate_rows(
    conn,
    trade_date: str,
    main_force_history=None,
    basic_info_frame=None,
    quiet: bool = False,
) -> tuple[pd.DataFrame, int, int, float, float]:
    captured = io.StringIO()
    output_context = redirect_stdout(captured) if quiet else nullcontext()
    try:
        with output_context:
            ordinary_started = time.monotonic()
            ordinary = get_strategy_picks(conn, trade_date)
            ordinary_seconds = time.monotonic() - ordinary_started
            main_force_started = time.monotonic()
            main_force = get_main_force_picks(
                conn,
                trade_date,
                history_frame=main_force_history,
                basic_info_frame=basic_info_frame,
            )
            main_force_seconds = time.monotonic() - main_force_started
    except Exception:
        if quiet:
            print(captured.getvalue(), end="")
        raise
    frames = [ordinary]
    if not main_force.empty:
        main_force = main_force.copy()
        main_force["战法"] = "👹 主力控盘"
        frames.append(main_force)
    combined = pd.concat(frames, ignore_index=True, sort=False)
    rows = prepare_strategy_rows(trade_date, combined)
    return (
        rows,
        len(prepare_strategy_rows(trade_date, ordinary)),
        len(main_force),
        ordinary_seconds,
        main_force_seconds,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="只读重算历史策略并比较新旧业务键；不会修改 strategy_picks"
    )
    parser.add_argument("start_date", help="开始日期 YYYYMMDD")
    parser.add_argument("end_date", nargs="?", help="结束日期 YYYYMMDD")
    parser.add_argument("--output", type=Path, help="结果 CSV 路径")
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="隐藏底层策略明细，只输出逐日汇总；异常时仍回放明细",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    start_date = validate_trade_date(args.start_date)
    end_date = validate_trade_date(args.end_date or args.start_date)
    if start_date > end_date:
        raise ValueError("开始日期不能晚于结束日期")

    commit, dirty = git_state()
    strategy_hash = file_sha256(REPORT_SCRIPT)
    output = args.output or (
        PROJECT_ROOT
        / "reports"
        / f"strategy_backfill_dry_run_{start_date}_{end_date}.csv"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    partial_output = output.with_suffix(output.suffix + ".partial")

    engine = get_engine()
    results = []
    started_at = datetime.now().astimezone()
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            conn.execute(text("SET TRANSACTION READ ONLY"))
            dates = audited_dates(conn, start_date, end_date)
            old_keys_by_date = existing_keys(conn, dates)
            cache_started = time.monotonic()
            if len(dates) > 1:
                main_force_history, basic_info_frame = load_main_force_cache(
                    conn, dates[0], dates[-1]
                )
                cache_enabled = True
            else:
                main_force_history = None
                basic_info_frame = None
                cache_enabled = False
            cache_load_seconds = time.monotonic() - cache_started
            print(
                f"只读回补 dry-run：{len(dates)} 个交易日，Git {commit[:12]}",
                f"({'dirty' if dirty else 'clean'})",
            )

            for index, trade_date in enumerate(dates, start=1):
                began = time.monotonic()
                (
                    rows,
                    ordinary_count,
                    main_force_count,
                    ordinary_seconds,
                    main_force_seconds,
                ) = calculate_rows(
                    conn,
                    trade_date,
                    main_force_history=main_force_history,
                    basic_info_frame=basic_info_frame,
                    quiet=args.quiet,
                )
                new_keys = set(zip(rows["strategy_name"], rows["ts_code"]))
                old_keys = old_keys_by_date[trade_date]
                result = {
                    "trade_date": trade_date,
                    "old_count": len(old_keys),
                    "new_count": len(new_keys),
                    "added_count": len(new_keys - old_keys),
                    "removed_count": len(old_keys - new_keys),
                    "unchanged_count": len(new_keys & old_keys),
                    "ordinary_count": ordinary_count,
                    "main_force_count": main_force_count,
                    "ordinary_seconds": round(ordinary_seconds, 3),
                    "main_force_seconds": round(main_force_seconds, 3),
                    "elapsed_seconds": round(time.monotonic() - began, 3),
                }
                results.append(result)
                pd.DataFrame(results).to_csv(partial_output, index=False)
                print(
                    f"[{index}/{len(dates)}] {trade_date}: "
                    f"{result['old_count']} -> {result['new_count']}，"
                    f"+{result['added_count']} / -{result['removed_count']}，"
                    f"{result['elapsed_seconds']:.1f}s"
                )
            transaction.rollback()
    finally:
        engine.dispose()

    partial_output.replace(output)
    metadata = {
        "mode": "read_only_dry_run",
        "start_date": start_date,
        "end_date": end_date,
        "generated_at": datetime.now().astimezone().isoformat(),
        "started_at": started_at.isoformat(),
        "git_commit": commit,
        "git_dirty": dirty,
        "strategy_file": str(REPORT_SCRIPT.relative_to(PROJECT_ROOT)),
        "strategy_sha256": strategy_hash,
        "main_force_cache_enabled": cache_enabled,
        "main_force_cache_load_seconds": round(cache_load_seconds, 3),
        "trade_dates": len(results),
        "old_count": sum(row["old_count"] for row in results),
        "new_count": sum(row["new_count"] for row in results),
        "added_count": sum(row["added_count"] for row in results),
        "removed_count": sum(row["removed_count"] for row in results),
        "result_csv": output.name,
        "result_sha256": file_sha256(output),
    }
    metadata_path = output.with_suffix(".json")
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"dry-run 完成：{output}")
    print(f"版本与汇总：{metadata_path}")


if __name__ == "__main__":
    main()
