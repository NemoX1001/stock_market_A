"""趋势/主升浪 最简信号 + 回测（只读，0 写库）。

依据：`docs/TREND_MAIN_WAVE_BACKTEST_DESIGN.md`（D1–D8 已拍板，2026-08-23）。
信号 = 250 日新高锚 + P1(amount_ma20≥2亿) + 冻结阈值
（prior_base_days≥9 × volume_ratio≥1.70 × industry_ret20_spread≤0.068 × up）。
买入 T+1 开盘；离场主口径 = 收盘 running peak 回撤 −15% + 250 日时间止损。

只读：`SET default_transaction_read_only = on`，0 写库；输出 CSV/JSON 到
`reports/trend_main_wave_backtest/`。
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable, Mapping

import numpy as np
import pandas as pd
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from stk_auction_availability import engine_for_database  # noqa: E402
from trend_main_wave_annotator import (  # noqa: E402
    load_stock_basic,
    require_read_only,
)

DEFAULT_ANNOTATOR_DIR = (
    PROJECT_ROOT / "reports" / "trend_main_wave_annotator"
    / "20030101_20050101_latest"
)
DEFAULT_PRECHECK_DIR = (
    PROJECT_ROOT / "reports" / "trend_main_wave_precheck"
    / "20030101_20050101_latest"
)

FROZEN_THRESHOLDS = {
    "prior_base_days_min": 9.0,
    "volume_ratio_min": 1.70,
    "industry_ret20_spread_max": 0.068,
    "market_state": "up",
}

POOLS = {
    "P1": lambda df: df["amount_ma20_yi"] >= 2.0,
    "P2": lambda df: df["amount_ma20_yi"] >= 5.0,
    "P3": lambda df: df["amount_ma20_yi"] < 2.0,
    "P0": lambda df: pd.Series(True, index=df.index),
}

EXIT_RULES = ["trail15", "trail10", "trail20", "atr20", "ma60", "label_exit"]
COSTS = [0.0010, 0.0015, 0.0020]
MAIN_COST = 0.0015


def read_csv_gz(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype={"ts_code": str, "t0": str, "industry": str})


def parse_label_true(series: pd.Series) -> pd.Series:
    """把预检 CSV 的 label 字符串映射为布尔（字符串 'false' 不得误判为真）。"""
    return series.astype(str).str.lower().isin(["true", "1"])


def apply_signal_filters(
    features: pd.DataFrame, thresholds: Mapping[str, Any]
) -> pd.DataFrame:
    """按候选池与冻结阈值过滤锚点，返回可交易信号。"""
    df = features.copy()
    mask = (
        (pd.to_numeric(df["prior_base_days"], errors="coerce")
         >= float(thresholds["prior_base_days_min"]))
        & (pd.to_numeric(df["volume_ratio"], errors="coerce")
           >= float(thresholds["volume_ratio_min"]))
        & (pd.to_numeric(df["industry_ret20_spread"], errors="coerce")
           <= float(thresholds["industry_ret20_spread_max"]))
        & (df["market_state"].astype(str) == str(thresholds["market_state"]))
    )
    return df.loc[mask].copy()


def prepare_price_frame(frame: pd.DataFrame, info: Mapping[str, str]) -> pd.DataFrame:
    list_date = info.get("list_date", "")
    if list_date:
        frame = frame[frame["trade_date"] >= list_date]
    out = frame.copy()
    for col in ("open", "high", "low", "close", "pre_close", "adj_factor",
                "amount", "up_limit", "down_limit"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    adj = out["adj_factor"]
    out["adj_open"] = out["open"] * adj
    out["adj_high"] = out["high"] * adj
    out["adj_low"] = out["low"] * adj
    out["adj_close"] = out["close"] * adj
    for col in ("adj_open", "adj_high", "adj_low", "adj_close"):
        out[f"{col}_ffill"] = out[col].ffill()
    return out


def _deferred_exit_idx(
    trigger_idx: int,
    end_cap: int,
    close: np.ndarray,
    down_limit: np.ndarray,
    adj_factor: np.ndarray,
    limit_tol: float,
    defer_max: int,
) -> tuple[int, bool]:
    """一字跌停/复权缺失顺延；返回 (exit_idx, held_over)。"""
    last_valid = -1
    for k in range(trigger_idx, min(trigger_idx + defer_max + 1, end_cap + 1)):
        valid = (
            np.isfinite(adj_factor[k]) and adj_factor[k] > 0
            and np.isfinite(close[k]) and close[k] > 0
        )
        if valid:
            last_valid = k
            if np.isfinite(down_limit[k]):
                if close[k] > down_limit[k] * (1 + limit_tol):
                    return k, False
            else:
                return k, False
    if last_valid >= 0:
        return last_valid, True
    return trigger_idx, True


def simulate_trade(
    code: str,
    frame: pd.DataFrame,
    t0: str,
    exit_rule: str,
    trail: float = 0.15,
    atr_mult: float = 2.5,
    max_hold: int = 250,
    limit_tol: float = 0.01,
    defer_max: int = 5,
) -> dict[str, Any] | None:
    """模拟单笔波段；返回成交记录，或 None 表示不可买/复权缺失。"""
    if t0 not in set(frame["trade_date"]):
        return None
    dates = frame["trade_date"].to_numpy()
    open_ = frame["open"].to_numpy(dtype="float64")
    close = frame["close"].to_numpy(dtype="float64")
    adj_factor = frame["adj_factor"].to_numpy(dtype="float64")
    up_limit = frame["up_limit"].to_numpy(dtype="float64")
    down_limit = frame["down_limit"].to_numpy(dtype="float64")
    adj_open = frame["adj_open"].to_numpy(dtype="float64")
    adj_close = frame["adj_close"].to_numpy(dtype="float64")
    adj_close_ffill = frame["adj_close_ffill"].to_numpy(dtype="float64")

    idx = int(np.flatnonzero(dates == t0)[0])
    entry_idx = idx + 1
    n = len(dates)
    if entry_idx >= n:
        return None
    if not (np.isfinite(adj_factor[entry_idx]) and adj_factor[entry_idx] > 0):
        return None
    if not (np.isfinite(open_[entry_idx]) and open_[entry_idx] > 0):
        return None
    if not np.isfinite(adj_open[entry_idx]) or adj_open[entry_idx] <= 0:
        return None
    if np.isfinite(up_limit[entry_idx]) and open_[entry_idx] >= up_limit[entry_idx] * (1 - limit_tol):
        return None

    entry_price = float(adj_open[entry_idx])
    end_cap = min(entry_idx + max_hold, n - 1)
    exit_idx = end_cap
    time_stop = True
    held_over = False

    if exit_rule in ("trail15", "trail10", "trail20"):
        trail = {"trail15": 0.15, "trail10": 0.10, "trail20": 0.20}[exit_rule]
        peak = entry_price
        for k in range(entry_idx, end_cap + 1):
            valid = (
                np.isfinite(adj_factor[k]) and adj_factor[k] > 0
                and np.isfinite(close[k]) and close[k] > 0
            )
            if valid:
                peak = max(peak, float(adj_close[k]))
                if adj_close[k] <= peak * (1 - trail):
                    exit_idx, held_over = _deferred_exit_idx(
                        k, end_cap, close, down_limit, adj_factor,
                        limit_tol, defer_max,
                    )
                    time_stop = False
                    break
            else:
                peak = max(peak, float(adj_close_ffill[k]))
        if time_stop:
            for k in range(end_cap, entry_idx - 1, -1):
                valid = (
                    np.isfinite(adj_factor[k]) and adj_factor[k] > 0
                    and np.isfinite(close[k]) and close[k] > 0
                )
                if valid:
                    exit_idx = k
                    break

    elif exit_rule == "atr20":
        tr = pd.DataFrame({
            "h": frame["adj_high"].ffill(),
            "l": frame["adj_low"].ffill(),
            "c": frame["adj_close_ffill"],
        })
        prev_c = tr["c"].shift(1)
        tr["tr"] = np.maximum.reduce([
            tr["h"] - tr["l"],
            (tr["h"] - prev_c).abs(),
            (tr["l"] - prev_c).abs(),
        ])
        atr = tr["tr"].rolling(20, min_periods=20).mean().to_numpy(dtype="float64")
        peak = entry_price
        stop = entry_price - atr_mult * (atr[entry_idx] if np.isfinite(atr[entry_idx]) else 0.0)
        for k in range(entry_idx, end_cap + 1):
            valid = (
                np.isfinite(adj_factor[k]) and adj_factor[k] > 0
                and np.isfinite(close[k]) and close[k] > 0
            )
            if valid:
                peak = max(peak, float(adj_close[k]))
                if np.isfinite(atr[k]) and atr[k] > 0:
                    stop = peak - atr_mult * atr[k]
                if adj_close[k] <= stop:
                    exit_idx, held_over = _deferred_exit_idx(
                        k, end_cap, close, down_limit, adj_factor,
                        limit_tol, defer_max,
                    )
                    time_stop = False
                    break

    elif exit_rule == "ma60":
        ma60 = pd.Series(adj_close_ffill).rolling(60, min_periods=60).mean().to_numpy(dtype="float64")
        for k in range(entry_idx, end_cap + 1):
            valid = (
                np.isfinite(adj_factor[k]) and adj_factor[k] > 0
                and np.isfinite(close[k]) and close[k] > 0
            )
            if valid and np.isfinite(ma60[k]) and adj_close[k] < ma60[k]:
                exit_idx, held_over = _deferred_exit_idx(
                    k, end_cap, close, down_limit, adj_factor,
                    limit_tol, defer_max,
                )
                time_stop = False
                break

    elif exit_rule == "label_exit":
        peak = entry_price
        peak_idx = entry_idx
        for k in range(entry_idx, min(entry_idx + 60, end_cap) + 1):
            if np.isfinite(adj_close[k]):
                if adj_close[k] > peak:
                    peak = float(adj_close[k])
                    peak_idx = k
        for k in range(peak_idx, end_cap + 1):
            valid = (
                np.isfinite(adj_factor[k]) and adj_factor[k] > 0
                and np.isfinite(close[k]) and close[k] > 0
            )
            if valid and adj_close[k] <= peak * (1 - 0.15):
                exit_idx, held_over = _deferred_exit_idx(
                    k, end_cap, close, down_limit, adj_factor,
                    limit_tol, defer_max,
                )
                time_stop = False
                break

    exit_price = float(adj_close[exit_idx]) if np.isfinite(adj_close[exit_idx]) else float(adj_close_ffill[exit_idx])
    if not np.isfinite(exit_price) or exit_price <= 0:
        return None
    gross_ret = exit_price / entry_price - 1.0
    return {
        "ts_code": code,
        "t0": t0,
        "entry_date": str(dates[entry_idx]),
        "exit_date": str(dates[exit_idx]),
        "entry_adj": round(entry_price, 6),
        "exit_adj": round(exit_price, 6),
        "gross_ret": round(float(gross_ret), 8),
        "duration_days": int(exit_idx - entry_idx),
        "exit_rule": exit_rule,
        "time_stop": bool(time_stop),
        "held_over": bool(held_over),
    }


def backtest_signals(
    signals: pd.DataFrame,
    price_frames: Mapping[str, pd.DataFrame],
    exit_rule: str,
) -> tuple[list[dict[str, Any]], int]:
    trades: list[dict[str, Any]] = []
    unavailable = 0
    for row in signals.itertuples(index=False):
        code = str(row.ts_code)
        frame = price_frames.get(code)
        if frame is None or len(frame) < 2:
            unavailable += 1
            continue
        trade = simulate_trade(code, frame, str(row.t0), exit_rule)
        if trade is None:
            unavailable += 1
            continue
        trade["pool"] = str(row.pool)
        trades.append(trade)
    return trades, unavailable


def trade_stats(trades: list[dict[str, Any]], cost: float) -> dict[str, Any]:
    if not trades:
        return {"n": 0}
    df = pd.DataFrame(trades)
    df["net_ret"] = df["gross_ret"] - 2 * cost
    wins = df.loc[df["net_ret"] > 0, "net_ret"]
    losses = df.loc[df["net_ret"] < 0, "net_ret"]
    gross_profit = float(wins.sum()) if len(wins) else 0.0
    gross_loss = float(losses.sum()) if len(losses) else 0.0
    pf = gross_profit / abs(gross_loss) if gross_loss else float("inf")
    payoff = (
        (float(wins.mean()) / abs(float(losses.mean())))
        if len(wins) and len(losses) else None
    )
    return {
        "n": int(len(df)),
        "mean_net": round(float(df["net_ret"].mean()), 6),
        "median_net": round(float(df["net_ret"].median()), 6),
        "win_rate": round(float((df["net_ret"] > 0).mean()), 6),
        "pf": round(pf, 6) if np.isfinite(pf) else None,
        "payoff": round(payoff, 6) if payoff is not None else None,
        "median_duration": round(float(df["duration_days"].median()), 2),
        "max_net": round(float(df["net_ret"].max()), 6),
        "min_net": round(float(df["net_ret"].min()), 6),
    }


def add_trade_daily_returns(
    daily: dict[str, list[float]],
    trade: Mapping[str, Any],
    frame: pd.DataFrame,
    cost: float,
) -> None:
    """把单笔交易的逐日净收益并入 daily 聚合；entry/exit 日各扣一次成本。"""
    dates = frame["trade_date"].to_numpy()
    adj_close = frame["adj_close_ffill"].to_numpy(dtype="float64")
    try:
        entry_idx = int(np.flatnonzero(dates == trade["entry_date"])[0])
        exit_idx = int(np.flatnonzero(dates == trade["exit_date"])[0])
    except IndexError:
        return
    for k in range(entry_idx, exit_idx + 1):
        prev = trade["entry_adj"] if k == entry_idx else adj_close[k - 1]
        if prev and np.isfinite(prev) and np.isfinite(adj_close[k]):
            ret = float(adj_close[k] / prev - 1.0)
        else:
            ret = 0.0
        if k == entry_idx:
            ret -= cost
        if k == exit_idx:
            ret -= cost
        daily.setdefault(str(dates[k]), []).append(ret)


def equity_from_daily(
    daily: Mapping[str, list[float]],
) -> tuple[pd.DataFrame, float]:
    """由 daily 日收益聚合得到 (日净值 DataFrame, 最大回撤)。"""
    columns = ["trade_date", "daily_ret", "equity"]
    if not daily:
        return pd.DataFrame(columns=columns), 0.0
    rows: list[dict[str, Any]] = []
    equity = 1.0
    peak = -np.inf
    max_dd = 0.0
    for day in sorted(daily):
        ret = float(np.mean(daily[day]))
        equity *= (1.0 + ret)
        rows.append({
            "trade_date": day,
            "daily_ret": round(ret, 10),
            "equity": round(equity, 10),
        })
        peak = max(peak, equity)
        if peak > 0:
            max_dd = min(max_dd, equity / peak - 1.0)
    return pd.DataFrame(rows, columns=columns), float(max_dd)


def equity_daily(
    trades: list[dict[str, Any]],
    price_frames: Mapping[str, pd.DataFrame],
    cost: float,
) -> pd.DataFrame:
    """逐日等权 mark-to-market，返回 trade_date/daily_ret/equity。"""
    daily: dict[str, list[float]] = {}
    for t in trades:
        frame = price_frames.get(t["ts_code"])
        if frame is None:
            continue
        add_trade_daily_returns(daily, t, frame, cost)
    eq_df, _ = equity_from_daily(daily)
    return eq_df


def equity_curve(
    trades: list[dict[str, Any]],
    price_frames: Mapping[str, pd.DataFrame],
    cost: float,
) -> tuple[list[float], float]:
    """返回 (净值序列, 最大回撤)，净值首项为 1.0。"""
    eq_df = equity_daily(trades, price_frames, cost)
    if eq_df.empty:
        return [1.0], 0.0
    equity = [1.0] + eq_df["equity"].tolist()
    peak = -np.inf
    max_dd = 0.0
    for value in equity:
        peak = max(peak, value)
        if peak > 0:
            max_dd = min(max_dd, value / peak - 1.0)
    return equity, float(max_dd)


def gate_eval(
    stats: dict[str, Any],
    max_dd: float,
    trades: list[dict[str, Any]] | None = None,
    oos: bool = False,
) -> dict[str, Any]:
    if stats.get("n", 0) == 0:
        gates: dict[str, Any] = {
            "e1": False, "e2": False, "e3": False, "e4": False, "e5": False,
        }
        gates["e6"] = False if trades is not None else None
        return gates
    e1 = stats.get("mean_net", 0.0) > 0
    e2 = stats.get("pf") is not None and stats["pf"] >= 1
    e3 = stats.get("payoff") is not None and stats["payoff"] >= 1
    e4 = max_dd >= -0.30
    e5 = stats["n"] >= 100
    gates = {"e1": e1, "e2": e2, "e3": e3, "e4": e4, "e5": e5}
    if trades is not None:
        years = {int(str(t["entry_date"])[:4]) for t in trades}
        gates["e6"] = len(years) >= 3
    else:
        gates["e6"] = None
    return gates


def year_breakdown(
    trades: list[dict[str, Any]], cost: float
) -> list[dict[str, Any]]:
    """按买入自然年拆统计，供 e6 日历门禁与 by-year 描述。"""
    if not trades:
        return []
    df = pd.DataFrame(trades)
    df["year"] = df["entry_date"].astype(str).str[:4]
    rows: list[dict[str, Any]] = []
    for year, group in df.groupby("year"):
        stats = trade_stats(group.to_dict("records"), cost)
        stats["year"] = str(year)
        rows.append(stats)
    return rows


def atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".partial", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, default=str)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def write_gz_csv(path: Path, frame: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
        frame.to_csv(stream, index=False)
    os.chmod(path, 0o600)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--annotator-dir", type=Path, default=DEFAULT_ANNOTATOR_DIR)
    parser.add_argument("--precheck-dir", type=Path, default=DEFAULT_PRECHECK_DIR)
    parser.add_argument("--data-start", default="20030101")
    parser.add_argument("--analysis-start", default="20050101")
    parser.add_argument("--end", default="99991231")
    parser.add_argument("--outdir", type=Path, default=None)
    parser.add_argument("--walk-forward", action="store_true")
    args = parser.parse_args()

    run_end = "latest" if args.end in ("99991231", "") else args.end
    outdir = args.outdir or (
        PROJECT_ROOT / "reports" / "trend_main_wave_backtest"
        / f"{args.data_start}_{args.analysis_start}_{run_end}"
    )

    features = read_csv_gz(args.precheck_dir / "feature_bucket.csv.gz")
    features["year"] = features["t0"].astype(str).str[:4]
    features["label_true"] = parse_label_true(features["label"])

    main_signals: dict[str, pd.DataFrame] = {}
    for pool_name, pool_mask in POOLS.items():
        sub = features[pool_mask(features)].copy()
        sub["pool"] = pool_name
        main_signals[pool_name] = apply_signal_filters(sub, FROZEN_THRESHOLDS)

    oos_signals: dict[int, pd.DataFrame] = {}
    if args.walk_forward:
        oos_signals = run_walk_forward(features)

    run_specs: list[dict[str, Any]] = []
    for pool_name in ("P1", "P2", "P3", "P0"):
        for exit_rule in EXIT_RULES:
            run_specs.append({
                "line": f"{pool_name}:{exit_rule}",
                "pool": pool_name,
                "exit_rule": exit_rule,
                "n_signals": int(len(main_signals[pool_name])),
            })
    wf_years: list[int] = []
    wf_n_signals: dict[int, int] = {}
    if args.walk_forward:
        wf_years = sorted(oos_signals)
        wf_n_signals = {year: int(len(sig)) for year, sig in oos_signals.items()}
        for year in wf_years:
            run_specs.append({
                "line": f"WF:{year}:trail15",
                "pool": "P1",
                "exit_rule": "trail15",
                "n_signals": wf_n_signals[year],
            })

    # 按个股索引信号，流式只读撮合后即丢弃该股日线，避免全市场日线常驻内存。
    pending: dict[str, list[tuple[str, str, str, str]]] = {}
    for pool_name in ("P1", "P2", "P3", "P0"):
        sig = main_signals[pool_name]
        for row in sig.itertuples(index=False):
            code = str(row.ts_code)
            t0 = str(row.t0)
            for exit_rule in EXIT_RULES:
                pending.setdefault(code, []).append(
                    (f"{pool_name}:{exit_rule}", pool_name, exit_rule, t0)
                )
    if args.walk_forward:
        for year in wf_years:
            line = f"WF:{year}:trail15"
            for row in oos_signals[year].itertuples(index=False):
                pending.setdefault(str(row.ts_code), []).append(
                    (line, "P1", "trail15", str(row.t0))
                )
    signal_counts = {
        pool: int(len(main_signals[pool])) for pool in ("P1", "P2", "P3", "P0")
    }
    del features, main_signals, oos_signals

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        database, user = require_read_only(conn)
        basics = load_stock_basic(conn)

    print(
        f"数据库 {database}（用户 {user}）只读事务；数据库写入 0 行"
    )
    print(
        f"数据 {args.data_start}..{args.end} / 冻结阈值 {FROZEN_THRESHOLDS} / "
        f"离场 {EXIT_RULES} / 成本 {COSTS}"
    )
    print("主口径信号 " + " ".join(f"{k}={v}" for k, v in signal_counts.items()))
    if args.walk_forward:
        print(f"walk-forward OOS 年 {wf_years} / OOS 信号 {sum(wf_n_signals.values())}")

    trades_by_line: dict[str, list[dict[str, Any]]] = {
        spec["line"]: [] for spec in run_specs
    }
    daily_by_line: dict[str, dict[str, list[float]]] = {
        spec["line"]: {} for spec in run_specs
    }
    unavailable_by_line: dict[str, int] = {
        spec["line"]: 0 for spec in run_specs
    }
    processed_stocks = 0

    with engine.connect() as conn:
        database, user = require_read_only(conn)
        for code, frame in iter_price_frames(conn, args.data_start, args.end):
            entries = pending.get(code)
            if not entries:
                continue
            info = basics.get(code, {"name": "", "market": "", "list_date": ""})
            prepared = prepare_price_frame(frame, info)
            if len(prepared) < 2:
                for line, _, _, _ in entries:
                    unavailable_by_line[line] += 1
                continue
            for line, pool_name, exit_rule, t0 in entries:
                trade = simulate_trade(code, prepared, t0, exit_rule)
                if trade is None:
                    unavailable_by_line[line] += 1
                    continue
                trade["line"] = line
                trade["pool"] = pool_name
                trade["gross_ret"] = float(trade["gross_ret"])
                trades_by_line[line].append(trade)
                add_trade_daily_returns(
                    daily_by_line[line], trade, prepared, MAIN_COST
                )
            processed_stocks += 1
            if processed_stocks % 200 == 0:
                print(f"  已处理 {processed_stocks} 只含信号个股（只读流式）")

    print(f"处理含信号个股 {processed_stocks} / 信号股数 {len(pending)}")

    summary: dict[str, Any] = {
        "database": database,
        "user": user,
        "frozen_thresholds": FROZEN_THRESHOLDS,
        "main": {},
        "walk_forward": {},
    }
    main_equity_df: pd.DataFrame | None = None
    for spec in run_specs:
        line = spec["line"]
        if line.startswith("WF:"):
            continue
        trades = trades_by_line[line]
        unavailable = unavailable_by_line[line]
        stats = trade_stats(trades, MAIN_COST)
        eq_df, max_dd = equity_from_daily(daily_by_line[line])
        summary["main"][line] = {
            "signals": spec["n_signals"],
            "trades": stats["n"] if "n" in stats else 0,
            "unavailable": unavailable,
            "stats": stats,
            "max_dd": max_dd,
            "gates": gate_eval(stats, max_dd, trades),
            "median_hold_ge15": bool(stats.get("median_duration", 0) >= 15),
            "by_year": year_breakdown(trades, MAIN_COST),
            "net_by_cost": {
                f"{int(c*10000)}bp": trade_stats(trades, c) for c in COSTS
            },
        }
        if line == "P1:trail15":
            main_equity_df = eq_df
            print(
                f"[{line}] 信号={spec['n_signals']} 成交={stats.get('n',0)} "
                f"不可买={unavailable} mean_net={stats.get('mean_net')} "
                f"PF={stats.get('pf')} 盈亏比={stats.get('payoff')} "
                f"max_dd={max_dd:.4f}"
            )

    if args.walk_forward:
        oos_trades: list[dict[str, Any]] = []
        oos_daily: dict[str, list[float]] = {}
        for year in wf_years:
            line = f"WF:{year}:trail15"
            trades = trades_by_line.get(line, [])
            unavailable = unavailable_by_line.get(line, 0)
            oos_trades.extend(trades)
            stats = trade_stats(trades, MAIN_COST)
            eq_df, max_dd = equity_from_daily(daily_by_line.get(line, {}))
            summary["walk_forward"][str(year)] = {
                "signals": wf_n_signals[year],
                "trades": stats["n"] if "n" in stats else 0,
                "unavailable": unavailable,
                "stats": stats,
                "max_dd": max_dd,
                "gates": gate_eval(stats, max_dd, trades),
            }
            for day, rets in daily_by_line.get(line, {}).items():
                oos_daily.setdefault(day, []).extend(rets)
        oos_stats = trade_stats(oos_trades, MAIN_COST)
        oos_eq_df, oos_dd = equity_from_daily(oos_daily)
        summary["walk_forward"]["OOS_total"] = {
            "stats": oos_stats, "max_dd": oos_dd,
            "gates": gate_eval(oos_stats, oos_dd, oos_trades, oos=True),
        }

    trades_rows: list[dict[str, Any]] = [
        trade for trades in trades_by_line.values() for trade in trades
    ]
    trades_df = pd.DataFrame(trades_rows)
    summary_path = outdir / "summary.json"
    trades_path = outdir / "trades.csv.gz"
    equity_path = outdir / "equity_daily.csv.gz"
    manifest_path = outdir / "manifest.json"
    write_gz_csv(trades_path, trades_df)
    if main_equity_df is not None:
        write_gz_csv(equity_path, main_equity_df)
    else:
        write_gz_csv(equity_path, pd.DataFrame(columns=["trade_date", "daily_ret", "equity"]))
    atomic_write_json(summary_path, summary)
    atomic_write_json(manifest_path, {
        "database": database,
        "user": user,
        "data_start": args.data_start,
        "analysis_start": args.analysis_start,
        "end": args.end,
        "walk_forward": args.walk_forward,
        "outputs": {
            "trades_csv": str(trades_path),
            "trades_rows": int(len(trades_df)),
            "equity_daily_csv": str(equity_path),
            "summary_json": str(summary_path),
        },
    })
    print(f"  trades -> {trades_path}")
    print(f"  equity_daily -> {equity_path}")
    print(f"  summary -> {summary_path}")
    print(f"  manifest -> {manifest_path}")


def run_walk_forward(
    features: pd.DataFrame,
    first_oos_year: int = 2015,
    grid_pbd: tuple[float, ...] = (1.0, 3.0, 5.0, 9.0, 13.0, 19.0, 30.0),
    grid_vr: tuple[float, ...] = (1.0, 1.2, 1.5, 1.7, 2.0),
    grid_spread: tuple[float, ...] = (0.02, 0.05, 0.068, 0.10),
) -> dict[int, pd.DataFrame]:
    """扩窗年度步进：用截至上一年末数据选阈值，应用到当年。"""
    years = sorted(set(int(y) for y in features["year"] if y.isdigit()))
    out: dict[int, pd.DataFrame] = {}
    for year in years:
        if year < first_oos_year:
            continue
        past = features[features["year"].astype(int) < year].copy()
        past = past[POOLS["P1"](past)].copy()
        if past.empty:
            continue
        best = None
        best_score = -1.0
        for pbd in grid_pbd:
            for vr in grid_vr:
                for spread in grid_spread:
                    m = (
                        (pd.to_numeric(past["prior_base_days"], errors="coerce") >= pbd)
                        & (pd.to_numeric(past["volume_ratio"], errors="coerce") >= vr)
                        & (pd.to_numeric(past["industry_ret20_spread"], errors="coerce") <= spread)
                        & (past["market_state"].astype(str) == "up")
                    )
                    sub = past.loc[m]
                    if len(sub) < 50:
                        continue
                    score = float(sub["label_true"].mean())
                    if score > best_score:
                        best_score = score
                        best = (pbd, vr, spread)
        if best is None:
            continue
        thresholds = {
            "prior_base_days_min": best[0],
            "volume_ratio_min": best[1],
            "industry_ret20_spread_max": best[2],
            "market_state": "up",
        }
        cur = features[features["year"].astype(int) == year].copy()
        cur = cur[POOLS["P1"](cur)].copy()
        cur["pool"] = "P1"
        out[year] = apply_signal_filters(cur, thresholds)
    return out


def iter_price_frames(
    conn, start: str, end: str, batch_size: int = 200_000
) -> Iterable[tuple[str, pd.DataFrame]]:
    """用服务端游标流式读取 daily_price，避免整表缓冲撑爆内存。"""
    sql = (
        "SELECT ts_code, trade_date, open, high, low, close, pre_close, "
        "adj_factor, amount, up_limit, down_limit FROM daily_price "
        "WHERE trade_date BETWEEN :start AND :end ORDER BY ts_code, trade_date"
    )
    columns = [
        "ts_code", "trade_date", "open", "high", "low", "close",
        "pre_close", "adj_factor", "amount", "up_limit", "down_limit",
    ]
    result = conn.execution_options(
        stream_results=True, max_row_buffer=batch_size
    ).execute(text(sql), {"start": start, "end": end})
    current_code: str | None = None
    parts: list[pd.DataFrame] = []
    while True:
        batch = result.fetchmany(batch_size)
        if not batch:
            break
        chunk = pd.DataFrame([tuple(row) for row in batch], columns=columns)
        chunk["trade_date"] = chunk["trade_date"].astype(str).str.replace(
            "-", "", regex=False
        )
        if chunk.empty:
            continue
        for code, group in chunk.groupby("ts_code", sort=False):
            code = str(code)
            if current_code is None:
                current_code = code
                parts = [group]
            elif code == current_code:
                parts.append(group)
            else:
                yield current_code, pd.concat(parts, ignore_index=True)
                current_code = code
                parts = [group]
    if current_code is not None:
        yield current_code, pd.concat(parts, ignore_index=True)


if __name__ == "__main__":
    main()
