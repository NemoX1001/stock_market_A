"""Build local-only stk_auction_research v1 artifacts from read-only SQL.

设计依据：docs/STK_AUCTION_RESEARCH_V1.md。本工具没有 --apply，不写数据库，不接入
run_daily.py；只向 reports/ 写本地研究资产。
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

from limit_list_d_publication import (
    atomic_write_json,
    engine_for_database,
    require_read_only,
    sha256,
    validate_database_name,
)
from runtime import PROJECT_ROOT
from stk_auction_research import (
    CONTRACT_PATH,
    SOURCE_COLUMNS,
    auction_market_day,
    auction_stock_day,
    load_contract,
)


SCRIPT_PATH = Path(__file__).resolve()
MODULE_PATH = PROJECT_ROOT / "scripts" / "stk_auction_research.py"
A_SHARE_LIKE_PATTERN = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")
A_SHARE_LIKE_FIRST = {"0", "3", "6", "8"}


def git_state() -> tuple[str, bool]:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    dirty = bool(subprocess.run(
        ["git", "status", "--porcelain"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip())
    return commit, dirty


def assert_availability(conn: Any, database_name: str) -> dict[str, int]:
    """D6 已拍板：全表必须为 documented 质量；任何非 documented 行直接拒绝。"""
    bad = {}
    bad["raw_stk_auction"] = int(conn.execute(text(
        "SELECT count(*) FROM raw_stk_auction "
        "WHERE availability_quality <> 'documented' "
        "OR available_at IS NULL "
        "OR history_quality <> 'documented_history'"
    )).scalar_one())
    return bad


def ratio_stats(
    series: pd.Series, label: str
) -> dict[str, Any]:
    series = series.dropna()
    if series.empty:
        return {"label": label, "count": 0}
    return {
        "label": label,
        "count": int(len(series)),
        "mean": round(float(series.mean()), 4),
        "median": round(float(series.median()), 4),
        "min": round(float(series.min()), 4),
        "max": round(float(series.max()), 4),
    }


def file_record(path: Path, rows: int, unique_keys: int) -> dict[str, Any]:
    return {
        "file": path.name, "rows": rows,
        "unique_business_keys": unique_keys, "sha256": sha256(path),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="只读生成 stk_auction_research v1 本地研究资产；没有写库入口"
    )
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    database_name = validate_database_name(args.database)

    commit, dirty = git_state()
    if dirty:
        raise RuntimeError("工作树不干净，拒绝生成不可复现的竞价研究 dry-run")
    contract = load_contract()

    engine = engine_for_database(database_name)
    start_date: str
    end_date: str
    source_counts: dict[str, int] = {}
    availability: dict[str, int] = {}
    frame: pd.DataFrame
    with engine.connect() as conn:
        transaction = conn.begin()
        actual_database, database_user = require_read_only(conn)
        if actual_database != database_name:
            raise RuntimeError("实际数据库与 dry-run 目标不一致")
        bounds = conn.execute(text(
            "SELECT min(trade_date), max(trade_date) FROM raw_stk_auction"
        )).one()
        if bounds.min is None:
            raise RuntimeError("raw_stk_auction 为空，无研究输入")
        start_date = args.start_date or str(bounds.min)
        end_date = args.end_date or str(bounds.max)
        if start_date > end_date:
            raise RuntimeError("start-date 晚于 end-date")
        availability = assert_availability(conn, database_name)
        if any(availability.values()):
            raise RuntimeError(
                "输入表存在非 documented 质量或非 documented_history 行，拒绝生成"
            )
        source_counts["raw_stk_auction"] = int(conn.execute(text(
            "SELECT count(*) FROM raw_stk_auction "
            "WHERE trade_date BETWEEN :start_date AND :end_date"
        ), {"start_date": start_date, "end_date": end_date}).scalar_one())
        frame = pd.read_sql_query(
            text(
                "SELECT trade_date, ts_code, vol, price, amount, pre_close, "
                "turnover_rate, volume_ratio, float_share "
                "FROM raw_stk_auction "
                "WHERE trade_date BETWEEN :start_date AND :end_date "
                "ORDER BY trade_date, ts_code"
            ),
            conn, params={"start_date": start_date, "end_date": end_date},
        )
        read_only = str(conn.execute(text("SHOW transaction_read_only")).scalar_one())
        transaction.rollback()

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = args.output_dir or (
        PROJECT_ROOT / "reports" /
        f"stk_auction_research_dry_run_{start_date}_{end_date}_{commit[:12]}_{stamp}"
    )
    output_dir = output_dir.resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if output_dir.parent != reports_root:
        raise RuntimeError("dry-run 输出目录必须直接位于项目 reports/ 下")
    if output_dir.exists():
        raise RuntimeError(f"输出目录已存在，拒绝覆盖: {output_dir}")
    reports_root.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(
        prefix=".stk_auction_research_v1_", dir=reports_root
    ))
    os.chmod(temporary, 0o700)

    stock_path = temporary / "auction_stock_day.csv.gz"
    market_path = temporary / "auction_market_day.csv.gz"
    summary_path = temporary / "summary.csv"
    audit_path = temporary / "audit.json"
    manifest_path = temporary / "manifest.json"

    trade_dates = sorted(frame["trade_date"].unique())
    stock_total = market_total = 0
    stock_unique = market_unique = 0
    empty_dates = 0
    header_written = False
    with gzip.open(stock_path, "wt", encoding="utf-8", newline="") as stock_stream, \
         gzip.open(market_path, "wt", encoding="utf-8", newline="") as market_stream:
        for trade_date in trade_dates:
            day_frame = frame[frame["trade_date"] == trade_date]
            if day_frame.empty:
                empty_dates += 1
                continue
            stock_day = auction_stock_day(day_frame, contract)
            market_day = auction_market_day(day_frame, contract)
            stock_day.to_csv(stock_stream, index=False, header=not header_written)
            market_day.to_csv(market_stream, index=False, header=not header_written)
            header_written = True
            stock_total += len(stock_day)
            market_total += len(market_day)
            stock_unique += int(
                stock_day[["trade_date", "ts_code"]].drop_duplicates().shape[0]
            )
            market_unique += int(
                market_day[["trade_date"]].drop_duplicates().shape[0]
            )
    for path in (stock_path, market_path):
        os.chmod(path, 0o600)

    numeric = frame[SOURCE_COLUMNS].copy()
    for field in ("vol", "price", "amount", "pre_close", "turnover_rate",
                  "volume_ratio", "float_share"):
        numeric[field] = pd.to_numeric(numeric[field], errors="coerce")
    price_ok = numeric["price"].gt(0) & numeric["price"].notna()
    vol_ok = numeric["vol"].gt(0) & numeric["vol"].notna()
    float_ok = numeric["float_share"].gt(0) & numeric["float_share"].notna()
    unit_checks = [
        ratio_stats(
            numeric.loc[price_ok & vol_ok, "amount"]
            / (numeric.loc[price_ok & vol_ok, "price"]
               * numeric.loc[price_ok & vol_ok, "vol"]),
            "stk_auction.amount_yuan_vol_shares",
        ),
        ratio_stats(
            numeric.loc[vol_ok & float_ok, "turnover_rate"]
            / (numeric.loc[vol_ok & float_ok, "vol"]
               / (numeric.loc[vol_ok & float_ok, "float_share"] * 10000) * 100),
            "stk_auction.turnover_rate_vol_float_share_pct",
        ),
    ]
    is_a_share_like = frame["ts_code"].astype(str).str.fullmatch(
        A_SHARE_LIKE_PATTERN.pattern
    ) & frame["ts_code"].astype(str).str[0].isin(A_SHARE_LIKE_FIRST)
    gap_uncomputable = int(
        (numeric["price"].isna() | numeric["price"].le(0)
         | numeric["pre_close"].isna() | numeric["pre_close"].le(0)).sum()
    )
    audit = {
        "availability_assert": {
            "required": "availability_quality=documented AND available_at IS NOT NULL "
                        "AND history_quality=documented_history",
            "violations": availability,
        },
        "unit_checks": unit_checks,
        "symbol_coverage": {
            "all_symbols": int(len(frame)),
            "a_share_like": int(is_a_share_like.sum()),
        },
        "gap_uncomputable": gap_uncomputable,
        "empty_trade_dates": empty_dates,
        "trade_dates": len(trade_dates),
    }
    atomic_write_json(audit_path, audit)

    files = [
        file_record(stock_path, stock_total, stock_unique),
        file_record(market_path, market_total, market_unique),
    ]
    summary = pd.DataFrame([
        {
            "file": record["file"], "rows": record["rows"],
            "unique_business_keys": record["unique_business_keys"],
        }
        for record in files
    ])
    summary.to_csv(summary_path, index=False)
    os.chmod(summary_path, 0o600)

    manifest = {
        "schema_version": 1,
        "mode": "stk_auction_research_v1_dry_run",
        "status": "complete",
        "start_date": start_date,
        "end_date": end_date,
        "database": actual_database,
        "transaction_read_only": read_only,
        "git_commit": commit,
        "git_dirty": dirty,
        "contract_sha256": sha256(CONTRACT_PATH),
        "module_sha256": sha256(MODULE_PATH),
        "script_sha256": sha256(SCRIPT_PATH),
        "source_counts": source_counts,
        "decision_time_policy": {
            "decision_time_scope": "pre_open",
            "eligible_pre_open": True,
            "eligible_intraday": False,
            "eligible_post_close": True,
            "pit_safe_historical_claim": True,
        },
        "files": files,
        "manifest_sha256": "",
        "started_at": datetime.now().astimezone().isoformat(),
    }
    manifest["manifest_sha256"] = ""
    atomic_write_json(manifest_path, manifest)
    manifest["manifest_sha256"] = sha256(manifest_path)
    atomic_write_json(manifest_path, manifest)
    os.rename(temporary, output_dir)
    os.chmod(output_dir, 0o700)
    print(f"stk_auction_research v1 dry-run 完成：{output_dir}")
    print(
        f"  auction_stock_day={stock_total} / auction_market_day={market_total} / "
        f"trade_dates={len(trade_dates)}"
    )
    print(f"  数据库写入：0 行 / transaction_read_only={read_only}")
    print(f"  manifest_sha256={manifest['manifest_sha256']}")


if __name__ == "__main__":
    main()
