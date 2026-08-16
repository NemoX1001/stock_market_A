"""S2 买点赛道预检：T+1 竞价买 / T+1 开盘买 vs T 日涨停排队买（只读，不写库）。

目标（勿迷失）：退出口径已封口（T+1 开盘卖是 S2 打板时点下最优退出）；"速翻倍"
的杠杆在买点——T 日涨停价排队买本质是追高，一字板还买不进。本预检在同一批
T 日涨停事件（M6 v2 空仓）上对比买点：

  b0_close  T 日 up_limit 排队买 → T+1 收盘卖（基准；T 日一字板不可买）
  b1_close  T+1 9:25 竞价价买（raw_stk_auction.price）→ T+1 收盘卖
  b2_close  T+1 开盘价买（daily_price.open）→ T+1 收盘卖
  b0_open   T 日 up_limit 排队买 → T+1 开盘卖（M6 v2 口径 A 全链参照）

样本线：母样本 / base（M6 v2：L1 题材领涨+首封早）/
L1+首封早+反转30%（翻倍候选） / L2∪L3 连板全（否定参照）。

翻倍口径统计：单笔几何增长率 / 算术均值 / 右尾捕获 / 胜率 / 盈亏比 / 等权回撤；
base 线补月度一致性。观察：bid_at_limit（T+1 竞价即涨停，买不进风险）、
竞价价相对开盘价折价（auction/open − 1）、T+1 一字板占比。
"""
from __future__ import annotations

import argparse
import gzip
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

BUY_POINTS = [
    ("b0_close", "T日涨停买→T+1收盘"),
    ("b1_close", "T+1竞价买→T+1收盘"),
    ("b2_close", "T+1开盘买→T+1收盘"),
    ("b0_open", "T日涨停买→T+1开盘(M6参照)"),
]


def load_candidates() -> pd.DataFrame:
    return pd.read_csv(
        gzip.open(CANDIDATES, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )


def _valid_adj(day: Any) -> bool:
    value = day.get("adj_factor")
    return value is not None and value > 0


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


def simulate_buypoints(cands: pd.DataFrame, day_map: dict,
                       calendar: list[str],
                       auction_map: dict[tuple[str, str], float]
                       ) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """T 日涨停事件 → 3 买点 × T+1 收盘卖 + M6 参照（b0_open）。

    U13 对称 adj（与 walk_forward_s2._adj_pair 一致）：b0 跨日腿任一侧 adj 缺失/
    非正 → 两侧原始价；b1/b2 为 T+1 同日买卖，无需复权。
    """
    idx = {date: i for i, date in enumerate(calendar)}
    rows: list[dict[str, Any]] = []
    stats = {"ca": 0, "no_auction": 0, "adj_symmetric_raw": 0,
             "bid_at_limit": 0}
    for row in cands.itertuples(index=False):
        t_date = row.trade_date
        t = day_map.get((t_date, row.ts_code))
        if t is None or t.get("up_limit") is None:
            continue
        pos = idx.get(t_date)
        if pos is None or pos + 1 >= len(calendar):
            continue
        d1 = day_map.get((calendar[pos + 1], row.ts_code))
        if d1 is None:
            continue
        if unresolved_ca(t, d1):
            stats["ca"] += 1
            continue
        up_limit = t["up_limit"]
        open_px = t["open"]
        one_word = (
            open_px is not None and up_limit is not None
            and abs(open_px / up_limit - 1.0) <= ONE_WORD_TOL
        )
        # U13 对称 adj（b0 跨日腿）
        pair_valid = _valid_adj(t) and _valid_adj(d1)
        buy_adj = t["adj_factor"] if pair_valid else 1.0
        d_adj = d1["adj_factor"] if pair_valid else 1.0
        if not pair_valid:
            stats["adj_symmetric_raw"] += 1
        d1_open = d1["open"] * d_adj if d1["open"] is not None else None
        d1_close = d1["close"] * d_adj if d1["close"] is not None else None
        if d1_open is None or d1_close is None:
            continue
        buy_basis = up_limit * buy_adj
        b0_open = (d1_open / buy_basis - 1.0 - COST
                   if d1_open else None)
        b0_close = d1_close / buy_basis - 1.0 - COST
        # T+1 竞价买（同日原始价）
        d1_date = calendar[pos + 1]
        auc = auction_map.get((d1_date, row.ts_code))
        if auc is None or auc <= 0:
            stats["no_auction"] += 1
            b1_close = None
        else:
            b1_close = d1["close"] / auc - 1.0 - COST
            d1_up = d1["up_limit"]
            if d1_up is not None and abs(auc / d1_up - 1.0) <= ONE_WORD_TOL:
                stats["bid_at_limit"] += 1
        # T+1 开盘买（同日原始价）
        b2_close = (d1["close"] / d1["open"] - 1.0 - COST
                    if d1["open"] is not None and d1["open"] > 0 else None)
        # T+1 一字板观察（开盘==涨停，开盘买可能买不进）
        t1_up = d1["up_limit"]
        t1_one_word = (
            d1["open"] is not None and t1_up is not None
            and abs(d1["open"] / t1_up - 1.0) <= ONE_WORD_TOL
        )
        # 竞价价相对开盘价折价（观察）
        auc_disc = (auc / d1["open"] - 1.0 if auc and auc > 0
                    and d1["open"] and d1["open"] > 0 else None)
        rows.append({
            "layer": row.layer, "trade_date": t_date, "d1_date": d1_date,
            "ts_code": row.ts_code, "month": t_date[:6], "one_word": one_word,
            "t1_one_word": t1_one_word,
            "max_board_height": _num(row.max_board_height),
            "theme_leader": row.theme_leader == "True",
            "ll_first_time": _num(row.ll_first_time),
            "mf_pct": _num(row.mf_pct) if hasattr(row, "mf_pct") else None,
            "b0_open": b0_open, "b0_close": b0_close,
            "b1_close": b1_close, "b2_close": b2_close,
            "auc_disc": auc_disc,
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
        "n": len(net), "geo": geo, "mean": float(net.mean()),
        "median": float(net.median()), "tail_share": tail,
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


def monthly_consistency(rows: list[dict[str, Any]], key: str) -> str:
    by_month: dict[str, list[float]] = {}
    for r in rows:
        v = r.get(key)
        if v is not None:
            by_month.setdefault(r["month"], []).append(v)
    pos = sum(1 for ms in by_month.values() if sum(ms) / len(ms) > 0)
    total = len(by_month)
    return f"{pos}/{total} 月正" if total else "n/a"


def fmt(st: dict, dd: float) -> str:
    return (f"n={st['n']:>4} 几何={st['geo']*100:+7.2f}% "
            f"算术={st['mean']*100:+7.2f}% 右尾={st['tail_share']:.1%} "
            f"胜率={st['win_rate']:.1%} 盈亏比={st['payoff']:.2f} "
            f"回撤={dd*100:+.1f}%")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    args = parser.parse_args()

    cands = load_candidates()
    cands = cands[cands["excluded"] == "False"].copy()

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        conn.exec_driver_sql("SET default_transaction_read_only = on")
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
        auc = pd.read_sql(
            "SELECT trade_date, ts_code, price FROM raw_stk_auction "
            "WHERE trade_date BETWEEN '20250117' AND '20260806' "
            "AND price IS NOT NULL", conn)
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

    auc["trade_date"] = auc["trade_date"].astype(str)
    auction_map = {
        (r.trade_date, r.ts_code): float(r.price)
        for r in auc.itertuples(index=False) if r.price is not None
    }

    rows, stats = simulate_buypoints(cands, day_map, calendar, auction_map)
    print(f"交易日 {len(calendar)} / eligible {len(cands)} / 有价可算 {len(rows)}")
    print(f"数据质量（U13 对称 adj）：ca={stats['ca']} / "
          f"adj_symmetric_raw={stats['adj_symmetric_raw']} / "
          f"no_auction={stats['no_auction']} / "
          f"bid_at_limit={stats['bid_at_limit']}（竞价即涨停，上限口径）")
    print("空仓规则：M6 v2（大盘 up 空仓 + 过热 max_board_height>=7 空仓）")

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

    for name, pred in lines:
        sub_all = [r for r in rows if v2_skip(r) and pred(r)]
        same = [r for r in sub_all if not r["one_word"]]
        ow = len(sub_all) - len(same)
        print(f"\n== {name}（n={len(sub_all)} / 非一字板同批 n={len(same)}"
              f" / T日一字板 {ow}）==")
        print("  -- 非一字板同批（3 买点 × T+1 收盘卖，同一行集横比）--")
        best = None
        for key, desc in BUY_POINTS[:3]:
            nets = pd.Series([r[key] for r in same if r[key] is not None])
            if len(nets) == 0:
                print(f"  {desc:<18} n=0")
                continue
            st = elastic_stats(nets)
            dd = max_drawdown(same, key)
            print(f"  {desc:<18} {fmt(st, dd)}")
            if len(nets) >= 30 and (best is None or st["geo"] > best[1]["geo"]):
                best = (key, st, dd)
        nets = pd.Series([r["b0_open"] for r in same if r["b0_open"] is not None])
        st = elastic_stats(nets)
        print(f"  {'M6参照 T日涨停→T+1开盘':<18} {fmt(st, max_drawdown(same, 'b0_open'))}")
        if best:
            key, st, dd = best
            base_nets = pd.Series([r["b0_close"] for r in same if r["b0_close"] is not None])
            delta = (st["geo"] - elastic_stats(base_nets)["geo"]) * 100
            print(f"  → 非一字板同批几何最优：{key}（n={st['n']} 几何={st['geo']*100:+.2f}% "
                  f"Δ vs b0_close={delta:+.2f}pp 回撤={dd*100:.1f}%）")
        if name.startswith("base"):
            print(f"  -- 月度一致性（base 线，非一字板同批）--")
            for key, desc in BUY_POINTS[:3]:
                print(f"  {desc:<18} {monthly_consistency(same, key)}")
        # 全样本（含 T 日一字板事件，不过一字板过滤）：b1/b2 的可解锁样本
        print(f"  -- 全样本（含 T 日一字板事件 {ow}）b1/b2（b0 对一字板不可买）--")
        for key in ("b1_close", "b2_close"):
            nets = pd.Series([r[key] for r in sub_all if r[key] is not None])
            if len(nets) == 0:
                print(f"  {key:<18} n=0")
                continue
            st = elastic_stats(nets)
            print(f"  {key:<18} {fmt(st, max_drawdown(sub_all, key))}")
        discs = [r["auc_disc"] for r in same if r["auc_disc"] is not None]
        if discs:
            print(f"  -- 观察：竞价价相对开盘价折价 auction/open−1 "
                  f"均值={float(np.mean(discs))*100:+.2f}% "
                  f"中位={float(np.median(discs))*100:+.2f}% "
                  f"n={len(discs)} --")
        t1ow = sum(1 for r in same if r["t1_one_word"])
        if t1ow:
            print(f"  -- 观察：T+1 一字板（开盘买可能买不进）{t1ow}/{len(same)} --")

    print("\n=== 买点 × 样本 几何矩阵（%，非一字板同批）===")
    header = "  " + "".join(f"{k:>12}" for k, _ in BUY_POINTS[:3])
    print(header)
    for name, pred in lines:
        sub_all = [r for r in rows if v2_skip(r) and pred(r)]
        same = [r for r in sub_all if not r["one_word"]]
        cells = []
        for key, _ in BUY_POINTS[:3]:
            nets = pd.Series([r[key] for r in same if r[key] is not None])
            cells.append(f"{elastic_stats(nets)['geo']*100:+11.2f}"
                         if len(nets) else f"{'n<1':>12}")
        print(f"  {name:<26}" + "".join(cells))


if __name__ == "__main__":
    main()
