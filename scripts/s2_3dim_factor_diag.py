"""S2 三维因素结构诊断：大盘 × 题材 × 个股（只读，不写库）。

目标（勿迷失）：既有 M6/S2 研究已冻结（"慢而稳守住本金"线固化，S2-2/3 引擎
已验收）。本诊断**放开门禁与空仓过滤**，在全部 eligible 样本（约 6085 行）上
回答一个问题：大盘/题材/个股三因素组合到底**有没有可榨取的结构**？

  - 不做 M6 v2 空仓过滤、不过热过滤、不排除一字板（只标记，记买不进风险）
  - 出口以 T+1 开盘卖为主（与既有证据可比）；T+1 收盘卖做稳健性核对
  - 判定只登记「有结构 / 无结构」：
      有结构 → 下一步才做带门禁的正式预检（S2-5 立项）
      无结构 → 三维组合维度封口，省下前向时间
      数据不足（登记线 n<60）→ 暂不判定，随 M6 前向累积后重跑

因素（全部来自冻结 candidates，无需新数据）：
  大盘 D  市场状态 up/range/down（近20日上证 cum20 ±2%）；情绪档 冷/中/热
          （当日 eligible 涨停家数分位）
  题材 S  题材领涨 theme_leader；题材扩散≥3 theme_diffusion_ge3；
          题材热度 max_hot_num 分位
  个股 I  板层 L1/L2/L3；首封早（≤S2_1 冻结中位 11:10:39）；
          封单强 limit_amount_ratio ≥当日中位；换手高 turnover_rate ≥当日中位

输出：9 因子单维分桶绩效；2 张三维网格（D×S×I 逐格）；3 条预登记组合
（方向先于数据）；结构判定。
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
COST = 0.002
ONE_WORD_TOL = 0.01
CA_TOL = 0.005
FIRST_SEAL_LATE = 111039.0  # S2_1 冻结中位（首封早分档）
SH_UP = 0.02
SH_DOWN = -0.02
MIN_N_VERDICT = 60  # 判定一条登记线所需最少样本


def load_candidates() -> pd.DataFrame:
    return pd.read_csv(
        gzip.open(CANDIDATES, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )


def _adj(day: Any) -> float:
    value = day.get("adj_factor")
    return value if value is not None and value > 0 else 1.0


def unresolved_ca(t: Any, d1: Any) -> bool:
    t_adj = t.get("adj_factor")
    d1_adj = d1.get("adj_factor")
    if t_adj is not None and t_adj > 0 and d1_adj is not None and d1_adj > 0:
        return False
    t_close = t.get("close")
    d1_pre = d1.get("pre_close")
    if t_close is None or d1_pre is None or t_close <= 0:
        return True
    return abs(t_close / d1_pre - 1.0) > CA_TOL


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def simulate_exits(cands: pd.DataFrame, day_map: dict,
                   calendar: list[str]) -> list[dict[str, Any]]:
    """T 日 up_limit 排队买 → T+1 开盘卖 / T+1 收盘卖（20bp，对称 adj 兜底）。

    与既有预检一致：任一侧 adj 缺失/非正 → 两侧按原始价（U13 对称兜底）。
    一字板只标记（one_word），不排除；CA 跳过。
    """
    idx = {date: i for i, date in enumerate(calendar)}
    rows: list[dict[str, Any]] = []
    for row in cands.itertuples(index=False):
        t_date = row.trade_date
        t = day_map.get((t_date, row.ts_code))
        if t is None or t.get("up_limit") is None:
            continue
        up_limit = t["up_limit"]
        open_px = t["open"]
        one_word = (
            open_px is not None
            and abs(open_px / up_limit - 1.0) <= ONE_WORD_TOL
        )
        pos = idx.get(t_date)
        if pos is None or pos + 1 >= len(calendar):
            continue
        d1_date = calendar[pos + 1]
        d1 = day_map.get((d1_date, row.ts_code))
        if d1 is None or d1.get("open") is None:
            continue
        if unresolved_ca(t, d1):
            continue
        adj_t, adj_d1 = _adj(t), _adj(d1)
        if (t.get("adj_factor") is None or t.get("adj_factor") <= 0
                or d1.get("adj_factor") is None or d1.get("adj_factor") <= 0):
            adj_t = adj_d1 = 1.0
        gross_open = d1["open"] * adj_d1 / (up_limit * adj_t) - 1.0
        gross_close = None
        if d1.get("close") is not None:
            gross_close = d1["close"] * adj_d1 / (up_limit * adj_t) - 1.0
        d1_one_word = (
            d1.get("open") is not None and d1.get("up_limit") is not None
            and abs(d1["open"] / d1["up_limit"] - 1.0) <= ONE_WORD_TOL
        )
        rows.append({
            "layer": row.layer,
            "trade_date": t_date, "d1_date": d1_date, "ts_code": row.ts_code,
            "name": row.name,
            "one_word": one_word,
            "d1_one_word": d1_one_word,
            "net_open": gross_open - COST,
            "net_close": gross_close - COST if gross_close is not None else None,
            "month": t_date[:6],
            "max_board_height": _num(row.max_board_height),
            "theme_leader": row.theme_leader == "True",
            "theme_diffusion_ge3": row.theme_diffusion_ge3 == "True",
            "max_hot_num": _num(row.max_hot_num),
            "ll_first_time": _num(row.ll_first_time),
            "limit_amount_ratio": _num(row.limit_amount_ratio),
            "turnover_rate": _num(row.turnover_rate),
            "seal_med": _num(row.seal_med),
            "to_med": _num(row.to_med),
        })
    return rows


def _tercile_labels(values: np.ndarray) -> tuple[float, float]:
    ordered = np.sort(values[~np.isnan(values)])
    if len(ordered) < 3:
        return float("nan"), float("nan")
    q33 = ordered[int(round((len(ordered) - 1) * 0.333))]
    q66 = ordered[int(round((len(ordered) - 1) * 0.666))]
    return float(q33), float(q66)


def _stats(nets: pd.Series) -> dict[str, float]:
    nets = nets.dropna()
    if len(nets) == 0:
        return {"n": 0}
    wins = (nets > 0).sum()
    losses = (nets < 0).sum()
    avg_win = nets[nets > 0].mean() if wins else float("nan")
    avg_loss = nets[nets < 0].mean() if losses else float("nan")
    pos_total = nets[nets > 0].sum()
    top = nets.nlargest(max(1, round(len(nets) * 0.1)))
    tail = (top[top > 0].sum() / pos_total) if pos_total else float("nan")
    return {
        "n": len(nets),
        "win_rate": round(wins / len(nets), 4),
        "mean": round(nets.mean(), 6),
        "median": round(nets.median(), 6),
        "profit_factor": round(
            pos_total / abs(nets[nets < 0].sum()), 4
        ) if losses and nets[nets < 0].sum() else float("nan"),
        "payoff_ratio": round(
            avg_win / abs(avg_loss), 4
        ) if losses and avg_loss else float("nan"),
        "tail_share": round(tail, 4),
        "max_single": round(nets.max(), 6),
    }


def max_drawdown(rows: list[dict[str, Any]], key: str) -> float:
    if not rows:
        return 0.0
    ordered = sorted(rows, key=lambda r: (r["trade_date"], r["ts_code"]))
    equity, peak, mdd = 0.0, 0.0, 0.0
    for r in ordered:
        value = r[key]
        if value is None or pd.isna(value):
            continue
        equity += value
        peak = max(peak, equity)
        mdd = min(mdd, equity - peak)
    return round(mdd, 6)


def fmt_line(label: str, rows: list[dict[str, Any]], key: str = "net_open",
             base_stats: dict | None = None, delta_pp: bool = False) -> dict:
    stats = _stats(pd.Series([r[key] for r in rows], dtype="float64"))
    stats["max_drawdown"] = max_drawdown(rows, key)
    n_days = len({r["trade_date"] for r in rows})
    delta = ""
    if delta_pp and base_stats and stats["n"]:
        delta = f" Δ均值{stats['mean']*100 - base_stats['mean']*100:+.2f}pp"
    print(
        f"  {label:<30} n={stats.get('n', 0):>4} 日数={n_days:>3} "
        f"胜率={stats.get('win_rate', 0):.1%} "
        f"均值={stats.get('mean', 0)*100:+.2f}% "
        f"中位={stats.get('median', 0)*100:+.2f}% "
        f"PF={stats.get('profit_factor', float('nan')):.2f} "
        f"盈亏比={stats.get('payoff_ratio', float('nan')):.2f} "
        f"回撤={stats.get('max_drawdown', 0)*100:.1f}%{delta}"
    )
    return stats


def add_bucket(buckets: dict[str, list[dict[str, Any]]], key: str,
               rows: list[dict[str, Any]]) -> None:
    buckets.setdefault(key, []).extend(rows)


def single_dim(rows: list[dict[str, Any]], base: dict,
               title: str, factors: list[tuple[str, str, Any]]) -> None:
    print(f"\n--- {title} ---")
    base_stats = fmt_line("  [基准] 全样本", rows, base_stats=None)
    for label, key, bucket_fn in factors:
        buckets: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            buckets.setdefault(bucket_fn(r), []).append(r)
        for k in sorted(buckets):
            fmt_line(f"  {label}·{k}", buckets[k], base_stats=base_stats,
                     delta_pp=True)


def cell_key(parts: list[str]) -> str:
    return " × ".join(parts)


def print_grid(title: str, rows: list[dict[str, Any]],
               dims: list[tuple[str, Any]],
               min_n: int = 60) -> None:
    """dims: [(维度标签, bucket_fn)]，逐格统计并按均值排序。"""
    print(f"\n=== {title} ===")
    buckets: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        keys: list[str] = []
        for label, fn in dims:
            keys.append(f"{label}={fn(r)}")
        buckets.setdefault(cell_key(keys), []).append(r)
    cells: list[tuple[dict[str, float], str, list[dict[str, Any]]]] = []
    for k, sub in buckets.items():
        st = _stats(pd.Series([r["net_open"] for r in sub], dtype="float64"))
        st["max_drawdown"] = max_drawdown(sub, "net_open")
        st["days"] = len({r["trade_date"] for r in sub})
        cells.append((st, k, sub))
    cells.sort(key=lambda x: (-x[0]["n"], -x[0]["mean"]))
    for st, k, sub in cells:
        flag = ""
        if st["n"] >= min_n:
            flag = " <=" if (st["mean"] > 0 and st["profit_factor"] >= 1.3
                             and st["max_drawdown"] >= -0.40) else " ⚠"
        print(
            f"  {k:<44} n={st['n']:>4} 日数={st['days']:>3} "
            f"胜率={st.get('win_rate', 0):.1%} "
            f"均值={st.get('mean', 0)*100:+.2f}% "
            f"PF={st.get('profit_factor', float('nan')):.2f} "
            f"回撤={st.get('max_drawdown', 0)*100:.1f}%{flag}"
        )
    print(f"  （<= 表示 n≥{min_n} 且 均值>0/PF≥1.3/回撤≥-40%；⚠ 表示 n≥{min_n} 但不满足）")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--min-date", default="20250116")
    parser.add_argument("--max-date", default="20260728")
    args = parser.parse_args()

    cands = load_candidates()
    cands = cands[cands["excluded"] == "False"].copy()
    cands = cands[
        (cands["trade_date"] >= args.min_date)
        & (cands["trade_date"] <= args.max_date)
    ].copy()
    for col in ("limit_amount_ratio", "turnover_rate", "max_hot_num"):
        cands[col] = pd.to_numeric(cands[col], errors="coerce")

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        conn.exec_driver_sql("SET default_transaction_read_only = on")
        prices = load_day_prices(conn, "20250101", args.max_date)
        calendar = sorted(prices["trade_date"].unique())
        day_map = day_price_map(prices)
        sh = pd.read_sql(
            "SELECT trade_date, close FROM index_daily "
            "WHERE ts_code='000001.SH' AND trade_date BETWEEN '20250101' "
            f"AND '{args.max_date}' ORDER BY trade_date", conn)
    sh["trade_date"] = pd.to_datetime(sh["trade_date"]).dt.strftime("%Y%m%d")
    sh["cum20"] = sh["close"] / sh["close"].shift(20) - 1.0
    market_state: dict[str, str] = {}
    for d, c in zip(sh["trade_date"], sh["cum20"]):
        if c is None or pd.isna(c):
            market_state[d] = "unknown"
        elif c >= SH_UP:
            market_state[d] = "up"
        elif c <= SH_DOWN:
            market_state[d] = "down"
        else:
            market_state[d] = "range"

    # 情绪档：当日 eligible 涨停家数三分位（冷/中/热）
    day_count = cands.groupby("trade_date").size()
    all_counts = day_count.values.astype(float)
    q33, q66 = _tercile_labels(all_counts)
    sentiment: dict[str, str] = {}
    for d, n in day_count.items():
        if math.isnan(q33) or n <= q33:
            sentiment[d] = "冷"
        elif n <= q66:
            sentiment[d] = "中"
        else:
            sentiment[d] = "热"

    # 封单强/换手高：当日中位（与 S2-3 Q2 口径一致）
    cands["seal_med"] = cands.groupby("trade_date")[
        "limit_amount_ratio"].transform(lambda s: s.dropna().median())
    cands["to_med"] = cands.groupby("trade_date")[
        "turnover_rate"].transform(lambda s: s.dropna().median())
    hot_values = cands["max_hot_num"].dropna().values.astype(float)
    hot_q33, hot_q66 = _tercile_labels(hot_values)

    rows = simulate_exits(cands, day_map, calendar)
    rows = [r for r in rows if args.min_date <= r["trade_date"] <= args.max_date]

    n_days = len({r["trade_date"] for r in rows})
    n_one_word = sum(1 for r in rows if r["one_word"])
    n_d1_one_word = sum(1 for r in rows if r["d1_one_word"])
    print(f"交易日 {n_days} / eligible {len(cands)} / 有价可算 {len(rows)}")
    print(f"观察：T日一字板 {n_one_word} / T+1一字板 {n_d1_one_word}（买不进风险）")
    print("口径：放开门禁与空仓过滤；只标记一字板不排除；T+1开盘卖为主、收盘卖稳健性核对")

    def D_state(r: dict[str, Any]) -> str:
        return market_state.get(r["trade_date"], "unknown")

    def D_sentiment(r: dict[str, Any]) -> str:
        return sentiment.get(r["trade_date"], "?")

    def S_leader(r: dict[str, Any]) -> str:
        return "领涨" if r["theme_leader"] else "非领涨"

    def S_diffuse(r: dict[str, Any]) -> str:
        return "扩散≥3" if r["theme_diffusion_ge3"] else "扩散<3"

    def S_heat(r: dict[str, Any]) -> str:
        v = r["max_hot_num"]
        if v is None or math.isnan(v) or math.isnan(hot_q33):
            return "?"
        if v <= hot_q33:
            return "低热"
        if v <= hot_q66:
            return "中热"
        return "高热"

    def I_layer(r: dict[str, Any]) -> str:
        return r["layer"]

    def I_early(r: dict[str, Any]) -> str:
        return "首封早" if (r["ll_first_time"] is not None
                            and r["ll_first_time"] <= FIRST_SEAL_LATE) else "首封晚"

    def I_seal(r: dict[str, Any]) -> str:
        if r["limit_amount_ratio"] is None or pd.isna(r["seal_med"]):
            return "?"
        return "封单强" if r["limit_amount_ratio"] >= r["seal_med"] else "封单弱"

    def I_turnover(r: dict[str, Any]) -> str:
        if r["turnover_rate"] is None or pd.isna(r["to_med"]):
            return "?"
        return "换手高" if r["turnover_rate"] >= r["to_med"] else "换手低"

    factors = [
        ("大盘·状态", D_state, ["down", "range", "up", "unknown"]),
        ("大盘·情绪", D_sentiment, ["冷", "中", "热", "?"]),
        ("题材·领涨", S_leader, ["领涨", "非领涨"]),
        ("题材·扩散", S_diffuse, ["扩散≥3", "扩散<3"]),
        ("题材·热度", S_heat, ["低热", "中热", "高热", "?"]),
        ("个股·板层", I_layer, ["L1", "L2", "L3"]),
        ("个股·首封", I_early, ["首封早", "首封晚"]),
        ("个股·封单", I_seal, ["封单强", "封单弱", "?"]),
        ("个股·换手", I_turnover, ["换手高", "换手低", "?"]),
    ]
    base_stats = _stats(pd.Series([r["net_open"] for r in rows], dtype="float64"))
    base_stats["max_drawdown"] = max_drawdown(rows, "net_open")
    print("\n=== 单维分桶（T+1 开盘卖；Δ均值 vs 全样本）===")
    fmt_line("  [基准] 全样本", rows)
    for label, fn, order in factors:
        buckets: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            buckets.setdefault(fn(r), []).append(r)
        position = {k: i for i, k in enumerate(order)}
        for k in sorted(buckets, key=lambda x: (position.get(x, 999), x)):
            fmt_line(f"  {label}·{k}", buckets[k], base_stats=base_stats,
                     delta_pp=True)

    print("\n=== 三维网格（T+1 开盘卖）===")
    print_grid("G1 大盘状态 × 题材领涨 × 板层", rows,
               [("D", D_state), ("S", S_leader), ("I", I_layer)])
    print_grid("G2 大盘状态 × 题材扩散 × 封单强度", rows,
               [("D", D_state), ("S", S_diffuse), ("I", I_seal)])
    print_grid("G3 大盘情绪 × 题材扩散 × 首封早晚", rows,
               [("D", D_sentiment), ("S", S_diffuse), ("I", I_early)])

    # 预登记组合（方向先于数据；理论依据见设计文档）
    def C1(r: dict[str, Any]) -> bool:
        return (D_state(r) in ("down", "range") and S_diffuse(r) == "扩散≥3"
                and I_layer(r) == "L1" and I_early(r) == "首封早"
                and I_seal(r) == "封单强")

    def C2(r: dict[str, Any]) -> bool:
        return (D_state(r) in ("down", "range") and S_leader(r) == "领涨"
                and I_layer(r) == "L1" and I_early(r) == "首封早")

    def C3(r: dict[str, Any]) -> bool:
        return (D_state(r) in ("down", "range") and S_diffuse(r) == "扩散≥3"
                and I_layer(r) in ("L2", "L3"))

    combos = [("C1 弱市×扩散≥3×L1早封强", C1),
              ("C2 弱市×题材领涨×L1早封", C2),
              ("C3 弱市×扩散≥3×连板", C3)]

    print("\n=== 预登记组合（T+1 开盘卖主口径 + T+1 收盘卖稳健性）===")
    combo_stats: dict[str, dict] = {}
    for label, pred in combos:
        sub = [r for r in rows if pred(r)]
        st = fmt_line(f"  {label}", sub, key="net_open", delta_pp=False)
        st["max_drawdown"] = max_drawdown(sub, "net_open")
        st["days"] = len({r["trade_date"] for r in sub})
        combo_stats[label] = st
        close_rows = [r for r in sub if r["net_close"] is not None]
        if close_rows:
            st_c = _stats(pd.Series(
                [r["net_close"] for r in close_rows], dtype="float64"))
            st_c["max_drawdown"] = max_drawdown(close_rows, "net_close")
            print(
                f"  {'':<12}（收盘卖稳健性）n={st_c['n']:>4} "
                f"胜率={st_c.get('win_rate', 0):.1%} "
                f"均值={st_c.get('mean', 0)*100:+.2f}% "
                f"PF={st_c.get('profit_factor', float('nan')):.2f} "
                f"回撤={st_c.get('max_drawdown', 0)*100:.1f}%"
            )

    print("\n=== 结构判定（只登记有结构/无结构）===")
    eligible_combos = [(label, st) for label, st in combo_stats.items()
                       if st["n"] >= MIN_N_VERDICT]
    passed = [(label, st) for label, st in eligible_combos
              if st["mean"] > 0 and st["profit_factor"] >= 1.3
              and st["max_drawdown"] >= -0.40]
    if passed:
        best = max(passed, key=lambda x: x[1]["mean"])
        print(f"  有结构：{best[0]} n={best[1]['n']} "
              f"均值={best[1]['mean']*100:+.2f}% PF={best[1]['profit_factor']:.2f} "
              f"回撤={best[1]['max_drawdown']*100:.1f}% → 建议立项带门禁正式预检")
        verdict = "有结构"
    elif eligible_combos:
        print("  无结构：登记线样本足够但无一满足 "
              "均值>0/PF≥1.3/回撤≥-40% → 三维组合维度封口，不再投入前向时间")
        verdict = "无结构"
    else:
        print(f"  数据不足：登记线样本均 <{MIN_N_VERDICT}，暂不判定，"
              "随 M6 前向累积后重跑")
        verdict = "数据不足"

    if args.output:
        payload = {
            "window": [args.min_date, args.max_date],
            "n_eligible": len(cands), "n_executable": len(rows),
            "n_days": n_days, "n_one_word": n_one_word,
            "n_d1_one_word": n_d1_one_word,
            "base": base_stats,
            "combos": {label: st for label, st in combo_stats.items()},
            "verdict": verdict,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        os.chmod(args.output, 0o600)
        print(f"\n诊断 JSON 已写：{args.output}")


if __name__ == "__main__":
    main()
