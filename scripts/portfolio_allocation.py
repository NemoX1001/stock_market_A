"""组合/资金管理新线：在冻结交易流上模拟仓位策略（纯离线，不连库）。

目标：在不改 M6/S2 选股、买点、卖出的前提下，比较固定仓位、分数 Kelly、
波动率目标、回撤降杠杆等策略对几何增长与回撤的影响。

输入默认使用现有冻结报告：
- S2-2 trades/equity：M6 v2 主判定线（main = L1 题材领涨 + 首封早，T+1 开盘卖）
- S2-3 trades/equity：q2 换手高稳健线

口径限制：本模拟基于 trades.csv.gz 的已实现 net_return 与 entry/exit_date，
持仓期间不做日频 mark-to-market，因此日内/未实现回撤会被低估；只用于同口径下
比较策略，不替代正式引擎的回撤。
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import statistics
from pathlib import Path
from typing import Any, Callable

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_TRADES = PROJECT_ROOT / "reports" / (
    "walk_forward_s2_2_report_20250116_20260728_5095c7834f39_20260815_182636"
    "/trades.csv.gz"
)
DEFAULT_EQUITY = PROJECT_ROOT / "reports" / (
    "walk_forward_s2_2_report_20250116_20260728_5095c7834f39_20260815_182636"
    "/equity.csv.gz"
)

POLICY_NAMES = ("fixed_fraction", "half_kelly", "vol_target", "drawdown_scale")


def load_trades(path: Path, line: str | None = None) -> list[dict[str, Any]]:
    """读取冻结 trades CSV，只保留可成交行；line=None 保留全部行。"""
    frame = pd.read_csv(gzip.open(path, "rt", encoding="utf-8"), dtype=str)
    if line is not None:
        frame = frame[frame["line"] == line]
    frame = frame[frame["executable"].astype(str).str.lower() == "true"]
    trades: list[dict[str, Any]] = []
    for row in frame.itertuples(index=False):
        try:
            net_return = float(row.net_return)
            entry_date = str(row.entry_date)
            exit_date = str(row.exit_date)
        except (TypeError, ValueError, AttributeError):
            continue
        trades.append({
            "trade_date": str(row.trade_date),
            "entry_date": entry_date,
            "exit_date": exit_date,
            "ts_code": str(row.ts_code),
            "name": str(getattr(row, "name", "")),
            "line": str(getattr(row, "line", "")),
            "net_return": net_return,
        })
    trades.sort(key=lambda item: (item["entry_date"], item["exit_date"],
                                  item["ts_code"]))
    return trades


def load_equity(path: Path) -> pd.DataFrame:
    return pd.read_csv(gzip.open(path, "rt", encoding="utf-8"), dtype=str)


def trading_days(trades: list[dict[str, Any]]) -> list[str]:
    days = {t["entry_date"] for t in trades}
    days.update(t["exit_date"] for t in trades)
    return sorted(days)


def _median(values: list[float]) -> float:
    return statistics.median(values) if values else 0.0


def realized_series_before(trades: list[dict[str, Any]],
                           entry_date: str) -> list[float]:
    """返回在当前 entry_date 之前已离场的收益序列。"""
    return [t["net_return"] for t in trades if t["exit_date"] < entry_date]


def kelly_fraction(realized: list[float], multiplier: float = 0.5,
                   cap: float = 0.25, floor: float = 0.05) -> float:
    """分数 Kelly：f = multiplier * (p*b - q) / b；无亏损或 b<=0 时退化为保守 floor。"""
    if len(realized) < 5:
        return floor
    wins = [v for v in realized if v > 0]
    losses = [v for v in realized if v < 0]
    if not wins or not losses:
        return floor
    p = len(wins) / len(realized)
    q = 1.0 - p
    avg_win = sum(wins) / len(wins)
    avg_loss = abs(sum(losses) / len(losses))
    if avg_loss == 0:
        return cap
    b = avg_win / avg_loss
    if b <= 0:
        return floor
    raw = (p * b - q) / b
    return min(cap, max(floor, multiplier * raw))


def vol_fraction(realized: list[float], target_vol: float = 0.03,
                 lookback: int = 20, cap: float = 0.25,
                 floor: float = 0.05) -> float:
    if len(realized) < 5:
        return cap / 2.0
    recent = realized[-lookback:]
    vol = statistics.pstdev(recent) if len(recent) >= 2 else 0.0
    if vol <= 0:
        return cap
    return min(cap, max(floor, target_vol / vol))


def drawdown_fraction(drawdown: float, max_drawdown: float = 0.30,
                      base: float = 0.50, floor: float = 0.05,
                      cap: float = 0.50) -> float:
    """回撤降杠杆：drawdown 越深仓位越小。drawdown 为负值。"""
    if drawdown >= 0:
        return base
    scale = max(0.0, 1.0 - abs(drawdown) / max_drawdown)
    return min(cap, max(floor, base * scale))


Policy = Callable[[list[dict[str, Any]], str, int, dict[str, Any]], float]


def policy_for(name: str) -> Policy:
    if name == "half_kelly":
        return lambda realized, date, slots, params: kelly_fraction(
            realized, params.get("multiplier", 0.5),
            params.get("cap", 0.25), params.get("floor", 0.05))
    if name == "vol_target":
        return lambda realized, date, slots, params: vol_fraction(
            realized, params.get("target_vol", 0.03),
            params.get("lookback", 20), params.get("cap", 0.25),
            params.get("floor", 0.05))
    if name == "drawdown_scale":
        return lambda realized, date, slots, params: drawdown_fraction(
            date_to_drawdown.get(date, 0.0),
            params.get("max_drawdown", 0.30),
            params.get("base", 0.50),
            params.get("floor", 0.05),
            params.get("cap", 0.50))
    return lambda realized, date, slots, params: 1.0 / max(1, slots)


date_to_drawdown: dict[str, float] = {}


def simulate_portfolio(
    trades: list[dict[str, Any]],
    policy_name: str = "fixed_fraction",
    slots: int = 2,
    params: dict[str, float] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """在已实现收益口径上模拟账户，返回 equity_rows 与 trade_records。"""
    params = params or {}
    policy = policy_for(policy_name)
    days = trading_days(trades)
    by_entry: dict[str, list[dict[str, Any]]] = {}
    for trade in trades:
        by_entry.setdefault(trade["entry_date"], []).append(trade)

    cash = 1.0
    peak = 1.0
    active: list[dict[str, Any]] = []
    equity_rows: list[dict[str, Any]] = []
    trade_records: list[dict[str, Any]] = []
    realized: list[float] = []
    date_to_drawdown.clear()

    for date in days:
        # 先结算当日离场
        for position in list(active):
            if position["exit_date"] == date:
                cash += position["value"] * (1.0 + position["net_return"])
                realized.append(position["net_return"])
                trade_records.append({
                    "entry_date": position["entry_date"],
                    "exit_date": position["exit_date"],
                    "ts_code": position["ts_code"],
                    "weight": position["weight"],
                    "net_return": position["net_return"],
                    "filled": True,
                })
                active.remove(position)

        # 再开新仓
        equity = cash + sum(p["value"] for p in active)
        for trade in by_entry.get(date, []):
            if len(active) >= slots:
                trade_records.append({
                    "entry_date": trade["entry_date"],
                    "exit_date": trade["exit_date"],
                    "ts_code": trade["ts_code"],
                    "weight": 0.0,
                    "net_return": trade["net_return"],
                    "filled": False,
                })
                continue
            weight = policy(realized, date, slots, params)
            value = equity * weight
            if value <= 0:
                trade_records.append({
                    "entry_date": trade["entry_date"],
                    "exit_date": trade["exit_date"],
                    "ts_code": trade["ts_code"],
                    "weight": 0.0,
                    "net_return": trade["net_return"],
                    "filled": False,
                })
                continue
            active.append({
                "entry_date": trade["entry_date"],
                "exit_date": trade["exit_date"],
                "ts_code": trade["ts_code"],
                "weight": weight,
                "value": value,
                "net_return": trade["net_return"],
            })
            cash -= value

        equity = cash + sum(p["value"] for p in active)
        peak = max(peak, equity)
        drawdown = equity / peak - 1.0
        date_to_drawdown[date] = drawdown
        equity_rows.append({
            "trade_date": date,
            "account_equity": round(equity, 8),
            "drawdown": round(drawdown, 8),
            "n_open_positions": len(active),
        })

    return equity_rows, trade_records


def portfolio_stats(equity_rows: list[dict[str, Any]],
                    trade_records: list[dict[str, Any]]) -> dict[str, Any]:
    if not equity_rows:
        return {"n_days": 0, "n_filled": 0, "n_skipped": 0}
    final = float(equity_rows[-1]["account_equity"])
    max_dd = min(float(row["drawdown"]) for row in equity_rows)
    filled = [r for r in trade_records if r["filled"]]
    skipped = [r for r in trade_records if not r["filled"]]
    net_contrib = [r["weight"] * r["net_return"] for r in filled]
    geo = math.prod(1.0 + v for v in net_contrib) - 1.0 if net_contrib else 0.0
    return {
        "n_days": len(equity_rows),
        "n_filled": len(filled),
        "n_skipped": len(skipped),
        "final_equity": round(final, 6),
        "total_return": round(final - 1.0, 6),
        "max_drawdown": round(max_dd, 6),
        "geometric_from_contrib": round(geo, 6),
        "calmar": round((final - 1.0) / abs(max_dd), 6) if max_dd else None,
    }


def compare_line(path: Path, line: str | None = "main",
                 slots: int = 2) -> None:
    trades = load_trades(path, line=line)
    print(f"\n=== {path.name} line={line or 'ALL'} trades={len(trades)} ===")
    for policy_name in POLICY_NAMES:
        equity, records = simulate_portfolio(trades, policy_name, slots=slots)
        stats = portfolio_stats(equity, records)
        print(f"  {policy_name:<16} final={stats['final_equity']:.4f} "
              f"total={stats['total_return']*100:+.2f}% "
              f"maxDD={stats['max_drawdown']*100:.2f}% "
              f"Calmar={stats['calmar']:.2f} "
              f"filled={stats['n_filled']}/{len(records)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trades", type=Path, default=DEFAULT_TRADES)
    parser.add_argument("--line", default="main")
    parser.add_argument("--slots", type=int, default=2)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    trades = load_trades(args.trades, line=args.line)
    results: dict[str, Any] = {}
    for policy_name in POLICY_NAMES:
        equity, records = simulate_portfolio(trades, policy_name, slots=args.slots)
        results[policy_name] = portfolio_stats(equity, records)

    print(f"trades={len(trades)} line={args.line or 'ALL'} slots={args.slots}")
    for name, stats in results.items():
        print(f"{name:<16} {json.dumps(stats, ensure_ascii=False)}")

    if args.output:
        payload = {
            "trades_path": str(args.trades),
            "line": args.line,
            "slots": args.slots,
            "n_trades": len(trades),
            "policies": results,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        print(f"结果已写：{args.output}")


if __name__ == "__main__":
    main()
