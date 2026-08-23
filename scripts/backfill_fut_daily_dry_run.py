#!/usr/bin/env python3
"""backfill_fut_daily_dry_run.py — 沪金/沪铜主力连续日线补数（默认 dry-run 0 写库）。

背景：趋势/主升浪线需商品周期真值（金/铜价）作共振过滤，但库内无期货表。
本工具按 tushare `fut_daily` 接口拉取主力连续（默认 AU.SHF/CU.SHF），
默认 dry-run 只读，`--apply` 才写入（`ON CONFLICT (ts_code, trade_date)
DO NOTHING`，幂等只补缺不覆盖）。建表见 `sql/migrations/009_create_fut_daily.sql`
（须先执行迁移，dry-run 也要读 `fut_daily` 做重叠分析）。

设计：
- 按年分块拉取，逐块校验（字段/代码/日期/区间/去重）。
- 与库内已有行做三分类重叠分析（新补 / 已存在 / 库有源缺）。
- 运行 JSON 落盘 reports/（0600），记录 code_commit/请求数/行数。

用法：
  venv/bin/python scripts/backfill_fut_daily_dry_run.py --database stock_db
  venv/bin/python scripts/backfill_fut_daily_dry_run.py --database stock_db \
    --apply --start-date 20100101 --end-date 20260818
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backfill_index_daily_dry_run import (  # noqa: E402
    analyze_overlap,
    chunk_years,
    latest_stored_trade_date,
)
from probe_limit_event_sources import ApiReader, git_state  # noqa: E402
from runtime import PROJECT_ROOT, get_tushare_pro, validate_trade_date  # noqa: E402
from stk_auction_availability import engine_for_database  # noqa: E402

FUT_FIELDS = [
    "ts_code", "trade_date", "pre_close", "pre_settle", "open", "high", "low",
    "close", "settle", "change1", "change2", "vol", "amount", "oi", "oi_chg",
]
DEFAULT_CODES = ["AU.SHF", "CU.SHF"]
DEFAULT_START_DATE = "20100101"
DEFAULT_REQUESTS_PER_MINUTE = 60
DEFAULT_REQUEST_BUDGET = 200
DEFAULT_MAX_ATTEMPTS = 3
DATE_PATTERN = r"^\d{8}$"


# ---------------------------------------------------------------------------
# 纯函数（可离线测试）
# ---------------------------------------------------------------------------

def validate_fut_frame(
    frame: pd.DataFrame, *, ts_code: str, start_date: str, end_date: str,
) -> pd.DataFrame:
    """校验单块 fut_daily 返回：字段、业务键、日期格式与区间、去重。"""
    if frame.empty:
        return pd.DataFrame(columns=FUT_FIELDS)
    missing = sorted(set(FUT_FIELDS) - set(frame.columns))
    if missing:
        raise RuntimeError(f"fut_daily 缺少字段: {missing}")
    result = frame[FUT_FIELDS].copy()
    result["ts_code"] = result["ts_code"].astype(str)
    result["trade_date"] = result["trade_date"].astype(str)
    bad_code = set(result["ts_code"]) - {ts_code}
    if bad_code:
        raise RuntimeError(f"fut_daily 返回非目标合约代码: {sorted(bad_code)[:5]}")
    if result["trade_date"].str.match(DATE_PATTERN).eq(False).any():
        raise RuntimeError("fut_daily 存在非法 trade_date（须 YYYYMMDD）")
    out_of_range = result[
        (result["trade_date"] < start_date) | (result["trade_date"] > end_date)
    ]
    if not out_of_range.empty:
        raise RuntimeError(
            f"fut_daily 存在区间外日期: {sorted(out_of_range['trade_date'].unique())[:5]}"
        )
    dup = result.duplicated(subset=["ts_code", "trade_date"])
    if dup.any():
        raise RuntimeError(
            f"fut_daily 存在重复业务键: {result.loc[dup, 'trade_date'].tolist()[:5]}"
        )
    return result


def validate_parameters(
    *, requests_per_minute: int, request_budget: int, max_attempts: int,
) -> None:
    if not 1 <= requests_per_minute <= 200:
        raise ValueError("requests_per_minute 必须在 1–200 之间")
    if request_budget < 2:
        raise ValueError("request_budget 至少覆盖 1 个合约 1 块")
    if max_attempts <= 0:
        raise ValueError("max_attempts 必须大于 0")


# ---------------------------------------------------------------------------
# 只读 / 写入
# ---------------------------------------------------------------------------

def read_only_conn(database: str) -> Any:
    conn = engine_for_database(database).connect()
    conn.exec_driver_sql("SET default_transaction_read_only = on")
    return conn


def fetch_fut_history(
    pro, reader: ApiReader, ts_code: str, start_date: str, end_date: str,
) -> pd.DataFrame:
    """按年分块拉取 fut_daily，逐块校验后拼接去重。"""
    frames: list[pd.DataFrame] = []
    for lo, hi in chunk_years(start_date, end_date):
        frame = reader.call(
            f"fut_daily {ts_code} {lo}..{hi}",
            lambda lo=lo, hi=hi: pro.fut_daily(
                ts_code=ts_code, start_date=lo, end_date=hi,
            ),
        )
        frame = validate_fut_frame(
            frame, ts_code=ts_code, start_date=lo, end_date=hi,
        )
        if not frame.empty:
            frames.append(frame)
    if not frames:
        raise RuntimeError(
            f"fut_daily {ts_code} 在 {start_date}..{end_date} 无任何返回，"
            "请检查接口权限/合约代码"
        )
    result = pd.concat(frames, ignore_index=True)
    return result.drop_duplicates(subset=["ts_code", "trade_date"], keep="first")


def load_db_fut(
    conn: Any, ts_code: str, start_date: str, end_date: str,
) -> pd.DataFrame:
    return pd.read_sql(
        "SELECT ts_code, trade_date FROM fut_daily "
        "WHERE ts_code = %(ts)s AND trade_date BETWEEN %(f)s AND %(t)s",
        conn, params={"ts": ts_code, "f": start_date, "t": end_date},
    )


def apply_insert(conn: Any, frame: pd.DataFrame, batch_size: int = 2000) -> int:
    """INSERT ... ON CONFLICT DO NOTHING，返回实际插入行数（幂等）。"""
    if frame.empty:
        return 0
    column_sql = ", ".join(FUT_FIELDS)
    placeholders = ", ".join(f":{name}" for name in FUT_FIELDS)
    statement = text(
        f"INSERT INTO fut_daily ({column_sql}) VALUES ({placeholders}) "
        "ON CONFLICT (ts_code, trade_date) DO NOTHING"
    )
    params = [
        {name: (None if pd.isna(row[name]) else row[name]) for name in FUT_FIELDS}
        for _, row in frame.iterrows()
    ]
    inserted = 0
    for offset in range(0, len(params), batch_size):
        inserted += int(
            conn.execute(statement, params[offset:offset + batch_size]).rowcount
        )
    return inserted


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

def print_report(result: dict[str, Any]) -> None:
    meta = result["meta"]
    print(f"== 1) 目标 ==")
    print(f"  合约 {meta['codes']} 区间 {meta['start_date']}..{meta['end_date']}"
          + ("（end=自动取 daily_price 最新收盘日）" if meta["end_auto"] else ""))
    print(f"  模式: {'dry-run（0 写库）' if not meta['applied'] else '已写入'}"
          f" | git={meta['code_commit'][:8]}{'*' if meta['code_dirty'] else ''}")

    print(f"\n== 2) 源端 tushare fut_daily ==")
    print(f"  请求 {result['fetch']['request_count']} 次 / "
          f"返回 {result['fetch']['rows']} 行")
    for code, days in result["fetch"]["days_by_code"].items():
        print(f"  {code}: {days} 个交易日")

    print(f"\n== 3) 库内 fut_daily（目标区间） ==")
    for code, overlap in result["overlap"].items():
        print(f"  {code}: 已有 {overlap['db_days_in_range']} 天 / "
              f"新补 {overlap['new_days']} 天 / 已存在 {overlap['exists_days']} 天"
              + (f" / 库有源缺 {overlap['db_missing_from_fetch']} 天"
                 if overlap["db_missing_from_fetch"] else ""))

    print(f"\n== 4) 结论 ==")
    if meta["applied"]:
        print(f"  已插入 {result['inserted']} 行（冲突跳过已存在行）")
    else:
        new_total = sum(o["new_days"] for o in result["overlap"].values())
        print(f"  本次将插入 {new_total} 行（--apply 后生效；已存在行不覆盖）")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="沪金/沪铜主力连续 fut_daily 补数（默认 dry-run 0 写库）")
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--codes", default=",".join(DEFAULT_CODES),
                        help="逗号分隔合约，默认 AU.SHF,CU.SHF")
    parser.add_argument("--start-date", default=DEFAULT_START_DATE)
    parser.add_argument("--end-date", default=None,
                        help="默认取 daily_price 最新收盘日")
    parser.add_argument("--apply", action="store_true",
                        help="写入 fut_daily（ON CONFLICT DO NOTHING）")
    parser.add_argument("--requests-per-minute", type=int,
                        default=DEFAULT_REQUESTS_PER_MINUTE)
    parser.add_argument("--request-budget", type=int,
                        default=DEFAULT_REQUEST_BUDGET)
    parser.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    parser.add_argument("--output", default=None)
    args = parser.parse_args()

    codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    if not codes:
        raise SystemExit("--codes 不能为空")
    start_date = validate_trade_date(args.start_date)
    validate_parameters(
        requests_per_minute=args.requests_per_minute,
        request_budget=args.request_budget,
        max_attempts=args.max_attempts,
    )

    conn = read_only_conn(args.database) if not args.apply \
        else engine_for_database(args.database).connect()
    commit, dirty = git_state()
    started_at = datetime.now().isoformat(timespec="seconds")
    result: dict[str, Any] = {
        "meta": {
            "codes": codes, "start_date": start_date,
            "end_date": args.end_date or "", "end_auto": args.end_date is None,
            "applied": args.apply, "code_commit": commit,
            "code_dirty": dirty, "started_at": started_at,
        },
        "fetch": {"request_count": 0, "rows": 0, "days_by_code": {}},
        "overlap": {}, "inserted": 0,
    }
    try:
        end_date = validate_trade_date(args.end_date) if args.end_date \
            else latest_stored_trade_date(conn)
        result["meta"]["end_date"] = end_date

        pro = get_tushare_pro()
        reader = ApiReader(
            minimum_interval=60.0 / args.requests_per_minute,
            max_attempts=args.max_attempts,
            max_requests=args.request_budget,
        )
        inserted_total = 0
        for ts_code in codes:
            fetched = fetch_fut_history(
                pro, reader, ts_code, start_date, end_date,
            )
            result["fetch"]["request_count"] = reader.request_count
            result["fetch"]["rows"] += int(len(fetched))
            result["fetch"]["days_by_code"][ts_code] = int(
                fetched["trade_date"].nunique()
            )

            db_frame = load_db_fut(conn, ts_code, start_date, end_date)
            overlap = analyze_overlap(
                set(fetched["trade_date"]), set(db_frame["trade_date"]),
            )
            result["overlap"][ts_code] = overlap

            if args.apply:
                new_dates = set(fetched["trade_date"]) - set(db_frame["trade_date"])
                new_rows = fetched[fetched["trade_date"].isin(new_dates)]
                inserted = apply_insert(conn, new_rows)
                conn.commit()
                inserted_total += int(inserted)
                if inserted != overlap["new_days"]:
                    raise RuntimeError(
                        f"{ts_code} 写入行数不一致: inserted={inserted} "
                        f"new={overlap['new_days']}"
                    )
        result["inserted"] = inserted_total

        result["meta"]["completed_at"] = datetime.now().isoformat(timespec="seconds")
        print_report(result)
    finally:
        conn.close()

    output = args.output
    if output is None:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        output = str(PROJECT_ROOT / "reports" /
                     f"backfill_fut_daily_{ts}.json")
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    Path(output).write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(output, 0o600)
    print(f"运行 JSON 已写：{output}")


if __name__ == "__main__":
    main()
