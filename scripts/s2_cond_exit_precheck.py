"""S2 条件退出预检：T+1 高开/开盘即涨停 → 持有至 T+2 开盘卖（只读，不写库）。

背景（2026-08-17 用户追问）：s2_exit_precheck 已封口退出口径——无脑让利润
奔跑（t2_close）在翻倍候选线上 Δ+0.83pp 但等权回撤 −52.5% 超限，base（M6 v2）
线上全部变体差于 t1_open。用户问："T+1 高开甚至涨停，是否也要 T+1 开盘卖？
卖点是否过于死板？" 本预检只回答一件事：**把 T+1 开盘卖升级为条件退出**——
T+1 竞价显示强势（高开 / 开盘即涨停）才持有到 T+2 开盘卖，否则仍按 T+1 开盘卖。

约束（勿迷失）：
- 仅研究线（A线/速翻倍），不动 M6 v2 冻结口径（base 线仍以 t1_open 为参照）。
- 决策信息只在 9:25 竞价可知（T+1 开盘价 / 是否开盘即涨停），与每日 9:25 预案
  工作流一致；T+1 收盘、断板与否不进条件（那不是 9:25 能知道的）。
- 样本内（冻结窗口 20250116..20260728，候选池冻结提交 99cc8b8），只报告不立项；
  通过/否定结论需用户拍板 + M6 前向确认。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from run_walk_forward_v3_dry_run import (  # noqa: E402
    day_price_map,
    load_day_prices,
)
from stk_auction_availability import engine_for_database  # noqa: E402
from s2_exit_precheck import (  # noqa: E402
    FIRST_SEAL_LATE,
    OVERHEAT_THRESHOLD,
    elastic_stats,
    load_candidates,
    max_drawdown,
    simulate_rows,
)

GAPS = (0.02, 0.03, 0.05)


def cond_exit_nets(rows: list[dict[str, Any]], gap_pct: float | None,
                   hold_if_limit: bool) -> tuple[list[float], int]:
    """条件退出净收益序列 + 持有到 T+2 开盘的笔数。

    gap_pct: T+1 开盘相对 T 日涨停买入价的涨幅阈值；None=不启用高开条件。
    hold_if_limit: T+1 开盘即涨停（容差 1%）→ 持有。
    未触发或 T+2 开盘缺失 → 回退 T+1 开盘卖（与基准同口径）。
    """
    nets: list[float] = []
    n_held = 0
    for r in rows:
        t1 = r["t1_open"]
        if t1 is None:
            continue
        t2 = r["t2_open"]
        gap = r.get("t1_open_pct")
        at_limit = bool(r.get("t1_at_limit"))
        hold = (
            (gap_pct is not None and gap is not None and gap >= gap_pct)
            or (hold_if_limit and at_limit)
        )
        if hold and t2 is not None:
            nets.append(t2)
            n_held += 1
        else:
            nets.append(t1)
    return nets, n_held


def variant_defs() -> list[tuple[str, float | None, bool]]:
    defs: list[tuple[str, float | None, bool]] = [("V0 t1_open基准", None, False)]
    for g in GAPS:
        defs.append((f"V1 高开≥{g*100:.0f}%", g, False))
    defs.append(("V2 开盘即涨停", None, True))
    for g in GAPS:
        defs.append((f"V3 高开≥{g*100:.0f}%∪涨停", g, True))
    return defs


def variant_mdd(rows: list[dict[str, Any]], nets: list[float]) -> float:
    keyed = [dict(r, v_net=n) for r, n in zip(rows, nets)]
    return max_drawdown(keyed, "v_net")


def line_report(name: str, sub: list[dict[str, Any]],
                table: dict[str, list[float]]) -> dict[str, Any]:
    common = [r for r in sub if r["t5_close"] is not None]
    if not common:
        print(f"\n== {name}（全样本 n={len(sub)} / adj 完整子集 n=0）==")
        table[name] = []
        return {"name": name, "common": common}
    base_nets = pd.Series([r["t1_open"] for r in common])
    base_st = elastic_stats(base_nets)
    base_geo = base_st["geo"]
    base_dd = max_drawdown(common, "t1_open")
    print(f"\n== {name}（全样本 n={len(sub)} / adj 完整子集 n={len(common)}）==")
    print(f"  V0 t1_open基准: n={base_st['n']:>4} 几何={base_geo*100:+7.2f}% "
          f"右尾={base_st['tail_share']:.1%} 胜率={base_st['win_rate']:.1%} "
          f"盈亏比={base_st['payoff']:.2f} 回撤={base_dd*100:.1f}%")
    best: tuple[str, dict, float, float] | None = None
    for label, gap_pct, hold_if_limit in variant_defs()[1:]:
        nets, n_held = cond_exit_nets(common, gap_pct, hold_if_limit)
        st = elastic_stats(pd.Series(nets))
        delta = (st["geo"] - base_geo) * 100
        dd = variant_mdd(common, nets)
        print(f"  {label:<18} n={st['n']:>4} 几何={st['geo']*100:+7.2f}% "
              f"Δ={delta:+6.2f}pp 右尾={st['tail_share']:.1%} "
              f"胜率={st['win_rate']:.1%} 盈亏比={st['payoff']:.2f} "
              f"回撤={dd*100:.1f}% 持有={n_held}/{len(common)}")
        if st["n"] >= 30 and (best is None or st["geo"] > best[1]["geo"]):
            best = (label, st, delta, dd)
    if best:
        label, st, delta, dd = best
        print(f"  → 子集几何最优：{label}（n={st['n']} 几何={st['geo']*100:+.2f}% "
              f"Δ={delta:+.2f}pp 右尾={st['tail_share']:.1%} 回撤={dd*100:.1f}%）")
    table[name] = []
    for label, gap_pct, hold_if_limit in variant_defs():
        if label == "V0 t1_open基准":
            table[name].append(0.0)
            continue
        nets, _ = cond_exit_nets(common, gap_pct, hold_if_limit)
        st = elastic_stats(pd.Series(nets))
        table[name].append((st["geo"] - base_geo) * 100)
    return {"name": name, "common": common}


def monthly_consistency(common: list[dict[str, Any]]) -> None:
    """V0 vs V3(高开≥2%∪涨停) 月度几何对比（月度 n≥3 才计入）。"""
    by_month: dict[str, list[dict[str, Any]]] = {}
    for r in common:
        by_month.setdefault(r["month"], []).append(r)
    rows: list[tuple[str, int, float, float]] = []
    for month in sorted(by_month):
        sub = by_month[month]
        if len(sub) < 3:
            continue
        base_geo = elastic_stats(pd.Series([r["t1_open"] for r in sub]))["geo"]
        nets, _ = cond_exit_nets(sub, 0.02, True)
        v3_geo = elastic_stats(pd.Series(nets))["geo"]
        rows.append((month, len(sub), base_geo, v3_geo))
    if not rows:
        print("  月度 n>=3 的月份不足，跳过")
        return
    n_better = sum(1 for _, _, b, v in rows if v >= b)
    print("\n=== 月度一致性（翻倍候选线：V0 vs V3 高开≥2%∪涨停）===")
    print("  月份     n   V0几何    V3几何   V3−V0")
    for month, n, b, v in rows:
        print(f"  {month}  {n:>3}  {b*100:+7.2f}%  {v*100:+7.2f}%  "
              f"{(v-b)*100:+6.2f}pp")
    print(f"  → V3 ≥ V0 的月份 {n_better}/{len(rows)}")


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

    rows, adj_stats = simulate_rows(cands, day_map, calendar)
    print(f"交易日 {len(calendar)} / eligible {len(cands)} / 有价可算 {len(rows)}")
    print(f"数据质量（U13 对称 adj）：adj_symmetric_raw="
          f"{adj_stats['adj_symmetric_raw']} / hold_adj_incomplete="
          f"{adj_stats['hold_adj_incomplete']}")
    print("空仓规则：M6 v2（大盘 up 空仓 + 过热 max_board_height>=7 空仓）+ 一字板排除")
    print("条件退出：T+1 开盘强势（高开/开盘即涨停）→ 持有至 T+2 开盘卖；否则 T+1 开盘卖")
    print("（决策仅用 9:25 竞价可知信息；只报告不立项）")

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
    subs = {name: [r for r in rows if apply(r) and pred(r)]
            for name, pred in lines}

    table: dict[str, list[float]] = {}
    for name, sub in subs.items():
        line_report(name, sub, table)

    print("\n=== 条件退出 × 样本 Δ几何矩阵（pp，相对同集 V0 t1_open；adj 完整子集）===")
    labels = [label for label, _, _ in variant_defs()]
    widths = [max(len(label) + 2, 9) for label in labels]
    print("  " + "".join(f"{label:>{w}}" for label, w in zip(labels, widths)))
    for name, cells in table.items():
        if not cells:
            print(f"  {name:<26}" + "-" * (sum(widths) + len(labels)))
            continue
        cells_fmt = "".join(
            f"{c:+{w-1}.2f}" for c, w in zip(cells, widths))
        print(f"  {name:<26}" + cells_fmt)

    l1 = subs.get("L1+首封早+反转30%(去领涨)", [])
    monthly_consistency([r for r in l1 if r["t5_close"] is not None])

    print("\n=== 判定（探索性，不立项）===")
    print("  通过候选 = Δ几何≥+0.3pp 且 n≥30 且 等权回撤≤−30% 且 月度≥2/3 正")
    print("  否则登记否定：T+1 开盘卖仍是 S2 打板时点最优，卖点不因高开/涨停放松")
    print("  结论需用户拍板 + M6 前向确认后回填 docs/S2_COND_EXIT_PRECHECK.md §5")


if __name__ == "__main__":
    main()
