"""S2 退出口径预检：翻倍型退出变体 vs T+1 开盘卖（只读，不写库）。

目标（勿迷失）：M6 v2（T+1 开盘卖）是"慢而稳守住本金"口径；"速翻倍"需要
"让利润奔跑"的退出。本预检在 S2 打板时点（T 日 up_limit 排队买，20bp，一字板
不可买、公司行动跳过、对称 adj、M6 v2 空仓）上，对同一批样本对比退出口径：

  t1_open            T+1 开盘卖（基准，M6 v2 口径 A）
  t1_close           T+1 收盘卖
  t2_close           T+2 收盘卖
  t5_close           T+5 收盘卖
  break_next_open    持有到断板（收盘<当日涨停价）后次日开盘卖，上限 T+5
  trail10           持有期最高收盘回撤 10% 收盘卖，上限 T+5
  half_split         T+1 开盘卖一半，剩余断板次日开盘卖（上限 T+5）

样本线（同一空仓/一字板过滤）：
  母样本（全 eligible） / base（M6 v2：L1 题材领涨+首封早） /
  L1+首封早+反转30%（去领涨，S2-3 翻倍口径候选） / L2∪L3 连板全（否定参照）

翻倍口径统计：单笔几何增长率 / 算术均值 / 右尾捕获（前10%盈利占比） / 胜率 /
盈亏比 / 等权回撤。放宽回撤上限（不再要求 -30% 内），重点看几何增长与右尾。
"""
from __future__ import annotations

import argparse
import gzip
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from run_walk_forward_v3_dry_run import (  # noqa: E402
    day_price_map,
    load_day_prices,
)
from stk_auction_availability import engine_for_database  # noqa: E402

CANDIDATES = PROJECT_ROOT / "reports" / (
    "board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038"
    "/candidates.csv.gz"
)
COST = 0.002
ONE_WORD_TOL = 0.01
CA_TOL = 0.005
OVERHEAT_THRESHOLD = 7
FIRST_SEAL_LATE = 111039.0  # S2_1 冻结中位
HOLD_LIMIT = 5  # 最长持有交易日（T+5 收盘）
TRAIL_PCT = 0.10

EXITS = [
    ("t1_open", "T+1 开盘卖（基准）"),
    ("t1_close", "T+1 收盘卖"),
    ("t2_close", "T+2 收盘卖"),
    ("t5_close", "T+5 收盘卖"),
    ("break_next_open", "断板次日开盘（上限T+5）"),
    ("trail10", "最高收盘回撤10%（上限T+5）"),
    ("half_split", "T+1半仓+剩余断板次日开盘"),
]


def load_candidates() -> pd.DataFrame:
    return pd.read_csv(
        gzip.open(CANDIDATES, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )


def unresolved_ca(t: Any, d1: Any) -> bool:
    t_adj = t.get("adj_factor")
    d1_adj = d1.get("adj_factor")
    if t_adj is not None and t_adj > 0 and d1_adj is not None and d1_adj > 0:
        return False
    t_close = t.get("close")
    d1_pre = d1.get("pre_close")
    if t_close is None or d1_pre is None or t_close <= 0:
        return True
    return abs(t_close / d1_pre - 1.0) > CA_TOL


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _valid_adj(day: Any) -> bool:
    value = day.get("adj_factor")
    return value is not None and value > 0


def simulate_rows(cands: pd.DataFrame, day_map: dict,
                  calendar: list[str]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """T 日 up_limit 买入，预计算各退出口径的卖出价与净收益。

    U13 数据质量红线（与 walk_forward_s2._adj_pair 一致）：收益一律对称复权——
    1 天腿任一 adj_factor 缺失/非正 → 两侧按原始价（价格连续性已通过，原始价即
    真实收益）；多日腿（T+2 起）要求 T..当日全程有效 adj，否则截断序列（禁止
    原始价跨日比较，单侧兜底曾在 2026-07-27 单日虚增 +1666% 假收益）。
    """
    idx = {date: i for i, date in enumerate(calendar)}
    rows: list[dict[str, Any]] = []
    stats = {"adj_symmetric_raw": 0, "hold_adj_incomplete": 0}
    for row in cands.itertuples(index=False):
        t_date = row.trade_date
        t = day_map.get((t_date, row.ts_code))
        if t is None or t.get("up_limit") is None:
            continue
        up_limit = t["up_limit"]
        open_px = t["open"]
        one_word = (
            open_px is not None and up_limit is not None
            and abs(open_px / up_limit - 1.0) <= ONE_WORD_TOL
        )
        pos = idx.get(t_date)
        if pos is None or pos + 1 >= len(calendar):
            continue
        t_adj_valid = _valid_adj(t)
        # 收集 T+1..T+5 的价格序列（前复权），断板/回撤/分批都在此上判定
        seq = []
        broken_at: int | None = None  # 断板日（相对 T+1 的第几天）
        peak: float | None = None
        trail_day: int | None = None
        buy_basis: float | None = None
        prev = t
        for k in range(1, HOLD_LIMIT + 1):
            if pos + k >= len(calendar):
                break
            d = day_map.get((calendar[pos + k], row.ts_code))
            if d is None:
                break
            # CA 未决检查按相邻日（prev→d）逐日进行，避免跨日误判
            if unresolved_ca(prev, d):
                break
            d_adj_valid = _valid_adj(d)
            pair_valid = t_adj_valid and d_adj_valid
            if k >= 2 and not pair_valid:
                stats["hold_adj_incomplete"] += 1
                break
            if k == 1:
                # U13 对称：1 天腿任一侧缺失/非正 → 两侧都按原始价（价格连续性
                # 已通过，原始价即真实收益）；仅当两侧都有效才用真实前复权因子
                buy_adj = t["adj_factor"] if pair_valid else 1.0
                buy_basis = up_limit * buy_adj
                peak = buy_basis
                if not pair_valid:
                    stats["adj_symmetric_raw"] += 1
            d_adj = d["adj_factor"] if pair_valid else 1.0
            d_open = d["open"] * d_adj if d["open"] is not None else None
            d_close = d["close"] * d_adj if d["close"] is not None else None
            d_up = d["up_limit"] * d_adj if d["up_limit"] is not None else None
            if d_open is None or d_close is None:
                break
            if broken_at is None and d_up is not None and d_close < d_up:
                broken_at = k
            if d_close > peak:
                peak = d_close
            elif trail_day is None and peak > 0 and d_close <= peak * (1 - TRAIL_PCT):
                trail_day = k
            seq.append({"k": k, "open": d_open, "close": d_close, "up": d_up})
            prev = d
        if not seq:
            continue
        n_days = len(seq)

        def px(k: int, field: str) -> float | None:
            for item in seq:
                if item["k"] == k:
                    return item[field]
            return None

        def net_of(sell_px: float | None, weight: float = 1.0) -> float | None:
            if sell_px is None:
                return None
            return (sell_px / buy_basis - 1.0 - COST) * weight

        t1_open = px(1, "open")
        t1_close = px(1, "close")
        t2_close = px(2, "close")
        # 条件退出观察字段（9:25 竞价可知）：T+1 开盘相对 T 日涨停买入价的涨幅、
        # T+1 开盘即涨停（容差 1%）、T+2 开盘（条件持有的卖出价）
        t1_open_pct = (t1_open / buy_basis - 1.0) if (t1_open is not None and buy_basis) else None
        t1_up = px(1, "up")
        t1_at_limit = bool(
            t1_open is not None and t1_up is not None
            and abs(t1_open / t1_up - 1.0) <= ONE_WORD_TOL
        )
        t2_open = px(2, "open")
        t5_close = px(5, "close")
        # 断板次日开盘（断板发生在 k 日 → k+1 日开盘卖；若 k==上限则用上限收盘）
        break_sell: float | None = None
        if broken_at is not None:
            if broken_at < HOLD_LIMIT:
                break_sell = px(broken_at + 1, "open")
            else:
                break_sell = px(broken_at, "close")
        # trail10：触发日收盘卖（trail_day 可能为 None → 上限收盘）
        trail_sell: float | None = None
        if trail_day is not None:
            trail_sell = px(trail_day, "close")
        elif t5_close is not None:
            trail_sell = t5_close
        # 分批：T+1 开盘卖一半 + 剩余断板次日开盘（无断板则 T+5 收盘）
        half_1 = net_of(t1_open, 0.5) if t1_open is not None else None
        half_2_sell = break_sell if break_sell is not None else t5_close
        half_2 = net_of(half_2_sell, 0.5) if half_2_sell is not None else None
        half_net = (half_1 + half_2) if (half_1 is not None and half_2 is not None) else None

        rows.append({
            "layer": row.layer, "trade_date": t_date, "ts_code": row.ts_code,
            "month": t_date[:6], "one_word": one_word,
            "max_board_height": _num(row.max_board_height),
            "theme_leader": row.theme_leader == "True",
            "ll_first_time": _num(row.ll_first_time),
            "mf_pct": _num(row.mf_pct) if hasattr(row, "mf_pct") else None,
            "t1_open": net_of(t1_open),
            "t1_open_pct": t1_open_pct,
            "t1_at_limit": t1_at_limit,
            "t2_open": net_of(t2_open),
            "t1_close": net_of(t1_close),
            "t2_close": net_of(t2_close),
            "t5_close": net_of(t5_close),
            "break_next_open": net_of(break_sell),
            "trail10": net_of(trail_sell),
            "half_split": half_net,
        })
    return rows, stats


def elastic_stats(net: pd.Series) -> dict:
    net = net.dropna()
    if len(net) == 0:
        return {"n": 0}
    wins = (net > 0).sum()
    losses = (net < 0).sum()
    pos_total = net[net > 0].sum()
    top = net.nlargest(max(1, round(len(net) * 0.1)))
    tail = (top[top > 0].sum() / pos_total) if pos_total else float("nan")
    avg_win = net[net > 0].mean() if wins else float("nan")
    avg_loss = net[net < 0].mean() if losses else float("nan")
    geo = float(np.expm1(np.log1p(net).mean())) if (net > -1).all() else float("nan")
    return {
        "n": len(net),
        "geo": geo,
        "mean": float(net.mean()),
        "median": float(net.median()),
        "tail_share": tail,
        "win_rate": float(wins / len(net)),
        "payoff": (float(avg_win / abs(avg_loss))
                  if losses and avg_loss else float("nan")),
    }


def max_drawdown(rows: list[dict[str, Any]], key: str) -> float:
    ordered = sorted(rows, key=lambda r: (r["trade_date"], r["ts_code"]))
    equity, peak, mdd = 0.0, 0.0, 0.0
    for r in ordered:
        v = r.get(key)
        if v is None:
            continue
        equity += v
        peak = max(peak, equity)
        mdd = min(mdd, equity - peak)
    return mdd


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    args = parser.parse_args()

    cands = load_candidates()
    cands = cands[cands["excluded"] == "False"].copy()

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        conn.exec_driver_sql("SET default_transaction_read_only = on")
        # 行情取到 20260814：候选最晚 20260728，T+5=20260804，持有期充足
        prices = load_day_prices(conn, "20240901", "20260814")
        calendar = sorted(prices[prices["trade_date"] >= "20250116"]
                          ["trade_date"].unique())
        day_map = day_price_map(prices)
        sh = pd.read_sql(
            "SELECT trade_date, close FROM index_daily WHERE ts_code='000001.SH' "
            "AND trade_date BETWEEN '20250101' AND '20260728' ORDER BY trade_date",
            conn)
        mf = pd.read_sql(
            "SELECT trade_date, ts_code, net_mf_amount FROM stock_moneyflow "
            "WHERE trade_date BETWEEN '20250116' AND '20260728'", conn)
    sh["trade_date"] = pd.to_datetime(sh["trade_date"]).dt.strftime("%Y%m%d")
    sh["cum20"] = sh["close"] / sh["close"].shift(20) - 1.0
    market_state = {}
    for d, c in zip(sh["trade_date"], sh["cum20"]):
        if c is None or pd.isna(c):
            market_state[d] = "unknown"
        elif c >= 0.02:
            market_state[d] = "up"
        elif c <= -0.02:
            market_state[d] = "down"
        else:
            market_state[d] = "range"

    max_ht_by_day = dict(zip(
        cands["trade_date"],
        pd.to_numeric(cands["max_board_height"], errors="coerce")))
    max_ht_by_day = {d: h for d, h in max_ht_by_day.items() if h is not None}

    mf["trade_date"] = pd.to_datetime(mf["trade_date"]).dt.strftime("%Y%m%d")
    mf_idx = mf.set_index(["trade_date", "ts_code"])["net_mf_amount"]
    cands["mf_amt"] = [float(mf_idx.get((d, c))) if (d, c) in mf_idx.index
                       else None for d, c in zip(cands["trade_date"],
                                                 cands["ts_code"])]
    cands["mf_pct"] = cands.groupby("trade_date")["mf_amt"].rank(
        ascending=False, pct=True)

    rows, adj_stats = simulate_rows(cands, day_map, calendar)
    print(f"交易日 {len(calendar)} / eligible {len(cands)} / 有价可算 {len(rows)}")
    print(f"数据质量（U13 对称 adj）：adj_symmetric_raw="
          f"{adj_stats['adj_symmetric_raw']} / hold_adj_incomplete="
          f"{adj_stats['hold_adj_incomplete']}")
    print("空仓规则：M6 v2（大盘 up 空仓 + 过热 max_board_height>=7 空仓）+ 一字板排除")

    def v2_skip(r: dict) -> bool:
        return (market_state.get(r["trade_date"]) != "up"
                and r["max_board_height"] is not None
                and r["max_board_height"] < OVERHEAT_THRESHOLD)

    def apply(r: dict) -> bool:
        return v2_skip(r) and not r["one_word"]

    def base(r: dict) -> bool:
        return (r["layer"] == "L1" and r["theme_leader"]
                and r["ll_first_time"] is not None
                and r["ll_first_time"] <= FIRST_SEAL_LATE)

    lines = [
        ("母样本(全 eligible)", lambda r: True),
        ("base(M6 v2)", base),
        ("L1+首封早+反转30%(去领涨)", lambda r: (r["layer"] == "L1"
         and r["ll_first_time"] is not None
         and r["ll_first_time"] <= FIRST_SEAL_LATE
         and r["mf_pct"] is not None and r["mf_pct"] >= 0.7)),
        ("L2∪L3 连板全", lambda r: r["layer"] in ("L2", "L3")),
    ]
    subs = {name: [r for r in rows if apply(r) and pred(r)]
            for name, pred in lines}

    for name, sub in subs.items():
        common = [r for r in sub if r["t5_close"] is not None]
        print(f"\n== {name}（全样本 n={len(sub)} / adj 完整子集 n={len(common)}）==")
        full_t1 = pd.Series([r["t1_open"] for r in sub if r["t1_open"] is not None])
        st = elastic_stats(full_t1)
        print(f"  全样本 t1_open（M6 v2 参照）: n={st['n']:>4} "
              f"几何={st['geo']*100:+.2f}% 算术={st['mean']*100:+.2f}% "
              f"右尾={st['tail_share']:.1%} 胜率={st['win_rate']:.1%} "
              f"盈亏比={st['payoff']:.2f} 回撤={max_drawdown(sub, 't1_open')*100:.1f}%")
        base_geo = elastic_stats(pd.Series(
            [r["t1_open"] for r in common if r["t1_open"] is not None]))["geo"]
        print("  -- adj 完整子集（T+1..T+5 全程有效 adj，7 出口同一行集横比）--")
        best = None
        for key, _ in EXITS:
            nets = pd.Series([r[key] for r in common if r[key] is not None])
            if len(nets) == 0:
                print(f"  {key:<16} n=0")
                continue
            st = elastic_stats(nets)
            delta = (st["geo"] - base_geo) * 100
            print(f"  {key:<16} n={st['n']:>4} 几何={st['geo']*100:+7.2f}% "
                  f"Δ={delta:+6.2f}pp 右尾={st['tail_share']:.1%} "
                  f"胜率={st['win_rate']:.1%} 盈亏比={st['payoff']:.2f} "
                  f"回撤={max_drawdown(common, key)*100:.1f}%")
            if len(nets) >= 30 and (best is None or st["geo"] > best[1]["geo"]):
                best = (key, st)
        if best:
            key, st = best
            delta = (st["geo"] - base_geo) * 100
            print(f"  → 子集几何最优：{key}（n={st['n']} 几何={st['geo']*100:+.2f}% "
                  f"Δ={delta:+.2f}pp 右尾={st['tail_share']:.1%} "
                  f"回撤={max_drawdown(common, key)*100:.1f}%）")

    print("\n=== 退出 × 样本 Δ几何矩阵（pp，相对同集 t1_open；adj 完整子集）===")
    header = "  " + "".join(f"{k:>10}" for k, _ in EXITS)
    print(header)
    for name, sub in subs.items():
        common = [r for r in sub if r["t5_close"] is not None]
        base_nets = pd.Series([r["t1_open"] for r in common if r["t1_open"] is not None])
        base_geo = elastic_stats(base_nets)["geo"]
        cells = []
        for key, _ in EXITS:
            nets = pd.Series([r[key] for r in common if r[key] is not None])
            if len(nets) == 0:
                cells.append(f"{'-':>10}")
                continue
            delta = (elastic_stats(nets)["geo"] - base_geo) * 100
            cells.append(f"{delta:+9.2f}")
        print(f"  {name:<26}" + "".join(cells))


if __name__ == "__main__":
    main()
