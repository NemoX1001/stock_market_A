"""S2 位置形态预检：涨停日位置/乖离 vs T+1 开盘卖（只读，不写库）。

目标（勿迷失）：检验用户质疑"打板买点=涨停价=近几日最高，买入就开始跌
（高位站岗）"。在 S2 打板时点口径（T 日 up_limit 排队买 → T+1 开盘卖，20bp、
一字板不可买、公司行动跳过、对称 adj、M6 v2 空仓：大盘 up 空仓 + 过热日
max_board_height>=7 空仓）上，用 T-1 收盘时点可观测的位置形态特征分组，
检验"高位首板 vs 低位首板"的 T+1 差异，并看叠加 M6 v2 判定线（L1 题材领涨 +
首封早<=111039）后是否有可用的过滤线。

位置形态特征（全部 T-1 收盘可得，无前视；adj_close = close*adj_factor 前复权）：
  P1 dist_prev_high_60  T-1 收盘 / 前60日最高收盘 - 1（<=0 = 已在前高区域）
  P2 dist_prev_high_120 T-1 收盘 / 前120日最高收盘 - 1
  P3 gain_5d            T-1 相对 T-6 收盘涨幅
  P4 gain_20d           T-1 相对 T-21 收盘涨幅
  P5 price_pct_60       T-1 收盘价在近60日 [min,max] 的分位（0~1，1=最高位）
  P6 bias_ma20          T-1 收盘 / MA20 - 1（乖离）
  P7 bias_ma60          T-1 收盘 / MA60 - 1

预登记假设（方向先于数据）：
  H1 高位首板（分位高/乖离大/距前高近）T+1 更差（高位站岗）→ 低位首板更好
  H2 高位强势首板 T+1 更好（动量延续）
检验：三分位分组是否单调、盈利笔 vs 亏损笔特征是否分离、叠加 base 后门禁
（弹性 e1-e6：mean>0/PF>=1/盈亏比>=1/回撤>=-30%/>=30 笔/>=40 日）。
"""
from __future__ import annotations

import argparse
import gzip
import math
import os
import sys
from pathlib import Path
from typing import Any, Callable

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
FIRST_SEAL_LATE = 111039.0  # 11:10:39，S2_1 冻结中位

# 位置特征定义（名称 -> (窗口/描述)），用于统一输出顺序
FEATURES = [
    ("dist_prev_high_60", "距前60日最高收盘"),
    ("dist_prev_high_120", "距前120日最高收盘"),
    ("gain_5d", "前5日涨幅"),
    ("gain_20d", "前20日涨幅"),
    ("price_pct_60", "近60日价格分位"),
    ("bias_ma20", "MA20乖离"),
    ("bias_ma60", "MA60乖离"),
]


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


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def compute_position_features(prices: pd.DataFrame) -> dict[tuple[str, str], dict]:
    """按 ts_code 分组，用前复权 adj_close 计算 T-1 时点位置特征。

    返回 {(date, ts_code): {feat: value}}，value 为 T-1 收盘时点可知的特征。
    至少需要 121 根历史 K 线（前120日窗口 + T-1）。
    """
    frame = prices.copy()
    frame["adj_close"] = frame["close"] * frame["adj_factor"].fillna(1.0)
    frame = frame.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    out: dict[tuple[str, str], dict] = {}
    for code, g in frame.groupby("ts_code"):
        if len(g) < 122:
            continue
        c = g["adj_close"]
        prev = c.shift(1)
        feats = pd.DataFrame({
            "dist_prev_high_60": prev / prev.rolling(60, min_periods=40).max() - 1.0,
            "dist_prev_high_120": prev / prev.rolling(120, min_periods=80).max() - 1.0,
            "gain_5d": prev / c.shift(6) - 1.0,
            "gain_20d": prev / c.shift(21) - 1.0,
            "price_pct_60": (
                (prev - prev.rolling(60, min_periods=40).min())
                / (prev.rolling(60, min_periods=40).max()
                   - prev.rolling(60, min_periods=40).min())
            ),
            "bias_ma20": prev / prev.rolling(20, min_periods=15).mean() - 1.0,
            "bias_ma60": prev / prev.rolling(60, min_periods=40).mean() - 1.0,
        })
        for date, row in zip(g["trade_date"], feats.itertuples(index=False)):
            entry = {}
            for fname in [f[0] for f in FEATURES]:
                v = getattr(row, fname)
                entry[fname] = None if v is None or not math.isfinite(v) else float(v)
            out[(date, code)] = entry
    return out


def simulate_open_exit(cands: pd.DataFrame, day_map: dict,
                       calendar: list[str],
                       feat_map: dict) -> list[dict[str, Any]]:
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
        feats = feat_map.get((t_date, row.ts_code), {})
        rows.append({
            "layer": row.layer, "trade_date": t_date, "d1_date": d1_date,
            "ts_code": row.ts_code, "name": row.name, "one_word": one_word,
            "net": gross - COST, "month": t_date[:6],
            "max_board_height": _num(row.max_board_height),
            "theme_leader": row.theme_leader == "True",
            "ll_first_time": _num(row.ll_first_time),
            **{f: feats.get(f) for f, _ in FEATURES},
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
             n_window_days: int = 0) -> dict:
    stats = elastic_stats(pd.Series([r["net"] for r in rows]))
    stats["max_drawdown"] = max_drawdown(rows)
    n_days = len({r["trade_date"] for r in rows})
    g = gates(stats, n_window_days)
    passed = all(g)
    delta = ""
    if base and stats["n"]:
        delta = f" Δ均值{stats['mean']*100 - base['mean']*100:+.2f}pp"
    print(
        f"  {name:<28} n={stats.get('n', 0):>4} "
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
        print(f"  {'':<28} 未过: {','.join(fails)}")
    return stats


def tercile_split(rows: list[dict[str, Any]],
                  feat: str) -> list[tuple[str, list[dict[str, Any]]]]:
    """按特征三分位（rank pct）分低/中/高，不足样本返回空。"""
    vals = [(r, r[feat]) for r in rows
            if r[feat] is not None and math.isfinite(r[feat])]
    if len(vals) < 30:
        return []
    pct = pd.Series([v for _, v in vals]).rank(pct=True)
    groups = {"低": pct <= 1 / 3, "中": (pct > 1 / 3) & (pct <= 2 / 3),
              "高": pct > 2 / 3}
    out = []
    for label, mask in groups.items():
        out.append((label, [r for (r, _), m in zip(vals, mask) if m]))
    return out


def win_loss_diff(rows: list[dict[str, Any]],
                  feat: str) -> None:
    vals = [(r["net"], r[feat]) for r in rows
            if r[feat] is not None and math.isfinite(r[feat])]
    if len(vals) < 10:
        return
    wins = [v for net, v in vals if net > 0]
    losses = [v for net, v in vals if net <= 0]
    if not wins or not losses:
        return
    w, l = pd.Series(wins), pd.Series(losses)
    print(
        f"  {feat:<20} 盈利笔 n={len(w):>3} 均值={w.mean():+.3f} "
        f"中位={w.median():+.3f} | 亏损笔 n={len(l):>3} "
        f"均值={l.mean():+.3f} 中位={l.median():+.3f} "
        f"差={w.mean()-l.mean():+.3f}"
    )


def monthly_consistency(label: str, rows: list[dict[str, Any]]) -> None:
    months: dict[str, list[float]] = {}
    for r in rows:
        months.setdefault(r["month"], []).append(r["net"])
    pos = sum(1 for v in months.values() if sum(v) > 0)
    print(f"  {label}: 月数={len(months)} 正收益月={pos} "
          + " ".join(f"{m}:{sum(v)*100:+.1f}%({len(v)})"
                     for m, v in sorted(months.items())))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    args = parser.parse_args()

    cands = load_candidates()
    cands = cands[cands["excluded"] == "False"].copy()

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        conn.exec_driver_sql("SET default_transaction_read_only = on")
        # 行情提前到 20240901：保证 20250116 事件日有前120日位置窗口
        prices = load_day_prices(conn, "20240901", "20260728")
        calendar = sorted(prices[prices["trade_date"] >= "20250116"]
                          ["trade_date"].unique())
        day_map = day_price_map(prices)
        sh = pd.read_sql(
            "SELECT trade_date, close FROM index_daily WHERE ts_code='000001.SH' "
            "AND trade_date BETWEEN '20250101' AND '20260728' ORDER BY trade_date",
            conn)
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

    feat_map = compute_position_features(prices)
    rows = simulate_open_exit(cands, day_map, calendar, feat_map)
    print(f"交易日 {len(calendar)} / eligible {len(cands)} / 有价可算 {len(rows)}")
    print("跳过（无 up_limit/无 T+1/CA/一字板标记）在行级直接过滤，一字板标记保留")

    non_air_days = [d for d in calendar
                    if (market_state.get(d) != "up" and d in max_ht_by_day
                        and max_ht_by_day[d] < OVERHEAT_THRESHOLD)]
    n_window_days = len(non_air_days)

    def v2_skip(r: dict) -> bool:
        return (market_state.get(r["trade_date"]) != "up"
                and r["max_board_height"] is not None
                and r["max_board_height"] < OVERHEAT_THRESHOLD)

    def base(r: dict) -> bool:
        return (r["layer"] == "L1" and r["theme_leader"]
                and r["ll_first_time"] is not None
                and r["ll_first_time"] <= FIRST_SEAL_LATE)

    def apply(r: dict) -> bool:
        return v2_skip(r) and not r["one_word"]

    sel = lambda pred: [r for r in rows if apply(r) and pred(r)]
    base_rows = sel(base)

    print("\n=== 位置形态 × T+1 开盘卖（M6 v2 空仓 + 一字板排除）===")
    print(f"非空仓窗口交易日={n_window_days}（e6 判定口径）")
    print(f"母样本 n={len(sel(lambda r: True))} / base(M6 v2) n={len(base_rows)}")

    for fname, desc in FEATURES:
        print(f"\n-- {fname}（{desc}）母样本三分位 --")
        for label, sub in tercile_split(sel(lambda r: True), fname):
            fmt_line(f"{label}", sub, None, n_window_days)
        print(f"-- {fname}（{desc}）base 三分位 --")
        for label, sub in tercile_split(base_rows, fname):
            fmt_line(f"{label}", sub, None, n_window_days)

    print("\n=== 盈利笔 vs 亏损笔 位置特征（base 子集，正=亏损笔更靠该侧）===")
    for fname, _ in FEATURES:
        win_loss_diff(base_rows, fname)

    print("\n=== base 叠加有利侧过滤（门禁判定，方向由三分位数据定）===")
    base_stats = elastic_stats(pd.Series([r["net"] for r in base_rows]))
    base_stats["max_drawdown"] = max_drawdown(base_rows)
    candidates: list[tuple[str, list[dict[str, Any]]]] = []
    for fname, _ in FEATURES:
        t = tercile_split(base_rows, fname)
        if not t:
            continue
        labels = {lab: sub for lab, sub in t}
        for lab, sub in labels.items():
            if len(sub) >= 20:
                candidates.append((f"{fname}_{lab}", sub))
    for name, sub in candidates:
        fmt_line(f"base+{name}", sub, base_stats, n_window_days)

    # 月度一致性：base 与数据选出的最优叠加线（样本>=20 中均值最高者）
    best = None
    for name, sub in candidates:
        st = elastic_stats(pd.Series([r["net"] for r in sub]))
        if st["n"] >= 20 and (best is None
                              or st["mean"] > best[1]["mean"]):
            best = (name, st)
    print("\n=== 月度一致性（base vs 最优叠加线）===")
    monthly_consistency("base", base_rows)
    if best:
        best_sub = [sub for n, sub in candidates if n == best[0]][0]
        monthly_consistency(f"base+{best[0]}", best_sub)

    # 案例：福日电子 20260716（用户抽查的"高位站岗"样本）
    print("\n=== 案例标注：福日电子 20260716（用户抽查）===")
    for r in rows:
        if r["ts_code"] == "600203.SH" and r["trade_date"] == "20260716":
            feats = " ".join(
                f"{f}={r[f]:+.3f}" for f, _ in FEATURES
                if r[f] is not None)
            print(f"  {r['name']} {r['trade_date']} net={r['net']*100:+.2f}% "
                  f"base={'是' if base(r) else '否'} | {feats}")
    if base_rows:
        loss_hi = sum(1 for r in base_rows if r["net"] <= 0
                      and r["price_pct_60"] is not None
                      and r["price_pct_60"] >= 2 / 3)
        loss_n = sum(1 for r in base_rows if r["net"] <= 0
                     and r["price_pct_60"] is not None)
        print(f"  base 亏损笔中 price_pct_60 高档(>=2/3) 占比: "
              f"{loss_hi}/{loss_n}")


if __name__ == "__main__":
    main()
