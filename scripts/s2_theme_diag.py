"""S2 打板时点 × 题材领涨 预判诊断（只读，不写库）。

对题材领涨（theme_leader）子集做详细分档与稳健性检验：×情绪 / ×板层 / ×题材扩散
/ ×首封时间 / ×月份一致性，并对比非题材领涨；输出同号窗比例与敏感性定义变体。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from run_walk_forward_v3_dry_run import (  # noqa: E402
    day_price_map,
    load_day_prices,
)
from s2_timing_precheck import (  # noqa: E402
    COST,
    build_sentiment,
    load_candidates,
    simulate,
)
from stk_auction_availability import engine_for_database  # noqa: E402


def stats(rows: list[dict]) -> dict:
    if not rows:
        return {"n": 0}
    net = pd.Series([r["net"] for r in rows])
    wins = (net > 0).sum()
    return {
        "n": len(net), "wr": round(wins / len(net), 4),
        "mean": round(net.mean(), 6), "median": round(net.median(), 6),
        "pf": round(net[net > 0].sum() / abs(net[net < 0].sum()), 4)
        if (net < 0).sum() else float("nan"),
    }


def fmt(s: dict) -> str:
    if s.get("n", 0) == 0:
        return "n=0"
    return (f"n={s['n']:4d} 胜率={s['wr']:.1%} 均值={s['mean']*100:+6.2f}% "
            f"中位={s['median']*100:+6.2f}% PF={s['pf']:.3f}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--start-date", default="20250116")
    parser.add_argument("--end-date", default="20260728")
    args = parser.parse_args()

    cands = load_candidates()
    cands = cands[
        (cands["trade_date"] >= args.start_date)
        & (cands["trade_date"] <= args.end_date)
    ].copy()
    sentiment = build_sentiment(cands)

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        conn.exec_driver_sql("SET default_transaction_read_only = on")
        prices = load_day_prices(conn, args.start_date, args.end_date)
        calendar = sorted(prices["trade_date"].unique())
    day_map = day_price_map(prices)

    eligible = cands[cands["excluded"] == "False"].copy()
    records, _ = simulate(eligible, day_map, calendar, sentiment)
    records = [r for r in records if abs(r["net"]) <= 0.5]

    tl = [r for r in records if r["theme_leader"]]
    nt = [r for r in records if not r["theme_leader"]]
    print("=== 主口径 ===")
    print("题材领涨:", fmt(stats(tl)))
    print("非题材领涨:", fmt(stats(nt)))

    print("\n=== 题材领涨 × 板层 ===")
    for layer in ("L1", "L2", "L3"):
        print(f"  {layer}:", fmt(stats([r for r in tl if r["layer"] == layer])))

    print("\n=== 题材领涨 × 情绪档 ===")
    for label, lo, hi in (("冷", -99, 1.2), ("中", 1.2, 2.4), ("热", 2.4, 99)):
        part = [r for r in tl if lo <= r["sentiment"] < hi]
        npart = [r for r in nt if lo <= r["sentiment"] < hi]
        print(f"  {label}: 领涨 {fmt(stats(part))} | 非领涨 {fmt(stats(npart))}")

    print("\n=== 题材领涨 × 概念内涨停家数（题材扩散）===")
    for r in tl:
        r["_umc"] = _num(r.get("max_u_member_count"))
    for r in nt:
        r["_umc"] = _num(r.get("max_u_member_count"))
    for label, pred in (("≥3", lambda r: r["_umc"] is not None and r["_umc"] >= 3),
                        ("<3", lambda r: r["_umc"] is not None and r["_umc"] < 3),
                        ("缺失", lambda r: r["_umc"] is None)):
        part = [r for r in tl if pred(r)]
        npart = [r for r in nt if pred(r)]
        print(f"  扩散{label}: 领涨 {fmt(stats(part))} | 非领涨 {fmt(stats(npart))}")

    print("\n=== 题材领涨 × 首封时间（早/晚）===")
    for r in tl:
        r["_ft"] = _num(r.get("ll_first_time"))
    for r in nt:
        r["_ft"] = _num(r.get("ll_first_time"))
    med = pd.Series([r["_ft"] for r in records if r["_ft"] is not None]).median()
    for label, pred in (("早(≤中位)", lambda r: r["_ft"] is not None and r["_ft"] <= med),
                        ("晚(>中位)", lambda r: r["_ft"] is not None and r["_ft"] > med),
                        ("缺失", lambda r: r["_ft"] is None)):
        part = [r for r in tl if pred(r)]
        npart = [r for r in nt if pred(r)]
        print(f"  {label}: 领涨 {fmt(stats(part))} | 非领涨 {fmt(stats(npart))}")

    print("\n=== 题材领涨 × 月份（一致性）===")
    tl_month = {}
    for r in tl:
        tl_month.setdefault(r["month"], []).append(r["net"])
    positive_months = 0
    for month in sorted(tl_month):
        nets = tl_month[month]
        s = stats([{"net": v} for v in nets])
        sign = "正" if s["mean"] > 0 else "负"
        if s["mean"] > 0:
            positive_months += 1
        print(f"  {month}: n={len(nets):3d} 均值={s['mean']*100:+6.2f}% 胜率={s['wr']:.0%} [{sign}]")
    total_months = len(tl_month)
    print(f"  同号窗：{positive_months}/{total_months} 个月正（占比 {positive_months/total_months:.0%}）")

    print("\n=== 敏感性：定义变体 ===")
    for r in records:
        r["_top3"] = r["top3"]
        r["_diff3"] = _num(r.get("theme_diffusion_ge3"))
    v1 = [r for r in records if r["_top3"]]
    v2 = [r for r in records if r["_diff3"] == 1.0]
    v3 = [r for r in records if r["theme_leader"] or r["_top3"]]
    print("  top3 成员:", fmt(stats(v1)))
    print("  theme_diffusion_ge3:", fmt(stats(v2)))
    print("  领涨 ∪ top3:", fmt(stats(v3)))


def _num(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


if __name__ == "__main__":
    main()
