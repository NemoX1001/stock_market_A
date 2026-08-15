"""连板清扫 S2 打板时点离线预判（只读，不写库）。

口径：T 日（事件日）收盘仍涨停的事件 → T 日 up_limit 排队买入 → T+1 卖出
（T+1 低点触 3% 止损 → 止损卖；否则 T+1 收盘卖），单边成本 20bp，与 v1.2
冻结参数一致；T 日一字板（open==up_limit）标记不可买。输出弹性口径统计
（几何/盈亏比/右尾）+ 分情绪/分板高/分市场地位/分月，对比 v3 D+1 接力口径。
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
from pathlib import Path
from typing import Any

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from limit_list_d_publication import required_setting  # noqa: E402
from run_walk_forward_v3_dry_run import (  # noqa: E402
    day_price_map,
    load_day_prices,
)
from stk_auction_availability import engine_for_database  # noqa: E402
from walk_forward_v3 import LAYERS  # noqa: E402

CANDIDATES = PROJECT_ROOT / "reports" / (
    "board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038"
    "/candidates.csv.gz"
)
V3_REPORT = PROJECT_ROOT / "reports" / (
    "walk_forward_v3_report_20250116_20260728_08c5634ca079_20260815_100815"
)
COST = 0.002
STOP_PCT = 0.03
SLIP = 0.005
ONE_WORD_TOL = 0.01
CA_TOL = 0.005
OVERHEAT_THRESHOLD = 7


def load_candidates() -> pd.DataFrame:
    frame = pd.read_csv(
        gzip.open(CANDIDATES, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )
    return frame


def build_sentiment(cands: pd.DataFrame) -> dict[str, float]:
    frame = cands.copy()
    frame["d"] = pd.to_datetime(frame["trade_date"])
    frame["d1pct"] = pd.to_numeric(frame["d1_pct_chg"], errors="coerce")
    g = frame.groupby("d").agg(
        n_events=("ts_code", "size"), sent_next=("d1pct", "mean"),
    ).reset_index().sort_values("d").reset_index(drop=True)
    g["sentiment"] = g["sent_next"].shift(1)
    return dict(zip(g["d"].dt.strftime("%Y%m%d"), g["sentiment"]))


def simulate(cands: pd.DataFrame, day_map: dict, calendar: list[str],
             sentiment: dict[str, float]) -> list[dict[str, Any]]:
    calendar_set = set(calendar)
    idx = {date: i for i, date in enumerate(calendar)}
    rows: list[dict[str, Any]] = []
    skipped = {"no_up_limit": 0, "no_t1_trading_day": 0, "no_t1_price": 0,
               "corporate_action": 0, "adj_symmetric_raw": 0}
    for row in cands.itertuples(index=False):
        t_date = row.trade_date
        t = day_map.get((t_date, row.ts_code))
        if t is None or t.get("up_limit") is None:
            skipped["no_up_limit"] += 1
            continue
        up_limit = t["up_limit"]
        adj_t = _adj(t)
        open_px = t["open"]
        one_word = (
            open_px is not None and up_limit is not None
            and abs(open_px / up_limit - 1.0) <= ONE_WORD_TOL
        )
        pos = idx.get(t_date)
        if pos is None or pos + 1 >= len(calendar):
            skipped["no_t1_trading_day"] += 1
            continue
        d1_date = calendar[pos + 1]
        d1 = day_map.get((d1_date, row.ts_code))
        if d1 is None or d1.get("low") is None or d1.get("close") is None:
            skipped["no_t1_price"] += 1
            continue
        if unresolved_ca(t, d1):
            skipped["corporate_action"] += 1
            continue
        adj_d1 = _adj(d1)
        # 对称 adj：任一缺失 → 两侧都按原始价（1 天持有 + 价格连续性已通过，
        # 原始价即真实收益；避免单侧真实累积因子导致的虚增/虚减）
        if (t.get("adj_factor") is None or t.get("adj_factor") <= 0
                or d1.get("adj_factor") is None or d1.get("adj_factor") <= 0):
            adj_t = adj_d1 = 1.0
            skipped["adj_symmetric_raw"] = skipped.get("adj_symmetric_raw", 0) + 1
        trigger = up_limit * (1.0 - STOP_PCT)
        low = d1["low"]
        if low is not None and low <= trigger:
            fill = min(trigger * (1.0 - SLIP), low)
            exit_reason = "stop_loss"
        else:
            fill = d1["close"]
            exit_reason = "d1_close"
        gross = fill * adj_d1 / (up_limit * adj_t) - 1.0
        rows.append({
            "layer": row.layer, "trade_date": t_date, "ts_code": row.ts_code,
            "d1_date": d1_date, "one_word": one_word,
            "exit_reason": exit_reason, "net": gross - COST,
            "up_limit": up_limit, "open_t": open_px, "close_t": t["close"],
            "pre_close_d1": d1.get("pre_close"),
            "d1_open": d1.get("open"), "d1_low": d1.get("low"),
            "d1_close": d1.get("close"),
            "adj_t": adj_t, "adj_d1": adj_d1,
            "sentiment": sentiment.get(t_date, float("nan")),
            "max_board_height": _num(row.max_board_height),
            "theme_leader": row.theme_leader == "True",
            "top3": row.max_is_top3_u_member == "True",
            "max_u_member_count": _num(row.max_u_member_count),
            "ll_first_time": _num(row.ll_first_time),
            "theme_diffusion_ge3": (
                1.0 if row.theme_diffusion_ge3 == "True" else 0.0
            ),
            "month": t_date[:6],
            "overheat_day": _num(row.max_board_height) >= OVERHEAT_THRESHOLD,
        })
    return rows, skipped


def _adj(day: Mapping[str, Any]) -> float:
    value = day.get("adj_factor")
    return value if value is not None and value > 0 else 1.0


def unresolved_ca(t: Mapping[str, Any], d1: Mapping[str, Any]) -> bool:
    """复权因子缺失且价格不连续 → 公司行动不可靠，跳过（与 v1 引擎一致）。"""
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


def elastic_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {"n": 0}
    net = pd.Series([r["net"] for r in rows])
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
        "total": round(net.sum(), 6),
        "profit_factor": round(
            pos_total / abs(net[net < 0].sum()), 4
        ) if losses and net[net < 0].sum() else float("nan"),
        "payoff_ratio": round(
            avg_win / abs(avg_loss), 4
        ) if losses and avg_loss else float("nan"),
        "tail_share": round(tail, 4),
        "max_single": round(net.max(), 6),
        "one_word_ratio": round(
            sum(1 for r in rows if r["one_word"]) / len(rows), 4
        ),
    }


def report_anomalies(rows: list[dict[str, Any]], limit: int = 10) -> None:
    """报告 |net| 超过单日涨跌幅合理上限（±50%）的异常行明细。"""
    extreme = [r for r in rows if r["net"] > 0.5 or r["net"] < -0.5]
    extreme.sort(key=lambda r: -abs(r["net"]))
    print(f"\n=== 异常行（|net|>50%，共 {len(extreme)} 行）===")
    for r in extreme[:limit]:
        print(
            f"  {r['trade_date']} {r['ts_code']} {r['layer']} "
            f"net={r['net']*100:+.1f}% up_limit={r['up_limit']} "
            f"T_open={r['open_t']} T_close={r['close_t']} "
            f"d1_open={r['d1_open']} d1_low={r['d1_low']} "
            f"d1_close={r['d1_close']} d1_pre={r['pre_close_d1']} "
            f"adj_t={r['adj_t']} adj_d1={r['adj_d1']} "
            f"reason={r['exit_reason']}"
        )


def fmt(stats: dict[str, Any]) -> str:
    if stats.get("n", 0) == 0:
        return "n=0"
    return (
        f"n={stats['n']} 胜率={stats['win_rate']:.1%} "
        f"均值={stats['mean']*100:+.2f}% 中位={stats['median']*100:+.2f}% "
        f"PF={stats['profit_factor']:.3f} 盈亏比={stats['payoff_ratio']:.3f} "
        f"右尾={stats['tail_share']:.1%} 最大单笔={stats['max_single']*100:+.1f}% "
        f"一字板={stats['one_word_ratio']:.1%}"
    )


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
        conn.exec_driver_sql(
            "SET default_transaction_read_only = on"
        )
        prices = load_day_prices(conn, args.start_date, args.end_date)
        calendar = sorted(prices["trade_date"].unique())
    day_map = day_price_map(prices)

    eligible = cands[cands["excluded"] == "False"].copy()
    records, skipped = simulate(eligible, day_map, calendar, sentiment)
    print(f"交易日 {len(calendar)} / v2 合格行 {len(eligible)} / 有价可算 {len(records)}")
    print("跳过原因:", json.dumps(skipped, ensure_ascii=False))

    def sub(pred):
        return [r for r in records if pred(r)]

    print("\n=== S2 打板时点（T 日 up_limit 买 → T+1 卖），弹性口径 ===")
    report_anomalies(records)
    clean = [r for r in records if abs(r["net"]) <= 0.5]
    print("全部:", fmt(elastic_stats(records)))
    print("剔除极端值(|net|<=50%):", fmt(elastic_stats(clean)))
    print("一字板排除:", fmt(elastic_stats(sub(lambda r: not r["one_word"]))))
    print("过热过滤后（max_board_height<7 日）:",
          fmt(elastic_stats(sub(lambda r: not r["overheat_day"] and abs(r["net"]) <= 0.5))))
    print("\n-- 分板层 --")
    for layer in LAYERS:
        print(f"  {layer}:", fmt(elastic_stats(
            sub(lambda r, L=layer: r["layer"] == L and abs(r["net"]) <= 0.5))))
    print("\n-- 分情绪档（冷/中/热）--")
    for label, lo, hi in (("冷", -99, 1.2), ("中", 1.2, 2.4), ("热", 2.4, 99)):
        part = [r for r in records
                if lo <= r["sentiment"] < hi and abs(r["net"]) <= 0.5]
        print(f"  {label}:", fmt(elastic_stats(part)))
    print("\n-- 分市场地位 --")
    print("  题材领涨:", fmt(elastic_stats(
        sub(lambda r: r["theme_leader"] and abs(r["net"]) <= 0.5))))
    print("  非题材领涨:", fmt(elastic_stats(
        sub(lambda r: not r["theme_leader"] and abs(r["net"]) <= 0.5))))
    print("  top3 成员:", fmt(elastic_stats(
        sub(lambda r: r["top3"] and abs(r["net"]) <= 0.5))))
    print("  非 top3:", fmt(elastic_stats(
        sub(lambda r: not r["top3"] and abs(r["net"]) <= 0.5))))
    print("\n-- 分月（过热过滤后）--")
    sub_all = sub(lambda r: not r["overheat_day"] and abs(r["net"]) <= 0.5)
    for month in sorted({r["month"] for r in sub_all}):
        print(f"  {month}:", fmt(elastic_stats(sub(lambda r, m=month: r["month"] == m))))

    if args.output:
        payload = {
            "all": elastic_stats(records),
            "no_one_word": elastic_stats(sub(lambda r: not r["one_word"])),
            "no_overheat": elastic_stats(sub(lambda r: not r["overheat_day"])),
            "by_layer": {layer: elastic_stats(
                sub(lambda r, L=layer: r["layer"] == L)) for layer in LAYERS},
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(args.output, 0o600)
        print(f"\n预判 JSON 已写：{args.output}")


if __name__ == "__main__":
    main()
