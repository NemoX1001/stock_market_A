"""趋势/主升浪 回测 v3：更快 regime 离场（只读，0 写库）。

依据：`docs/TREND_MAIN_WAVE_BACKTEST_V3_DESIGN.md`（2026-08-23 已拍板）。
在 v2（A regime 离场 + B 并发上限 + 固定资金）基础上，只把指数 regime 离场
从「慢」（MA60 六阶段 / 20 日动量）换成「快」：

- 主口径 regime `ma20`：指数 close < MA20。
- 敏感性 `ma10`（close<MA10）、`ma20s`（close<MA20 且 MA20 近 10 日斜率≤0）、
  `state10`（指数 10 日动量 ≤ −2%）；`ma60` 作 v2 基线参照。
- 动作同 v2：regime=down 当日收盘清仓，且 down 日不开新仓。

只读：`SET TRANSACTION READ ONLY`，0 写库；输出到
`reports/trend_main_wave_backtest_v3/`。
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
    load_index,
    load_stock_basic,
    require_read_only,
)
from trend_main_wave_backtest import (  # noqa: E402
    FROZEN_THRESHOLDS,
    MAIN_COST,
    POOLS,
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
from trend_main_wave_backtest_v2 import (  # noqa: E402
    apply_regime_exit,
    equity_from_weighted_daily,
    simulate_portfolio,
    trade_daily_map,
)

DEFAULT_PRECHECK_DIR = (
    PROJECT_ROOT / "reports" / "trend_main_wave_precheck"
    / "20030101_20050101_latest"
)

EXIT_RULES_V3 = ["trail15", "trail20", "label_exit"]
REGIMES_V3 = ["ma20", "ma10", "ma20s", "state10", "ma60"]
CAP_MAIN = 10
CAP_EXTRA = 20
MAIN_LINE = "P1:trail15:ma20"
POOL_EXITS_V3 = [
    ("P1", "trail15"), ("P1", "trail20"), ("P1", "label_exit"),
    ("P0", "trail15"), ("P3", "trail15"),
]
STATE10_THRESHOLD = -0.02


def build_regime_off_v3(index_frame: pd.DataFrame) -> dict[str, frozenset[str]]:
    """返回各 regime 的 down 日集合（frozenset，可哈希、只读）。

    - ma60：close < MA60 且 MA60 近 20 日斜率 ≤ 0（v2 基线）。
    - ma20：close < MA20。
    - ma10：close < MA10。
    - ma20s：close < MA20 且 MA20 近 10 日斜率 ≤ 0。
    - state10：10 日动量 ≤ −2%。
    """
    frame = index_frame.copy()
    close = pd.to_numeric(frame["close"], errors="coerce")
    ma60 = close.rolling(60, min_periods=60).mean()
    ma20 = close.rolling(20, min_periods=20).mean()
    ma10 = close.rolling(10, min_periods=10).mean()
    slope60 = ma60 / ma60.shift(20) - 1.0
    slope20_10 = ma20 / ma20.shift(10) - 1.0
    ret10 = close / close.shift(10) - 1.0

    out: dict[str, set[str]] = {k: set() for k in REGIMES_V3}
    for day, c, m60, s60, m20, s20, m10, r10 in zip(
        frame["trade_date"].astype(str),
        close, ma60, slope60, ma20, slope20_10, ma10, ret10,
    ):
        if pd.isna(c):
            continue
        if not (pd.isna(m60) or pd.isna(s60)) and c < m60 and s60 <= 0.0:
            out["ma60"].add(day)
        if not pd.isna(m20) and c < m20:
            out["ma20"].add(day)
        if not pd.isna(m10) and c < m10:
            out["ma10"].add(day)
        if not (pd.isna(m20) or pd.isna(s20)) and c < m20 and s20 <= 0.0:
            out["ma20s"].add(day)
        if not pd.isna(r10) and r10 <= STATE10_THRESHOLD:
            out["state10"].add(day)
    return {k: frozenset(v) for k, v in out.items()}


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
        PROJECT_ROOT / "reports" / "trend_main_wave_backtest_v3"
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

    pending: dict[str, list[tuple[str, str, str]]] = {}
    for pool_name, exit_rule in POOL_EXITS_V3:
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

    regime_off = build_regime_off_v3(index_frame)

    print(
        f"数据库 {database}（用户 {user}）只读事务；数据库写入 0 行"
    )
    print(
        f"数据 {args.data_start}..{args.end} / 冻结阈值 {FROZEN_THRESHOLDS} / "
        f"离场 {EXIT_RULES_V3} / regime {REGIMES_V3} / 并发 主{CAP_MAIN}+"
        f"{MAIN_LINE}@{CAP_EXTRA}"
    )
    print("主口径信号 " + " ".join(f"{k}={v}" for k, v in signal_counts.items()))
    print("regime down 日 " + " ".join(
        f"{k}={len(regime_off[k])}" for k in REGIMES_V3
    ))

    line_keys = [
        f"{pool}:{exit_rule}:{regime}"
        for pool, exit_rule in POOL_EXITS_V3 for regime in REGIMES_V3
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
                    for regime in REGIMES_V3:
                        unavailable_by_line[f"{pool_name}:{exit_rule}:{regime}"] += 1
                continue
            for pool_name, exit_rule, t0 in entries:
                base = simulate_trade(code, prepared, t0, exit_rule)
                if base is None:
                    for regime in REGIMES_V3:
                        unavailable_by_line[f"{pool_name}:{exit_rule}:{regime}"] += 1
                    continue
                base["ts_code"] = code
                base["t0"] = t0
                base["pool"] = pool_name
                base["exit_rule"] = exit_rule
                for regime in REGIMES_V3:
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
        "state10_threshold": STATE10_THRESHOLD,
        "regime": {k: len(regime_off[k]) for k in REGIMES_V3},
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
        for cap in [CAP_MAIN] + ([CAP_EXTRA] if line == MAIN_LINE else []):
            admitted, skipped, eq_df, max_dd = simulate_portfolio(candidates, cap)
            stats = trade_stats(admitted, MAIN_COST)
            line_summary[f"cap{cap}"] = {
                "skipped": skipped,
                "trades": stats.get("n", 0),
                "stats": stats,
                "max_dd": max_dd,
                "gates": gate_eval(stats, max_dd, admitted),
                "median_hold_ge15": bool(stats.get("median_duration", 0) >= 15),
                "by_year": year_breakdown(admitted, MAIN_COST),
            }
            if line == MAIN_LINE and cap == CAP_MAIN:
                main_equity_df = eq_df
                print(
                    f"[{line}@{cap}] 信号={n_signals} 成交={stats.get('n',0)} "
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
