#!/usr/bin/env python3
"""backfill_fina_history_dry_run.py — fina_indicator 历史报告期补数（默认 dry-run 0 写库）。

背景：库内 `fina_indicator` 仅 20231231 起 6 期，不足以支撑趋势/主升浪线
基本面共振的 2018+ 验证。本工具按 tushare `fina_indicator` 接口（必填
`ts_code`）分批回补历史报告期，默认 dry-run 只读，`--apply` 才写入
（`ON CONFLICT (ts_code, end_date) DO NOTHING`，幂等只补缺不覆盖已存在期）。

设计：
- 报告期 = 起始年（默认 2017）起每季 0331/0630/0930/1231，到库内最新
  `end_date` 为止；已存在期（行数 ≥ 阈值）跳过不重拉。
- 每期按 `stock_basic` 上市日过滤后分批拉取（默认 100 只/批），逐批校验、
  拼接后按 (ts_code, end_date) 保留最新 `ann_date`。
- 写库用 SQLAlchemy 反射表类型 + `INSERT ... ON CONFLICT DO NOTHING`，
  避免 pandas 直写与 text 绑定的类型漂移（表内 `ebitda` 为 text）。

用法：
  venv/bin/python scripts/backfill_fina_history_dry_run.py --database stock_db
  venv/bin/python scripts/backfill_fina_history_dry_run.py --database stock_db --apply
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
from sqlalchemy import MetaData, Table, inspect, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

sys.path.insert(0, str(Path(__file__).resolve().parent))
from probe_limit_event_sources import ApiReader, git_state  # noqa: E402
from runtime import PROJECT_ROOT, get_tushare_pro, validate_trade_date  # noqa: E402
from stk_auction_availability import engine_for_database  # noqa: E402

REQUIRED_FIELDS = {
    "ts_code", "ann_date", "end_date", "eps", "roe", "gross_margin",
    "profit_dedt", "netprofit_yoy", "tr_yoy", "debt_to_assets",
}
DEFAULT_START_YEAR = 2017
DEFAULT_BATCH_SIZE = 100
DEFAULT_REQUESTS_PER_MINUTE = 60
DEFAULT_REQUEST_BUDGET = 2000
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_EXISTING_THRESHOLD = 100
QUARTER_SUFFIXES = ("0331", "0630", "0930", "1231")


# ---------------------------------------------------------------------------
# 纯函数（可离线测试）
# ---------------------------------------------------------------------------

def quarter_periods(start_year: int, end_period: str) -> list[str]:
    """生成 [start_year Q1, end_period] 内所有季末报告期（含两端）。"""
    validate_trade_date(end_period)
    if not 1990 <= start_year <= 2999:
        raise ValueError(f"非法起始年: {start_year}")
    end_year = int(end_period[:4])
    if end_year < start_year:
        raise ValueError("end_period 早于起始年")
    periods: list[str] = []
    for year in range(start_year, end_year + 1):
        for suffix in QUARTER_SUFFIXES:
            period = f"{year}{suffix}"
            if period <= end_period:
                periods.append(period)
    return periods


def missing_periods(
    periods: list[str], existing_counts: dict[str, int],
    threshold: int = DEFAULT_EXISTING_THRESHOLD,
) -> list[str]:
    """返回库内行数低于阈值（视为缺失）的报告期，保持输入顺序。"""
    return [p for p in periods if existing_counts.get(p, 0) < threshold]


def chunk_codes(codes: list[str], batch_size: int) -> list[list[str]]:
    """把 ts_code 列表按 batch_size 切块。"""
    codes = sorted(codes)
    return [codes[i:i + batch_size] for i in range(0, len(codes), batch_size)]


def eligible_codes(codes_with_list: pd.DataFrame, period: str) -> list[str]:
    """按上市日过滤：list_date <= 报告期 或 上市日缺失者纳入。"""
    if codes_with_list.empty:
        return []
    mask = (
        codes_with_list["list_date"].isna()
        | (codes_with_list["list_date"].astype(str) <= period)
    )
    return sorted(codes_with_list.loc[mask, "ts_code"].astype(str).tolist())


def validate_fina_frame(frame: pd.DataFrame, *, period: str) -> pd.DataFrame:
    """校验单批 fina_indicator 返回：关键字段、报告期一致。空返回原样。"""
    if frame.empty:
        return frame.copy()
    missing = sorted(REQUIRED_FIELDS - set(frame.columns))
    if missing:
        raise RuntimeError(f"fina_indicator 缺少字段: {missing}")
    result = frame.copy()
    result["ts_code"] = result["ts_code"].astype(str)
    result["end_date"] = result["end_date"].astype(str)
    bad_period = set(result["end_date"]) - {period}
    if bad_period:
        raise RuntimeError(
            f"fina_indicator 返回非目标报告期: {sorted(bad_period)[:5]}"
        )
    return result


def dedup_keep_latest(frame: pd.DataFrame) -> pd.DataFrame:
    """按 (ts_code, end_date) 去重，保留最新 ann_date；ann_date 缺失排最前。"""
    return (
        frame.sort_values("ann_date", na_position="first")
        .drop_duplicates(subset=["ts_code", "end_date"], keep="last")
    )


def reindex_to_table(frame: pd.DataFrame, table_columns: list[str]) -> pd.DataFrame:
    """对齐库表列，缺列补 None，NaN 转 None（object dtype 保证 None 不被吞回 NaN）。"""
    result = frame.reindex(columns=table_columns).astype(object)
    return result.where(pd.notnull(result), None)


def validate_parameters(
    *, start_year: int, batch_size: int, requests_per_minute: int,
    request_budget: int, max_attempts: int,
) -> None:
    if not 1990 <= start_year <= 2999:
        raise ValueError("start_year 必须在 1990–2999 之间")
    if not 1 <= batch_size <= 500:
        raise ValueError("batch_size 必须在 1–500 之间")
    if not 1 <= requests_per_minute <= 200:
        raise ValueError("requests_per_minute 必须在 1–200 之间")
    if request_budget < 2:
        raise ValueError("request_budget 至少覆盖 1 期 1 批")
    if max_attempts <= 0:
        raise ValueError("max_attempts 必须大于 0")


# ---------------------------------------------------------------------------
# 只读 / 写入
# ---------------------------------------------------------------------------

def read_only_conn(database: str) -> Any:
    conn = engine_for_database(database).connect()
    conn.exec_driver_sql("SET default_transaction_read_only = on")
    return conn


def stock_basic_frame(conn: Any) -> pd.DataFrame:
    return pd.read_sql(
        text("SELECT ts_code, list_date FROM stock_basic ORDER BY ts_code"),
        conn,
    )


def latest_period(conn: Any) -> str:
    value = conn.execute(text("SELECT MAX(end_date) FROM fina_indicator")).scalar()
    if not value:
        raise RuntimeError("fina_indicator 为空，无法确定最新报告期")
    return validate_trade_date(str(value))


def existing_period_counts(conn: Any, lo: str, hi: str) -> dict[str, int]:
    rows = conn.execute(text(
        "SELECT end_date, COUNT(*) FROM fina_indicator "
        "WHERE end_date BETWEEN :lo AND :hi GROUP BY end_date"
    ), {"lo": lo, "hi": hi}).fetchall()
    return {str(r[0]): int(r[1]) for r in rows}


def table_columns(engine: Any) -> list[str]:
    return [c["name"] for c in inspect(engine).get_columns("fina_indicator")]


def fetch_period(
    pro, reader: ApiReader, codes: list[str], period: str, batch_size: int,
) -> pd.DataFrame:
    """按 ts_code 分批拉取单期 fina_indicator，校验、拼接、去重。"""
    frames: list[pd.DataFrame] = []
    for batch in chunk_codes(codes, batch_size):
        code_list = ",".join(batch)
        frame = reader.call(
            f"fina_indicator {period} {len(batch)}只",
            lambda code_list=code_list: pro.fina_indicator(
                ts_code=code_list, period=period,
            ),
        )
        frame = validate_fina_frame(frame, period=period)
        if not frame.empty:
            frames.append(frame)
    if not frames:
        raise RuntimeError(
            f"fina_indicator {period} 源端无任何返回，请检查接口权限/参数"
        )
    return dedup_keep_latest(pd.concat(frames, ignore_index=True))


def apply_insert_fina(engine: Any, frame: pd.DataFrame, batch_size: int = 1000) -> int:
    """反射表类型 + ON CONFLICT DO NOTHING 插入。

    返回驱动上报的 rowcount；大 executemany 下该值可能失真，仅作调试参考，
    报表口径以 main() 中按 `len(frame) - 已存在行数` 计算为准。
    """
    if frame.empty:
        return 0
    table = Table("fina_indicator", MetaData(), autoload_with=engine)
    statement = pg_insert(table).on_conflict_do_nothing(
        index_elements=["ts_code", "end_date"]
    )
    records = []
    for _, row in frame.iterrows():
        record = {}
        for name in table.c.keys():
            value = row[name]
            if value is None:
                record[name] = None
            elif isinstance(value, float) and pd.isna(value):
                record[name] = None
            else:
                record[name] = value.item() if hasattr(value, "item") else value
        records.append(record)
    inserted = 0
    with engine.begin() as conn:
        for offset in range(0, len(records), batch_size):
            inserted += int(
                conn.execute(statement, records[offset:offset + batch_size]).rowcount
            )
    return inserted


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

def print_report(result: dict[str, Any]) -> None:
    meta = result["meta"]
    print(f"== 1) 目标 ==")
    print(f"  报告期 {meta['periods'][0]}..{meta['periods'][-1]} "
          f"共 {len(meta['periods'])} 期，缺 {len(meta['missing_periods'])} 期")
    print(f"  模式: {'dry-run（0 写库）' if not meta['applied'] else '已写入'}"
          f" | git={meta['code_commit'][:8]}{'*' if meta['code_dirty'] else ''}")

    print(f"\n== 2) 源端 tushare fina_indicator ==")
    print(f"  请求 {result['fetch']['request_count']} 次 / "
          f"返回 {result['fetch']['rows']} 行")
    for period, info in result["fetch"]["by_period"].items():
        print(f"  {period}: {info['rows']} 行 / ann {info['ann_min']}..{info['ann_max']}")

    print(f"\n== 3) 结论 ==")
    if meta["applied"]:
        print(f"  已处理 {result['rows_processed']} 行"
              f"（ON CONFLICT DO NOTHING 幂等；预计冲突跳过 "
              f"{result['skipped_existing_estimate']} 行）")
    else:
        print(f"  本次将处理 {result['rows_processed']} 行（--apply 后生效；"
              "已存在期不覆盖）")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="fina_indicator 历史报告期补数（默认 dry-run 0 写库）")
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--start-year", type=int, default=DEFAULT_START_YEAR)
    parser.add_argument("--end-period", default=None,
                        help="默认取库内最新 end_date")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--apply", action="store_true",
                        help="写入 fina_indicator（ON CONFLICT DO NOTHING）")
    parser.add_argument("--requests-per-minute", type=int,
                        default=DEFAULT_REQUESTS_PER_MINUTE)
    parser.add_argument("--request-budget", type=int,
                        default=DEFAULT_REQUEST_BUDGET)
    parser.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    parser.add_argument("--output", default=None)
    args = parser.parse_args()

    validate_parameters(
        start_year=args.start_year, batch_size=args.batch_size,
        requests_per_minute=args.requests_per_minute,
        request_budget=args.request_budget, max_attempts=args.max_attempts,
    )

    engine = engine_for_database(args.database)
    conn = read_only_conn(args.database) if not args.apply \
        else engine.connect()
    commit, dirty = git_state()
    started_at = datetime.now().isoformat(timespec="seconds")
    result: dict[str, Any] = {
        "meta": {
            "start_year": args.start_year, "end_period": args.end_period or "",
            "end_auto": args.end_period is None, "applied": args.apply,
            "code_commit": commit, "code_dirty": dirty, "started_at": started_at,
            "periods": [], "missing_periods": [],
        },
        "fetch": {"request_count": 0, "rows": 0, "by_period": {}},
        "rows_processed": 0,
        "skipped_existing_estimate": 0,
    }
    try:
        end_period = validate_trade_date(args.end_period) if args.end_period \
            else latest_period(conn)
        result["meta"]["end_period"] = end_period

        periods = quarter_periods(args.start_year, end_period)
        existing = existing_period_counts(conn, periods[0], periods[-1])
        missing = missing_periods(periods, existing)
        result["meta"]["periods"] = periods
        result["meta"]["missing_periods"] = missing
        if missing:
            print(f"库内已有 {len(periods) - len(missing)} 期 / "
                  f"缺 {len(missing)} 期：{missing[0]}..{missing[-1]}")
        else:
            print("库内报告期已齐，无需补数")

        if missing:
            basics = stock_basic_frame(conn)
            pro = get_tushare_pro()
            reader = ApiReader(
                minimum_interval=60.0 / args.requests_per_minute,
                max_attempts=args.max_attempts,
                max_requests=args.request_budget,
            )
            cols = table_columns(engine)
            processed_total = 0
            skipped_estimate = 0
            for period in missing:
                codes = eligible_codes(basics, period)
                frame = fetch_period(pro, reader, codes, period, args.batch_size)
                frame = reindex_to_table(frame, cols)
                result["fetch"]["rows"] += int(len(frame))
                ann = frame["ann_date"].dropna()
                result["fetch"]["by_period"][period] = {
                    "rows": int(len(frame)),
                    "ann_min": str(ann.min()) if not ann.empty else None,
                    "ann_max": str(ann.max()) if not ann.empty else None,
                }
                print(f"  {period}: 拉取 {len(frame)} 行（{len(codes)} 只候选）")
                processed_total += int(len(frame))
                skipped_estimate += int(existing.get(period, 0))
                if args.apply:
                    apply_insert_fina(engine, frame)
            result["rows_processed"] = processed_total
            result["skipped_existing_estimate"] = skipped_estimate
            result["fetch"]["request_count"] = reader.request_count

        result["meta"]["completed_at"] = datetime.now().isoformat(timespec="seconds")
        print_report(result)
    finally:
        conn.close()

    output = args.output
    if output is None:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        output = str(PROJECT_ROOT / "reports" /
                     f"backfill_fina_history_{ts}.json")
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    Path(output).write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(output, 0o600)
    print(f"运行 JSON 已写：{output}")


if __name__ == "__main__":
    main()
