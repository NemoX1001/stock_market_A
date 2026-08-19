#!/usr/bin/env python3
"""backfill_index_daily_dry_run.py — 000001.SH 指数日线长历史补数（默认只读 dry-run）。

背景：`index_daily` 库内仅 20200102 起（窗口覆盖审计确认），而
`regime_history_audit`（指数长历史标定）与扩窗后策略的 market_state
（上证 20 日动量）都需要 2020 前的 000001.SH 日线。本工具一次性补齐
`index_daily` 长历史（tushare `index_daily` 接口，按年分块拉取）。

设计：
- 默认 dry-run：`default_transaction_read_only=on`，0 写库；`--apply` 才写入。
- 写入用 `INSERT ... ON CONFLICT (ts_code, trade_date) DO NOTHING`：只补缺、
  不覆盖库内已有行（2020+ 现状保留），幂等可重跑。
- 对库内已有行做 close/pct_chg 一致性抽查（防源端口径漂移，报告不阻断）。
- 运行 JSON 落盘 reports/（0600），记录 code_commit/请求数/行数。

用法：
  venv/bin/python scripts/backfill_index_daily_dry_run.py --database stock_db
  venv/bin/python scripts/backfill_index_daily_dry_run.py --database stock_db \
    --apply --start-date 19900101 --end-date 20260818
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
from probe_limit_event_sources import ApiReader, git_state  # noqa: E402
from runtime import PROJECT_ROOT, get_tushare_pro, validate_trade_date  # noqa: E402
from stk_auction_availability import engine_for_database  # noqa: E402

INDEX_CODE = "000001.SH"
INDEX_FIELDS = [
    "ts_code", "trade_date", "open", "high", "low", "close",
    "pre_close", "change", "pct_chg", "vol", "amount",
]
NUMERIC_FIELDS = [
    "open", "high", "low", "close", "pre_close", "change", "pct_chg",
    "vol", "amount",
]
DEFAULT_START_DATE = "19900101"
DEFAULT_REQUESTS_PER_MINUTE = 60
DEFAULT_REQUEST_BUDGET = 120
DEFAULT_MAX_ATTEMPTS = 3
DATE_PATTERN = r"^\d{8}$"


# ---------------------------------------------------------------------------
# 纯函数（可离线测试）
# ---------------------------------------------------------------------------

def chunk_years(start_date: str, end_date: str) -> list[tuple[str, str]]:
    """把 [start_date, end_date] 切成按年分块，避免单次拉取超接口行数上限。"""
    validate_trade_date(start_date)
    validate_trade_date(end_date)
    start_year = int(start_date[:4])
    end_year = int(end_date[:4])
    chunks: list[tuple[str, str]] = []
    for year in range(start_year, end_year + 1):
        lo = f"{year}0101" if year > start_year else start_date
        hi = f"{year}1231" if year < end_year else end_date
        chunks.append((lo, hi))
    return chunks


def validate_index_frame(
    frame: pd.DataFrame, *, ts_code: str, start_date: str, end_date: str,
) -> pd.DataFrame:
    """校验单块 index_daily 返回：字段、业务键、日期格式与区间、去重。"""
    if frame.empty:
        return pd.DataFrame(columns=INDEX_FIELDS)
    missing = sorted(set(INDEX_FIELDS) - set(frame.columns))
    if missing:
        raise RuntimeError(f"index_daily 缺少字段: {missing}")
    result = frame[INDEX_FIELDS].copy()
    result["ts_code"] = result["ts_code"].astype(str)
    result["trade_date"] = result["trade_date"].astype(str)
    bad_code = set(result["ts_code"]) - {ts_code}
    if bad_code:
        raise RuntimeError(f"index_daily 返回非目标指数代码: {sorted(bad_code)[:5]}")
    if result["trade_date"].str.match(DATE_PATTERN).eq(False).any():
        raise RuntimeError("index_daily 存在非法 trade_date（须 YYYYMMDD）")
    out_of_range = result[
        (result["trade_date"] < start_date) | (result["trade_date"] > end_date)
    ]
    if not out_of_range.empty:
        raise RuntimeError(
            f"index_daily 存在区间外日期: {sorted(out_of_range['trade_date'].unique())[:5]}"
        )
    dup = result.duplicated(subset=["ts_code", "trade_date"])
    if dup.any():
        raise RuntimeError(
            f"index_daily 存在重复业务键: {result.loc[dup, 'trade_date'].tolist()[:5]}"
        )
    return result


def analyze_overlap(
    fetched_dates: set[str], db_dates: set[str],
) -> dict[str, int]:
    """补数三分类：新补 / 已存在 / 库内有而源端缺失。"""
    fetched = set(fetched_dates)
    db = set(db_dates)
    return {
        "fetched_days": len(fetched),
        "db_days_in_range": len(db),
        "new_days": len(fetched - db),
        "exists_days": len(fetched & db),
        "db_missing_from_fetch": len(db - fetched),
    }


def _same_number(a: Any, b: Any) -> bool:
    if pd.isna(a) and pd.isna(b):
        return True
    if pd.isna(a) or pd.isna(b):
        return False
    return abs(float(a) - float(b)) < 1e-9


def value_mismatches(fetched: pd.DataFrame, db: pd.DataFrame) -> list[dict[str, Any]]:
    """库内已有行与源端取值不一致清单（close / pct_chg 逐字段）。"""
    if fetched.empty or db.empty:
        return []
    merged = fetched.merge(
        db, on=["ts_code", "trade_date"], suffixes=("_fetch", "_db"),
        how="inner",
    )
    out: list[dict[str, Any]] = []
    for _, row in merged.iterrows():
        diffs = [
            field for field in ("close", "pct_chg")
            if not _same_number(row[f"{field}_fetch"], row[f"{field}_db"])
        ]
        if diffs:
            out.append({
                "trade_date": str(row["trade_date"]),
                "fields": diffs,
                "fetch": {f: row[f"{f}_fetch"] for f in diffs},
                "db": {f: row[f"{f}_db"] for f in diffs},
            })
    return out


# ---------------------------------------------------------------------------
# 只读 / 写入
# ---------------------------------------------------------------------------

def read_only_conn(database: str) -> Any:
    conn = engine_for_database(database).connect()
    conn.exec_driver_sql("SET default_transaction_read_only = on")
    return conn


def load_db_index(
    conn: Any, ts_code: str, start_date: str, end_date: str,
) -> pd.DataFrame:
    return pd.read_sql(
        "SELECT ts_code, trade_date, close, pct_chg FROM index_daily "
        "WHERE ts_code = %(ts)s AND trade_date BETWEEN %(f)s AND %(t)s",
        conn, params={"ts": ts_code, "f": start_date, "t": end_date},
    )


def latest_stored_trade_date(conn: Any) -> str:
    value = conn.execute(
        text("SELECT MAX(trade_date) FROM daily_price")
    ).scalar()
    if not value:
        raise RuntimeError("daily_price 为空，无法确定最近收盘交易日")
    return validate_trade_date(str(value))


def fetch_index_history(
    pro, reader: ApiReader, ts_code: str, start_date: str, end_date: str,
) -> pd.DataFrame:
    """按年分块拉取 index_daily，逐块校验后拼接去重。"""
    frames: list[pd.DataFrame] = []
    for lo, hi in chunk_years(start_date, end_date):
        frame = reader.call(
            f"index_daily {lo}..{hi}",
            lambda lo=lo, hi=hi: pro.index_daily(
                ts_code=ts_code, start_date=lo, end_date=hi,
            ),
        )
        frame = validate_index_frame(
            frame, ts_code=ts_code, start_date=lo, end_date=hi,
        )
        if not frame.empty:
            frames.append(frame)
    if not frames:
        raise RuntimeError(
            f"index_daily 源端在 {start_date}..{end_date} 无任何返回，"
            "请检查接口权限/参数"
        )
    result = pd.concat(frames, ignore_index=True)
    result = result.drop_duplicates(subset=["ts_code", "trade_date"], keep="first")
    return result


def apply_insert(conn: Any, frame: pd.DataFrame, batch_size: int = 2000) -> int:
    """INSERT ... ON CONFLICT DO NOTHING，返回实际插入行数（幂等）。"""
    if frame.empty:
        return 0
    column_sql = ", ".join(INDEX_FIELDS)
    placeholders = ", ".join(f":{name}" for name in INDEX_FIELDS)
    statement = text(
        f"INSERT INTO index_daily ({column_sql}) VALUES ({placeholders}) "
        "ON CONFLICT (ts_code, trade_date) DO NOTHING"
    )
    params = [
        {name: (None if pd.isna(row[name]) else row[name])
         for name in INDEX_FIELDS}
        for _, row in frame.iterrows()
    ]
    inserted = 0
    for offset in range(0, len(params), batch_size):
        inserted += int(conn.execute(statement, params[offset:offset + batch_size]).rowcount)
    return inserted


def validate_parameters(
    *, requests_per_minute: int, request_budget: int, max_attempts: int,
) -> None:
    if not 1 <= requests_per_minute <= 200:
        raise ValueError("requests_per_minute 必须在 1–200 之间")
    if request_budget < 2:
        raise ValueError("request_budget 至少覆盖 1 次交易日历和 1 块")
    if max_attempts <= 0:
        raise ValueError("max_attempts 必须大于 0")


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

def print_report(result: dict[str, Any]) -> None:
    meta = result["meta"]
    print(f"== 1) 目标 ==")
    print(f"  ts_code={meta['ts_code']} 区间 {meta['start_date']}..{meta['end_date']}"
          + ("（end=自动取 daily_price 最新收盘日）" if meta["end_auto"] else ""))
    print(f"  模式: {'dry-run（0 写库）' if not meta['applied'] else '已写入'}"
          f" | git={meta['code_commit'][:8]}{'*' if meta['code_dirty'] else ''}")

    fetch = result["fetch"]
    print(f"\n== 2) 源端 tushare index_daily ==")
    print(f"  请求 {fetch['request_count']} 次 / 返回 {fetch['rows']} 行 / "
          f"覆盖 {fetch['days']} 个交易日")
    by_year = fetch["rows_by_year"]
    sample = ", ".join(f"{y}:{n}" for y, n in sorted(by_year.items()))
    print(f"  按年行数: {sample}")

    overlap = result["overlap"]
    print(f"\n== 3) 库内 index_daily（目标区间）==")
    print(f"  已有 {overlap['db_days_in_range']} 天 / "
          f"新补 {overlap['new_days']} 天 / 已存在 {overlap['exists_days']} 天"
          + (f" / 库有源缺 {overlap['db_missing_from_fetch']} 天"
             if overlap["db_missing_from_fetch"] else ""))
    mismatches = result["mismatches"]
    if mismatches:
        print(f"  ⚠ 已存在行数值不一致（close/pct_chg）: {len(mismatches)} 处，"
              f"样例 {mismatches[:3]}")
    else:
        print("  已存在行 close/pct_chg 与源端一致 ✅")

    print(f"\n== 4) 结论 ==")
    if meta["applied"]:
        print(f"  已插入 {result['inserted']} 行（冲突跳过 "
              f"{overlap['exists_days']} 天）")
    else:
        print(f"  本次将插入 {overlap['new_days']} 行（--apply 后生效；"
              "已存在行不覆盖）")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="000001.SH index_daily 长历史补数（默认 dry-run 0 写库）")
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--ts-code", default=INDEX_CODE)
    parser.add_argument("--start-date", default=DEFAULT_START_DATE)
    parser.add_argument("--end-date", default=None,
                        help="默认取 daily_price 最新收盘日")
    parser.add_argument("--apply", action="store_true",
                        help="写入 index_daily（ON CONFLICT DO NOTHING）")
    parser.add_argument("--requests-per-minute", type=int,
                        default=DEFAULT_REQUESTS_PER_MINUTE)
    parser.add_argument("--request-budget", type=int,
                        default=DEFAULT_REQUEST_BUDGET)
    parser.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    parser.add_argument("--output", default=None)
    args = parser.parse_args()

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
            "ts_code": args.ts_code, "start_date": start_date,
            "end_date": args.end_date or "", "end_auto": args.end_date is None,
            "applied": args.apply, "code_commit": commit,
            "code_dirty": dirty, "started_at": started_at,
        },
        "fetch": {}, "overlap": {}, "mismatches": [], "inserted": 0,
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
        fetched = fetch_index_history(
            pro, reader, args.ts_code, start_date, end_date,
        )
        result["fetch"] = {
            "request_count": reader.request_count,
            "rows": int(len(fetched)),
            "days": int(fetched["trade_date"].nunique()),
            "rows_by_year": {
                str(year): int(len(group))
                for year, group in fetched.groupby(
                    fetched["trade_date"].str[:4])
            },
        }

        db_frame = load_db_index(conn, args.ts_code, start_date, end_date)
        overlap = analyze_overlap(
            set(fetched["trade_date"]), set(db_frame["trade_date"]),
        )
        result["overlap"] = overlap
        result["mismatches"] = value_mismatches(fetched, db_frame)

        if args.apply:
            new_dates = set(fetched["trade_date"]) - set(db_frame["trade_date"])
            new_rows = fetched[fetched["trade_date"].isin(new_dates)]
            inserted = apply_insert(conn, new_rows)
            conn.commit()
            result["inserted"] = int(inserted)
            if inserted != overlap["new_days"]:
                raise RuntimeError(
                    f"写入行数不一致: inserted={inserted} "
                    f"new={overlap['new_days']}"
                )

        result["meta"]["completed_at"] = datetime.now().isoformat(
            timespec="seconds")
        print_report(result)
    finally:
        conn.close()

    output = args.output
    if output is None:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        output = str(PROJECT_ROOT / "reports" /
                     f"backfill_index_daily_{ts}.json")
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    Path(output).write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(output, 0o600)
    print(f"运行 JSON 已写：{output}")


if __name__ == "__main__":
    main()
