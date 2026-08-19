"""概念层 has_u 来源对拍（只读，单日秒级）。

完整口径（orig）：概念层事件事实取自 raw_kpl_list（tag=涨停/自然涨停 → has_u）。
替代口径（sub）：取自 limit_list_d U 行 + 日线 is_limit 全市场补齐（复刻
crossval_kpl_substitute 的 substitute_event_frame，含 --ntm-gap-max /
--ntm-protect-streak / --concept-has-u-dp 同参）。

输出：
  1) orig / sub 的 has_u 股票数、对称差分行明细（kpl tag / ll limit /
     dp is_limit / dp limit_times / last_gap / trailing）；
  2) 两口径概念层 u_member_count 差异最大的概念（u_market_share 分母也列）；
     —— 用于解释 theme_leader / max_is_top3 翻转（m6 假信号根源）。

用法：venv/bin/python scripts/diag_concept_hasu_sources.py --database stock_db \\
      --date 20260804 [--ntm-gap-max 3] [--ntm-protect-streak]
数据库写入：0 行；只读事务。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from crossval_kpl_substitute import (  # noqa: E402
    _pos_int,
    apply_kpl_absent_overrides,
    build_substitute_event_source,
    dp_is_limit_codes,
    load_last_gap,
    load_trailing_limit_counts,
    substitute_event_frame,
)
from kpl_concept_research import concept_day_metrics, stock_event_day  # noqa: E402
from limit_list_d_publication import (  # noqa: E402
    engine_for_database,
    require_read_only,
    validate_database_name,
)
from m6_daily_signal import (  # noqa: E402
    event_rows_to_normalized,
    load_concept_sources,
    load_day_prices,
    load_event_sources,
)

STREAK_WINDOW = 13


def main() -> None:
    parser = argparse.ArgumentParser(
        description="概念层 has_u 来源对拍（只读 0 写库）")
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--date", required=True)
    parser.add_argument("--ntm-gap-max", type=int, default=None)
    parser.add_argument("--ntm-protect-streak", action="store_true")
    args = parser.parse_args()
    database_name = validate_database_name(args.database)

    engine = engine_for_database(database_name)
    with engine.connect() as conn:
        transaction = conn.begin()
        require_read_only(conn)
        trade_date = args.date
        all_days = [str(d) for d in conn.execute(text(
            "SELECT DISTINCT trade_date FROM daily_price "
            "WHERE trade_date <= :d ORDER BY trade_date"
        ), {"d": trade_date}).scalars().all()]
        if trade_date not in all_days:
            raise RuntimeError(f"{trade_date} 不是 daily_price 中的交易日")
        pos = all_days.index(trade_date)
        if pos == 0:
            raise RuntimeError("无前一交易日")
        prev_date = all_days[pos - 1]
        if pos < STREAK_WINDOW - 1:
            raise RuntimeError("窗口起点前不足 12 个交易日")

        day_prices = load_day_prices(conn, trade_date)
        source = load_event_sources(conn, prev_date, trade_date)
        # 替代口径只重建当日事件（前一交易日行只用于 ll_row 对照，不进
        # sub 事件源/概念事实——否则 has_u 对称差会被昨日 ll 行污染）
        day_source = source[source["trade_date"] == trade_date]
        u_codes = [
            str(code) for code in
            day_source.loc[day_source["ll_limit"].eq("U"), "ts_code"]
        ]
        window_days = all_days[pos - STREAK_WINDOW + 1:pos + 1]
        map_codes = sorted(set(u_codes) | set(dp_is_limit_codes(day_prices)))
        trailing_map = load_trailing_limit_counts(
            conn, trade_date, map_codes, window_days)
        gap_map = load_last_gap(conn, trade_date, map_codes, window_days)
        dp_lt_map = {
            str(code): _pos_int(limit_times)
            for code, limit_times in zip(
                day_prices["ts_code"], day_prices["limit_times"])
        }
        sub_source = build_substitute_event_source(
            day_source, dp_lt_map, trailing_map, gap_map, args.ntm_gap_max,
            args.ntm_protect_streak,
        )
        sub_events = apply_kpl_absent_overrides(
            event_rows_to_normalized(sub_source))
        sub_event_frame = substitute_event_frame(
            sub_source,
            day_prices=day_prices,
            dp_limit_times_map=dp_lt_map,
            trailing_count_map=trailing_map,
            last_gap_map=gap_map,
            ntm_gap_max=args.ntm_gap_max,
            ntm_protect_streak=args.ntm_protect_streak,
            fill_has_u_from_dp=True,
            trade_date=trade_date,
        )
        concept_frame, orig_event_frame = load_concept_sources(conn, trade_date)

        orig_sd = stock_event_day(orig_event_frame)
        sub_sd = stock_event_day(sub_event_frame)
        orig_u = set(orig_sd.loc[orig_sd["has_u"], "ts_code"])
        sub_u = set(sub_sd.loc[sub_sd["has_u"], "ts_code"])
        print(f"交易日 {trade_date} / 概念成员帧 n={len(concept_frame)}")
        print(f"  orig has_u（kpl 涨停/自然涨停）: n={len(orig_u)}")
        print(f"  sub has_u（ll U + dp 补齐）    : n={len(sub_u)}")
        print(f"  对称差: orig-only={len(orig_u - sub_u)}  "
              f"sub-only={len(sub_u - orig_u)}")

        ll_row = {
            (str(r.trade_date), str(r.ts_code)): r
            for r in source.itertuples(index=False)
        }
        dp_info: dict[str, dict[str, Any]] = {}
        dp_index = day_prices.set_index("ts_code")
        for code in orig_u | sub_u:
            if code not in dp_index.index:
                dp_info[code] = {"is_limit": None, "limit_times": None}
                continue
            r = dp_index.loc[code]
            close, up_limit = r["close"], r["up_limit"]
            is_limit = bool(
                close is not None and up_limit is not None
                and float(close) >= float(up_limit) - 0.01)
            dp_info[code] = {"is_limit": is_limit,
                             "limit_times": _pos_int(r["limit_times"])}

        for code in sorted(orig_u - sub_u):
            row = ll_row.get((trade_date, code))
            kpl_tags = (row.kpl_tags if row is not None else None)
            ll_limit = (row.ll_limit if row is not None else None)
            print(f"    [orig-only] {code} kpl_tags={kpl_tags} "
                  f"ll_limit={ll_limit} dp={dp_info.get(code)} "
                  f"trailing={trailing_map.get(code)} last_gap={gap_map.get(code)}")
        for code in sorted(sub_u - orig_u):
            row = ll_row.get((trade_date, code))
            ll_limit = (row.ll_limit if row is not None else None)
            print(f"    [sub-only] {code} ll_limit={ll_limit} "
                  f"dp={dp_info.get(code)} trailing={trailing_map.get(code)} "
                  f"last_gap={gap_map.get(code)}")

        if len(concept_frame):
            cm_o = concept_day_metrics(concept_frame, orig_sd)
            cm_s = concept_day_metrics(concept_frame, sub_sd)
            joined = cm_o.merge(
                cm_s,
                on=["trade_date", "concept_code"],
                suffixes=("_orig", "_sub"),
            )
            joined["u_diff"] = (
                joined["u_member_count_sub"] - joined["u_member_count_orig"])
            joined = joined[joined["u_diff"] != 0].copy()
            joined = joined.reindex(
                joined["u_diff"].abs().sort_values(ascending=False).index)
            print(f"\n== 概念层 u_member_count 差异（共 {len(joined)} 个概念）==")
            for _, r in joined.head(12).iterrows():
                print(f"  {r['concept_code']} {r['concept_name_orig']} "
                      f"orig={r['u_member_count_orig']} sub={r['u_member_count_sub']} "
                      f"Δ={r['u_diff']:+d} member={r['member_count_orig']} "
                      f"share_orig={r['u_market_share_orig']} "
                      f"share_sub={r['u_market_share_sub']}")
            mkt_o = int(cm_o["u_market_share"].notna().sum())
            mkt_s = int(cm_s["u_market_share"].notna().sum())
            print(f"  （market_u_count orig={cm_o['market_u_count'].iloc[0]} "
                  f"sub={cm_s['market_u_count'].iloc[0]}；"
                  f"有 share 概念 orig={mkt_o} sub={mkt_s}）")

        read_only = str(conn.execute(
            text("SHOW transaction_read_only")).scalar_one())
        transaction.rollback()
    if read_only != "on":
        raise RuntimeError("诊断必须运行在只读事务中")
    print(f"\n数据库写入：0 行 / transaction_read_only={read_only}")


if __name__ == "__main__":
    main()
