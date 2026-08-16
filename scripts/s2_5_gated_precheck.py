"""S2-5 带门禁正式预检：S2-3dim 结构线的门禁判定（只读，不写库）。

目标（勿迷失）：S2-3dim 结构诊断（提交 b3f1af5）在放开门禁/空仓后判定
"有结构"——封单强 × 题材扩散≥3 × 首封早 是跨网格一致正方向，且大盘 up /
情绪热 反而最强。本预检把这些结构线**套回标准门禁 e1–e6**，回答：
哪条线值得前向立项（S2-5 判定），环境方向（up/热 vs 弱市）如何取舍。

口径：
  - 样本：全部 eligible（excluded=False），20250116–20260728，共 364 交易日
  - 空仓：无 M6 v2 空仓、无过热过滤（环境分档代替空仓，空仓规则本身是待验变量）
  - 买入：T 日 up_limit 排队买，单边 20bp；一字板在可成交口径排除（与 S2 引擎
    一致，观察计数保留）
  - 卖出：主口径 = T+1 开盘卖（退出维度已封口，见 S2_EXIT_PRECHECK §5）；
    t1_close/t2_close/t5_close/break_next_open/trail10/half_split 仅作报告
  - 复权：U13 对称 adj（复用 s2_exit_precheck.simulate_rows，多日腿 T+2 起要求
    全程有效 adj，禁止原始价跨日比较）
  - 门禁 e1–e6（与 S2-1/2/3 同口径）：mean>0 / PF>=1 / 盈亏比>=1 /
    最大回撤>=-30% / n>=30 / 交易日>=40

登记线（方向先于数据，来自 S2-3dim 结构）：
  REF  母样本（全 eligible，参照）
  A1   强结构线：封单强 × 扩散≥3 × 首封早（全环境）
  A2   A1 × 题材领涨
  A3   A1 × 情绪热
  A4   A1 × 大盘 up
  B1   弱市线：大盘 down/range × 扩散≥3 × L1 × 首封早 × 封单强（=诊断 C1）
  CTL  对照：L1 × 首封早（无封单/扩散过滤，检验封单/扩散的增量）

判定：A/B 线过 e1–e6 即登记为前向候选；过线线之间按均值/回撤/月度一致性
排序；不过线的方向（如环境维度 up vs 弱市）记录但不立项。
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

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from run_walk_forward_v3_dry_run import (  # noqa: E402
    day_price_map,
    load_day_prices,
)
from s2_exit_precheck import simulate_rows  # noqa: E402（U13 对称 adj 多日撮合）
from stk_auction_availability import engine_for_database  # noqa: E402

CANDIDATES = PROJECT_ROOT / "reports" / (
    "board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038"
    "/candidates.csv.gz"
)
COST = 0.002
ONE_WORD_TOL = 0.01
FIRST_SEAL_LATE = 111039.0  # S2_1 冻结中位（首封早分档）
SH_UP = 0.02
SH_DOWN = -0.02
EXITS = ["t1_open", "t1_close", "t2_close", "t5_close",
         "break_next_open", "trail10", "half_split"]


def load_candidates() -> pd.DataFrame:
    return pd.read_csv(
        gzip.open(CANDIDATES, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _tercile_labels(values: np.ndarray) -> tuple[float, float]:
    ordered = np.sort(values[~np.isnan(values)])
    if len(ordered) < 3:
        return float("nan"), float("nan")
    q33 = ordered[int(round((len(ordered) - 1) * 0.333))]
    q66 = ordered[int(round((len(ordered) - 1) * 0.666))]
    return float(q33), float(q66)


def _stats(nets: pd.Series) -> dict[str, float]:
    nets = nets.dropna()
    if len(nets) == 0:
        return {"n": 0}
    wins = (nets > 0).sum()
    losses = (nets < 0).sum()
    avg_win = nets[nets > 0].mean() if wins else float("nan")
    avg_loss = nets[nets < 0].mean() if losses else float("nan")
    pos_total = nets[nets > 0].sum()
    top = nets.nlargest(max(1, round(len(nets) * 0.1)))
    tail = (top[top > 0].sum() / pos_total) if pos_total else float("nan")
    return {
        "n": len(nets),
        "win_rate": round(wins / len(nets), 4),
        "mean": round(nets.mean(), 6),
        "median": round(nets.median(), 6),
        "geo": round(float(np.expm1(np.log1p(nets).mean())), 6),
        "profit_factor": round(
            pos_total / abs(nets[nets < 0].sum()), 4
        ) if losses and nets[nets < 0].sum() else float("nan"),
        "payoff_ratio": round(
            avg_win / abs(avg_loss), 4
        ) if losses and avg_loss else float("nan"),
        "tail_share": round(tail, 4),
        "max_single": round(nets.max(), 6),
    }


def max_drawdown(rows: list[dict[str, Any]], key: str) -> float:
    if not rows:
        return 0.0
    ordered = sorted(rows, key=lambda r: (r["trade_date"], r["ts_code"]))
    equity, peak, mdd = 0.0, 0.0, 0.0
    for r in ordered:
        value = r[key]
        if value is None or pd.isna(value):
            continue
        equity += value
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


def fmt_full(name: str, rows: list[dict[str, Any]], key: str = "t1_open",
             n_window_days: int = 0) -> dict:
    stats = _stats(pd.Series([r[key] for r in rows], dtype="float64"))
    stats["max_drawdown"] = max_drawdown(rows, key)
    n_days = len({r["trade_date"] for r in rows})
    g = gates(stats, n_window_days)
    passed = all(g)
    fails = [f"e{i+1}" for i, ok in enumerate(g) if not ok] if not passed else []
    print(
        f"  {name:<30} n={stats.get('n', 0):>4} 日数={n_days:>3} "
        f"胜率={stats.get('win_rate', 0):.1%} "
        f"均值={stats.get('mean', 0)*100:+.2f}% "
        f"几何={stats.get('geo', 0)*100:+.2f}% "
        f"PF={stats.get('profit_factor', float('nan')):.2f} "
        f"盈亏比={stats.get('payoff_ratio', float('nan')):.2f} "
        f"右尾={stats.get('tail_share', float('nan')):.1%} "
        f"回撤={stats.get('max_drawdown', 0)*100:.1f}% "
        f"{'✅' if passed else '❌ ' + ','.join(fails)}"
    )
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--min-date", default="20250116")
    parser.add_argument("--max-date", default="20260728")
    args = parser.parse_args()

    cands = load_candidates()
    cands = cands[cands["excluded"] == "False"].copy()
    cands = cands[
        (cands["trade_date"] >= args.min_date)
        & (cands["trade_date"] <= args.max_date)
    ].copy()
    for col in ("limit_amount_ratio", "turnover_rate", "max_hot_num"):
        cands[col] = pd.to_numeric(cands[col], errors="coerce")
    cands["seal_med"] = cands.groupby("trade_date")[
        "limit_amount_ratio"].transform(lambda s: s.dropna().median())
    cands["to_med"] = cands.groupby("trade_date")[
        "turnover_rate"].transform(lambda s: s.dropna().median())

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        conn.exec_driver_sql("SET default_transaction_read_only = on")
        prices = load_day_prices(conn, "20250101", args.max_date)
        calendar = sorted(prices["trade_date"].unique())
        day_map = day_price_map(prices)
        sh = pd.read_sql(
            "SELECT trade_date, close FROM index_daily "
            "WHERE ts_code='000001.SH' AND trade_date BETWEEN '20250101' "
            f"AND '{args.max_date}' ORDER BY trade_date", conn)
    sh["trade_date"] = pd.to_datetime(sh["trade_date"]).dt.strftime("%Y%m%d")
    sh["cum20"] = sh["close"] / sh["close"].shift(20) - 1.0
    market_state: dict[str, str] = {}
    for d, c in zip(sh["trade_date"], sh["cum20"]):
        if c is None or pd.isna(c):
            market_state[d] = "unknown"
        elif c >= SH_UP:
            market_state[d] = "up"
        elif c <= SH_DOWN:
            market_state[d] = "down"
        else:
            market_state[d] = "range"

    day_count = cands.groupby("trade_date").size()
    q33, q66 = _tercile_labels(day_count.values.astype(float))
    sentiment: dict[str, str] = {}
    for d, n in day_count.items():
        if math.isnan(q33) or n <= q33:
            sentiment[d] = "冷"
        elif n <= q66:
            sentiment[d] = "中"
        else:
            sentiment[d] = "热"

    rows, sim_stats = simulate_rows(cands, day_map, calendar)
    # 回填结构因子（simulate_rows 未携带；按 (trade_date, ts_code) 对齐）
    factor_cols = cands.set_index(["trade_date", "ts_code"])[
        ["theme_diffusion_ge3", "limit_amount_ratio", "turnover_rate",
         "seal_med", "to_med", "max_hot_num"]]
    for r in rows:
        key = (r["trade_date"], r["ts_code"])
        if key not in factor_cols.index:
            continue
        f = factor_cols.loc[key]
        r["diff_ge3"] = f["theme_diffusion_ge3"] == "True"
        r["limit_amount_ratio"] = _num(f["limit_amount_ratio"])
        r["turnover_rate"] = _num(f["turnover_rate"])
        r["seal_med"] = _num(f["seal_med"])
        r["to_med"] = _num(f["to_med"])
        r["max_hot_num"] = _num(f["max_hot_num"])

    rows = [r for r in rows if args.min_date <= r["trade_date"] <= args.max_date]
    n_days = len({r["trade_date"] for r in rows})
    n_one_word = sum(1 for r in rows if r["one_word"])
    print(f"交易日 {n_days} / eligible {len(cands)} / 有价可算 {len(rows)}"
          f"（adj_symmetric_raw={sim_stats['adj_symmetric_raw']} / "
          f"hold_adj_incomplete={sim_stats['hold_adj_incomplete']}）")
    print(f"观察：T日一字板 {n_one_word}（可成交口径排除，计数保留）")
    print("口径：无 M6 v2 空仓/过热过滤（环境分档代替）；T日涨停买 → T+1开盘卖"
          "主口径 20bp；U13 对称 adj；门禁 e1–e6")

    def D_state(r: dict[str, Any]) -> str:
        return market_state.get(r["trade_date"], "unknown")

    def D_sentiment(r: dict[str, Any]) -> str:
        return sentiment.get(r["trade_date"], "?")

    def seal_strong(r: dict[str, Any]) -> bool:
        return (r["limit_amount_ratio"] is not None and r["seal_med"] is not None
                and not pd.isna(r["seal_med"])
                and r["limit_amount_ratio"] >= r["seal_med"])

    def early(r: dict[str, Any]) -> bool:
        return (r["ll_first_time"] is not None
                and r["ll_first_time"] <= FIRST_SEAL_LATE)

    def executable(r: dict[str, Any]) -> bool:
        return not r["one_word"]

    def A1(r: dict[str, Any]) -> bool:
        return seal_strong(r) and r.get("diff_ge3") and early(r)

    lines = [
        ("REF 母样本", lambda r: True),
        ("A1 强结构(封强×扩散≥3×早封)", A1),
        ("A2 A1×题材领涨", lambda r: A1(r) and r["theme_leader"]),
        ("A3 A1×情绪热", lambda r: A1(r) and D_sentiment(r) == "热"),
        ("A4 A1×大盘up", lambda r: A1(r) and D_state(r) == "up"),
        ("B1 弱市×扩散≥3×L1早封强",
         lambda r: (D_state(r) in ("down", "range") and r.get("diff_ge3")
                    and r["layer"] == "L1" and early(r) and seal_strong(r))),
        ("CTL L1×早封(无封单/扩散)",
         lambda r: r["layer"] == "L1" and early(r)),
    ]
    window_days = n_days

    print("\n=== 主口径门禁判定（T+1 开盘卖，可成交=非一字板）===")
    line_stats: dict[str, dict] = {}
    for label, pred in lines:
        sub = [r for r in rows if executable(r) and pred(r)]
        st = fmt_full(f"  {label}", sub, key="t1_open",
                      n_window_days=window_days)
        st["max_drawdown"] = max_drawdown(sub, "t1_open")
        st["days"] = len({r["trade_date"] for r in sub})
        line_stats[label] = st

    print("\n=== 退出 × 线 几何增长矩阵（%，仅报告；退出维度已封口）===")
    header = f"  {'线':<30}" + "".join(f"{e:>10}" for e in EXITS)
    print(header)
    for label, pred in lines:
        sub = [r for r in rows if executable(r) and pred(r)]
        cells = []
        for e in EXITS:
            vals = pd.Series([r[e] for r in sub], dtype="float64").dropna()
            cells.append(f"{float(np.expm1(np.log1p(vals).mean()))*100:+7.2f}"
                         if len(vals) else f"{'—':>10}")
        print(f"  {label:<30}" + "".join(f"{c:>10}" for c in cells))

    print("\n=== 翻倍口径（几何/右尾；T+1 开盘卖主口径 + 各线最优出口标注）===")
    for label, pred in lines:
        sub = [r for r in rows if executable(r) and pred(r)]
        if not sub:
            print(f"  {label:<30} n=0")
            continue
        nets = pd.Series([r["t1_open"] for r in sub], dtype="float64")
        st = _stats(nets)
        st["days"] = len({r["trade_date"] for r in sub})
        best: tuple[str, float] = ("", float("-inf"))
        for e in EXITS:
            vals = pd.Series([r[e] for r in sub], dtype="float64").dropna()
            if len(vals) >= 30:
                geo = float(np.expm1(np.log1p(vals).mean()))
                if geo > best[1]:
                    best = (e, geo)
        print(
            f"  {label:<30} n={st['n']:>4} 日数={st['days']:>3} "
            f"t1_open几何={st['geo']*100:+.2f}% 右尾={st.get('tail_share', float('nan')):.1%} "
            f"等权回撤={max_drawdown(sub, 't1_open')*100:.1f}%"
            + (f" 最优出口(仅报告)={best[0]} 几何={best[1]*100:+.2f}%"
               if best[0] else "")
        )

    print("\n=== 月度一致性（主口径 t1_open；仅对 n>=30 的登记线）===")
    for label, pred in lines:
        sub = [r for r in rows if executable(r) and pred(r)]
        if len(sub) < 30:
            continue
        months: dict[str, list[float]] = {}
        for r in sub:
            months.setdefault(r["month"], []).append(r["t1_open"])
        pos = sum(1 for v in months.values() if sum(v) > 0)
        print(f"  {label}: 月数={len(months)} 正收益月={pos} "
              + " ".join(f"{m}:{sum(v)*100:+.1f}%({len(v)})"
                         for m, v in sorted(months.items())))

    print("\n=== 判定（只登记过门禁的线）===")
    passed_lines = []
    for label, pred in lines:
        sub = [r for r in rows if executable(r) and pred(r)]
        st = _stats(pd.Series([r["t1_open"] for r in sub], dtype="float64"))
        st["max_drawdown"] = max_drawdown(sub, "t1_open")
        st["days"] = len({r["trade_date"] for r in sub})
        if all(gates(st, window_days)):
            passed_lines.append((label, st))
    if passed_lines:
        ranked = sorted(passed_lines, key=lambda x: (-x[1]["mean"],
                                                      x[1]["max_drawdown"]))
        for label, st in ranked:
            print(f"  ✅ {label:<28} n={st['n']:>4} 均值={st['mean']*100:+.2f}% "
                  f"回撤={st['max_drawdown']*100:.1f}%")
        print(f"  过线 {len(passed_lines)} 条 → 登记为前向候选；"
              "排序按均值优先、回撤次之（翻倍口径另看几何与右尾）")
        verdict = "过线"
    else:
        print("  无登记线过 e1–e6 → 结构线在门禁下不成立，三维组合维度维持封口")
        verdict = "无过线"

    if args.output:
        payload = {
            "window": [args.min_date, args.max_date],
            "n_eligible": len(cands), "n_executable": len(rows),
            "n_days": n_days, "n_one_word": n_one_word,
            "sim_stats": sim_stats,
            "lines": line_stats,
            "verdict": verdict,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        os.chmod(args.output, 0o600)
        print(f"\n预检 JSON 已写：{args.output}")


if __name__ == "__main__":
    main()
