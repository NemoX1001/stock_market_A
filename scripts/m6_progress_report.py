"""M6 前向模拟 半自动进度汇报（只读，不写库）。

读 m6/daily_log.csv（每日信号侧）+ m6/trades.csv（正式成交）+ m6/signals/
T_*.csv（每日信号含观察标记），仅统计 20260817 起非预览冻结 v2 范围，输出
CHECKLIST §6 约定的汇报口径：
  回放交易日 / 日历自然月 / 信号数 / 可成交笔数 / main 前向指标（mean/PF/
  盈亏比/回撤）+ 判据进度（40 日 / 30 笔 / e1-e6）/ g6 偏差预检 / 低位弱势
  观察标记统计。纯本地文件，不连数据库，0 写入。

用法：
  venv/bin/python scripts/m6_progress_report.py
  venv/bin/python scripts/m6_progress_report.py --m6-dir m6
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# M6 判据（docs/M6_FORWARD_SIM_DESIGN.md §2 / docs/M6_DAILY_CHECKLIST.md §6）
MIN_TRADING_DAYS = 40
MIN_EXECUTABLE = 30
FORWARD_START_DATE = "20260817"
G6_PRICE_BIAS_THRESHOLD = 0.01  # 单笔价格偏差均值 >1% 触发
G6_FILL_RATE_BIAS_THRESHOLD = 0.10  # 成交率偏差 >10pp 触发


def _num(value: Any) -> float | None:
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if pd.notna(out) else None


def _load_daily_log(m6_dir: Path) -> pd.DataFrame:
    path = m6_dir / "daily_log.csv"
    if not path.exists():
        raise RuntimeError(f"找不到 {path}（先跑 m6_daily_signal.py 生成信号日）")
    frame = pd.read_csv(path, dtype={"trade_date": str})
    frame["trade_date"] = frame["trade_date"].astype(str).str.strip()
    for column in ("pool", "eligible", "theme_leaders", "signals",
                   "signals_sel_f4", "overheat_skip", "market_state_up",
                   "max_board_height", "fillable", "filled", "exited"):
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame


def _load_trades(m6_dir: Path) -> pd.DataFrame:
    path = m6_dir / "trades.csv"
    if not path.exists():
        return pd.DataFrame()
    frame = pd.read_csv(path, dtype={"signal_date": str, "ts_code": str})
    frame["signal_date"] = frame["signal_date"].astype(str).str.strip()
    return frame


def _load_signals(m6_dir: Path) -> pd.DataFrame:
    files = sorted((m6_dir / "signals").glob("T_*.csv"))
    frames = []
    for path in files:
        frame = pd.read_csv(path, dtype=str, keep_default_na=False)
        frame["trade_date"] = frame["trade_date"].astype(str).str.strip()
        frames.append(frame)
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def _truthy(series: pd.Series) -> pd.Series:
    return series.astype(str).str.strip().str.lower().isin({"1", "true", "yes"})


def _formal_v2_scope(
    log: pd.DataFrame, trades: pd.DataFrame, signals: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Limit progress metrics to formal M6 v2 forward records.

    Older test fixtures and legacy exports without provenance columns keep their
    previous behavior. Production signal files carry the full v2/preview schema,
    which lets us exclude preview days and non-v2 trade rows without discarding
    their separately archived history.
    """
    required = {
        "trade_date", "ts_code", "preview", "excluded", "theme_leader",
        "overheat", "market_state_up", "is_sel_f4", "layer",
    }
    if signals.empty or not required.issubset(signals.columns):
        return log, trades, signals

    dates = signals["trade_date"].astype(str).str.strip()
    formal = (~_truthy(signals["preview"])) & dates.ge(FORWARD_START_DATE)
    formal_dates = set(dates[formal])
    scoped_log = log[log["trade_date"].isin(formal_dates)].copy()
    scoped_signals = signals[formal].copy()

    v2 = (
        (~_truthy(scoped_signals["excluded"]))
        & _truthy(scoped_signals["theme_leader"])
        & (~_truthy(scoped_signals["overheat"]))
        & (~_truthy(scoped_signals["market_state_up"]))
        & _truthy(scoped_signals["is_sel_f4"])
        & scoped_signals["layer"].astype(str).eq("L1")
    )
    keys = set(zip(
        scoped_signals.loc[v2, "trade_date"].astype(str),
        scoped_signals.loc[v2, "ts_code"].astype(str),
    ))
    if trades.empty:
        scoped_trades = trades
    else:
        keep = [
            (str(day), str(code)) in keys
            for day, code in zip(trades["signal_date"], trades["ts_code"])
        ]
        scoped_trades = trades.loc[keep].copy()
    return scoped_log, scoped_trades, scoped_signals


def _drawdown(net: pd.Series) -> float:
    equity, peak, mdd = 0.0, 0.0, 0.0
    for value in net:
        equity += value
        peak = max(peak, equity)
        mdd = min(mdd, equity - peak)
    return mdd


def fmt_money(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100:+.2f}%"


def compute_progress(m6_dir: Path) -> dict[str, Any]:
    """聚合 daily_log/trades/signals 返回汇报数据（纯本地只读）。"""
    log = _load_daily_log(m6_dir)
    trades = _load_trades(m6_dir)
    signals = _load_signals(m6_dir)
    log, trades, signals = _formal_v2_scope(log, trades, signals)

    if log.empty:
        raise RuntimeError("daily_log 无正式 M6 v2 前向记录")
    log = log.sort_values("trade_date").reset_index(drop=True)
    first_day = log["trade_date"].iloc[0]
    last_day = log["trade_date"].iloc[-1]
    d0 = datetime.strptime(first_day, "%Y%m%d")
    d1 = datetime.strptime(last_day, "%Y%m%d")
    calendar_months = max(1, (d1.year - d0.year) * 12 + d1.month - d0.month + 1)
    n_days = len(log)
    n_signals = int(log["signals"].fillna(0).sum())
    n_signals_f4 = int(log["signals_sel_f4"].fillna(0).sum())
    n_air = int((log["signals"].fillna(0) == 0).sum())

    # 可成交 / 已退出
    filled_rows = trades[trades["filled"].fillna(0).astype(int) == 1] \
        if not trades.empty else trades
    n_filled = len(filled_rows)
    done = filled_rows[filled_rows["net_return"].notna()] if not trades.empty \
        else filled_rows
    n_exited = len(done)

    # main 前向指标（net_return 非空且 filled=1 的已退出笔）
    stats: dict[str, float | None] = {"n": n_exited}
    if n_exited >= 2:
        done_sorted = done.sort_values(
            ["signal_date", "ts_code"]).reset_index(drop=True)
        net = pd.to_numeric(done_sorted["net_return"], errors="coerce").dropna()
        stats["win_rate"] = float((net > 0).mean())
        stats["mean"] = float(net.mean())
        stats["median"] = float(net.median())
        pos, neg = net[net > 0].sum(), abs(net[net < 0].sum())
        stats["profit_factor"] = float(pos / neg) if neg > 0 else None
        wins, losses = net[net > 0], net[net < 0]
        stats["payoff"] = (float(wins.mean() / abs(losses.mean()))
                           if len(losses) > 0 else None)
        stats["max_drawdown"] = _drawdown(net)
    else:
        stats.update(win_rate=None, mean=None, median=None,
                     profit_factor=None, payoff=None, max_drawdown=None)

    # g6 预检
    fill_rate = n_filled / n_signals if n_signals else None
    price_bias: float | None = None
    auction_vs_open: float | None = None
    if not trades.empty and "open_price" in trades.columns:
        bias = []
        for _, row in trades.iterrows():
            if _num(row.get("open_price")) is None:
                continue
            up = _num(row.get("up_limit"))
            if up is None or up <= 0:
                continue
            bias.append(_num(row["open_price"]) / up - 1.0)
        if bias:
            price_bias = sum(bias) / len(bias)
    if not trades.empty and "auction_price" in trades.columns:
        diff = []
        for _, row in trades.iterrows():
            a = _num(row.get("auction_price"))
            o = _num(row.get("open_price"))
            if a is not None and o is not None and o > 0:
                diff.append(a / o - 1.0)
        if diff:
            auction_vs_open = sum(diff) / len(diff)

    # 判据进度
    gates = [
        ("e1 mean>0", stats["mean"] is not None and stats["mean"] > 0),
        ("e2 PF>=1", stats["profit_factor"] is not None
         and stats["profit_factor"] >= 1),
        ("e3 盈亏比>=1", stats["payoff"] is not None
         and stats["payoff"] >= 1),
        ("e4 回撤>=-30%", stats["max_drawdown"] is not None
         and stats["max_drawdown"] >= -0.30),
        ("e5 可成交>=30", n_filled >= MIN_EXECUTABLE),
        ("e6 交易日>=40", n_days >= MIN_TRADING_DAYS),
    ]
    passed = sum(1 for _, ok in gates if ok)

    # 观察标记（低位弱势首板）
    low_pos_total = low_pos_sig = 0
    if not signals.empty and "low_pos_weak" in signals.columns:
        low = _truthy(signals["low_pos_weak"])
        sig = _truthy(signals["is_signal"])
        low_pos_total = int(low.sum())
        low_pos_sig = int((low & sig).sum())

    # g6 偏差预检
    g6_flags: list[str] = []
    if fill_rate is not None and 1 - fill_rate > G6_FILL_RATE_BIAS_THRESHOLD:
        g6_flags.append(f"成交率偏差 {(1 - fill_rate):.1%} >10pp")
    if price_bias is not None and abs(price_bias) > G6_PRICE_BIAS_THRESHOLD:
        g6_flags.append(f"开盘价相对挂单价偏差均值 {price_bias:+.2%} >1%")
    return {
        "first_day": first_day, "last_day": last_day,
        "n_days": n_days, "calendar_months": calendar_months,
        "n_signals": n_signals, "n_signals_f4": n_signals_f4,
        "n_air": n_air, "n_filled": n_filled, "n_exited": n_exited,
        "fill_rate": fill_rate, "stats": stats,
        "gates": gates, "passed": passed,
        "g6_flags": g6_flags, "price_bias": price_bias,
        "auction_vs_open": auction_vs_open,
        "low_pos_total": low_pos_total, "low_pos_sig": low_pos_sig,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--m6-dir", type=Path,
                        default=PROJECT_ROOT / "m6")
    args = parser.parse_args()
    progress = compute_progress(args.m6_dir)

    n_days = progress["n_days"]
    n_filled = progress["n_filled"]
    stats = progress["stats"]
    print(f"M6 前向模拟进度汇报（{progress['last_day']}，回放交易日 {n_days}/{MIN_TRADING_DAYS}）")
    print(f"  区间 {progress['first_day']}..{progress['last_day']} / "
          f"日历自然月 {progress['calendar_months']}（需 ≥2）")
    print(f"  信号数：main={progress['n_signals']} / sel_f4={progress['n_signals_f4']} "
          f"/ 空仓日={progress['n_air']}")
    fill_rate = progress["fill_rate"]
    print(f"  成交：可成交 {n_filled}/{MIN_EXECUTABLE} 笔，已退出并计价 "
          f"{progress['n_exited']} 笔"
          + (f"（成交率 {fill_rate:.0%}）" if fill_rate is not None else ""))
    if stats["n"] >= 2:
        print(f"  main 前向指标（已退出）：胜率={stats['win_rate']:.1%} "
              f"均值={fmt_money(stats['mean'])} 中位={fmt_money(stats['median'])} "
              f"PF={stats['profit_factor']:.2f} 盈亏比={stats['payoff']:.2f} "
              f"回撤={fmt_money(stats['max_drawdown'])}")
    else:
        print("  main 前向指标：样本不足（已退出 <2 笔）")
    print("  判据进度：" + f"{progress['passed']}/6 通过（" + " ".join(
        f"{name}={'✅' if ok else '❌'}" for name, ok in progress["gates"]) + ")")
    if n_days < MIN_TRADING_DAYS:
        print(f"  距 e6 还差 {MIN_TRADING_DAYS - n_days} 个回放交易日；"
              f"距 e5 还差 {max(0, MIN_EXECUTABLE - n_filled)} 笔可成交")
    g6_flags = progress["g6_flags"]
    g6_note = "正常"
    if progress["price_bias"] is not None:
        g6_note += f"（open/up_limit 均值 {progress['price_bias']:+.2%}）"
    print("  g6 偏差预检：" + ("；".join(g6_flags) if g6_flags else g6_note))
    if progress["auction_vs_open"] is not None:
        print(f"  竞价价 vs 开盘价偏差均值：{progress['auction_vs_open']:+.2%}"
              "（0 表示尚未人工复核 9:25 竞价价）")
    print(f"  观察标记：low_pos_weak 候选 {progress['low_pos_total']} / "
          f"其中信号 {progress['low_pos_sig']}（仅观察，不参与判定）")
    print("  数据库写入：0（本工具只读本地文件）")


if __name__ == "__main__":
    main()
