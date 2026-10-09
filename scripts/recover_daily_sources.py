"""Recover missing daily sources and rebuild artifacts after they become available."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from daily_four_sources import default_runner, run_four_sources
from limit_list_d_publication import engine_for_database
from report_quality import missing_daily_sources
from runtime import PROJECT_ROOT, validate_trade_date
from pipeline_run import RunJournal


RUNNING_RECORD_FILES = (
    "m6/daily_log.csv", "m6/trades.csv",
    "s26/daily_log.csv", "s26/trades.csv",
    "s27/daily_log.csv", "s27/trades.csv",
)


def rebuild_artifacts(trade_date: str) -> None:
    commands = (
        ["export_report.py", trade_date],
        ["generate_ai_prompt.py", trade_date],
        ["run_strategy_daily_flow.py", "--date", trade_date],
        ["validate_daily_artifacts.py", "--date", trade_date],
    )
    for args in commands:
        command = [sys.executable, str(PROJECT_ROOT / "scripts" / args[0]), *args[1:]]
        print(f"🚀 恢复后重建: {' '.join(args)}")
        subprocess.run(command, cwd=PROJECT_ROOT, check=True)


def _recover(
    trade_date: str, database: str, retries: int, retry_delay: float,
    journal,
) -> int:
    engine = engine_for_database(database)
    before = missing_daily_sources(engine, trade_date)
    journal.payload["missing_sources"] = before
    journal.payload["artifacts_status"] = "rebuilding" if not before else "stale"
    journal._write()
    if not before:
        print("✅ 四源已经齐全，直接重建正式报表与三线。")
        rebuild_artifacts(trade_date)
        return 0

    previous = os.environ.get("STOCK_REPRO_ALLOWED_DIRTY_PATHS")
    os.environ["STOCK_REPRO_ALLOWED_DIRTY_PATHS"] = ",".join(
        RUNNING_RECORD_FILES
    )
    try:
        statuses = run_four_sources(
            trade_date, database, runner=default_runner, engine=engine,
            kpl_retries=retries, retry_delay_seconds=retry_delay,
        )
    finally:
        if previous is None:
            os.environ.pop("STOCK_REPRO_ALLOWED_DIRTY_PATHS", None)
        else:
            os.environ["STOCK_REPRO_ALLOWED_DIRTY_PATHS"] = previous
    for item in statuses:
        journal.record_source(item)
        print(f"{item['source']}: {item['status']} - {item['detail']}")

    remaining = missing_daily_sources(engine, trade_date)
    journal.payload["missing_sources"] = remaining
    if remaining:
        print(f"⚠️ 仍缺数据源: {', '.join(remaining)}；保留降级产物，不重建正式版。")
        return 2
    rebuild_artifacts(trade_date)
    print("✅ 数据源已恢复，正式复盘、AI 提示词和三线工作簿已重建。")
    return 0


def recover(trade_date: str, database: str, retries: int, retry_delay: float) -> int:
    trade_date = validate_trade_date(trade_date)
    prior = sorted((PROJECT_ROOT / "reports" / "runs").glob(
        f"daily_{trade_date}_*.json"), key=lambda path: path.stat().st_mtime)
    journal = RunJournal(PROJECT_ROOT, trade_date, database)
    journal.payload["kind"] = "source_recovery"
    journal.payload["related_runs"] = [path.name for path in prior]
    journal.payload["artifacts_status"] = "unverified"
    timer = journal.time_step("recover_sources_and_rebuild_artifacts")
    try:
        code = _recover(trade_date, database, retries, retry_delay, journal)
    except BaseException as exc:
        timer.finish("failed", type(exc).__name__)
        journal.payload["artifacts_status"] = "unverified"
        journal.finalize("interrupted" if isinstance(exc, KeyboardInterrupt) else "failed",
                         journal.payload["missing_sources"])
        raise
    timer.finish("success" if code == 0 else "partial")
    journal.payload["artifacts_status"] = "validated" if code == 0 else "stale"
    journal.finalize("success" if code == 0 else "partial",
                     journal.payload["missing_sources"])
    return code


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("trade_date", type=validate_trade_date)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--retry-delay", type=float, default=30)
    args = parser.parse_args()
    return recover(args.trade_date, args.database, args.retries, args.retry_delay)


if __name__ == "__main__":
    raise SystemExit(main())
