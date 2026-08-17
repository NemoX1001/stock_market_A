"""S2-6 A线 trades 自动预填/回填工具（只读库，不写生产）。

职责（docs/S2_6_FORWARD_DESIGN.md §4 与 docs/S2_6_RUN_DAILY_RUNBOOK.md §4）：
读取 s26/signals/T_*.csv（a1 判定线），从生产库预填/回填 s26/trades.csv：
- auction_price = raw_stk_auction(T+1) 09:25 竞价价（库内有即回填）
- exit_date/open_price/exit_price = daily_price(T+1) 开盘（T+1 开盘卖，封口；
  exit_price 与 open_price 同值）
- gross/net = open_price(T+1) / up_limit(T) − 1；net 扣 20bp（与 S2-2 回测可比）
- filled 默认 = 竞价价 ≤ up_limit(T) 且 T 非一字板；T 日一字板置 0；竞价/行情
  缺失留空待人工 9:25 记录（人工字段 filled/fill_reason/notes 仅填空，已有值
  保留）。
同步回填 s26/daily_log.csv 的 fillable/filled/exited。

数据库写入：0 行；只读事务。不接入 run_daily.py 正式产物链。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from sqlalchemy import text  # noqa: E402

from fill_m6_trades import (  # noqa: E402（复用只读装载器）
    load_auction_prices,
    load_open_prices,
    next_trading_day,
)
from run_m6_daily import resolve_next_trading_day  # noqa: E402（日历感知 T+2）
from limit_list_d_publication import (  # noqa: E402
    engine_for_database,
    require_read_only,
    validate_database_name,
)
from m6_daily_signal import fmt, to_float  # noqa: E402
from s26_common import (  # noqa: E402（与 run_s2_6_daily 共用）
    a1_signal_mask,
    cond_hold_flag,
    load_a_line_signal_csv,
)

TRADES_COLUMNS = [
    "trade_date", "ts_code", "name", "layer", "board_streak", "theme_leader",
    "up_limit", "one_word_t_open", "selection", "line", "auction_price",
    "filled", "fill_reason", "exit_date", "open_price", "exit_price",
    "gross_return", "net_return",
    "cond_hold", "cond_exit_date", "cond_exit_price",
    "cond_gross_return", "cond_net_return", "notes",
]
MANUAL_COLUMNS = ["filled", "fill_reason", "notes"]
BUSINESS_KEY = ["trade_date", "ts_code"]
COST_BPS = 0.002


def prefill_trade_row(
    signal: Mapping[str, Any],
    t1_date: str | None,
    t1_auction: float | None,
    t1_open: float | None,
    t2_date: str | None = None,
    t2_open: float | None = None,
) -> dict[str, str]:
    """单笔 A 线信号 → trades 预填行（纯函数，可离线测试）。

    V1(2%) 条件退出并行记账：T+1 开盘 ≥ T 日涨停价×1.02 → cond_hold=1，
    持有至 T+2 开盘卖（cond_exit_date=T+2，price/收益待 T+2 收盘回填）；
    否则 cond_hold=0，条件退出 ≡ 基准 T+1 开盘卖（cond 收益与基准一致）。
    """
    row: dict[str, str] = {column: "" for column in TRADES_COLUMNS}
    row["trade_date"] = str(signal["trade_date"])
    row["ts_code"] = str(signal["ts_code"])
    row["name"] = str(signal.get("name") or "")
    row["layer"] = str(signal.get("layer") or "")
    row["board_streak"] = str(signal.get("board_streak") or "")
    row["theme_leader"] = "1" if signal["theme_leader"] else "0"
    row["up_limit"] = fmt(signal["up_limit"])
    row["one_word_t_open"] = "1" if signal["one_word_t_open"] else "0"
    row["selection"] = "a1"
    row["line"] = "a1 强结构"

    up_limit = to_float(signal["up_limit"])
    one_word_t = bool(signal["one_word_t_open"])
    row["auction_price"] = fmt(t1_auction)
    notes: list[str] = []
    if one_word_t:
        row["filled"] = "0"
        row["fill_reason"] = "T 日一字板（口径不可买）"
        notes.append("预案：一字板不追价（口径不可买）")
    elif up_limit is None:
        row["fill_reason"] = "无 T 日涨停价（数据异常，待人工确认）"
        notes.append("预案：数据异常，待人工确认后决定")
    elif t1_date is None:
        row["fill_reason"] = "无 T+1 交易日（待补充）"
        notes.append("预案：待确认 T+1 交易日")
    elif t1_auction is None:
        row["fill_reason"] = "T+1 竞价缺失（待人工 9:25 记录）"
        notes.append("预案：9:25 记录竞价后按分支复核")
    elif t1_auction <= up_limit + 1e-9:
        row["filled"] = "1"
        if t1_auction < up_limit - 1e-9:
            notes.append(
                f"实际竞价 {t1_auction:.2f} 低于挂单价 {up_limit:.2f}（有利成交）"
            )
        notes.append("预案：竞价≤挂单价，按挂单价买入")
    else:
        row["filled"] = "0"
        row["fill_reason"] = "开盘高于挂单价（一字板/未成交）"
        notes.append("预案：不追价")

    if t1_date is not None:
        row["exit_date"] = t1_date
        row["open_price"] = fmt(t1_open)
        row["exit_price"] = fmt(t1_open)
        if t1_open is None and not row["fill_reason"]:
            row["fill_reason"] = "T+1 开盘价缺失（待人工记录）"
    if row["filled"] == "1" and t1_open is not None and up_limit is not None:
        gross = round(t1_open / up_limit - 1.0, 6)
        row["gross_return"] = f"{gross:.6f}"
        row["net_return"] = f"{gross - COST_BPS:.6f}"

    # V1(2%) 条件退出并行记账（研究线；决策仅用 T+1 开盘价，9:25 后可判）
    hold = cond_hold_flag(up_limit, t1_open)
    row["cond_hold"] = hold
    if hold == "1" and t2_date is not None:
        row["cond_exit_date"] = t2_date
        row["cond_exit_price"] = fmt(t2_open)
        if t2_open is not None and up_limit is not None and up_limit > 0:
            cond_gross = round(t2_open / up_limit - 1.0, 6)
            row["cond_gross_return"] = f"{cond_gross:.6f}"
            row["cond_net_return"] = f"{cond_gross - COST_BPS:.6f}"
    elif hold == "0" and t1_open is not None and up_limit is not None:
        # 未触发：条件退出 ≡ 基准 T+1 开盘卖（同一卖出价、同一收益）
        row["cond_exit_date"] = t1_date or ""
        row["cond_exit_price"] = fmt(t1_open)
        cond_gross = round(t1_open / up_limit - 1.0, 6)
        row["cond_gross_return"] = f"{cond_gross:.6f}"
        row["cond_net_return"] = f"{cond_gross - COST_BPS:.6f}"
    suffix = "预填自 DB，9:25 人工复核"
    row["notes"] = ";".join(notes + [suffix]) if notes else suffix
    return row


def merge_existing(
    existing: pd.DataFrame, new_rows: list[dict[str, str]]
) -> pd.DataFrame:
    """重建 trades.csv：本次重建的信号行派生列一律重算、人工列仅填空保留；
    不在本次重建集合中的历史行原样保留（只增不删）。"""
    by_key: dict[tuple[str, str], dict[str, str]] = {}
    if not existing.empty:
        by_key = {
            (str(r["trade_date"]), str(r["ts_code"])): {
                column: str(r[column]) if column in r and pd.notna(r[column]) else ""
                for column in TRADES_COLUMNS
            }
            for r in existing.to_dict("records")
        }
    merged: list[dict[str, str]] = []
    for row in new_rows:
        key = (row["trade_date"], row["ts_code"])
        prev = by_key.get(key)
        if prev:
            for column in MANUAL_COLUMNS:
                if prev.get(column):
                    row[column] = prev[column]
            by_key.pop(key, None)
        merged.append(row)
    for key in sorted(by_key):
        merged.append(by_key[key])
    merged.sort(key=lambda r: (r["trade_date"], r["ts_code"]))
    return pd.DataFrame(merged, columns=TRADES_COLUMNS)


def prefilled_rows_from_signals(
    conn: Any,
    signals: pd.DataFrame,
    t1_overrides: Mapping[str, str] | None = None,
) -> list[dict[str, str]]:
    """按信号日分组批量取 T+1 行情/竞价并生成预填行。

    t1_overrides：trade_date → T+1 交易日。用于 T 为库内最新交易日（T+1 尚无
    行情数据但交易日已确定）的场景（run_s2_6_daily 每日编排）；缺省时仍从库
    的下一交易日推导。
    """
    t1_overrides = t1_overrides or {}
    rows: list[dict[str, str]] = []
    for trade_date, group in signals.groupby("trade_date", sort=True):
        t1_date = t1_overrides.get(str(trade_date))
        if t1_date is None:
            t1_date = next_trading_day(conn, str(trade_date))
        # T+2 用日历感知解析（T+1 收盘当天 T+2 尚无行情数据，但日期已可确定）
        t2_date = None
        if t1_date is not None:
            t2_date, _ = resolve_next_trading_day(conn, t1_date)
        codes = [str(c) for c in group["ts_code"]]
        auctions: dict[str, float] = {}
        opens_t1: dict[str, float] = {}
        opens_t2: dict[str, float] = {}
        if t1_date is not None:
            auctions = load_auction_prices(conn, t1_date, codes)
            opens_t1 = load_open_prices(conn, t1_date, codes)
        if t2_date is not None:
            opens_t2 = load_open_prices(conn, t2_date, codes)
        for _, sig in group.iterrows():
            ts_code = str(sig["ts_code"])
            rows.append(prefill_trade_row(
                sig, t1_date,
                auctions.get(ts_code), opens_t1.get(ts_code),
                t2_date, opens_t2.get(ts_code),
            ))
    return rows


def update_daily_log_prefill(
    log_path: Path, trades: pd.DataFrame
) -> None:
    """把 trades 预填结果回填 daily_log 人工列（仅填空，保留已有值）。"""
    if not log_path.exists():
        return
    log = pd.read_csv(log_path, dtype=str, keep_default_na=False)
    for column in ("fillable", "filled", "exited", "notes"):
        if column not in log.columns:
            log[column] = ""
    by_date = {
        str(date): group
        for date, group in trades.groupby("trade_date", sort=True)
    }
    for idx in log.index:
        date = str(log.loc[idx, "trade_date"])
        group = by_date.get(date)
        if group is None or group.empty:
            continue
        if not str(log.loc[idx, "fillable"]):
            log.loc[idx, "fillable"] = str(int((group["filled"] == "1").sum()))
        if not str(log.loc[idx, "filled"]):
            log.loc[idx, "filled"] = str(int((group["filled"] == "1").sum()))
        if not str(log.loc[idx, "exited"]):
            log.loc[idx, "exited"] = str(
                int(group["open_price"].ne("").sum())
            )
        if not str(log.loc[idx, "notes"]):
            log.loc[idx, "notes"] = "预填自 fill_s2_6_trades，待人工复核"
    log.to_csv(log_path, index=False)


def load_all_a1_signals(signals_dir: Path) -> pd.DataFrame:
    """读取全部 s26 信号 CSV，按 a1 判定线取可成交信号（纯函数，可离线测试）。"""
    files = sorted(signals_dir.glob("T_*.csv"))
    if not files:
        return pd.DataFrame()
    frames = [
        load_a_line_signal_csv(path)
        for path in files
    ]
    frame = pd.concat(frames, ignore_index=True)
    return frame[a1_signal_mask(frame)].copy()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="S2-6 A线 trades 预填/回填（只读库，0 写生产）"
    )
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--signals-dir", type=Path,
                        default=PROJECT_ROOT / "s26" / "signals")
    parser.add_argument("--trades-path", type=Path,
                        default=PROJECT_ROOT / "s26" / "trades.csv")
    parser.add_argument("--log-path", type=Path,
                        default=PROJECT_ROOT / "s26" / "daily_log.csv")
    args = parser.parse_args()
    database_name = validate_database_name(args.database)
    engine = engine_for_database(database_name)

    signals = load_all_a1_signals(args.signals_dir)
    with engine.connect() as conn:
        transaction = conn.begin()
        actual_database, database_user = require_read_only(conn)
        if actual_database != database_name:
            raise RuntimeError("实际数据库与预填工具目标不一致")
        rows = prefilled_rows_from_signals(conn, signals)
        read_only = str(conn.execute(
            text("SHOW transaction_read_only")
        ).scalar_one())
        transaction.rollback()
    if read_only != "on":
        raise RuntimeError("预填工具必须运行在只读事务中")

    existing = pd.DataFrame()
    if args.trades_path.exists():
        existing = pd.read_csv(args.trades_path, dtype=str,
                               keep_default_na=False)
    trades = merge_existing(existing, rows)
    args.trades_path.parent.mkdir(parents=True, exist_ok=True)
    trades.to_csv(args.trades_path, index=False, na_rep="")
    update_daily_log_prefill(args.log_path, trades)

    print(f"S2-6 A线 trades 预填完成：{args.trades_path}")
    print(f"  a1 信号={len(signals)} / trades 行={len(trades)} / "
          f"可成交默认={int((trades['filled'] == '1').sum())} / "
          f"待人工={int(trades['filled'].eq('').sum())}")
    print(f"  数据库写入：0 行 / transaction_read_only={read_only}")


if __name__ == "__main__":
    main()
