"""题材资金轮动 × 大盘状态 离线预判（只读，不写库）。

检验"主力资金 → 板块轮动 → 上涨波段"假设链：
  1. T 日题材主力净流入（stock_moneyflow × tdx_concepts）排名，
     是否预测 T+1 板块动量（等权收益）、涨停扩散（家数）、首板次日收益；
  2. 该预测力是否依赖大盘状态（000001.SH 20 日累计收益，up>=2% / down<=-2%）；
  3. 可交易代理：T 日净流入 Top10 题材 → T+1 打该题材首板 → T+2 开盘卖，
     对比全市场首板（S2 无资金过滤口径），弹性口径统计。

口径约定与现有脚本一致：单边成本 20bp、一字板不可买、复权因子缺失且价格
不连续（公司行动）跳过，缺失复权因子但价格连续采用对称原始价口径。
聚合在 SQL 侧完成（PG join+groupby），脚本仅回传题材-日/首板行级结果。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path

import pandas as pd
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from stk_auction_availability import engine_for_database  # noqa: E402

COST = 0.002
ONE_WORD_TOL = 0.01
CA_TOL = 0.005
OVERHEAT_THRESHOLD = 7
UP_THRESHOLD = 2.0
DOWN_THRESHOLD = -2.0
MIN_FLOW_STOCKS = 5
BUCKETS = ["Top10", "11-20", "21-50", "其余正流入", "负流入"]

FLOW_SQL = """
    SELECT mf.trade_date, tc.block_name,
           SUM(mf.net_mf_amount) / 1e8 AS inflow_yi,
           COUNT(*) AS n_flow,
           SUM(CASE WHEN mf.net_mf_amount > 0 THEN 1 ELSE 0 END) AS n_pos
    FROM stock_moneyflow mf
    JOIN {map_table} tc ON mf.ts_code = tc.ts_code
    WHERE mf.trade_date BETWEEN :s AND :e
    GROUP BY mf.trade_date, tc.block_name
"""
PERF_SQL = """
    SELECT dp.trade_date, tc.block_name,
           AVG(dp.pct_chg) AS mean_pct,
           COUNT(*) AS n_stocks,
           SUM(CASE WHEN dp.is_limit THEN 1 ELSE 0 END) AS n_limit,
           SUM(CASE WHEN dp.limit_times = 1 AND dp.is_limit
                    THEN 1 ELSE 0 END) AS n_first,
           SUM(CASE WHEN dp.limit_times >= 2 AND dp.is_limit
                    THEN 1 ELSE 0 END) AS n_2plus,
           SUM(dp.amount) / 1e8 AS amount_yi
    FROM daily_price dp
    JOIN {map_table} tc ON dp.ts_code = tc.ts_code
    WHERE dp.trade_date BETWEEN :s AND :e
    GROUP BY dp.trade_date, tc.block_name
"""
FIRSTBOARD_SQL = """
    WITH px AS (
        SELECT trade_date, ts_code, open, close, pre_close, up_limit,
               adj_factor, limit_times, is_limit,
               LEAD(open)      OVER (PARTITION BY ts_code ORDER BY trade_date)
                   AS nx_open,
               LEAD(close)     OVER (PARTITION BY ts_code ORDER BY trade_date)
                   AS nx_close,
               LEAD(pre_close) OVER (PARTITION BY ts_code ORDER BY trade_date)
                   AS nx_pre,
               LEAD(adj_factor) OVER (PARTITION BY ts_code ORDER BY trade_date)
                   AS nx_adj
        FROM daily_price
        WHERE trade_date BETWEEN :s AND :e
    )
    SELECT px.trade_date, px.ts_code, px.open, px.close, px.pre_close,
           px.up_limit, px.adj_factor, px.nx_open, px.nx_close, px.nx_pre,
           px.nx_adj, mf.net_mf_amount
    FROM px
    LEFT JOIN stock_moneyflow mf
      ON px.trade_date = mf.trade_date AND px.ts_code = mf.ts_code
    WHERE px.is_limit AND px.limit_times = 1
      AND px.nx_close IS NOT NULL AND px.nx_open IS NOT NULL
"""


def _read_only(conn) -> None:
    conn.exec_driver_sql("SET default_transaction_read_only = on")


def _d8(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series).dt.strftime("%Y%m%d")


def query_blocks(conn, sql: str, start: str, end: str) -> pd.DataFrame:
    df = pd.read_sql(text(sql), conn, params={"s": start, "e": end})
    df["trade_date"] = _d8(df["trade_date"])
    return df


def load_index(conn, start: str, end: str) -> pd.DataFrame:
    df = pd.read_sql(text("""
        SELECT trade_date, close FROM index_daily
        WHERE ts_code = '000001.SH' AND trade_date BETWEEN :s AND :e
        ORDER BY trade_date
    """), conn, params={"s": start, "e": end})
    df["trade_date"] = _d8(df["trade_date"])
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    df["cum20"] = df["close"] / df["close"].shift(20) - 1.0
    return df


def market_state(cum20: float | None) -> str:
    if cum20 is None or math.isnan(cum20):
        return "unknown"
    if cum20 >= UP_THRESHOLD / 100.0:
        return "up"
    if cum20 <= DOWN_THRESHOLD / 100.0:
        return "down"
    return "range"


def firstboard_carry(fb: pd.DataFrame, cmap: pd.DataFrame) -> pd.DataFrame:
    """首板 → 次日收盘卖，扣 20bp；返回 (trade_date, block) 聚合。"""
    rows = []
    for r in fb.itertuples(index=False):
        if not r.close or not r.nx_close:
            continue
        t_adj, nx_adj = r.adj_factor, r.nx_adj
        adj_ok = (t_adj is not None and t_adj > 0
                  and nx_adj is not None and nx_adj > 0)
        if adj_ok:
            adj_t, adj_nx = float(t_adj), float(nx_adj)
        else:
            if not r.nx_pre or abs(r.close / r.nx_pre - 1.0) > CA_TOL:
                continue
            adj_t = adj_nx = 1.0
        gross = r.nx_close * adj_nx / (r.close * adj_t) - 1.0
        one_word = (
            r.open is not None and r.up_limit is not None
            and abs(r.open / r.up_limit - 1.0) <= ONE_WORD_TOL
        )
        rows.append({"trade_date": r.trade_date, "ts_code": r.ts_code,
                     "one_word": bool(one_word), "net": gross - COST})
    carry = pd.DataFrame(rows)
    if carry.empty:
        return pd.DataFrame(columns=["trade_date", "block_name",
                                     "carry_mean", "carry_n", "carry_n_ow"])
    carry = carry.merge(cmap, on="ts_code", how="inner")
    return carry.groupby(["trade_date", "block_name"], as_index=False).agg(
        carry_mean=("net", "mean"),
        carry_n=("net", "size"),
        carry_n_ow=("one_word", "sum"),
    )


def spearman(x: pd.Series, y: pd.Series) -> float | None:
    xx = x.astype(float).rank()
    yy = y.astype(float).rank()
    if xx.nunique() < 2 or yy.nunique() < 2:
        return None
    value = xx.corr(yy)
    return None if value is None or math.isnan(value) else float(value)


def bucket_of(rank: float, inflow: float) -> str:
    if rank <= 10:
        return "Top10"
    if rank <= 20:
        return "11-20"
    if rank <= 50:
        return "21-50"
    return "负流入" if inflow <= 0 else "其余正流入"


def build_main(fc: pd.DataFrame, pc: pd.DataFrame, carry: pd.DataFrame,
               sh: pd.DataFrame, cal: list[str]) -> pd.DataFrame:
    prev_of = {d: cal[i - 1] for i, d in enumerate(cal) if i > 0}
    pnext = pc.copy()
    pnext["signal_date"] = pnext["trade_date"].map(prev_of)
    pnext = pnext[pnext["signal_date"].notna()]
    rename = {c: "next_" + c for c in
              ("mean_pct", "n_limit", "n_first", "n_2plus", "n_stocks")}
    pnext = pnext.rename(columns=rename)

    carry = carry.copy()
    carry["signal_date"] = carry["trade_date"].map(prev_of)
    carry = carry[carry["signal_date"].notna()]

    m = fc.merge(
        pnext[["signal_date", "block_name"] + list(rename.values())],
        left_on=["trade_date", "block_name"],
        right_on=["signal_date", "block_name"], how="left")
    m = m.merge(
        carry[["signal_date", "block_name", "carry_mean", "carry_n",
               "carry_n_ow"]],
        left_on=["trade_date", "block_name"],
        right_on=["signal_date", "block_name"], how="left",
        suffixes=("", "_c"))
    m["next_density"] = m["next_n_limit"] / m["next_n_stocks"]
    m["next_first_density"] = m["next_n_first"] / m["next_n_stocks"]
    m = m[m["n_flow"] >= MIN_FLOW_STOCKS].copy()
    m["rank"] = m.groupby("trade_date")["inflow_yi"].rank(
        ascending=False, method="first")
    m["bucket"] = [bucket_of(r, i) for r, i in zip(m["rank"], m["inflow_yi"])]
    m = m.merge(sh[["trade_date", "cum20"]], on="trade_date", how="left")
    m["market_state"] = m["cum20"].map(market_state)
    return m


def print_main_effects(m: pd.DataFrame, title: str) -> None:
    print(f"\n=== {title} ===")
    print(f"{'分档':<10}{'题材-日':>8}{'次日等权收益':>13}{'次日涨停密度':>11}"
          f"{'次日涨停':>9}{'首板次日净收益':>14}{'样本':>7}")
    for b in BUCKETS:
        sub = m[m["bucket"] == b]
        if len(sub) == 0:
            continue
        carry = sub["carry_mean"].dropna()
        print(f"{b:<10}{len(sub):>8}{sub['next_mean_pct'].mean():>+12.2f}%"
              f"{sub['next_density'].mean()*100:>10.2f}%"
              f"{sub['next_n_limit'].mean():>9.1f}"
              f"{(carry.mean()*100 if len(carry) else float('nan')):>+13.2f}%"
              f"{len(carry):>7}")


def print_rank_ic(m: pd.DataFrame, label: str = "") -> tuple:
    ics_ret, ics_lim = [], []
    for _, g in m.groupby("trade_date"):
        if len(g) >= 20:
            g = g.dropna(subset=["next_mean_pct"])
            ic = spearman(g["inflow_yi"], g["next_mean_pct"])
            if ic is not None:
                ics_ret.append(ic)
        g2 = g.dropna(subset=["next_n_limit"])
        if len(g2) >= 20:
            ic = spearman(g2["inflow_yi"], g2["next_n_limit"])
            if ic is not None:
                ics_lim.append(ic)

    def ic_line(name, values):
        s = pd.Series(values)
        if len(s) == 0:
            print(f"  {name}: 无样本")
            return
        mean = s.mean()
        std = s.std(ddof=1)
        z = mean / (std / math.sqrt(len(s))) if std else float("nan")
        print(f"  {name}: 日数={len(s)} 均值={mean:+.4f} "
              f"正比例={(s > 0).mean():.1%} z={z:+.2f}")

    print(f"\n=== Rank IC{label}（净流入 vs 次日，按日 Spearman）===")
    ic_line("次日板块等权收益", ics_ret)
    ic_line("次日涨停家数", ics_lim)
    return ics_ret, ics_lim


def print_by_state(m: pd.DataFrame) -> None:
    print("\n=== 分大盘状态（次日板块等权收益 / 涨停家数）===")
    for state in ("up", "range", "down"):
        sub = m[m["market_state"] == state]
        if len(sub) == 0:
            continue
        line = f"  {state}: 题材-日={len(sub)}"
        for b in BUCKETS:
            part = sub[sub["bucket"] == b]
            if len(part) == 0:
                continue
            line += (f" | {b} 收益={part['next_mean_pct'].mean():+.2f}% "
                     f"涨停={part['next_n_limit'].mean():.1f}")
        print(line)


def print_persistence(m: pd.DataFrame, pc: pd.DataFrame,
                      cal: list[str]) -> None:
    print("\n=== 轮动持续性（Top10 题材 T+1..T+3 涨停家数均值）===")
    top10 = m[m["bucket"] == "Top10"][["trade_date", "block_name"]]
    pc_idx = pc.set_index(["trade_date", "block_name"])["n_limit"]
    for k in (1, 2, 3):
        values = []
        for d, block in top10.itertuples(index=False):
            pos = cal.index(d)
            if pos + k < len(cal):
                key = (cal[pos + k], block)
                if key in pc_idx.index:
                    values.append(pc_idx.loc[key])
        s = pd.Series(values)
        print(f"  T+{k}: 样本={len(s)} 涨停家数均值={s.mean():.2f} "
              f"中位={s.median():.1f}")


def print_flow_confirm(fb: pd.DataFrame) -> None:
    """T 日首板股按 T 日主力净流入分位 → T+1 开盘卖（成本 20bp）。"""
    rows = []
    for r in fb.itertuples(index=False):
        if (r.up_limit is None or pd.isna(r.up_limit) or r.open is None
                or pd.isna(r.open) or r.nx_open is None or pd.isna(r.nx_open)):
            continue
        if abs(r.open / r.up_limit - 1.0) <= ONE_WORD_TOL:
            continue
        t_adj, nx_adj = r.adj_factor, r.nx_adj
        adj_ok = (t_adj is not None and t_adj > 0
                  and nx_adj is not None and nx_adj > 0)
        if adj_ok:
            adj_t, adj_nx = float(t_adj), float(nx_adj)
        else:
            if (not r.pre_close or pd.isna(r.pre_close)
                    or abs(r.close / r.pre_close - 1.0) > CA_TOL):
                continue
            adj_t = adj_nx = 1.0
        gross = r.nx_open * adj_nx / (r.up_limit * adj_t) - 1.0
        rows.append({"trade_date": r.trade_date, "ts_code": r.ts_code,
                     "net_mf_amount": r.net_mf_amount, "net": gross - COST})
    df = pd.DataFrame(rows)
    if df.empty:
        print("  无样本")
        return
    df["mf_rank_pct"] = df.groupby("trade_date")["net_mf_amount"].rank(
        ascending=False, pct=True)
    groups = [
        ("全部", df),
        ("净流入>0", df[df["net_mf_amount"] > 0]),
        ("净流入<=0", df[df["net_mf_amount"] <= 0]),
        ("净流入前20%", df[df["mf_rank_pct"] <= 0.2]),
        ("净流入后20%", df[df["mf_rank_pct"] >= 0.8]),
        ("净流入缺失", df[df["net_mf_amount"].isna()]),
    ]
    for label, sub in groups:
        stats = elastic_stats(sub["net"])
        print(f"  {label}: {fmt(stats)}")


def simulate_firstboard(fb: pd.DataFrame, cmap: pd.DataFrame,
                        cal: list[str], sh: pd.DataFrame,
                        m: pd.DataFrame, top10_only: bool,
                        label: str, states: tuple | None = None,
                        overheat: bool = False,
                        max_board_height: dict | None = None) -> dict:
    """T 日（可选 Top10 题材过滤）→ T+1 打首板 → T+2 开盘卖，成本 20bp。"""
    day_idx = {d: i for i, d in enumerate(cal)}
    if top10_only:
        top_blocks = m[m["bucket"] == "Top10"].groupby("trade_date")[
            "block_name"].apply(set).to_dict()
        stock_blocks = cmap.groupby("ts_code")["block_name"].apply(set)
    state_of = dict(zip(sh["trade_date"], sh["cum20"].map(market_state)))
    fb = fb.copy()
    fb["di"] = fb["trade_date"].map(day_idx)
    fb = fb[fb["di"].notna() & (fb["di"] > 0)]
    fb["t_date"] = fb["di"].map({i: cal[i - 1] for i in range(1, len(cal))})
    if states:
        fb["state"] = fb["t_date"].map(state_of)
        fb = fb[fb["state"].isin(states)]
    if overheat:
        fb = fb[fb["t_date"].map(max_board_height or {}) < OVERHEAT_THRESHOLD]
    if top10_only:
        def in_top(row):
            blocks = stock_blocks.get(row.ts_code)
            return bool(blocks and top_blocks.get(row.t_date, set()) & blocks)
        keep = [in_top(r) for r in fb.itertuples(index=False)]
        fb = fb[pd.Series(keep, index=fb.index)]

    rows = []
    for r in fb.itertuples(index=False):
        up_limit = r.up_limit
        if (up_limit is None or pd.isna(up_limit) or r.open is None
                or pd.isna(r.open) or r.nx_open is None
                or pd.isna(r.nx_open)):
            continue
        if abs(r.open / up_limit - 1.0) <= ONE_WORD_TOL:
            continue
        t_adj, nx_adj = r.adj_factor, r.nx_adj
        adj_ok = (t_adj is not None and t_adj > 0
                  and nx_adj is not None and nx_adj > 0)
        if adj_ok:
            adj_t, adj_nx = float(t_adj), float(nx_adj)
        else:
            if (not r.pre_close or pd.isna(r.pre_close)
                    or abs(r.close / r.pre_close - 1.0) > CA_TOL):
                continue
            adj_t = adj_nx = 1.0
        gross = r.nx_open * adj_nx / (up_limit * adj_t) - 1.0
        rows.append({"net": gross - COST, "t_date": r.t_date,
                     "d1": r.trade_date, "ts_code": r.ts_code})

    stats = elastic_stats(pd.Series([r["net"] for r in rows]))
    print(f"  {label}: {fmt(stats)}")
    return stats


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


def fmt(stats: dict) -> str:
    if stats.get("n", 0) == 0:
        return "n=0"
    return (
        f"n={stats['n']} 胜率={stats['win_rate']:.1%} "
        f"均值={stats['mean']*100:+.2f}% 中位={stats['median']*100:+.2f}% "
        f"PF={stats['profit_factor']:.3f} 盈亏比={stats['payoff_ratio']:.3f} "
        f"右尾={stats['tail_share']:.1%} 最大单笔={stats['max_single']*100:+.1f}%"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--start-date", default="20250116")
    parser.add_argument("--end-date", default="20260814")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        _read_only(conn)
        cmap = pd.read_sql(text(
            "SELECT ts_code, block_name FROM tdx_concepts"), conn)
        imap = pd.read_sql(text(
            "SELECT ts_code, block_name FROM tdx_industries"), conn)
        sh = load_index(conn, args.start_date, args.end_date)
        cal_df = pd.read_sql(text("""
            SELECT DISTINCT trade_date FROM daily_price
            WHERE trade_date BETWEEN :s AND :e ORDER BY trade_date
        """), conn, params={"s": args.start_date, "e": args.end_date})
        cal = sorted(_d8(cal_df["trade_date"]).tolist())
        fc = query_blocks(conn, FLOW_SQL.format(map_table="tdx_concepts"),
                          args.start_date, args.end_date)
        pc = query_blocks(conn, PERF_SQL.format(map_table="tdx_concepts"),
                          args.start_date, args.end_date)
        ic_map = query_blocks(conn, FLOW_SQL.format(map_table="tdx_industries"),
                              args.start_date, args.end_date)
        ipc = query_blocks(conn, PERF_SQL.format(map_table="tdx_industries"),
                           args.start_date, args.end_date)
        fb = pd.read_sql(text(FIRSTBOARD_SQL), conn,
                         params={"s": args.start_date, "e": args.end_date})
        fb["trade_date"] = _d8(fb["trade_date"])
        max_ht_df = pd.read_sql(text("""
            SELECT trade_date, MAX(limit_times) AS max_ht FROM daily_price
            WHERE trade_date BETWEEN :s AND :e GROUP BY trade_date
        """), conn, params={"s": args.start_date, "e": args.end_date})
        max_board_height = dict(zip(_d8(max_ht_df["trade_date"]),
                                    max_ht_df["max_ht"]))

    print(f"交易日 {len(cal)}（{args.start_date}..{args.end_date}）")
    print(f"题材-日 {len(fc):,} / 行业-日 {len(ic_map):,} / "
          f"首板行 {len(fb):,} / 题材 {cmap['block_name'].nunique()} / "
          f"行业 {imap['block_name'].nunique()}")

    m = build_main(fc, pc, firstboard_carry(fb, cmap), sh, cal)
    print_main_effects(m, "主效应：题材主力净流入排名 → 次日板块表现")
    ics_ret, ics_lim = print_rank_ic(m)
    print_by_state(m)
    print_persistence(m, pc, cal)

    mi = build_main(ic_map, ipc, firstboard_carry(fb, imap), sh, cal)
    print_main_effects(mi, "敏感性：行业主力净流入排名 → 次日行业表现")
    print_rank_ic(mi, "（行业口径）")

    print("\n=== 个股资金确认：T 日首板股 T 日主力净流入 → T+1 开盘卖 ===")
    print_flow_confirm(fb)

    print("\n=== 组合模拟：T 日 Top10 题材 → T+1 打该题材首板 → T+2 开盘卖 ===")
    simulate_firstboard(fb, cmap, cal, sh, m, top10_only=True,
                        label="Top10 题材首板（全部状态）",
                        max_board_height=max_board_height)
    simulate_firstboard(fb, cmap, cal, sh, m, top10_only=True,
                        label="Top10 题材首板（仅 up/range）",
                        states=("up", "range"),
                        max_board_height=max_board_height)
    simulate_firstboard(fb, cmap, cal, sh, m, top10_only=True,
                        label="Top10 题材首板（仅 up）", states=("up",),
                        max_board_height=max_board_height)
    simulate_firstboard(fb, cmap, cal, sh, m, top10_only=True,
                        label="Top10 题材首板（仅 up/range + 不过热）",
                        states=("up", "range"), overheat=True,
                        max_board_height=max_board_height)
    print("  对照线（同进出场规则，仅资金过滤不同）：")
    simulate_firstboard(fb, cmap, cal, sh, m, top10_only=False,
                        label="全市场首板（全部状态）",
                        max_board_height=max_board_height)
    simulate_firstboard(fb, cmap, cal, sh, m, top10_only=False,
                        label="全市场首板（仅 up/range + 不过热）",
                        states=("up", "range"), overheat=True,
                        max_board_height=max_board_height)

    if args.output:
        payload = {
            "window": [args.start_date, args.end_date],
            "trade_dates": len(cal),
            "rank_ic_ret": {"mean": float(pd.Series(ics_ret).mean()),
                            "positive_share": float((pd.Series(ics_ret) > 0).mean()),
                            "days": len(ics_ret)},
            "rank_ic_limit": {"mean": float(pd.Series(ics_lim).mean()),
                              "positive_share": float((pd.Series(ics_lim) > 0).mean()),
                              "days": len(ics_lim)},
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        os.chmod(args.output, 0o600)
        print(f"\n预判 JSON 已写：{args.output}")


if __name__ == "__main__":
    main()
