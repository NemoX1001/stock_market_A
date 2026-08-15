"""S2 打板时点预判数据覆盖诊断（只读）。

统计 v2 合格行中未能参与 S2 预判的原因分类（T 日无价/up_limit 缺失/T+1 无交易日
或停牌），确认 n=3143 不是有偏子样本。
"""
from __future__ import annotations

import argparse
import gzip
import sys
from pathlib import Path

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
ONE_WORD_TOL = 0.01


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--start-date", default="20250116")
    parser.add_argument("--end-date", default="20260728")
    args = parser.parse_args()

    cands = pd.read_csv(
        gzip.open(CANDIDATES, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )
    cands = cands[
        (cands["trade_date"] >= args.start_date)
        & (cands["trade_date"] <= args.end_date)
    ]
    eligible = cands[cands["excluded"] == "False"]
    print(f"v2 合格行: {len(eligible)}")

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        conn.exec_driver_sql("SET default_transaction_read_only = on")
        prices = load_day_prices(conn, args.start_date, args.end_date)
        calendar = sorted(prices["trade_date"].unique())
    day_map = day_price_map(prices)
    idx = {date: i for i, date in enumerate(calendar)}
    print(f"交易日历: {len(calendar)} ({calendar[0]}..{calendar[-1]})")

    reasons: dict[str, int] = {}
    by_layer: dict[str, dict[str, int]] = {}
    one_word_by_layer: dict[str, int] = {}
    for row in eligible.itertuples(index=False):
        t = day_map.get((row.trade_date, row.ts_code))
        layer = row.layer
        by_layer.setdefault(layer, {})
        if t is None:
            reasons["T 日无价格"] = reasons.get("T 日无价格", 0) + 1
            by_layer[layer]["T 日无价格"] = by_layer[layer].get("T 日无价格", 0) + 1
            continue
        if t.get("up_limit") is None or t.get("adj_factor") is None:
            reasons["T 日 up_limit/adj 缺失"] = (
                reasons.get("T 日 up_limit/adj 缺失", 0) + 1)
            by_layer[layer]["T 日 up_limit/adj 缺失"] = (
                by_layer[layer].get("T 日 up_limit/adj 缺失", 0) + 1)
            continue
        pos = idx.get(row.trade_date)
        if pos is None or pos + 1 >= len(calendar):
            reasons["T 日不在日历/无 T+1 交易日"] = (
                reasons.get("T 日不在日历/无 T+1 交易日", 0) + 1)
            by_layer[layer]["无 T+1 交易日"] = (
                by_layer[layer].get("无 T+1 交易日", 0) + 1)
            continue
        d1 = day_map.get((calendar[pos + 1], row.ts_code))
        if d1 is None or d1.get("low") is None or d1.get("close") is None:
            reasons["T+1 停牌/缺价"] = reasons.get("T+1 停牌/缺价", 0) + 1
            by_layer[layer]["T+1 停牌/缺价"] = (
                by_layer[layer].get("T+1 停牌/缺价", 0) + 1)
            continue
        if t.get("open") is not None and abs(
                t["open"] / t["up_limit"] - 1.0) <= ONE_WORD_TOL:
            one_word_by_layer[layer] = one_word_by_layer.get(layer, 0) + 1

    print("\n=== 缺失原因（总）===")
    for reason, count in sorted(reasons.items(), key=lambda kv: -kv[1]):
        print(f"  {reason}: {count}")
    print(f"\n=== 按层缺失 ===")
    for layer in ("L1", "L2", "L3"):
        sub = eligible[eligible["layer"] == layer]
        print(f"  {layer}: 合格 {len(sub)}")
        for reason, count in by_layer.get(layer, {}).items():
            print(f"    {reason}: {count}")
    print(f"\n=== 一字板（T 日 open==up_limit，不可买）===")
    for layer in ("L1", "L2", "L3"):
        sub = eligible[eligible["layer"] == layer]
        print(f"  {layer}: {one_word_by_layer.get(layer, 0)} / {len(sub)}")

    # 按缺失原因看 board_streak/日期分布，判断是否有偏
    print("\n=== 被跳过行按 board_streak 分布（vs 全部合格行）===")
    eligible["streak"] = pd.to_numeric(eligible["board_streak"], errors="coerce")
    print("  全部合格行:", eligible["streak"].value_counts().sort_index().to_dict())
    # 重新统计被跳过行
    skipped: list[str] = []
    for row in eligible.itertuples(index=False):
        t = day_map.get((row.trade_date, row.ts_code))
        if t is None or t.get("up_limit") is None:
            skipped.append(row.board_streak)
            continue
        pos = idx.get(row.trade_date)
        if pos is None or pos + 1 >= len(calendar):
            skipped.append(row.board_streak)
            continue
        d1 = day_map.get((calendar[pos + 1], row.ts_code))
        if d1 is None or d1.get("low") is None or d1.get("close") is None:
            skipped.append(row.board_streak)
    sk = pd.Series(skipped, dtype=object)
    print("  被跳过行:", sk.value_counts().sort_index().to_dict())


if __name__ == "__main__":
    main()
