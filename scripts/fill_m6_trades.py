"""M6 trades 自动预填工具 + 窗口外重放（只读库，不写生产）。

职责（docs/M6_FORWARD_SIM_DESIGN.md §3-4 与 docs/M6_DAILY_SIGNAL.md §3）：
1. 主模式（默认）：读取 m6/signals/T_*.csv 信号清单，从生产库预填
   m6/trades.csv——auction_price=raw_stk_auction(T+1) 09:25 竞价价、
   exit_date/open_price=daily_price(T+1) 开盘、gross/net=按 S2-2 冻结口径
   （T 日 up_limit 应挂单价买入 → T+1 开盘卖，net 扣 20bp）；filled 默认 =
   竞价价 ≤ up_limit(T) 且 T 非一字板（冻结口径可买）。人工字段
   （filled/fill_reason/notes）仅填空，已有值保留，供 9:25 人工复核。
2. 窗口模式（--window START END）：对冻结研究样本外的每个交易日直接从库
   复刻 v2+S2 语义（与 m6_daily_signal 同源）生成信号并按同一口径重放，
   输出 reports/m6_window_evidence_*/ 本地证据资产（不写 m6/trades.csv，
   不污染 M6 前向记录）。

口径说明（与 S2-2 回测可比）：
- gross_return = open_price(T+1) / up_limit(T) − 1；net_return = gross − 0.002。
  up_limit(T) 为信号清单“应挂单价”（M6 设计 §1/§3 冻结字段）。真实 9:25
  竞价价记录在 auction_price 列（U3/g6 第一手数据）；若实际竞价低于挂单价
  属有利成交，在 notes 标注，M6 结束按预登记 g6 判据评估偏差。
- filled 默认仅当 竞价价 ≤ up_limit(T) 且 T 非一字板时置 1（开盘不高于挂单价
  的限价买单必成交）；T 日一字板（冻结口径不可买）与开盘高于挂单价（一字板/
  跳空未成交）置 0；竞价/行情缺失留空待人工。

数据库写入：0 行；只读事务。不接入 run_daily.py 正式产物链。
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping

import pandas as pd
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from board_ladder_v2 import board_streak_from_event  # noqa: E402
from limit_list_d_publication import (  # noqa: E402
    engine_for_database,
    require_read_only,
    sha256,
    validate_database_name,
)
from m6_daily_signal import (  # noqa: E402
    S2_CONTRACT,
    assemble_day_signal,
    concept_theme_features,
    event_rows_to_normalized,
    fmt,
    load_concept_sources,
    load_day_prices,
    load_event_sources,
    load_sh_index,
    load_stock_basic,
    recent_trading_days,
    sh_cum20_single,
    to_float,
)
from walk_forward import market_state  # noqa: E402

TRADES_COLUMNS = [
    "signal_date", "ts_code", "name", "layer", "theme_leader", "overheat",
    "market_state_up", "up_limit", "is_sel_f4", "auction_price", "filled",
    "fill_reason", "exit_date", "open_price", "gross_return", "net_return",
    "notes",
]
MANUAL_COLUMNS = ["filled", "fill_reason", "notes"]
DB_COLUMNS = [
    "auction_price", "exit_date", "open_price", "gross_return", "net_return",
]
SIGNAL_DERIVED_COLUMNS = [
    "signal_date", "ts_code", "name", "layer", "theme_leader", "overheat",
    "market_state_up", "up_limit", "is_sel_f4",
]
COST_BPS = 0.002
BUSINESS_KEY = ["signal_date", "ts_code"]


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


def main_signal_mask(frame: pd.DataFrame) -> pd.Series:
    """旧 main 判定线（v1）= 合格 & 题材领涨全层 & 不过热 & 市场状态非 up。"""
    return (
        (~frame["excluded"].astype(bool))
        & frame["theme_leader"].astype(bool)
        & (~frame["overheat"].astype(bool))
        & (~frame["market_state_up"].astype(bool))
    )


def main_l1_f4_signal_mask(frame: pd.DataFrame) -> pd.Series:
    """M6 判定线 v2 = 合格 & L1 题材领涨 & 首封早(F4) & 不过热 & 市场状态非 up。

    2026-08-16 用户拍板升级（docs/STRATEGY_ROADMAP.md §7.4）：题材领涨且
    layer==L1 且 ll_first_time <= 冻结中位 111039.0（is_sel_f4=True）。
    """
    return (
        main_signal_mask(frame)
        & frame["is_sel_f4"].astype(bool)
        & frame["layer"].astype(str).eq("L1")
    )


def prefill_trade_row(
    signal: Mapping[str, Any],
    t1_date: str | None,
    t1_auction: float | None,
    t1_open: float | None,
    auction_missing_filled: bool = False,
) -> dict[str, str]:
    """单笔信号 → trades 预填行（纯函数，可离线测试）。"""
    row: dict[str, str] = {column: "" for column in TRADES_COLUMNS}
    row["signal_date"] = str(signal["trade_date"])
    row["ts_code"] = str(signal["ts_code"])
    row["name"] = str(signal.get("name") or "")
    row["layer"] = str(signal.get("layer") or "")
    row["theme_leader"] = "1" if signal["theme_leader"] else "0"
    row["overheat"] = "1" if signal["overheat"] else "0"
    row["market_state_up"] = "1" if signal["market_state_up"] else "0"
    row["up_limit"] = fmt(signal["up_limit"])
    row["is_sel_f4"] = "1" if signal["is_sel_f4"] else "0"

    up_limit = to_float(signal["up_limit"])
    one_word_t = bool(signal["one_word_t_open"])
    row["auction_price"] = fmt(t1_auction)
    notes: list[str] = []
    if one_word_t:
        row["filled"] = "0"
        row["fill_reason"] = "T 日一字板（冻结口径不可买）"
        notes.append("预案：一字板不追价（冻结口径不可买）")
    elif up_limit is None:
        row["fill_reason"] = "无 T 日涨停价（数据异常，待人工确认）"
        notes.append("预案：数据异常，待人工确认后决定")
    elif t1_date is None:
        row["fill_reason"] = "无 T+1 交易日（待补充）"
        notes.append("预案：待确认 T+1 交易日")
    elif t1_auction is None:
        if auction_missing_filled:
            row["filled"] = "1"
            row["fill_reason"] = "T+1 竞价缺失，按默认规则（竞价≤涨停价）按挂单价成交"
            notes.append("预案：历史窗口竞价缺失，按默认成交规则（竞价≤涨停价）")
        else:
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
        if t1_open is None and not row["fill_reason"]:
            row["fill_reason"] = "T+1 开盘价缺失（待人工记录）"
    if row["filled"] == "1" and t1_open is not None and up_limit is not None:
        gross = round(t1_open / up_limit - 1.0, 6)
        row["gross_return"] = f"{gross:.6f}"
        row["net_return"] = f"{gross - COST_BPS:.6f}"
    suffix = "预填自 DB，9:25 人工复核"
    row["notes"] = ";".join(notes + [suffix]) if notes else suffix
    return row


def merge_existing(
    existing: pd.DataFrame, new_rows: list[dict[str, str]]
) -> pd.DataFrame:
    """重建 trades.csv：本次重建的信号行派生列一律重算、人工列仅填空保留；
    不在本次重建集合中的历史行原样保留（只增不删，防止判定线切换/漏跑清空）。"""
    by_key: dict[tuple[str, str], dict[str, str]] = {}
    if not existing.empty:
        by_key = {
            (str(r["signal_date"]), str(r["ts_code"])): {
                column: str(r[column]) if column in r and pd.notna(r[column]) else ""
                for column in TRADES_COLUMNS
            }
            for r in existing.to_dict("records")
        }
    merged: list[dict[str, str]] = []
    for row in new_rows:
        key = (row["signal_date"], row["ts_code"])
        prev = by_key.get(key)
        if prev:
            for column in MANUAL_COLUMNS:
                if prev.get(column):
                    row[column] = prev[column]
            by_key.pop(key, None)
        merged.append(row)
    for key in sorted(by_key):
        merged.append(by_key[key])
    merged.sort(key=lambda r: (r["signal_date"], r["ts_code"]))
    return pd.DataFrame(merged, columns=TRADES_COLUMNS)


def next_trading_day(conn: Any, trade_date: str) -> str | None:
    day = conn.execute(text(
        "SELECT min(trade_date) FROM daily_price WHERE trade_date > :d"
    ), {"d": trade_date}).scalar()
    return str(day) if day is not None else None


def load_auction_prices(
    conn: Any, trade_date: str, codes: Iterable[str]
) -> dict[str, float]:
    code_list = sorted(set(codes))
    if not code_list:
        return {}
    rows = conn.execute(text(
        "SELECT ts_code, price FROM raw_stk_auction "
        "WHERE trade_date = :d AND ts_code = ANY(:codes)"
    ), {"d": trade_date, "codes": code_list}).fetchall()
    return {str(r.ts_code): float(r.price) for r in rows}


def load_open_prices(
    conn: Any, trade_date: str, codes: Iterable[str]
) -> dict[str, float]:
    code_list = sorted(set(codes))
    if not code_list:
        return {}
    rows = conn.execute(text(
        "SELECT ts_code, open FROM daily_price "
        "WHERE trade_date = :d AND ts_code = ANY(:codes)"
    ), {"d": trade_date, "codes": code_list}).fetchall()
    return {str(r.ts_code): float(r.open) for r in rows}


def prefilled_rows_from_signals(
    conn: Any,
    signals: pd.DataFrame,
    t1_overrides: Mapping[str, str] | None = None,
    auction_missing_filled: bool = False,
) -> list[dict[str, str]]:
    """按信号日分组批量取 T+1 行情/竞价并生成预填行。

    t1_overrides：signal_date → T+1 交易日。用于 T 为库内最新交易日（T+1 尚无
    行情数据但交易日已确定）的场景，如 run_m6_daily 每日编排；缺省时仍从库
    的下一交易日推导。
    """
    t1_overrides = t1_overrides or {}
    rows: list[dict[str, str]] = []
    for trade_date, group in signals.groupby("trade_date", sort=True):
        t1_date = t1_overrides.get(str(trade_date))
        if t1_date is None:
            t1_date = next_trading_day(conn, str(trade_date))
        codes = [str(c) for c in group["ts_code"]]
        auctions: dict[str, float] = {}
        opens: dict[str, float] = {}
        if t1_date is not None:
            auctions = load_auction_prices(conn, t1_date, codes)
            opens = load_open_prices(conn, t1_date, codes)
        for _, sig in group.iterrows():
            ts_code = str(sig["ts_code"])
            rows.append(prefill_trade_row(
                sig, t1_date,
                auctions.get(ts_code), opens.get(ts_code),
                auction_missing_filled=auction_missing_filled,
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
        for date, group in trades.groupby("signal_date", sort=True)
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
            log.loc[idx, "notes"] = "预填自 fill_m6_trades，待人工复核"
    log.to_csv(log_path, index=False)


def event_day_status(conn: Any, trade_date: str) -> tuple[str, str]:
    """事件层预检：返回 (status, note)。

    ok=有合格 U 事件可正常复刻；no_candidates=当日无 U 事件；
    data_gap=事件层源缺失（如 limit_list_d 缺日，全部 source_gap，冻结口径
    无可合格候选）；error=事件层无数据/非交易日。
    """
    days_desc = recent_trading_days(conn, trade_date, 21)
    if not days_desc or days_desc[0] != trade_date:
        return "error", f"{trade_date} 不是 daily_price 中的交易日"
    days = list(reversed(days_desc))
    prev_date = days[-2] if len(days) > 1 else None
    if prev_date is None:
        return "error", f"{trade_date} 没有前序交易日"
    events = event_rows_to_normalized(
        load_event_sources(conn, prev_date, trade_date)
    )
    day_events = events[events["trade_date"] == trade_date]
    if day_events.empty:
        return "error", f"事件层在 {trade_date} 无数据"
    up = day_events[day_events["event_type"] == "U"]
    if up.empty:
        return "no_candidates", f"{trade_date} 当日无 U 事件"
    eligible = int(up["research_eligible_post_close"].astype(str).eq("True").sum())
    if eligible == 0:
        return "data_gap", (
            f"{trade_date} 事件层源缺失（limit_list_d 缺日，U 事件全部 "
            f"source_gap；冻结口径无可合格候选）"
        )
    return "ok", ""


def daily_signal_frame(
    conn: Any, trade_date: str, selection: str = "main",
    use_substitute: bool = False,
) -> pd.DataFrame:
    """单日库复刻 v2+S2 信号（与 m6_daily_signal.main 同源，供窗口重放）。

    use_substitute=True：kpl 缺席时用替代口径装配预览帧（preview=1），
    供 run_m6_daily 预览模式与验收器复用（见 kpl_substitute_preview）。
    """
    days_desc = recent_trading_days(conn, trade_date, 21)
    if not days_desc or days_desc[0] != trade_date:
        raise RuntimeError(f"{trade_date} 不是 daily_price 中的交易日")
    days = list(reversed(days_desc))
    prev_date = days[-2] if len(days) > 1 else None
    if prev_date is None:
        raise RuntimeError(f"{trade_date} 没有前序交易日，无法计算晋级率")
    if use_substitute:
        from kpl_substitute_preview import substitute_day_artifacts
        artifacts = substitute_day_artifacts(
            conn, trade_date, days, prev_date, selection=selection,
        )
        return artifacts["frame"]

    event_source = load_event_sources(conn, prev_date, trade_date)
    events = event_rows_to_normalized(event_source)
    day_events = events[events["trade_date"] == trade_date].copy()
    prev_events = events[events["trade_date"] == prev_date].copy()
    if day_events.empty:
        raise RuntimeError(f"事件层在 {trade_date} 无数据")

    prev_first_board_codes = set(
        str(code) for code in
        prev_events.loc[
            (prev_events["event_type"] == "U")
            & (pd.to_numeric(prev_events["ll_limit_times"], errors="coerce") == 1),
            "ts_code",
        ]
    )
    day_prices = load_day_prices(conn, trade_date)
    if day_prices.empty:
        raise RuntimeError(f"daily_price 在 {trade_date} 无数据")
    promotion_count = 0
    if prev_first_board_codes:
        prev_df = day_prices[day_prices["ts_code"].isin(prev_first_board_codes)]
        promotion_count = int((prev_df["limit_times"] >= 2).sum())

    concept_frame, event_frame = load_concept_sources(conn, trade_date)
    basic_info = load_stock_basic(conn)
    sh_index = load_sh_index(conn, days)
    sh_map = {
        str(row.trade_date): to_float(row.pct_chg)
        for row in sh_index.itertuples(index=False)
    }
    cum20 = sh_cum20_single(sh_map, days)
    market_state_value = market_state(cum20, S2_CONTRACT)
    sh_index_pct = sh_map.get(trade_date)

    candidate_keys: set[tuple[str, str]] = set()
    dp_index = day_prices.set_index("ts_code").index
    for _, event in day_events[day_events["event_type"] == "U"].iterrows():
        streak = board_streak_from_event(event)
        if streak is None or pd.isna(streak) or int(streak) > 4:
            continue
        ts_code = str(event["ts_code"])
        if ts_code in dp_index:
            candidate_keys.add((trade_date, ts_code))
    theme_leader_map, csd_group = concept_theme_features(
        concept_frame, event_frame, candidate_keys
    )
    frame = assemble_day_signal(
        day_events, prev_first_board_codes, promotion_count,
        theme_leader_map, csd_group, day_prices, basic_info,
        sh_index_pct, market_state_value, selection=selection,
    )
    frame["preview"] = 0
    return frame


def line_metrics(net_returns: list[float]) -> dict[str, Any]:
    n = len(net_returns)
    if n == 0:
        return {"n": 0, "mean": None, "win_rate": None, "pf": None,
                "profit_loss_ratio": None}
    wins = [x for x in net_returns if x > 0]
    losses = [x for x in net_returns if x < 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    avg_win = gross_win / len(wins) if wins else None
    avg_loss = gross_loss / len(losses) if losses else None
    return {
        "n": n,
        "mean": round(sum(net_returns) / n, 6),
        "win_rate": round(len(wins) / n, 6),
        "pf": round(gross_win / gross_loss, 6) if gross_loss > 0 else None,
        "profit_loss_ratio": round(avg_win / avg_loss, 6)
        if avg_win is not None and avg_loss is not None and avg_loss > 0
        else None,
    }


def run_window_evidence(
    conn: Any, start_date: str, end_date: str,
    auction_missing_filled: bool = False,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """窗口外重放：逐日库复刻信号 → 同一口径预填/回放。"""
    calendar = [
        str(day) for day in conn.execute(text(
            "SELECT DISTINCT trade_date FROM daily_price "
            "WHERE trade_date BETWEEN :s AND :e ORDER BY trade_date"
        ), {"s": start_date, "e": end_date}).scalars().all()
    ]
    if not calendar:
        raise RuntimeError(f"窗口 {start_date}..{end_date} 内无交易日")
    rows: list[dict[str, str]] = []
    per_day: list[dict[str, Any]] = []
    for trade_date in calendar:
        status, note = event_day_status(conn, trade_date)
        if status != "ok":
            per_day.append({
                "trade_date": trade_date, "status": status, "note": note,
            })
            continue
        frame = daily_signal_frame(conn, trade_date, selection="main")
        signals = frame[main_signal_mask(frame)].copy()
        per_day.append({
            "trade_date": trade_date,
            "status": "ok",
            "market_state": str(frame["market_state"].iloc[0]),
            "market_state_up": bool(frame["market_state_up"].iloc[0]),
            "overheat": bool(frame["overheat"].iloc[0]),
            "max_board_height": int(frame["max_board_height"].iloc[0]),
            "signals": int(len(signals)),
            "signals_sel_f4": int(signals["is_sel_f4"].astype(bool).sum()),
        })
        rows.extend(prefilled_rows_from_signals(
            conn, signals, auction_missing_filled=auction_missing_filled))
    main_net = [float(r["net_return"]) for r in rows if r["net_return"]]
    sel4_net = [
        float(r["net_return"]) for r in rows
        if r["is_sel_f4"] == "1" and r["net_return"]
    ]
    audit: dict[str, Any] = {
        "mode": "m6_window_evidence",
        "start_date": start_date,
        "end_date": end_date,
        "trade_days": len(calendar),
        "selection": "main（冻结判定线）",
        "semantics": (
            "T 日 up_limit 应挂单价买 → T+1 开盘卖；gross=open/up_limit−1；"
            "net=gross−20bp；filled 默认=竞价≤up_limit 且 T 非一字板；"
            "auction_price=raw_stk_auction(T+1) 真实竞价价"
            + ("；竞价缺失日按默认成交规则（竞价≤涨停价）视为成交"
               if auction_missing_filled else "")
        ),
        "frozen": False,
        "note": "冻结研究样本外（20250116..20260728）补充证据，非 M6 前向判门禁样本",
        "auction_missing_fill": auction_missing_filled,
        "auction_missing_fills": int(sum(
            1 for r in rows
            if r["filled"] == "1"
            and r["fill_reason"].startswith("T+1 竞价缺失，按默认规则")
        )),
        "data_gap_days": [
            d["trade_date"] for d in per_day if d["status"] == "data_gap"
        ],
        "per_day": per_day,
        "lines": {"main": line_metrics(main_net), "sel_f4": line_metrics(sel4_net)},
    }
    return rows, audit


def write_window_asset(
    rows: list[dict[str, str]],
    audit: dict[str, Any],
    output_dir: Path,
    commit: str,
    dirty: bool,
    read_only: str,
) -> Path:
    output_dir = output_dir.resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if output_dir.parent != reports_root:
        raise RuntimeError("窗口证据输出目录必须直接位于项目 reports/ 下")
    if output_dir.exists():
        raise RuntimeError(f"输出目录已存在，拒绝覆盖: {output_dir}")
    reports_root.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".m6_window_evidence_",
                                      dir=reports_root))
    os.chmod(temporary, 0o700)
    frame = pd.DataFrame(rows, columns=TRADES_COLUMNS)
    trades_path = temporary / "window_trades.csv.gz"
    with gzip.open(trades_path, "wt", encoding="utf-8", newline="") as stream:
        frame.to_csv(stream, index=False, na_rep="")
    audit["trades_rows"] = int(len(frame))
    audit["unique_keys"] = int(
        frame[["signal_date", "ts_code"]].drop_duplicates().shape[0]
    )
    audit_path = temporary / "audit.json"
    with audit_path.open("w", encoding="utf-8") as stream:
        json.dump(audit, stream, ensure_ascii=False, indent=2, sort_keys=True)
    os.chmod(audit_path, 0o600)
    manifest = {
        "mode": "m6_window_evidence",
        "status": "complete",
        "start_date": audit["start_date"],
        "end_date": audit["end_date"],
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "git_commit": commit,
        "git_dirty": dirty,
        "frozen": False,
        "script": "scripts/fill_m6_trades.py",
        "script_sha256": sha256(Path(__file__).resolve()),
        "outputs": {
            "window_trades.csv.gz": {
                "sha256": sha256(trades_path),
                "rows": int(len(frame)),
            },
        },
        "audit_sha256": sha256(audit_path),
        "database_writes": 0,
        "transaction_read_only": read_only,
    }
    manifest_path = temporary / "manifest.json"
    with manifest_path.open("w", encoding="utf-8") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2, sort_keys=True)
    os.chmod(manifest_path, 0o600)
    os.replace(temporary, output_dir)
    return output_dir


def main() -> None:
    parser = argparse.ArgumentParser(
        description="M6 trades 自动预填（信号清单×库）与窗口外重放；只读库"
    )
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--signals-dir", type=Path,
                        default=PROJECT_ROOT / "m6" / "signals")
    parser.add_argument("--trades-path", type=Path,
                        default=PROJECT_ROOT / "m6" / "trades.csv")
    parser.add_argument("--log-path", type=Path,
                        default=PROJECT_ROOT / "m6" / "daily_log.csv")
    parser.add_argument("--date", help="只处理指定信号日 T（YYYYMMDD）")
    parser.add_argument("--window", nargs=2, metavar=("START", "END"),
                        help="窗口外重放（YYYYMMDD YYYYMMDD），输出 reports/ 证据资产")
    parser.add_argument("--auction-missing-assume-filled", action="store_true",
                        help="仅 --window：T+1 竞价缺失时按默认规则（竞价≤涨停价）视为成交"
                             "（历史窗口 raw_stk_auction 缺失期）")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    database_name = validate_database_name(args.database)
    commit, dirty = git_state()
    engine = engine_for_database(database_name)

    if args.auction_missing_assume_filled and args.window is None:
        raise RuntimeError(
            "--auction-missing-assume-filled 仅用于 --window 窗口重放"
        )
    if args.window is not None:
        start_date, end_date = args.window
        if start_date > end_date:
            raise RuntimeError("--window 起始晚于结束")
        with engine.connect() as conn:
            transaction = conn.begin()
            actual_database, database_user = require_read_only(conn)
            if actual_database != database_name:
                raise RuntimeError("实际数据库与预填工具目标不一致")
            rows, audit = run_window_evidence(
                conn, start_date, end_date,
                auction_missing_filled=args.auction_missing_assume_filled,
            )
            read_only = str(conn.execute(
                text("SHOW transaction_read_only")
            ).scalar_one())
            transaction.rollback()
        if read_only != "on":
            raise RuntimeError("预填工具必须运行在只读事务中")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_dir = args.output_dir or (
            PROJECT_ROOT / "reports"
            / f"m6_window_evidence_{start_date}_{end_date}_{commit[:12]}_{stamp}"
        )
        output_dir = write_window_asset(
            rows, audit, output_dir, commit, dirty, read_only
        )
        print(f"M6 窗口外重放（{start_date}..{end_date}）完成：{output_dir}")
        print(f"  交易日={audit['trade_days']} / 信号={len(rows)} "
              f"/ 可成交默认={sum(1 for r in rows if r['filled'] == '1')}")
        if audit["auction_missing_fills"]:
            print(f"  其中竞价缺失按默认规则成交="
                  f"{audit['auction_missing_fills']} 笔")
        for line, metrics in audit["lines"].items():
            print(f"  {line}: {metrics}")
        empty_days = [d["trade_date"] for d in audit["per_day"]
                      if d.get("signals", 0) == 0]
        gap_days = audit["data_gap_days"]
        print(f"  空仓/无信号日={len(empty_days)} / 数据缺口日={len(gap_days)}")
        if gap_days:
            print(f"  gap: {','.join(gap_days)}")
        return

    signal_dir = args.signals_dir.resolve()
    files = sorted(signal_dir.glob("T_*.csv"))
    if args.date:
        files = [f for f in files if f.name == f"T_{args.date}.csv"]
    if not files:
        raise RuntimeError(f"信号目录无 T_*.csv: {signal_dir}")
    frames = [
        pd.read_csv(path, dtype=str, keep_default_na=False) for path in files
    ]
    frame = pd.concat(frames, ignore_index=True)
    for column in ("excluded", "theme_leader", "overheat", "market_state_up",
                   "is_sel_f4", "one_word_t_open"):
        if column not in frame.columns:
            raise RuntimeError(f"信号 CSV 缺少列: {column}")
    frame["excluded"] = frame["excluded"].astype(str).eq("True").astype(bool)
    frame["theme_leader"] = frame["theme_leader"].astype(str).eq("True").astype(bool)
    frame["overheat"] = frame["overheat"].astype(str).eq("True").astype(bool)
    frame["market_state_up"] = frame["market_state_up"].astype(str).eq("True").astype(bool)
    frame["is_sel_f4"] = frame["is_sel_f4"].astype(str).eq("True").astype(bool)
    frame["one_word_t_open"] = frame["one_word_t_open"].astype(str).eq("True").astype(bool)
    signals = frame[main_signal_mask(frame)].copy()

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

    print(f"M6 trades 预填完成：{args.trades_path}")
    print(f"  信号行={len(signals)} / trades 行={len(trades)} / "
          f"可成交默认={int((trades['filled'] == '1').sum())} / "
          f"待人工={int(trades['filled'].eq('').sum())}")
    print(f"  数据库写入：0 行 / transaction_read_only={read_only}")


if __name__ == "__main__":
    main()
