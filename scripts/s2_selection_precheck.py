"""S2 选择层预检：M6 v2 线 + 资金反转/流动性/市场宽度 叠加（只读，不写库）。

目标（勿迷失）：在 S2 打板时点口径（T 日 up_limit 排队买 → T+1 开盘卖，
20bp、一字板不可买、公司行动跳过、对称 adj）上，检验"资金反转 + 市场宽度 +
流动性"是否能做出比 M6 v2（L1 题材领涨 + 首封早，71 笔 +1.65%/PF 4.58/
回撤 −2.4%，e1–e6 全过）更好的选择线。空仓规则与 M6 v2 一致：大盘状态 up
空仓 + 过热日（max_board_height>=7）空仓。

预登记特征（方向先于数据）：
  R1 主力净流入后50%（当日 eligible 分位，反转）→ +
  R2 主力净流入后20% → +
  Q1 量比 vol_ratio >= 当日中位（资金进场未打板）→ +
  Q2 换手率 turnover_rate >= 当日中位 → +
  W1 炸板率 broken_rate <= 当日中位（情绪健康）→ +
  W2 晋级率 promotion_rate >= 当日中位（晋级顺畅）→ +

弹性门禁 e1–e6（S0 拍板）：mean>0 / PF>=1 / 盈亏比>=1 / 最大回撤>=-30% /
>=30 笔 / >=40 交易日。
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import sys
from pathlib import Path
from typing import Any

import pandas as pd
import numpy as np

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
FIRST_SEAL_LATE = 111039.0  # 11:10:39，S2_1 冻结中位


def load_candidates() -> pd.DataFrame:
    frame = pd.read_csv(
        gzip.open(CANDIDATES, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )
    return frame


def _adj(day: Any) -> float:
    value = day.get("adj_factor")
    return value if value is not None and value > 0 else 1.0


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


def _num(value: str) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def simulate_open_exit(cands: pd.DataFrame, day_map: dict,
                       calendar: list[str]) -> list[dict[str, Any]]:
    """T 日 up_limit 排队买 → T+1 开盘卖，成本 20bp（M6 v2 判定线）。"""
    idx = {date: i for i, date in enumerate(calendar)}
    rows: list[dict[str, Any]] = []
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
        d1_date = calendar[pos + 1]
        d1 = day_map.get((d1_date, row.ts_code))
        if d1 is None or d1.get("open") is None:
            continue
        if unresolved_ca(t, d1):
            continue
        adj_t, adj_d1 = _adj(t), _adj(d1)
        if (t.get("adj_factor") is None or t.get("adj_factor") <= 0
                or d1.get("adj_factor") is None or d1.get("adj_factor") <= 0):
            adj_t = adj_d1 = 1.0
        gross = d1["open"] * adj_d1 / (up_limit * adj_t) - 1.0
        rows.append({
            "layer": row.layer, "trade_date": t_date, "d1_date": d1_date,
            "ts_code": row.ts_code, "one_word": one_word,
            "net": gross - COST, "month": t_date[:6],
            "max_board_height": _num(row.max_board_height),
            "theme_leader": row.theme_leader == "True",
            "ll_first_time": _num(row.ll_first_time),
            "vol_ratio": _num(row.vol_ratio),
            "turnover_rate": _num(row.turnover_rate),
            "broken_rate": _num(row.broken_rate),
            "promotion_rate": _num(row.promotion_rate),
            "net_mf_amount": _num(row.net_mf_amount),
            "mf_pct": _num(row.mf_pct) if hasattr(row, "mf_pct") else None,
            "vol_med": _num(row.vol_med) if hasattr(row, "vol_med") else None,
            "to_med": _num(row.to_med) if hasattr(row, "to_med") else None,
            "brk_med": _num(row.brk_med) if hasattr(row, "brk_med") else None,
            "prom_med": _num(row.prom_med) if hasattr(row, "prom_med") else None,
            "to_pct": _num(row.to_pct) if hasattr(row, "to_pct") else None,
        })
    return rows


def elastic_stats(net: pd.Series) -> dict:
    net = net.dropna()
    if len(net) == 0:
        return {"n": 0}
    wins = (net > 0).sum()
    losses = (net < 0).sum()
    avg_win = net[net > 0].mean() if wins else float("nan")
    avg_loss = net[net < 0].mean() if losses else float("nan")
    pos_total = net[net > 0].sum()
    top = net.nlargest(max(1, round(len(net) * 0.1)))
    tail = (top[top > 0].sum() / pos_total) if pos_total else float("nan")
    return {
        "n": len(net),
        "win_rate": round(wins / len(net), 4),
        "mean": round(net.mean(), 6),
        "median": round(net.median(), 6),
        "profit_factor": round(
            pos_total / abs(net[net < 0].sum()), 4
        ) if losses and net[net < 0].sum() else float("nan"),
        "payoff_ratio": round(
            avg_win / abs(avg_loss), 4
        ) if losses and avg_loss else float("nan"),
        "tail_share": round(tail, 4),
        "max_single": round(net.max(), 6),
    }


def max_drawdown(rows: list[dict[str, Any]]) -> float:
    if not rows:
        return 0.0
    ordered = sorted(rows, key=lambda r: (r["trade_date"], r["ts_code"]))
    equity, peak, mdd = 0.0, 0.0, 0.0
    for r in ordered:
        equity += r["net"]
        peak = max(peak, equity)
        mdd = min(mdd, equity - peak)
    return round(mdd, 6)


def gates(stats: dict, n_days: int) -> list[bool]:
    if stats.get("n", 0) == 0:
        return [False] * 6
    return [
        stats["mean"] > 0,
        stats["profit_factor"] >= 1,
        stats["payoff_ratio"] >= 1,
        stats.get("max_drawdown", 0.0) >= -0.30,
        stats["n"] >= 30,
        n_days >= 40,
    ]


def fmt_line(name: str, rows: list[dict[str, Any]],
             base: dict | None = None,
             n_window_days: int = 0) -> None:
    stats = elastic_stats(pd.Series([r["net"] for r in rows]))
    stats["max_drawdown"] = max_drawdown(rows)
    n_days = len({r["trade_date"] for r in rows})
    g = gates(stats, n_window_days)
    passed = all(g)
    delta = ""
    if base and stats["n"]:
        delta = f" Δ均值{stats['mean']*100 - base['mean']*100:+.2f}pp"
    print(
        f"  {name:<26} n={stats.get('n', 0):>4} "
        f"胜率={stats.get('win_rate', 0):.1%} "
        f"均值={stats.get('mean', 0)*100:+.2f}% "
        f"中位={stats.get('median', 0)*100:+.2f}% "
        f"PF={stats.get('profit_factor', float('nan')):.2f} "
        f"盈亏比={stats.get('payoff_ratio', float('nan')):.2f} "
        f"回撤={stats.get('max_drawdown', 0)*100:.1f}% "
        f"日数={n_days} {'✅' if passed else '❌'}"
        f"{delta}"
    )
    if not passed and stats.get("n", 0) > 0:
        fails = [f"e{i+1}" for i, ok in enumerate(g) if not ok]
        print(f"  {'':<26} 未过: {','.join(fails)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    cands = load_candidates()
    cands = cands[cands["excluded"] == "False"].copy()
    for col in ("vol_ratio", "turnover_rate", "broken_rate",
                "promotion_rate"):
        cands[col] = pd.to_numeric(cands[col], errors="coerce")

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        conn.exec_driver_sql("SET default_transaction_read_only = on")
        prices = load_day_prices(conn, "20250116", "20260728")
        calendar = sorted(prices["trade_date"].unique())
        day_map = day_price_map(prices)
        mf = pd.read_sql(
            "SELECT trade_date, ts_code, net_mf_amount FROM stock_moneyflow "
            "WHERE trade_date BETWEEN '20250116' AND '20260728'", conn)
        sh = pd.read_sql(
            "SELECT trade_date, close FROM index_daily WHERE ts_code='000001.SH' "
            "AND trade_date BETWEEN '20250101' AND '20260728' ORDER BY trade_date",
            conn)
    mf["trade_date"] = pd.to_datetime(mf["trade_date"]).dt.strftime("%Y%m%d")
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
    mf_idx = mf.set_index(["trade_date", "ts_code"])["net_mf_amount"]

    max_ht_by_day = dict(zip(
        cands["trade_date"],
        pd.to_numeric(cands["max_board_height"], errors="coerce")))
    max_ht_by_day = {d: h for d, h in max_ht_by_day.items() if h is not None}

    cands["net_mf_amount"] = [
        float(mf_idx.get((d, c))) if (d, c) in mf_idx.index else None
        for d, c in zip(cands["trade_date"], cands["ts_code"])
    ]
    # eligible 内当日分位（特征口径与 O3 一致）
    cands["mf_pct"] = cands.groupby("trade_date")["net_mf_amount"].rank(
        ascending=False, pct=True)
    cands["vol_med"] = cands.groupby("trade_date")["vol_ratio"].transform(
        lambda s: s.dropna().median())
    cands["to_med"] = cands.groupby("trade_date")["turnover_rate"].transform(
        lambda s: s.dropna().median())
    cands["brk_med"] = cands.groupby("trade_date")["broken_rate"].transform(
        lambda s: s.dropna().median())
    cands["prom_med"] = cands.groupby("trade_date")["promotion_rate"].transform(
        lambda s: s.dropna().median())
    cands["to_pct"] = cands.groupby("trade_date")["turnover_rate"].rank(
        ascending=True, pct=True)

    rows = simulate_open_exit(cands, day_map, calendar)
    print(f"交易日 {len(calendar)} / eligible {len(cands)} / 有价可算 {len(rows)}")
    print("跳过（无 up_limit/无 T+1/CA/一字板标记）在行级直接过滤，一字板标记保留")

    def sel(pred):
        return [r for r in rows if pred(r)]

    non_air_days = [d for d in calendar
                    if (market_state.get(d) != "up" and d in max_ht_by_day
                        and max_ht_by_day[d] < OVERHEAT_THRESHOLD)]
    n_window_days = len(non_air_days)

    def v2_skip(r):
        # M6 v2 空仓：大盘 up 空仓 + 过热日空仓
        return (market_state.get(r["trade_date"]) != "up"
                and r["max_board_height"] is not None
                and r["max_board_height"] < OVERHEAT_THRESHOLD)

    def base(r):
        return (r["layer"] == "L1" and r["theme_leader"]
                and r["ll_first_time"] is not None
                and r["ll_first_time"] <= FIRST_SEAL_LATE)

    def not_one_word(r):
        return not r["one_word"]

    # 所有线都套 v2 空仓 + 一字板排除
    def apply(r):
        return v2_skip(r) and not_one_word(r)

    lines = [
        ("母样本(全 eligible)", lambda r: True),
        ("M6 v2 base(参照)", base),
        ("base+R1 反转后50%", lambda r: base(r) and (r["mf_pct"] is not None and r["mf_pct"] >= 0.5)),
        ("base+R2 反转后20%", lambda r: base(r) and (r["mf_pct"] is not None and r["mf_pct"] >= 0.8)),
        ("base+Q1 量比高", lambda r: base(r) and (r["vol_ratio"] is not None and r["vol_ratio"] >= r["vol_med"])),
        ("base+Q2 换手高", lambda r: base(r) and (r["turnover_rate"] is not None and r["turnover_rate"] >= r["to_med"])),
        ("base+W1 炸板率低", lambda r: base(r) and (r["broken_rate"] is not None and r["broken_rate"] <= r["brk_med"])),
        ("base+W2 晋级率高", lambda r: base(r) and (r["promotion_rate"] is not None and r["promotion_rate"] >= r["prom_med"])),
        ("base+R1+Q1", lambda r: base(r) and (r["mf_pct"] is not None and r["mf_pct"] >= 0.5) and (r["vol_ratio"] is not None and r["vol_ratio"] >= r["vol_med"])),
        ("base+R1+Q1+W1", lambda r: base(r) and (r["mf_pct"] is not None and r["mf_pct"] >= 0.5) and (r["vol_ratio"] is not None and r["vol_ratio"] >= r["vol_med"]) and (r["broken_rate"] is not None and r["broken_rate"] <= r["brk_med"])),
        ("L1+首封早+反转50%(去领涨)", lambda r: r["layer"] == "L1" and r["ll_first_time"] is not None and r["ll_first_time"] <= FIRST_SEAL_LATE and (r["mf_pct"] is not None and r["mf_pct"] >= 0.5)),
        ("L1+首封早(去领涨,无反转)", lambda r: r["layer"] == "L1" and r["ll_first_time"] is not None and r["ll_first_time"] <= FIRST_SEAL_LATE),
        ("L1+首封早+反转20%(去领涨)", lambda r: r["layer"] == "L1" and r["ll_first_time"] is not None and r["ll_first_time"] <= FIRST_SEAL_LATE and (r["mf_pct"] is not None and r["mf_pct"] >= 0.8)),
        ("L1+首封早+反转30%(去领涨)", lambda r: r["layer"] == "L1" and r["ll_first_time"] is not None and r["ll_first_time"] <= FIRST_SEAL_LATE and (r["mf_pct"] is not None and r["mf_pct"] >= 0.7)),
        ("L1+反转50%(去领涨/早封)", lambda r: r["layer"] == "L1" and (r["mf_pct"] is not None and r["mf_pct"] >= 0.5)),
        ("母样本+Q2 换手高", lambda r: r["turnover_rate"] is not None and r["turnover_rate"] >= r["to_med"]),
        ("base+Q2 换手高(前40%)", lambda r: base(r) and (r["to_pct"] is not None and r["to_pct"] >= 0.6)),
        ("base+Q2 换手高(前60%)", lambda r: base(r) and (r["to_pct"] is not None and r["to_pct"] >= 0.4)),
        ("base+Q2 换手高(前30%)", lambda r: base(r) and (r["to_pct"] is not None and r["to_pct"] >= 0.7)),
    ]
    print("\n=== 选择层预检（M6 v2 空仓规则 + 一字板排除，T+1 开盘卖 20bp）===")
    print(f"非空仓窗口交易日={n_window_days}（e6 判定口径，与 S2-2 引擎一致）")
    base_stats = None
    for name, pred in lines:
        sub = sel(lambda r, p=pred: apply(r) and p(r))
        fmt_line(name, sub, base_stats, n_window_days)
        if name == "M6 v2 base(参照)":
            base_stats = elastic_stats(pd.Series([r["net"] for r in sub]))
            base_stats["max_drawdown"] = max_drawdown(sub)

    print("\n=== 翻倍口径（几何增长/右尾捕获，放宽回撤上限）===")
    double_lines = [
        ("母样本(全 eligible)", lambda r: True),
        ("base(参照)", base),
        ("L1+首封早(去领涨,无反转)", lambda r: r["layer"] == "L1" and r["ll_first_time"] is not None and r["ll_first_time"] <= FIRST_SEAL_LATE),
        ("L1+首封早+反转20%(去领涨)", lambda r: r["layer"] == "L1" and r["ll_first_time"] is not None and r["ll_first_time"] <= FIRST_SEAL_LATE and (r["mf_pct"] is not None and r["mf_pct"] >= 0.8)),
        ("L1+首封早+反转30%(去领涨)", lambda r: r["layer"] == "L1" and r["ll_first_time"] is not None and r["ll_first_time"] <= FIRST_SEAL_LATE and (r["mf_pct"] is not None and r["mf_pct"] >= 0.7)),
        ("L1+首封早+反转50%(去领涨)", lambda r: r["layer"] == "L1" and r["ll_first_time"] is not None and r["ll_first_time"] <= FIRST_SEAL_LATE and (r["mf_pct"] is not None and r["mf_pct"] >= 0.5)),
        ("L2∪L3 连板全", lambda r: r["layer"] in ("L2", "L3")),
    ]
    for name, pred in double_lines:
        sub = sel(lambda r, p=pred: apply(r) and p(r))
        nets = pd.Series([r["net"] for r in sub])
        if len(nets) == 0:
            print(f"  {name:<30} n=0")
            continue
        geo = float(np.expm1(np.log1p(nets).mean()))
        st = elastic_stats(nets)
        n_days = len({r["trade_date"] for r in sub})
        print(
            f"  {name:<30} n={len(nets):>4} 日数={n_days:>3} "
            f"单笔几何={geo*100:+.2f}% 算术={nets.mean()*100:+.2f}% "
            f"右尾={st.get('tail_share', float('nan')):.1%} "
            f"胜率={st.get('win_rate', 0):.1%} "
            f"盈亏比={st.get('payoff_ratio', float('nan')):.2f} "
            f"等权回撤={max_drawdown(sub)*100:.1f}%"
        )

    print("\n=== 月度一致性（base vs base+Q2）===")
    base_rows = sel(lambda r: apply(r) and base(r))
    q2_rows = sel(lambda r: apply(r) and base(r)
                  and r["turnover_rate"] is not None
                  and r["turnover_rate"] >= r["to_med"])
    for label, rr in (("base", base_rows), ("base+Q2", q2_rows)):
        months = {}
        for r in rr:
            months.setdefault(r["month"], []).append(r["net"])
        pos = sum(1 for v in months.values() if sum(v) > 0)
        print(f"  {label}: 月数={len(months)} 正收益月={pos} "
              + " ".join(f"{m}:{sum(v)*100:+.1f}%({len(v)})"
                         for m, v in sorted(months.items())))

    if args.output:
        payload = {"window": ["20250116", "20260728"],
                   "n_eligible": len(cands), "n_executable": len(rows)}
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        os.chmod(args.output, 0o600)
        print(f"\n预判 JSON 已写：{args.output}")


if __name__ == "__main__":
    main()
