"""B×C 组合预登记 + A 仓位串接（只读 DB，0 写库）。

B = 题材生命周期特征（theme_lifecycle_features）
C = 资金流形态（fund_flow_shape_precheck）
A = 组合仓位层（portfolio_allocation）

预登记组合（方向先于跑批，见 docs/S2_6_FORWARD_DESIGN 语境）：
  B_MIN_AGE   theme_min_age_days >= 全候选 median（题材更成熟）
  B_HOT_MOM   theme_lead_hot_num_mom >= median（领涨题材热度动量正）
  B_SHARE     theme_lead_share_delta >= median（领涨题材涨停池份额上升）
  C_LG_NEG    lg_imb <= 0（大单净卖压/反转）

最终输出：A1 与上述单线/组合线的 e1–e6，并对通过线做 A 层仓位策略对比。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from fund_flow_shape_precheck import (  # noqa: E402
    _d8,
    _read_only,
    a1_markers,
    flow_features,
    fmt_gate,
    load_candidates,
    max_drawdown,
    stats,
)
from run_walk_forward_v3_dry_run import (  # noqa: E402
    day_price_map,
    load_calendar,
    load_day_prices,
)
from s2_exit_precheck import simulate_rows  # noqa: E402
from stk_auction_availability import engine_for_database  # noqa: E402
from theme_lifecycle_features import (  # noqa: E402
    _build_calendar_index,
    build_features,
    collect_concept_codes,
    load_concept_index,
)
from portfolio_allocation import (  # noqa: E402
    POLICY_NAMES,
    portfolio_stats,
    simulate_portfolio,
)

B_FEATURES = [
    "theme_min_age_days",
    "theme_lead_hot_num_mom",
    "theme_lead_share_delta",
]


def line_masks(df: pd.DataFrame,
               b_medians: dict[str, float]) -> dict[str, pd.Series]:
    a1 = df["is_a1"] == True  # noqa: E712
    masks: dict[str, pd.Series] = {
        "A1": a1,
        "A1+C_LG_NEG": a1 & (df["lg_imb"] <= 0),
        "A1+B_MIN_AGE": a1 & (df["theme_min_age_days"] >= b_medians["theme_min_age_days"]),
        "A1+B_HOT_MOM": a1 & (df["theme_lead_hot_num_mom"] >= b_medians["theme_lead_hot_num_mom"]),
        "A1+B_SHARE": a1 & (df["theme_lead_share_delta"] >= b_medians["theme_lead_share_delta"]),
        "A1+B_MIN_AGE+C_LG": (a1 & (df["theme_min_age_days"] >= b_medians["theme_min_age_days"])
                               & (df["lg_imb"] <= 0)),
        "A1+B_HOT_MOM+C_LG": (a1 & (df["theme_lead_hot_num_mom"] >= b_medians["theme_lead_hot_num_mom"])
                               & (df["lg_imb"] <= 0)),
        "A1+B_SHARE+C_LG": (a1 & (df["theme_lead_share_delta"] >= b_medians["theme_lead_share_delta"])
                             & (df["lg_imb"] <= 0)),
    }
    return masks


def portfolio_records(df: pd.DataFrame, mask: pd.Series,
                      calendar: list[str]) -> list[dict[str, Any]]:
    next_day = {d: calendar[i + 1] for i, d in enumerate(calendar)
                if i + 1 < len(calendar)}
    sub = df[mask]
    records = []
    for r in sub.itertuples(index=False):
        exit_date = next_day.get(str(r.trade_date))
        if exit_date is None or r.t1_open is None or pd.isna(r.t1_open):
            continue
        records.append({
            "trade_date": str(r.trade_date),
            "entry_date": str(r.trade_date),
            "exit_date": exit_date,
            "ts_code": str(r.ts_code),
            "name": str(getattr(r, "name", "")),
            "line": "bc_combo",
            "net_return": float(r.t1_open),
        })
    records.sort(key=lambda item: (item["entry_date"], item["exit_date"],
                                   item["ts_code"]))
    return records


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--min-date", default="20250116")
    parser.add_argument("--max-date", default="20260728")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    candidates = a1_markers(load_candidates())
    concept_index, concept_calendar = load_concept_index()
    _build_calendar_index(concept_calendar)
    keys = set(zip(candidates["trade_date"], candidates["ts_code"]))
    print("building B lifecycle features...")
    b_features = build_features(
        candidates, concept_index, concept_calendar,
        collect_concept_codes(keys),
    )[["trade_date", "ts_code"] + B_FEATURES]

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        _read_only(conn)
        calendar = load_calendar(conn, args.min_date, args.max_date)
        prices = load_day_prices(conn, args.min_date, args.max_date)
        flow = pd.read_sql(text("""
            WITH mf AS (
                SELECT trade_date, ts_code,
                       net_mf_amount,
                       buy_lg_amount, sell_lg_amount,
                       buy_elg_amount, sell_elg_amount,
                       LAG(net_mf_amount) OVER (
                           PARTITION BY ts_code ORDER BY trade_date
                       ) AS net_mf_prev,
                       SUM(net_mf_amount) OVER (
                           PARTITION BY ts_code ORDER BY trade_date
                           ROWS BETWEEN 2 PRECEDING AND CURRENT ROW
                       ) AS net_mf_3d,
                       SUM(net_mf_amount) OVER (
                           PARTITION BY ts_code ORDER BY trade_date
                           ROWS BETWEEN 4 PRECEDING AND CURRENT ROW
                       ) AS net_mf_5d
                FROM stock_moneyflow
                WHERE trade_date BETWEEN :s AND :e
            )
            SELECT * FROM mf
        """), conn, params={"s": args.min_date, "e": args.max_date})

    flow["trade_date"] = _d8(flow["trade_date"])
    day_map = day_price_map(prices)
    rows, adj_stats = simulate_rows(candidates, day_map, calendar)
    rows_df = pd.DataFrame(rows)
    c_features = flow_features(flow, candidates)
    rows_df = rows_df.merge(
        candidates.set_index(["trade_date", "ts_code"])[
            ["is_a1", "theme_leader", "max_board_height"]],
        on=["trade_date", "ts_code"], how="left")
    rows_df = rows_df.merge(b_features, on=["trade_date", "ts_code"], how="left")
    rows_df = rows_df.merge(
        c_features[["trade_date", "ts_code", "lg_imb", "elg_imb",
                    "net_mf_ratio", "net_mf_3d", "net_mf_5d",
                    "net_mf_accel"]],
        on=["trade_date", "ts_code"], how="left")

    executable = rows_df[~rows_df["one_word"]].copy()
    n_days = len({r["trade_date"] for r in rows})
    b_medians = {col: float(b_features[col].median()) for col in B_FEATURES}
    masks = line_masks(executable, b_medians)
    print(f"\n交易日 {n_days} / 可成交 {len(executable)} / "
          f"B特征阈值={ {k: round(v,4) for k,v in b_medians.items()} }")
    print(f"U13 adj_symmetric_raw={adj_stats['adj_symmetric_raw']} / "
          f"hold_adj_incomplete={adj_stats['hold_adj_incomplete']}")

    gate_results: dict[str, Any] = {}
    print("\n=== B×C 预登记组合门禁 ===")
    for label, mask in masks.items():
        sub_rows = executable[mask].to_dict("records")
        gate_results[label] = fmt_gate(label, sub_rows, "t1_open", n_days)

    passed = {k: v for k, v in gate_results.items() if v.get("passed")}
    print(f"\n通过线 {len(passed)} 条")
    portfolio_results: dict[str, Any] = {}
    for label, _ in passed.items():
        records = portfolio_records(executable, masks[label], calendar)
        if not records:
            continue
        print(f"\n=== A 串接：{label} ===")
        line_port = {}
        for policy in POLICY_NAMES:
            equity, trade_records = simulate_portfolio(records, policy, slots=2)
            line_port[policy] = portfolio_stats(equity, trade_records)
        portfolio_results[label] = line_port
        for policy, st in line_port.items():
            print(f"  {policy:<16} final={st['final_equity']:.4f} "
                  f"maxDD={st['max_drawdown']*100:.2f}% "
                  f"Calmar={st['calmar']:.2f} "
                  f"filled={st['n_filled']}/{len(records)}")

    if args.output:
        payload = {
            "window": [args.min_date, args.max_date],
            "b_medians": b_medians,
            "adj_stats": adj_stats,
            "gates": gate_results,
            "portfolio": portfolio_results,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
        os.chmod(args.output, 0o600)
        print(f"\n组合预检 JSON 已写：{args.output}")


if __name__ == "__main__":
    main()
