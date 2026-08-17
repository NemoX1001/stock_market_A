"""资金流形态 × board_ladder v2 叠加预检（只读，不写库）。

C 方向的新证据设计（不再重复“净流入追涨/龙虎榜净买入”旧假设）：
在 v2 冻结候选上检验资金流的**形态与反转**特征是否相对 A1 结构线有增量：
  - net_mf_ratio         主力净流入 / 当日成交额（元口径归一）
  - lg_imb / elg_imb     大单、特大单买卖不平衡
  - net_mf_3d / net_mf_5d 3/5 日累计主力净流入
  - net_mf_accel         主力净流入一阶差分
  - seat features        龙虎榜席位聚合（仅 20251226 起，描述性）

收益口径：T 日 up_limit 排队买 → T+1 开盘卖，20bp；一字板不可买；
U13 对称 adj。门禁 e1–e6：mean>0 / PF>=1 / 盈亏比>=1 / 回撤>=-30% /
n>=30 / 交易日>=40。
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
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from run_walk_forward_v3_dry_run import (  # noqa: E402
    day_price_map,
    load_calendar,
    load_day_prices,
    load_index_daily,
)
from s2_exit_precheck import simulate_rows  # noqa: E402
from stk_auction_availability import engine_for_database  # noqa: E402

CANDIDATES = PROJECT_ROOT / "reports" / (
    "board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038"
    "/candidates.csv.gz"
)
COST = 0.002
FIRST_SEAL_LATE = 111039.0
UP_THRESHOLD = 0.02
DOWN_THRESHOLD = -0.02


def _read_only(conn) -> None:
    conn.exec_driver_sql("SET default_transaction_read_only = on")


def _d8(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series).dt.strftime("%Y%m%d")


def load_candidates() -> pd.DataFrame:
    return pd.read_csv(gzip.open(CANDIDATES, "rt", encoding="utf-8"),
                       dtype=str, keep_default_na=False)


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def a1_markers(candidates: pd.DataFrame) -> pd.DataFrame:
    """在 board_ladder v2 候选上复刻 A1 判定，不写库。"""
    frame = candidates[candidates["excluded"] == "False"].copy()
    frame["limit_amount_ratio"] = pd.to_numeric(
        frame["limit_amount_ratio"], errors="coerce")
    frame["ll_first_time"] = pd.to_numeric(
        frame["ll_first_time"], errors="coerce")
    frame["seal_med"] = frame.groupby("trade_date")[
        "limit_amount_ratio"].transform("median")
    frame["is_a1"] = (
        (frame["limit_amount_ratio"] >= frame["seal_med"])
        & (frame["theme_diffusion_ge3"] == "True")
        & (frame["ll_first_time"] <= FIRST_SEAL_LATE)
    )
    return frame


def flow_features(flow: pd.DataFrame, candidates: pd.DataFrame) -> pd.DataFrame:
    """把资金流原始字段归一到候选行，输出形态特征。"""
    candidates = candidates[["trade_date", "ts_code", "amount_yi"]].copy()
    candidates["amount_yi"] = pd.to_numeric(candidates["amount_yi"],
                                            errors="coerce")
    out = candidates.merge(flow, on=["trade_date", "ts_code"], how="left")
    out["net_mf_ratio"] = np.where(
        out["amount_yi"].notna() & (out["amount_yi"] != 0)
        & out["net_mf_amount"].notna(),
        out["net_mf_amount"] / 10000.0 / out["amount_yi"],
        np.nan,
    )
    for prefix in ("lg", "elg"):
        buy = out[f"buy_{prefix}_amount"].astype(float)
        sell = out[f"sell_{prefix}_amount"].astype(float)
        denom = buy + sell
        out[f"{prefix}_imb"] = np.where(denom != 0, (buy - sell) / denom, np.nan)
    out["net_mf_accel"] = (
        out["net_mf_amount"].astype(float) - out["net_mf_prev"].astype(float)
    )
    return out


def flow_bucket(series: pd.Series, q33: float, q66: float) -> pd.Series:
    out = pd.Series("中", index=series.index, dtype="object")
    out[series <= q33] = "低"
    out[series > q66] = "高"
    out[series.isna()] = "缺失"
    return out


def stats(net: pd.Series) -> dict[str, Any]:
    net = pd.to_numeric(net, errors="coerce").dropna()
    if net.empty:
        return {"n": 0}
    wins = (net > 0).sum()
    losses = (net < 0).sum()
    pos_total = float(net[net > 0].sum())
    neg_total = abs(float(net[net < 0].sum()))
    avg_win = float(net[net > 0].mean()) if wins else float("nan")
    avg_loss = float(net[net < 0].mean()) if losses else float("nan")
    geo = float(np.expm1(np.log1p(net).mean())) if (net > -1).all() else float("nan")
    top = net.nlargest(max(1, round(len(net) * 0.1)))
    tail = float(top[top > 0].sum() / pos_total) if pos_total else float("nan")
    return {
        "n": int(len(net)),
        "win_rate": float(wins / len(net)),
        "mean": float(net.mean()),
        "median": float(net.median()),
        "geo": geo,
        "profit_factor": float(pos_total / neg_total) if losses and neg_total else float("nan"),
        "payoff_ratio": float(avg_win / abs(avg_loss)) if losses and avg_loss else float("nan"),
        "tail_share": tail,
        "max_single": float(net.max()),
    }


def max_drawdown(rows: list[dict[str, Any]], key: str) -> float:
    ordered = sorted(rows, key=lambda r: (r["trade_date"], r["ts_code"]))
    equity, peak, mdd = 0.0, 0.0, 0.0
    for r in ordered:
        value = r.get(key)
        if value is None or pd.isna(value):
            continue
        equity += float(value)
        peak = max(peak, equity)
        mdd = min(mdd, equity - peak)
    return mdd


def gates(st: dict[str, Any], n_days: int) -> list[bool]:
    if st.get("n", 0) == 0:
        return [False] * 6
    return [
        st["mean"] > 0,
        st["profit_factor"] >= 1,
        st["payoff_ratio"] >= 1,
        st.get("max_drawdown", -1.0) >= -0.30,
        st["n"] >= 30,
        n_days >= 40,
    ]


def fmt_gate(name: str, rows: list[dict[str, Any]], key: str,
             n_days: int) -> dict[str, Any]:
    st = stats(pd.Series([r[key] for r in rows], dtype="float64"))
    st["max_drawdown"] = max_drawdown(rows, key)
    st["days"] = n_days
    g = gates(st, n_days)
    st["passed"] = all(g)
    st["fails"] = [f"e{i+1}" for i, ok in enumerate(g) if not ok]
    print(f"  {name:<38} n={st['n']:>4} 日数={n_days:>3} "
          f"均值={st['mean']*100:+.2f}% PF={st['profit_factor']:.2f} "
          f"盈亏比={st['payoff_ratio']:.2f} 回撤={st['max_drawdown']*100:.1f}% "
          f"{'✅' if st['passed'] else '❌ ' + ','.join(st['fails'])}")
    return st


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--min-date", default="20250116")
    parser.add_argument("--max-date", default="20260728")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    candidates = a1_markers(load_candidates())
    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        _read_only(conn)
        calendar = load_calendar(conn, args.min_date, args.max_date)
        prices = load_day_prices(conn, args.min_date, args.max_date)
        sh = load_index_daily(conn, args.min_date, args.max_date)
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
        seat = pd.read_sql(text("""
            SELECT trade_date, ts_code,
                   COUNT(*) AS n_seats,
                   COALESCE(SUM(net_buy), 0) AS seat_net,
                   COALESCE(SUM(CASE WHEN side = '1' THEN net_buy ELSE 0 END), 0)
                       AS side1_net,
                   COALESCE(SUM(CASE WHEN side = '0' THEN net_buy ELSE 0 END), 0)
                       AS side0_net,
                   COALESCE(SUM(CASE WHEN exalter = '机构专用' THEN net_buy ELSE 0 END), 0)
                       AS inst_net,
                   COALESCE(SUM(CASE WHEN exalter = '深股通专用' THEN net_buy ELSE 0 END), 0)
                       AS north_net
            FROM top_list_detail
            WHERE trade_date BETWEEN :s AND :e
            GROUP BY trade_date, ts_code
        """), conn, params={"s": args.min_date, "e": args.max_date})

    flow["trade_date"] = _d8(flow["trade_date"])
    seat["trade_date"] = _d8(seat["trade_date"])
    sh["trade_date"] = _d8(sh["trade_date"])
    sh = sh[sh["ts_code"] == "000001.SH"].sort_values("trade_date").copy()
    sh["cum20"] = pd.to_numeric(sh["pct_chg"], errors="coerce").rolling(20).mean() / 100.0

    day_map = day_price_map(prices)
    rows, adj_stats = simulate_rows(candidates, day_map, calendar)
    rows = [r for r in rows if args.min_date <= r["trade_date"] <= args.max_date]
    n_days = len({r["trade_date"] for r in rows})

    feats = flow_features(flow, candidates)
    seat_feats = seat.rename(columns={
        "n_seats": "n_seats", "seat_net": "seat_net",
        "side1_net": "side1_net", "side0_net": "side0_net",
        "inst_net": "inst_net", "north_net": "north_net",
    })
    a1_cols = candidates.set_index(["trade_date", "ts_code"])[
        ["is_a1", "theme_leader", "max_board_height"]]
    # rows 为 list，先转 DataFrame
    rows_df = pd.DataFrame(rows)
    rows_df = rows_df.merge(a1_cols, on=["trade_date", "ts_code"], how="left")
    rows_df = rows_df.merge(
        feats[["trade_date", "ts_code", "net_mf_ratio", "lg_imb", "elg_imb",
               "net_mf_3d", "net_mf_5d", "net_mf_accel", "net_mf_amount"]],
        on=["trade_date", "ts_code"], how="left")
    rows_df = rows_df.merge(seat_feats, on=["trade_date", "ts_code"], how="left")

    print(f"交易日 {n_days} / eligible {len(candidates)} / 有价可算 {len(rows_df)}")
    print(f"U13 adj_symmetric_raw={adj_stats['adj_symmetric_raw']} / "
          f"hold_adj_incomplete={adj_stats['hold_adj_incomplete']}")
    print(f"flow join={rows_df['net_mf_amount'].notna().sum()} "
          f"seat join={rows_df['n_seats'].notna().sum()}")

    executable = rows_df[~rows_df["one_word"]].copy()
    # 单因子方向观察
    print("\n=== 单因子分位方向（executable，T+1 开盘卖） ===")
    features = ["net_mf_ratio", "lg_imb", "elg_imb",
                "net_mf_3d", "net_mf_5d", "net_mf_accel"]
    for col in features:
        values = pd.to_numeric(executable[col], errors="coerce")
        if values.nunique() < 3:
            continue
        q33, q66 = values.quantile(0.333), values.quantile(0.666)
        executable[col + "_bucket"] = flow_bucket(values, q33, q66)
        low = stats(executable.loc[executable[col + "_bucket"] == "低", "t1_open"])
        mid = stats(executable.loc[executable[col + "_bucket"] == "中", "t1_open"])
        high = stats(executable.loc[executable[col + "_bucket"] == "高", "t1_open"])
        hl = (high.get("mean", float("nan")) - low.get("mean", float("nan")))
        print(f"  {col:<15} low={low.get('n',0)}/{low.get('mean',float('nan'))*100:+.2f}% "
              f"mid={mid.get('mean',float('nan'))*100:+.2f}% "
              f"high={high.get('n',0)}/{high.get('mean',float('nan'))*100:+.2f}% "
              f"h-l={hl*100:+.2f}pp")

    # A1 与资金流反转叠加门禁
    print("\n=== A1 叠加线门禁（可成交，T+1 开盘卖） ===")
    a1 = executable[executable["is_a1"] == True]
    lines = [
        ("A1 基准", a1),
        ("A1 + net_mf_ratio<=0", a1[
            pd.to_numeric(a1["net_mf_ratio"], errors="coerce") <= 0]),
        ("A1 + net_mf_ratio<=当日中位", a1[
            pd.to_numeric(a1["net_mf_ratio"], errors="coerce")
            <= a1.groupby("trade_date")["net_mf_ratio"].transform("median")]),
        ("A1 + lg_imb<=0", a1[
            pd.to_numeric(a1["lg_imb"], errors="coerce") <= 0]),
    ]
    results = {}
    for name, sub in lines:
        sub_rows = sub.to_dict("records")
        results[name] = fmt_gate(name, sub_rows, "t1_open", n_days)

    if args.output:
        payload = {
            "window": [args.min_date, args.max_date],
            "n_eligible": len(candidates),
            "n_executable": len(executable),
            "adj_stats": adj_stats,
            "single_factor": [],
            "lines": results,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
        os.chmod(args.output, 0o600)
        print(f"\n预检 JSON 已写：{args.output}")


if __name__ == "__main__":
    main()
