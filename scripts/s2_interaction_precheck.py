"""U1 情绪×特征交互诊断离线预判（只读，不写库）。

口径：S2 打板时点（T 日 up_limit 买 → T+1 卖，对称 adj，扣 20bp，3% 止损），
母样本 = v2 合格 × 有价可算，|net|<=50%，过热过滤（max_board_height<7）为主口径。
检验：8 个预登记特征（F1–F8）主效应（Welch z 检验 + BH-FDR q=0.1）+
情绪 3 档条件效应网格（探索性，不做 FDR）。设计见
docs/S2_INTERACTION_U1_DESIGN.md。
"""
from __future__ import annotations

import argparse
import json
import math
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
from s2_timing_precheck import (  # noqa: E402
    build_sentiment,
    load_candidates,
    simulate,
)
from stk_auction_availability import engine_for_database  # noqa: E402

SENTIMENT_BUCKETS = (("冷", -99.0, 1.2), ("中", 1.2, 2.4), ("热", 2.4, 99.0))
FDR_Q = 0.1


def _num(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def group_stats(nets: list[float]) -> dict[str, Any]:
    if not nets:
        return {"n": 0}
    arr = np.asarray(nets, dtype=float)
    wins = (arr > 0).sum()
    losses = arr[arr < 0]
    pos = arr[arr > 0]
    return {
        "n": int(len(arr)),
        "mean": round(float(arr.mean()), 6),
        "win_rate": round(wins / len(arr), 4),
        "pf": round(float(pos.sum() / abs(losses.sum())), 4)
        if len(losses) and losses.sum() != 0 else None,
    }


def welch_z(a: list[float], b: list[float]) -> tuple[float, float]:
    """均值差 (a-b) 的 Welch z 统计量与双侧 p（正态近似，Φ 用 erf）。"""
    x = np.asarray(a, dtype=float)
    y = np.asarray(b, dtype=float)
    nx, ny = len(x), len(y)
    if nx < 2 or ny < 2:
        return float("nan"), float("nan")
    vx, vy = x.var(ddof=1), y.var(ddof=1)
    se = math.sqrt(vx / nx + vy / ny)
    if se == 0 or math.isnan(se):
        return float("nan"), float("nan")
    z = (x.mean() - y.mean()) / se
    p_two = 2.0 * (1.0 - 0.5 * (1.0 + math.erf(abs(z) / math.sqrt(2.0))))
    return z, p_two


def bh_fdr(pvals: list[float], q: float) -> list[bool]:
    """Benjamini-Hochberg，返回与输入同序的通过布尔。"""
    order = sorted(range(len(pvals)), key=lambda i: pvals[i])
    m = len(pvals)
    threshold = 0.0
    for rank, i in enumerate(order, start=1):
        if pvals[i] <= rank * q / m:
            threshold = pvals[i]
    return [p <= threshold for p in pvals]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--start-date", default="20250116")
    parser.add_argument("--end-date", default="20260728")
    parser.add_argument("--output", type=Path, default=None)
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
    records, skipped = simulate(eligible, day_map, calendar, sentiment)
    records = [r for r in records if abs(r["net"]) <= 0.5]

    extra = eligible[["trade_date", "ts_code", "ll_open_times",
                      "limit_amount_ratio", "amount_yi"]].copy()
    keyed = {}
    for row in extra.itertuples(index=False):
        keyed[(row.trade_date, row.ts_code)] = row
    for r in records:
        e = keyed.get((r["trade_date"], r["ts_code"]))
        r["_open_times"] = _num(e.ll_open_times) if e else None
        r["_lim_ratio"] = _num(e.limit_amount_ratio) if e else None
        r["_amount"] = _num(e.amount_yi) if e else None

    def fil(pred: Callable[[dict], bool]) -> list[dict]:
        return [r for r in records if pred(r)]

    main_sample = fil(lambda r: not r["overheat_day"])
    print(f"交易日 {len(calendar)} / v2 合格 {len(eligible)} / 有价可算 "
          f"{len(records)} / 过热过滤后 {len(main_sample)}")
    print("跳过原因:", json.dumps(skipped, ensure_ascii=False))

    med_ft = float(pd.Series([_num(r["ll_first_time"]) for r in main_sample
                              if _num(r["ll_first_time"]) is not None]).median())
    med_lr = float(pd.Series([r["_lim_ratio"] for r in main_sample
                              if r["_lim_ratio"] is not None]).median())
    med_amt = float(pd.Series([r["_amount"] for r in main_sample
                               if r["_amount"] is not None]).median())

    # 每特征 bucket_fn 返回 1=高/是组、0=低/否组、None=缺失（不进两组比较）
    features: list[tuple[str, str, Callable[[dict], int | None], float | None]] = [
        ("F1", "题材领涨 theme_leader",
         lambda r: 1 if r["theme_leader"] else 0, 1.0),
        ("F2", "top3 成员",
         lambda r: 1 if r["top3"] else 0, 1.0),
        ("F3", "题材扩散 ≥3",
         lambda r: (1 if _num(r.get("theme_diffusion_ge3")) == 1.0
                    else (0 if _num(r.get("theme_diffusion_ge3")) == 0.0
                          else None)), 1.0),
        ("F4", "首封早 (≤中位)",
         lambda r: (None if _num(r["ll_first_time"]) is None
                    else (1 if _num(r["ll_first_time"]) <= med_ft else 0)), 1.0),
        ("F5", "开板 0 次",
         lambda r: (None if r["_open_times"] is None
                    else (1 if r["_open_times"] == 0 else 0)), 1.0),
        ("F6", "封单强 (≥中位)",
         lambda r: (None if r["_lim_ratio"] is None
                    else (1 if r["_lim_ratio"] >= med_lr else 0)), 1.0),
        ("F7", "板层 L1",
         lambda r: 1 if r["layer"] == "L1" else 0, 1.0),
        ("F8", "成交额大 (≥中位)",
         lambda r: (None if r["_amount"] is None
                    else (1 if r["_amount"] >= med_amt else 0)), None),
    ]

    print("\n=== 主效应（过热过滤后，Welch z + BH-FDR q=0.1）===")
    fdr_rows = []
    for fid, name, bucket_fn, direction in features:
        pos = [r["net"] for r in main_sample if bucket_fn(r) == 1]
        neg = [r["net"] for r in main_sample if bucket_fn(r) == 0]
        n_missing = sum(1 for r in main_sample if bucket_fn(r) is None)
        ps, ns = group_stats(pos), group_stats(neg)
        z, p_two = welch_z(pos, neg)
        if direction is not None:
            p_one = (1.0 - 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))) \
                if z == z else float("nan")
            p_use = p_one
        else:
            p_use = p_two
        fdr_rows.append({
            "fid": fid, "name": name, "dir": direction,
            "n_pos": ps["n"], "mean_pos": ps["mean"], "n_neg": ns["n"],
            "mean_neg": ns["mean"], "diff": (ps["mean"] - ns["mean"])
            if ps["n"] and ns["n"] else None, "z": z, "p": p_use,
        })
        fmt = (f"  {fid} {name:<18} 高/是 n={ps['n']:4d} "
               f"均值={ps['mean']*100:+6.2f}% 胜率={ps['win_rate']:.1%} PF="
               f"{ps['pf'] if ps['pf'] is not None else float('nan'):.2f} | "
               f"低/否 n={ns['n']:4d} 均值={ns['mean']*100:+6.2f}%"
               + (f" | 缺失 n={n_missing}" if n_missing else ""))
        if ps["n"] and ns["n"]:
            fmt += (f" | 差={fdr_rows[-1]['diff']*100:+.2f}% "
                    f"z={z:+.2f} p={'%.4g' % p_use}")
        print(fmt)
    fdr_flags = bh_fdr([r["p"] for r in fdr_rows], FDR_Q)
    for row, flag in zip(fdr_rows, fdr_flags):
        row["fdr_pass"] = flag
    print(f"  BH-FDR(q={FDR_Q}) 通过: "
          + ", ".join(r["fid"] for r, f in zip(fdr_rows, fdr_flags) if f)
          + ("（无）" if not any(fdr_flags) else ""))

    print("\n=== 交互网格（情绪 3 档 × 特征，条件效应=高/是 − 低/否，探索性）===")
    grid = {}
    for fid, name, bucket_fn, direction in features:
        line = [f"  {fid} {name:<16}"]
        grid[fid] = {}
        for label, lo, hi in SENTIMENT_BUCKETS:
            bucket = [r for r in main_sample if lo <= r["sentiment"] < hi]
            pos = [r["net"] for r in bucket if bucket_fn(r) == 1]
            neg = [r["net"] for r in bucket if bucket_fn(r) == 0]
            z, p_two = welch_z(pos, neg)
            ps, ns = group_stats(pos), group_stats(neg)
            diff = (ps["mean"] - ns["mean"]) if ps["n"] and ns["n"] else None
            grid[fid][label] = {
                "n_high": ps["n"], "mean_high": ps["mean"],
                "n_low": ns["n"], "mean_low": ns["mean"],
                "diff": diff, "z": z, "p_two": p_two,
            }
            if diff is None:
                cell = "n=0"
            else:
                sig = "**" if p_two < 0.05 else "  "
                cell = (f"{sig}{label} 差={diff*100:+.2f}% "
                        f"(高{ps['n']}/{ns['n']}低, z={z:+.2f}, p={'%.3g' % p_two})")
            line.append(cell)
        print(" | ".join(line))

    print("\n=== 敏感性：不过热过滤主效应 ===")
    for fid, name, bucket_fn, direction in features:
        pos = [r["net"] for r in records if bucket_fn(r) == 1]
        neg = [r["net"] for r in records if bucket_fn(r) == 0]
        ps, ns = group_stats(pos), group_stats(neg)
        z, p_two = welch_z(pos, neg)
        if ps["n"] and ns["n"]:
            print(f"  {fid} {name:<18} 差={(ps['mean']-ns['mean'])*100:+.2f}% "
                  f"n={ps['n']}/{ns['n']} z={z:+.2f} p={'%.3g' % p_two}")

    if args.output:
        payload = {
            "n_all": len(records), "n_main": len(main_sample),
            "medians": {"ll_first_time": med_ft, "limit_amount_ratio": med_lr,
                        "amount_yi": med_amt},
            "main_effects": fdr_rows, "fdr_q": FDR_Q,
            "interaction_grid": grid,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        print(f"\n预判 JSON 已写：{args.output}")


if __name__ == "__main__":
    main()
