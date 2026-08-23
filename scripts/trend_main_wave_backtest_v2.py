"""趋势/主升浪 回测 v2：regime 离场 + 并发上限 + 固定资金组合（只读，0 写库）。

依据：`docs/TREND_MAIN_WAVE_BACKTEST_V2_DESIGN.md`（A+B 已拍板，2026-08-23）。
在 v1 最简信号（冻结阈值）上叠加：
A. 持有期 regime 离场——上证指数 MA60 六阶段 `down`（close<MA60 且斜率≤0）
   当日收盘清仓，且 down 日不开新仓；敏感性 `market_state=down`。
B. 并发上限 + 固定资金——`max_concurrent=10`（敏感性 20），每笔等权
   `1/cap`，满仓跳过，未占用资金计现金，逐日 mark-to-market。

只读：`SET TRANSACTION READ ONLY`，0 写库；输出到
`reports/trend_main_wave_backtest_v2/`。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from stk_auction_availability import engine_for_database  # noqa: E402
from trend_main_wave_annotator import (  # noqa: E402
    build_market_state,
    load_index,
    load_stock_basic,
    require_read_only,
)
from trend_main_wave_backtest import (  # noqa: E402
    FROZEN_THRESHOLDS,
    MAIN_COST,
    POOLS,
    _deferred_exit_idx,
    apply_signal_filters,
    atomic_write_json,
    gate_eval,
    iter_price_frames,
    parse_label_true,
    prepare_price_frame,
    read_csv_gz,
    simulate_trade,
    trade_stats,
    write_gz_csv,
    year_breakdown,
)

DEFAULT_PRECHECK_DIR = (
    PROJECT_ROOT / "reports" / "trend_main_wave_precheck"
    / "20030101_20050101_latest"
)

EXIT_RULES_V2 = ["trail15", "trail20", "label_exit"]
REGIMES = ["ma60", "state"]
CAPS = [10, 20]
POOL_EXITS = [
    ("P1", "trail15"), ("P1", "trail20"), ("P1", "label_exit"),
    ("P2", "trail15"), ("P3", "trail15"), ("P0", "trail15"),
]


def build_regime_off(index_frame: pd.DataFrame) -> dict[str, frozenset[str]]:
    """返回 {'ma60': down 日集合, 'state': market_state=down 日集合}。"""
    frame = index_frame.copy()
    close = pd.to_numeric(frame["close"], errors="coerce")
    ma60 = close.rolling(60, min_periods=60).mean()
    slope = ma60 / ma60.shift(20) - 1.0
    ma60_down: set[str] = set()
    for day, c, m, s in zip(frame["trade_date"].astype(str), close, ma60, slope):
        if not (pd.isna(c) or pd.isna(m) or pd.isna(s)):
            if c < m and s <= 0.0:
                ma60_down.add(day)
    state = build_market_state(frame)
    state_down = {day for day, value in state.items() if value == "down"}
    return {"ma60": frozenset(ma60_down), "state": frozenset(state_down)}


def apply_regime_exit(
    trade: Mapping[str, Any],
    frame: pd.DataFrame,
    force_dates: frozenset[str],
    limit_tol: float = 0.01,
    defer_max: int = 5,
) -> dict[str, Any]:
    """持有期内首个 regime=down 日收盘清仓（一字跌停顺延），否则原样返回。"""
    dates = frame["trade_date"].to_numpy()
    close = frame["close"].to_numpy(dtype="float64")
    down_limit = frame["down_limit"].to_numpy(dtype="float64")
    adj_factor = frame["adj_factor"].to_numpy(dtype="float64")
    adj_close = frame["adj_close"].to_numpy(dtype="float64")
    adj_close_ffill = frame["adj_close_ffill"].to_numpy(dtype="float64")
    entry_idx = int(np.flatnonzero(dates == trade["entry_date"])[0])
    exit_idx = int(np.flatnonzero(dates == trade["exit_date"])[0])
    out = dict(trade)
    out["regime_exit"] = False
    for k in range(entry_idx, exit_idx + 1):
        if str(dates[k]) not in force_dates:
            continue
        end_cap = min(k + defer_max, len(dates) - 1)
        new_exit, held = _deferred_exit_idx(
            k, end_cap, close, down_limit, adj_factor, limit_tol, defer_max
        )
        exit_price = (
            float(adj_close[new_exit])
            if np.isfinite(adj_close[new_exit])
            else float(adj_close_ffill[new_exit])
        )
        out["exit_date"] = str(dates[new_exit])
        out["exit_adj"] = round(exit_price, 6)
        out["gross_ret"] = round(exit_price / float(trade["entry_adj"]) - 1.0, 8)
        out["duration_days"] = int(new_exit - entry_idx)
        out["regime_exit"] = True
        out["held_over"] = bool(held)
        out["time_stop"] = False
        break
    return out


def trade_daily_map(
    trade: Mapping[str, Any], frame: pd.DataFrame, cost: float
) -> dict[str, float]:
    """单笔交易逐日净收益（entry/exit 日各扣一次成本），用于组合模拟。"""
    dates = frame["trade_date"].to_numpy()
    adj_close_ffill = frame["adj_close_ffill"].to_numpy(dtype="float64")
    entry_idx = int(np.flatnonzero(dates == trade["entry_date"])[0])
    exit_idx = int(np.flatnonzero(dates == trade["exit_date"])[0])
    daily: dict[str, float] = {}
    for k in range(entry_idx, exit_idx + 1):
        prev = trade["entry_adj"] if k == entry_idx else adj_close_ffill[k - 1]
        if prev and np.isfinite(prev) and np.isfinite(adj_close_ffill[k]):
            ret = float(adj_close_ffill[k] / prev - 1.0)
        else:
            ret = 0.0
        if k == entry_idx:
            ret -= cost
        if k == exit_idx:
            ret -= cost
        daily[str(dates[k])] = ret
    return daily


def equity_from_weighted_daily(
    daily: Mapping[str, list[float]],
) -> tuple[pd.DataFrame, float]:
    """由权重化日收益聚合（求和）得到 (日净值 DataFrame, 最大回撤)。"""
    columns = ["trade_date", "daily_ret", "equity"]
    if not daily:
        return pd.DataFrame(columns=columns), 0.0
    rows: list[dict[str, Any]] = []
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for day in sorted(daily):
        ret = float(sum(daily[day]))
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


def simulate_portfolio(
    entries: list[dict[str, Any]], max_concurrent: int
) -> tuple[list[dict[str, Any]], int, pd.DataFrame, float]:
    """固定资金 1.0 + 每笔 1/cap 等权，满仓跳过；返回 (成交, skipped, 净值, 回撤)。"""
    ordered = sorted(
        entries, key=lambda e: (str(e["entry_date"]), str(e["t0"]), str(e["ts_code"]))
    )
    open_slots: list[str] = []
    daily: dict[str, list[float]] = {}
    admitted: list[dict[str, Any]] = []
    skipped = 0
    for entry in ordered:
        open_slots = [d for d in open_slots if d >= str(entry["entry_date"])]
        if len(open_slots) >= max_concurrent:
            skipped += 1
            continue
        open_slots.append(str(entry["exit_date"]))
        admitted.append(entry)
        weight = 1.0 / max_concurrent
        for day, ret in entry["daily_map"].items():
            daily.setdefault(day, []).append(weight * ret)
    eq_df, max_dd = equity_from_weighted_daily(daily)
    return admitted, skipped, eq_df, max_dd


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--precheck-dir", type=Path, default=DEFAULT_PRECHECK_DIR)
    parser.add_argument("--data-start", default="20030101")
    parser.add_argument("--analysis-start", default="20050101")
    parser.add_argument("--end", default="99991231")
    parser.add_argument("--outdir", type=Path, default=None)
    args = parser.parse_args()

    run_end = "latest" if args.end in ("99991231", "") else args.end
    outdir = args.outdir or (
        PROJECT_ROOT / "reports" / "trend_main_wave_backtest_v2"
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

    # 按个股索引 (pool, exit_rule, t0) 信号
    pending: dict[str, list[tuple[str, str, str]]] = {}
    for pool_name, exit_rule in POOL_EXITS:
        sig = main_signals[pool_name]
        for row in sig.itertuples(index=False):
            pending.setdefault(str(row.ts_code), []).append(
                (pool_name, exit_rule, str(row.t0))
            )
    signal_counts = {pool: int(len(main_signals[pool])) for pool in POOLS}
    del features, main_signals

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        database, user = require_read_only(conn)
        basics = load_stock_basic(conn)
        index_frame = load_index(conn, args.data_start, args.end)

    regime_off = build_regime_off(index_frame)

    print(
        f"数据库 {database}（用户 {user}）只读事务；数据库写入 0 行"
    )
    print(
        f"数据 {args.data_start}..{args.end} / 冻结阈值 {FROZEN_THRESHOLDS} / "
        f"离场 {EXIT_RULES_V2} / regime {REGIMES} / 并发 {CAPS}"
    )
    print("主口径信号 " + " ".join(f"{k}={v}" for k, v in signal_counts.items()))
    print(f"regime ma60 down 日 {len(regime_off['ma60'])} / state down 日 {len(regime_off['state'])}")

    line_keys = [
        f"{pool}:{exit_rule}:{regime}"
        for pool, exit_rule in POOL_EXITS for regime in REGIMES
    ]
    trades_by_line: dict[str, list[dict[str, Any]]] = {k: [] for k in line_keys}
    unavailable_by_line: dict[str, int] = {k: 0 for k in line_keys}
    entry_blocked_by_line: dict[str, int] = {k: 0 for k in line_keys}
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
                for pool_name, exit_rule, _ in entries:
                    for regime in REGIMES:
                        unavailable_by_line[f"{pool_name}:{exit_rule}:{regime}"] += 1
                continue
            for pool_name, exit_rule, t0 in entries:
                base = simulate_trade(code, prepared, t0, exit_rule)
                if base is None:
                    for regime in REGIMES:
                        unavailable_by_line[f"{pool_name}:{exit_rule}:{regime}"] += 1
                    continue
                base["ts_code"] = code
                base["t0"] = t0
                base["pool"] = pool_name
                base["exit_rule"] = exit_rule
                for regime in REGIMES:
                    line = f"{pool_name}:{exit_rule}:{regime}"
                    force = regime_off[regime]
                    if str(base["entry_date"]) in force:
                        entry_blocked_by_line[line] += 1
                        continue
                    trade = apply_regime_exit(base, prepared, force)
                    trade["line"] = line
                    trade["regime"] = regime
                    trade["gross_ret"] = float(trade["gross_ret"])
                    trade["daily_map"] = trade_daily_map(trade, prepared, MAIN_COST)
                    trades_by_line[line].append(trade)
            processed_stocks += 1
            if processed_stocks % 200 == 0:
                print(f"  已处理 {processed_stocks} 只含信号个股（只读流式）")

    print(f"处理含信号个股 {processed_stocks} / 信号股数 {len(pending)}")

    summary: dict[str, Any] = {
        "database": database,
        "user": user,
        "frozen_thresholds": FROZEN_THRESHOLDS,
        "regime": {"ma60_down_days": len(regime_off["ma60"]), "state_down_days": len(regime_off["state"])},
        "lines": {},
    }
    main_equity_df: pd.DataFrame | None = None
    all_trades: list[dict[str, Any]] = []
    for line in line_keys:
        pool_name, exit_rule, regime = line.split(":")
        n_signals = signal_counts[pool_name]
        candidates = trades_by_line[line]
        line_summary: dict[str, Any] = {
            "signals": n_signals,
            "unavailable": unavailable_by_line[line],
            "entry_blocked": entry_blocked_by_line[line],
        }
        for cap in CAPS:
            admitted, skipped, eq_df, max_dd = simulate_portfolio(candidates, cap)
            stats = trade_stats(admitted, MAIN_COST)
            line_summary[f"cap{cap}"] = {
                "skipped": skipped,
                "trades": stats["n"] if "n" in stats else 0,
                "stats": stats,
                "max_dd": max_dd,
                "gates": gate_eval(stats, max_dd, admitted),
                "median_hold_ge15": bool(stats.get("median_duration", 0) >= 15),
                "by_year": year_breakdown(admitted, MAIN_COST),
            }
            if pool_name == "P1" and exit_rule == "trail15" and regime == "ma60" and cap == 10:
                main_equity_df = eq_df
                print(
                    f"[{line}@10] 信号={n_signals} 成交={stats.get('n',0)} "
                    f"跳过={skipped} 拦新仓={entry_blocked_by_line[line]} "
                    f"mean_net={stats.get('mean_net')} PF={stats.get('pf')} "
                    f"盈亏比={stats.get('payoff')} max_dd={max_dd:.4f}"
                )
        summary["lines"][line] = line_summary
        for trade in candidates:
            t = dict(trade)
            t.pop("daily_map", None)
            all_trades.append(t)

    trades_df = pd.DataFrame(all_trades)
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


if __name__ == "__main__":
    main()
