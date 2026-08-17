"""独立只读探测：校验某交易日 kpl_list 是否真的缺数据（源端 vs 库内）。

用法：venv/bin/python scripts/probe_kpl_list_gap.py 20260817
只读：Tushare 接口（交易日历 / kpl_list 五标签 / 同族接口）+ 库内 raw_kpl_list
最新日期查询；不写库、不产生 reports 产物。
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime

sys.path.insert(0, "scripts")

from runtime import get_engine, get_tushare_pro, validate_trade_date  # noqa: E402
from sqlalchemy import text  # noqa: E402

TAGS = ("涨停", "炸板", "跌停", "自然涨停", "竞价")
FIELDS = "ts_code,name,trade_date,tag,theme,status,lu_time,last_time,limit_order"


def main() -> None:
    parser = argparse.ArgumentParser(description="kpl_list 缺口独立探测（只读）")
    parser.add_argument("trade_date", help="交易日 YYYYMMDD")
    args = parser.parse_args()
    date = validate_trade_date(args.trade_date)

    pro = get_tushare_pro()

    print("== 1) 交易日历（前一交易日..目标日）==")
    try:
        cal = pro.trade_cal(
            exchange="SSE", start_date=date, end_date=date, is_open="1",
            fields="cal_date,is_open",
        )
        print("  目标日是否开盘交易日:",
              "是" if len(cal) and str(cal["cal_date"].iloc[0]) == date else "否")
    except Exception as exc:
        print(f"  异常: {type(exc).__name__}: {exc}")

    print(f"\n== 2) kpl_list {date}（五个标签）==")
    total = 0
    for tag in TAGS:
        try:
            frame = pro.kpl_list(trade_date=date, tag=tag, fields=FIELDS)
            print(f"  tag={tag}: rows={len(frame)}")
            total += len(frame)
        except Exception as exc:
            print(f"  tag={tag}: 异常 {type(exc).__name__}: {exc}")
    print(f"  合计: {total}")

    print("\n== 3) 开盘啦同族接口（当日）==")
    for name, fn in (
        ("kpl_concept_cons", lambda: pro.kpl_concept_cons(trade_date=date)),
        ("kpl_concept", lambda: pro.kpl_concept(trade_date=date)),
    ):
        try:
            frame = fn()
            print(f"  {name} rows={len(frame)}")
        except Exception as exc:
            print(f"  {name} 异常: {type(exc).__name__}: {exc}")

    print("\n== 4) 库内 raw_kpl_list ==")
    try:
        engine = get_engine()
        with engine.connect() as conn:
            latest = conn.execute(
                text("SELECT max(trade_date) FROM raw_kpl_list")).scalar_one()
            cnt = conn.execute(
                text("SELECT count(*) FROM raw_kpl_list WHERE trade_date=:d"),
                {"d": date}).scalar_one()
        print(f"  max(trade_date)={latest} / {date} 行数={cnt}")
    except Exception as exc:
        print(f"  库连接失败: {type(exc).__name__}: {str(exc)[:120]}")

    verdict = "目标日有数据" if total > 0 else (
        "确认源端缺数据（五标签全空）→ 按 docs/S2_6_RUN_DAILY_RUNBOOK.md §2.2.1 处理"
        if total == 0 else "部分标签有数据，需进一步核对")
    print(f"\n== 结论 ==\n  {verdict}")


if __name__ == "__main__":
    main()
