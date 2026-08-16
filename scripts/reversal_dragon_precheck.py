"""资金反转 × 龙虎榜 离线预判（只读，不写库）。

承接 `rotation_momentum_precheck.py`（O3 第一轮：资金流追涨否定、个股资金确认
呈反转）：
  A 段（全窗口）：首板资金反转确认——T 日首板按主力净流入分档，控制流通市值/
     成交额三分位后，检验"净流入低/流出首板次日弹性更高"是否稳健（是否纯小
     市值效应）。
  B 段（龙虎榜窗口 20251226 起）：top_list.net_buy（席位净买入）→ 次日收益；
     首板 ∩ 龙虎榜净买入（游资确认的打板）→ T+1 开盘卖；叠加资金流反转的
     综合线。

口径：成本 20bp/笔（A 段与 B2/B3 打板口径 20bp；B1 完整买+卖按 40bp 并注明）；
一字板（open/up_limit-1<=1%）不可买；复权因子缺失且价格不连续（>0.5%）按
公司行动跳过，缺失但连续用对称原始价；大盘状态沿用 000001.SH 20 日累计收益
（up>=2% / down<=-2%）。聚合在 PG 侧完成，脚本只读。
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
UP_THRESHOLD = 2.0
DOWN_THRESHOLD = -2.0

FB_SQL = """
    WITH px AS (
        SELECT trade_date, ts_code, open, close, pre_close, up_limit,
               adj_factor, amount, limit_times, is_limit,
               LEAD(open)      OVER (PARTITION BY ts_code ORDER BY trade_date)
                   AS nx_open,
               LEAD(pre_close) OVER (PARTITION BY ts_code ORDER BY trade_date)
                   AS nx_pre,
               LEAD(adj_factor) OVER (PARTITION BY ts_code ORDER BY trade_date)
                   AS nx_adj
        FROM daily_price
        WHERE trade_date BETWEEN :s AND :e
    )
    SELECT px.trade_date, px.ts_code, px.open, px.close, px.pre_close,
           px.up_limit, px.adj_factor, px.amount, px.nx_open,
           px.nx_pre, px.nx_adj, mf.net_mf_amount
    FROM px
    LEFT JOIN stock_moneyflow mf
      ON px.trade_date = mf.trade_date AND px.ts_code = mf.ts_code
    WHERE px.is_limit AND px.limit_times = 1 AND px.nx_open IS NOT NULL
"""
TOP_SQL = """
    SELECT trade_date, ts_code,
           MAX(net_buy) AS net_buy,
           MAX(amount) AS amount,
           COUNT(*) AS n_reasons
    FROM top_list
    WHERE trade_date BETWEEN :s AND :e
    GROUP BY trade_date, ts_code
"""
# 龙虎榜股票 T+1 开盘买 → T+2 开盘卖 需要两日 LEAD
PX_LEAD2_SQL = """
    WITH px AS (
        SELECT trade_date, ts_code, open, close, pre_close, up_limit,
               adj_factor, limit_times, is_limit,
               LEAD(open, 1) OVER (PARTITION BY ts_code ORDER BY trade_date)
                   AS nx_open,
               LEAD(adj_factor, 1)
                   OVER (PARTITION BY ts_code ORDER BY trade_date) AS nx_adj,
               LEAD(open, 2) OVER (PARTITION BY ts_code ORDER BY trade_date)
                   AS nx2_open,
               LEAD(adj_factor, 2)
                   OVER (PARTITION BY ts_code ORDER BY trade_date) AS nx2_adj
        FROM daily_price
        WHERE trade_date BETWEEN :s AND :e
    )
    SELECT trade_date, ts_code, nx_open, nx_adj, nx2_open, nx2_adj
    FROM px
    WHERE nx_open IS NOT NULL AND nx2_open IS NOT NULL
"""


def _read_only(conn) -> None:
    conn.exec_driver_sql("SET default_transaction_read_only = on")


def _d8(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series).dt.strftime("%Y%m%d")


def market_state(cum20: float | None) -> str:
    if cum20 is None or math.isnan(cum20):
        return "unknown"
    if cum20 >= UP_THRESHOLD / 100.0:
        return "up"
    if cum20 <= DOWN_THRESHOLD / 100.0:
        return "down"
    return "range"


def fb_rows(fb: pd.DataFrame) -> pd.DataFrame:
    """首板 → T+1 开盘卖净收益（20bp），返回行级表。"""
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
                     "net_mf_amount": r.net_mf_amount,
                     "amount": r.amount, "net": gross - COST})
    return pd.DataFrame(rows)


def top_rows(top: pd.DataFrame, px2: pd.DataFrame,
             cost: float = 2 * COST) -> pd.DataFrame:
    """上榜股 T+1 开盘买 → T+2 开盘卖；cost 默认双边 40bp。"""
    m = top.merge(px2, on=["trade_date", "ts_code"], how="inner")
    rows = []
    for r in m.itertuples(index=False):
        if (r.nx_open is None or pd.isna(r.nx_open)
                or r.nx2_open is None or pd.isna(r.nx2_open)):
            continue
        adj_ok = (r.nx_adj is not None and r.nx_adj > 0
                  and r.nx2_adj is not None and r.nx2_adj > 0)
        if adj_ok:
            adj1, adj2 = float(r.nx_adj), float(r.nx2_adj)
        else:
            adj1 = adj2 = 1.0
        gross = r.nx2_open * adj2 / (r.nx_open * adj1) - 1.0
        rows.append({"trade_date": r.trade_date, "ts_code": r.ts_code,
                     "net_buy": r.net_buy, "net": gross - cost})
    return pd.DataFrame(rows)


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


def flow_bucket(net_mf: float | None, pct: float | None) -> str:
    if net_mf is None or pd.isna(net_mf):
        return "缺失"
    if pct is None or pd.isna(pct):
        return "缺失"
    if pct <= 0.2:
        return "前20%"
    if pct <= 0.5:
        return "20-50%"
    if pct <= 0.8:
        return "50-80%"
    return "后20%"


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
        fb = pd.read_sql(text(FB_SQL), conn,
                         params={"s": args.start_date, "e": args.end_date})
        fb["trade_date"] = _d8(fb["trade_date"])
        basic = pd.read_sql(text("""
            SELECT trade_date, ts_code, circ_mv, turnover_rate, volume_ratio
            FROM daily_basic WHERE trade_date BETWEEN :s AND :e
        """), conn, params={"s": args.start_date, "e": args.end_date})
        basic["trade_date"] = _d8(basic["trade_date"])
        top = pd.read_sql(text(TOP_SQL), conn,
                          params={"s": args.start_date, "e": args.end_date})
        top["trade_date"] = _d8(top["trade_date"])
        px2 = pd.read_sql(text(PX_LEAD2_SQL), conn,
                          params={"s": args.start_date, "e": args.end_date})
        px2["trade_date"] = _d8(px2["trade_date"])
        sh = pd.read_sql(text("""
            SELECT trade_date, close FROM index_daily
            WHERE ts_code = '000001.SH' AND trade_date BETWEEN :s AND :e
            ORDER BY trade_date
        """), conn, params={"s": args.start_date, "e": args.end_date})
        sh["trade_date"] = _d8(sh["trade_date"])
        sh["close"] = pd.to_numeric(sh["close"], errors="coerce")
        sh["cum20"] = sh["close"] / sh["close"].shift(20) - 1.0

    cal = sorted(fb["trade_date"].unique())
    print(f"交易日 {len(cal)}（{args.start_date}..{args.end_date}）")
    print(f"首板行 {len(fb):,} / daily_basic 行 {len(basic):,} / "
          f"龙虎榜-日 {len(top):,}")

    rows = fb_rows(fb)
    rows = rows.merge(basic[["trade_date", "ts_code", "circ_mv",
                             "turnover_rate", "volume_ratio"]],
                      on=["trade_date", "ts_code"], how="left")
    rows["mf_pct"] = rows.groupby("trade_date")["net_mf_amount"].rank(
        ascending=False, pct=True)
    rows["mv_pct"] = rows.groupby("trade_date")["circ_mv"].rank(pct=True)
    rows["amt_pct"] = rows.groupby("trade_date")["amount"].rank(pct=True)
    rows["flow"] = [flow_bucket(m, p) for m, p in
                    zip(rows["net_mf_amount"], rows["mf_pct"])]
    rows["mv3"] = ["小" if p <= 1/3 else ("中" if p <= 2/3 else "大")
                   for p in rows["mv_pct"]]
    rows["amt3"] = ["小" if p <= 1/3 else ("中" if p <= 2/3 else "大")
                    for p in rows["amt_pct"]]

    print("\n=== A. 首板资金反转确认（T 日首板 → T+1 开盘卖，20bp）===")
    print("-- 整体（按 T 日主力净流入分位）--")
    for b in ("前20%", "20-50%", "50-80%", "后20%", "缺失"):
        sub = rows[rows["flow"] == b]
        if len(sub):
            print(f"  {b}: {fmt(elastic_stats(sub['net']))}")
    print("-- 控制流通市值三分位 × 净流入分位 --")
    print(f"{'市值':<4}{'前20%':>22}{'后20%':>22}{'缺失':>22}")
    for mv in ("小", "中", "大"):
        cells = []
        for b in ("前20%", "后20%", "缺失"):
            sub = rows[(rows["mv3"] == mv) & (rows["flow"] == b)]
            st = elastic_stats(sub["net"])
            cells.append(f"{st.get('n',0):>5} {st.get('mean',float('nan'))*100:+.2f}% PF={st.get('profit_factor',float('nan')):.2f}")
        print(f"  {mv}: " + " | ".join(cells))
    print("-- 控制成交额三分位 × 净流入分位 --")
    print(f"{'成交额':<5}{'前20%':>22}{'后20%':>22}{'缺失':>22}")
    for am in ("小", "中", "大"):
        cells = []
        for b in ("前20%", "后20%", "缺失"):
            sub = rows[(rows["amt3"] == am) & (rows["flow"] == b)]
            st = elastic_stats(sub["net"])
            cells.append(f"{st.get('n',0):>5} {st.get('mean',float('nan'))*100:+.2f}% PF={st.get('profit_factor',float('nan')):.2f}")
        print(f"  {am}: " + " | ".join(cells))

    # B 段：龙虎榜（窗口内实际数据 20251226 起）
    print("\n=== B. 龙虎榜 net_buy → 次日（数据实际窗口 20251226 起）===")
    trows = top_rows(top, px2)
    print(f"上榜-日（含次日双日价）: {len(trows):,} / 净买入>0: "
          f"{(trows['net_buy'] > 0).sum() if len(trows) else 0}")
    if len(trows):
        trows["nb_pct"] = trows.groupby("trade_date")["net_buy"].rank(
            ascending=False, pct=True)
        print("-- B1 上榜股 T+1 开盘买 → T+2 开盘卖（双边 40bp）--")
        for label, sub in [
            ("全部", trows),
            ("净买入>0", trows[trows["net_buy"] > 0]),
            ("净买入<=0", trows[trows["net_buy"] <= 0]),
            ("净买入前20%", trows[trows["nb_pct"] <= 0.2]),
            ("净买入后20%", trows[trows["nb_pct"] >= 0.8]),
        ]:
            print(f"  {label}: {fmt(elastic_stats(sub['net']))}")

    # B2/B3：首板 ∩ 龙虎榜
    top_keys = set(map(tuple, top[["trade_date", "ts_code"]].itertuples(
        index=False, name=None))) if len(top) else set()
    rows["on_top"] = [1 if (d, c) in top_keys else 0
                      for d, c in zip(rows["trade_date"], rows["ts_code"])]
    rows = rows.merge(top[["trade_date", "ts_code", "net_buy"]],
                      on=["trade_date", "ts_code"], how="left")
    fb_top = rows[rows["on_top"] == 1]
    print(f"\n-- B2 首板 ∩ 龙虎榜（T 日打板 → T+1 开盘卖，20bp）--")
    print(f"  样本: {len(fb_top):,}（全窗口首板 {len(rows):,} 中）")
    if len(fb_top):
        print("  全部上榜首板:", fmt(elastic_stats(fb_top["net"])))
        print("  净买入>0:", fmt(elastic_stats(
            fb_top[fb_top["net_buy"] > 0]["net"])))
        print("  净买入<=0:", fmt(elastic_stats(
            fb_top[fb_top["net_buy"] <= 0]["net"])))
        print("  对照全市场首板:", fmt(elastic_stats(rows["net"])))
        print("-- B3 综合线：首板 ∩ 龙虎榜净买入>0 ∩ 主力净流入<=0 --")
        combo = fb_top[(fb_top["net_buy"] > 0)
                       & (fb_top["net_mf_amount"].fillna(0) <= 0)]
        print("  综合线:", fmt(elastic_stats(combo["net"]))
              if len(combo) else "n=0")
        rev = fb_top[fb_top["net_mf_amount"].fillna(0) <= 0]
        print("  反转对照（首板∩上榜∩净流入<=0）:", fmt(
            elastic_stats(rev["net"])) if len(rev) else "n=0")

    if args.output:
        payload = {
            "window": [args.start_date, args.end_date],
            "trade_dates": len(cal),
            "n_fb": len(rows),
            "n_top_days": len(top),
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        os.chmod(args.output, 0o600)
        print(f"\n预判 JSON 已写：{args.output}")


if __name__ == "__main__":
    main()
