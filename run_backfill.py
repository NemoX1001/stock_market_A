"""Run the canonical daily pipeline for one or more historical trading days."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from scripts.runtime import get_tushare_pro, validate_trade_date


PROJECT_ROOT = Path(__file__).resolve().parent


def trading_dates(start_date: str, end_date: str) -> list[str]:
    start_date = validate_trade_date(start_date)
    end_date = validate_trade_date(end_date)
    if start_date > end_date:
        raise ValueError("开始日期不能晚于结束日期")
    calendar = get_tushare_pro().trade_cal(
        exchange="SSE", start_date=start_date, end_date=end_date, is_open="1"
    )
    return sorted(calendar["cal_date"].astype(str).tolist())


def main() -> None:
    if len(sys.argv) not in (2, 3):
        raise SystemExit("用法: python run_backfill.py START_DATE [END_DATE]")
    start_date = sys.argv[1]
    end_date = sys.argv[2] if len(sys.argv) == 3 else start_date
    dates = trading_dates(start_date, end_date)
    if not dates:
        print("指定区间没有交易日")
        return

    for index, trade_date in enumerate(dates, start=1):
        print(f"\n[{index}/{len(dates)}] 回溯交易日 {trade_date}")
        subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "run_daily.py"), trade_date],
            cwd=PROJECT_ROOT,
            check=True,
        )


if __name__ == "__main__":
    main()
