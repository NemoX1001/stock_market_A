"""只读 regime 分层预检：把历史窗口按 regime 分桶，逐段套 e1–e6 门禁。

目标（勿迷失）：现有 A1–A4 / B1 / CTL 已在全窗口过 S2-5 门禁，但没有牛熊制度
层——尚未按 regime 分段验证门禁、无弱市仓位开关，且约 380 交易日样本可能不足
两个完整周期。本脚本只出证据，不落地制度开关/仓位层：
  1. 用生产口径 market_state（上证 20 日累计涨跌）分 up/range/down；
  2. 另附 3 套候选 regime 定义做对比（S2-5 close 口径 / MA60 位置+斜率 /
     涨停家数 20 日 z-score）；
  3. 对每条线在每个 regime 段内独立算 e1–e6，重点看 down 段 e4（回撤）与
     e6（段内交易日 >= 40）、以及各段样本量。

口径（复用 S2-5，不另造门禁）：
  - 候选池 = v2 冻结 candidates.csv.gz（excluded=False）
  - 无 M6 v2 空仓 / 无过热过滤；环境以 regime 分桶代替
  - 买入 = T 日 up_limit 排队买，单边 20bp；一字板在可成交口径排除
  - 卖出 = T+1 开盘卖（退出维度已封口）
  - 复权 = U13 对称 adj（复用 s2_exit_precheck.simulate_rows）
  - 门禁 = mean>0 / PF>=1 / 盈亏比>=1 / 回撤>=-30% / n>=30 / 段内交易日>=40

数据库：只读事务，0 写库。输出可选 JSON（本地文件，0600）。
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Callable, Mapping

import numpy as np
import pandas as pd
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from limit_list_d_publication import (  # noqa: E402
    engine_for_database,
    require_read_only,
)
from run_walk_forward_v3_dry_run import (  # noqa: E402
    day_price_map,
    load_day_prices,
    sh_cum20_map,
)
from s2_exit_precheck import simulate_rows  # noqa: E402
from s2_5_gated_precheck import (  # noqa: E402
    CANDIDATES as S25_CANDIDATES,
    FIRST_SEAL_LATE,
    _num,
    _stats,
    _tercile_labels,
    gates,
    max_drawdown,
)
from walk_forward import market_state  # noqa: E402
from walk_forward_s2 import load_contract as load_s2_contract  # noqa: E402

COST = 0.002
STATES = ("up", "range", "down", "unknown")
REGIME_ORDER = ("up", "range", "down")
BREADTH_WINDOW = 20
BREADTH_Z_UP = 0.5
BREADTH_Z_DOWN = -0.5
MA_SLOPE_WINDOW = 20
MA_WINDOW = 60
S2_CONTRACT = load_s2_contract()


def load_eligible_candidates(
    candidates_path: Path = S25_CANDIDATES,
    min_date: str = "20250116",
    max_date: str = "20260728",
) -> pd.DataFrame:
    """加载 v2 冻结 eligible 候选，并复算 S2-5 的每日封单中位。"""
    cands = pd.read_csv(
        gzip.open(candidates_path, "rt", encoding="utf-8"),
        dtype=str,
        keep_default_na=False,
    )
    cands = cands[cands["excluded"] == "False"].copy()
    cands = cands[
        (cands["trade_date"] >= min_date)
        & (cands["trade_date"] <= max_date)
    ].copy()
    for column in ("limit_amount_ratio", "turnover_rate", "max_hot_num"):
        cands[column] = pd.to_numeric(cands[column], errors="coerce")
    cands["seal_med"] = cands.groupby("trade_date")[
        "limit_amount_ratio"
    ].transform(lambda s: s.dropna().median())
    return cands


def _close_ratio_state(
    close: Mapping[str, float], dates: list[str]
) -> dict[str, str]:
    series = pd.Series(
        [close.get(day) for day in dates], index=dates, dtype="float64"
    )
    series = series.replace([np.inf, -np.inf], np.nan).ffill()
    cum20 = series / series.shift(20) - 1.0
    out: dict[str, str] = {}
    up = float(S2_CONTRACT["benchmarks"]["market_state_up_threshold_pct"]) / 100.0
    down = float(S2_CONTRACT["benchmarks"]["market_state_down_threshold_pct"]) / 100.0
    for day in dates:
        value = cum20.get(day)
        if value is None or pd.isna(value):
            out[day] = "unknown"
        elif value >= up:
            out[day] = "up"
        elif value <= down:
            out[day] = "down"
        else:
            out[day] = "range"
    return out


def ma60_regime(
    close: Mapping[str, float], dates: list[str]
) -> dict[str, str]:
    """长均线候选：MA60 位置 + MA60 近 20 日斜率。"""
    series = pd.Series(
        [close.get(day) for day in dates], index=dates, dtype="float64"
    ).replace([np.inf, -np.inf], np.nan)
    ma = series.rolling(MA_WINDOW, min_periods=MA_WINDOW).mean()
    slope = ma / ma.shift(MA_SLOPE_WINDOW) - 1.0
    out: dict[str, str] = {}
    for day in dates:
        price = series.get(day)
        ma_value = ma.get(day)
        slope_value = slope.get(day)
        if (
            price is None or pd.isna(price)
            or ma_value is None or pd.isna(ma_value)
            or slope_value is None or pd.isna(slope_value)
        ):
            out[day] = "unknown"
        elif price > ma_value and slope_value >= 0.0:
            out[day] = "up"
        elif price < ma_value and slope_value <= 0.0:
            out[day] = "down"
        else:
            out[day] = "range"
    return out


def breadth_regime(
    counts: pd.Series, dates: list[str]
) -> dict[str, str]:
    """涨停家数候选：近 20 日 eligible 数的滚动 z-score。"""
    series = counts.reindex(dates).fillna(0.0).astype("float64")
    rolling_mean = series.rolling(BREADTH_WINDOW, min_periods=BREADTH_WINDOW).mean()
    rolling_std = series.rolling(BREADTH_WINDOW, min_periods=BREADTH_WINDOW).std(ddof=0)
    out: dict[str, str] = {}
    for day in dates:
        mean = rolling_mean.get(day)
        std = rolling_std.get(day)
        if mean is None or pd.isna(mean) or std is None or pd.isna(std):
            out[day] = "unknown"
            continue
        if std == 0:
            out[day] = "range"
            continue
        z = (series.get(day) - mean) / std
        if z >= BREADTH_Z_UP:
            out[day] = "up"
        elif z <= BREADTH_Z_DOWN:
            out[day] = "down"
        else:
            out[day] = "range"
    return out


def production_market_state(
    index_frame: pd.DataFrame, dates: list[str]
) -> dict[str, str]:
    """生产口径：上证近 20 个交易日 pct_chg 累计，复用 walk_forward。"""
    cum20 = sh_cum20_map(index_frame, dates)
    return {
        day: market_state(cum20.get(day), S2_CONTRACT)
        for day in dates
    }


def build_regime_definitions(
    sh_full: pd.DataFrame,
    full_dates: list[str],
    window_dates: list[str],
    eligible_counts: pd.Series,
) -> dict[str, dict[str, str]]:
    """构建 4 套 regime 定义：日期 -> up/range/down/unknown。

    指数类 regime（mom20_pct / mom20_close / ma60）在 full_dates 上计算，
    避免窗口首段丢失滚动历史；breadth_z20 因候选 CSV 无窗口前历史，只在
    window_dates 上计算（首 19 日自然为 unknown）。
    sh_full 必须含 trade_date / pct_chg / close，且已按日期排序。
    """
    index_frame = sh_full[["ts_code", "trade_date", "pct_chg"]].copy()
    index_frame["pct_chg"] = pd.to_numeric(index_frame["pct_chg"], errors="coerce")
    close = dict(zip(sh_full["trade_date"], pd.to_numeric(sh_full["close"], errors="coerce")))
    return {
        "mom20_pct": production_market_state(index_frame, full_dates),
        "mom20_close": _close_ratio_state(close, full_dates),
        "ma60": ma60_regime(close, full_dates),
        "breadth_z20": breadth_regime(eligible_counts, window_dates),
    }


def make_line_predicates(
    state_map: Mapping[str, str],
    sentiment_map: Mapping[str, str],
) -> list[tuple[str, Callable[[dict[str, Any]], bool]]]:
    """按 S2-5 语义构造七条线（REF 仅参照）。"""

    def d_state(row: dict[str, Any]) -> str:
        return state_map.get(row["trade_date"], "unknown")

    def d_sentiment(row: dict[str, Any]) -> str:
        return sentiment_map.get(row["trade_date"], "?")

    def seal_strong(row: dict[str, Any]) -> bool:
        return (
            row.get("limit_amount_ratio") is not None
            and row.get("seal_med") is not None
            and not pd.isna(row.get("seal_med"))
            and row["limit_amount_ratio"] >= row["seal_med"]
        )

    def early(row: dict[str, Any]) -> bool:
        return (
            row.get("ll_first_time") is not None
            and row["ll_first_time"] <= FIRST_SEAL_LATE
        )

    def a1(row: dict[str, Any]) -> bool:
        return seal_strong(row) and bool(row.get("diff_ge3")) and early(row)

    return [
        ("REF 母样本", lambda row: True),
        ("A1 强结构", a1),
        ("A2 A1×题材领涨", lambda row: a1(row) and row["theme_leader"]),
        ("A3 A1×情绪热", lambda row: a1(row) and d_sentiment(row) == "热"),
        ("A4 A1×大盘up", lambda row: a1(row) and d_state(row) == "up"),
        ("B1 弱市线", lambda row: (
            d_state(row) in ("down", "range")
            and bool(row.get("diff_ge3"))
            and row["layer"] == "L1"
            and early(row)
            and seal_strong(row)
        )),
        ("CTL 对照", lambda row: row["layer"] == "L1" and early(row)),
    ]


def _segment_days(
    state_map: Mapping[str, str], calendar: list[str], state: str
) -> int:
    return sum(1 for day in calendar if state_map.get(day) == state)


def segment_stats(
    rows: list[dict[str, Any]],
    predicate: Callable[[dict[str, Any]], bool],
    state_map: Mapping[str, str],
    calendar: list[str],
    state: str,
) -> dict[str, Any]:
    """给定 regime 段，统计一条线的 e1–e6 门禁。"""
    sub = [
        row for row in rows
        if not row["one_word"]
        and predicate(row)
        and state_map.get(row["trade_date"]) == state
    ]
    stats = _stats(pd.Series([row["t1_open"] for row in sub], dtype="float64"))
    stats["max_drawdown"] = max_drawdown(sub, "t1_open")
    stats["line_days"] = len({row["trade_date"] for row in sub})
    stats["segment_days"] = _segment_days(state_map, calendar, state)
    gate_flags = gates(stats, stats["segment_days"])
    stats["passed"] = all(gate_flags)
    stats["failed_gates"] = [
        f"e{index + 1}"
        for index, ok in enumerate(gate_flags)
        if not ok
    ]
    return stats


def format_stat_row(
    line: str, state: str, stats: Mapping[str, Any]
) -> str:
    mean = stats.get("mean", 0.0) or 0.0
    geo = stats.get("geo", 0.0) or 0.0
    pf = stats.get("profit_factor", float("nan"))
    payoff = stats.get("payoff_ratio", float("nan"))
    tail = stats.get("tail_share", float("nan"))
    drawdown = stats.get("max_drawdown", 0.0) or 0.0
    verdict = "✅" if stats.get("passed") else (
        "❌ " + ",".join(stats.get("failed_gates", []))
    )
    pf_text = f"{pf:.2f}" if pd.notna(pf) else "—"
    payoff_text = f"{payoff:.2f}" if pd.notna(payoff) else "—"
    tail_text = f"{tail:.1%}" if pd.notna(tail) else "—"
    return (
        f"  {line:<24} {state:<6} n={stats.get('n', 0):>4} "
        f"有信号日={stats.get('line_days', 0):>3} "
        f"段日数={stats.get('segment_days', 0):>3} "
        f"胜率={stats.get('win_rate', 0) or 0:.1%} "
        f"均值={mean*100:+.2f}% "
        f"几何={geo*100:+.2f}% "
        f"PF={pf_text} "
        f"盈亏比={payoff_text} "
        f"右尾={tail_text} "
        f"回撤={drawdown*100:.1f}% "
        f"{verdict}"
    )


def print_regime_summary(
    definitions: Mapping[str, Mapping[str, str]], calendar: list[str]
) -> None:
    print("\n=== 1. regime 定义与天数/占比 ===")
    total = len(calendar)
    print(f"  窗口交易日 {total}（含 unknown 日；unknown 不进入门禁分桶）\n")
    for name, state_map in definitions.items():
        counts = {state: 0 for state in REGIME_ORDER}
        for day in calendar:
            state = state_map.get(day)
            if state in counts:
                counts[state] += 1
        parts = "  ".join(
            f"{state}={counts[state]}({counts[state]/total:.1%})"
            for state in REGIME_ORDER
        )
        unknown = sum(1 for day in calendar if state_map.get(day) == "unknown")
        print(f"  {name:<14} {parts}  unknown={unknown}")


def print_gate_table(
    title: str,
    definitions: Mapping[str, Mapping[str, str]],
    rows: list[dict[str, Any]],
    lines: list[tuple[str, Callable[[dict[str, Any]], bool]]],
    calendar: list[str],
) -> None:
    print(f"\n=== {title} ===")
    for definition_name, state_map in definitions.items():
        print(f"\n--- {definition_name} ---")
        for line, predicate in lines:
            for state in REGIME_ORDER:
                stats = segment_stats(
                    rows, predicate, state_map, calendar, state
                )
                print(format_stat_row(line, state, stats))


def print_down_focus(
    definitions: Mapping[str, Mapping[str, str]],
    rows: list[dict[str, Any]],
    sentiment_map: Mapping[str, str],
    calendar: list[str],
) -> None:
    print("\n=== 3. down 段聚焦（e4 回撤 / e6 段内交易日 / 样本量） ===")
    print("  注：B1 设计上只在 down/range 出现；A4 设计上只在 up 出现。\n")
    for definition_name, state_map in definitions.items():
        print(f"\n--- {definition_name} / down ---")
        lines = make_line_predicates(state_map, sentiment_map)
        for line, predicate in lines:
            stats = segment_stats(
                rows, predicate, state_map, calendar, "down"
            )
            print(format_stat_row(line, "down", stats))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--min-date", default="20250116")
    parser.add_argument("--max-date", default="20260728")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    cands = load_eligible_candidates(
        min_date=args.min_date, max_date=args.max_date
    )
    if cands.empty:
        raise RuntimeError("候选池为空，请检查日期窗口")

    price_start = "20250101"
    price_end = (
        pd.to_datetime(args.max_date, format="%Y%m%d") + pd.Timedelta(days=14)
    ).strftime("%Y%m%d")
    index_start = (
        pd.to_datetime(args.min_date, format="%Y%m%d") - pd.Timedelta(days=180)
    ).strftime("%Y%m%d")

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        database, user = require_read_only(conn)
        prices = load_day_prices(conn, price_start, price_end)
        sh_full = pd.read_sql_query(
            text(
                "SELECT ts_code, trade_date, pct_chg, close FROM index_daily "
                "WHERE ts_code = '000001.SH' "
                "AND trade_date BETWEEN :start AND :end "
                "ORDER BY trade_date"
            ),
            conn,
            params={"start": index_start, "end": args.max_date},
        )
        conn.rollback()
    sh_full["trade_date"] = sh_full["trade_date"].astype(str)
    sh_full = sh_full.drop_duplicates("trade_date", keep="last").sort_values(
        "trade_date"
    ).reset_index(drop=True)
    if sh_full.empty:
        raise RuntimeError("index_daily 上证指数数据为空")

    all_calendar = sorted(prices["trade_date"].astype(str).unique())
    window_calendar = [
        day for day in all_calendar
        if args.min_date <= day <= args.max_date
    ]
    index_dates = sh_full["trade_date"].tolist()
    index_dates_filtered = [
        day for day in index_dates if args.min_date <= day <= args.max_date
    ]
    # 以 index_daily 的窗口交易日为主，避免 index 缺日时把无状态日误计入。
    window_calendar = index_dates_filtered or window_calendar

    day_map = day_price_map(prices)
    rows, sim_stats = simulate_rows(cands, day_map, all_calendar)

    factor_cols = cands.set_index(["trade_date", "ts_code"])[
        [
            "theme_diffusion_ge3", "limit_amount_ratio",
            "turnover_rate", "seal_med", "max_hot_num",
        ]
    ]
    for row in rows:
        key = (row["trade_date"], row["ts_code"])
        if key not in factor_cols.index:
            continue
        factor = factor_cols.loc[key]
        row["diff_ge3"] = factor["theme_diffusion_ge3"] == "True"
        row["limit_amount_ratio"] = _num(factor["limit_amount_ratio"])
        row["turnover_rate"] = _num(factor["turnover_rate"])
        row["seal_med"] = _num(factor["seal_med"])
        row["max_hot_num"] = _num(factor["max_hot_num"])

    rows = [
        row for row in rows
        if args.min_date <= row["trade_date"] <= args.max_date
    ]

    eligible_counts = cands.groupby("trade_date").size()
    day_count = eligible_counts
    q33, q66 = _tercile_labels(day_count.values.astype(float))
    sentiment_map: dict[str, str] = {}
    for day, count in day_count.items():
        if math.isnan(q33) or count <= q33:
            sentiment_map[day] = "冷"
        elif count <= q66:
            sentiment_map[day] = "中"
        else:
            sentiment_map[day] = "热"

    definitions = build_regime_definitions(
        sh_full, index_dates, window_calendar, eligible_counts
    )
    print(f"数据库 {database}（用户 {user}）只读事务；数据库写入 0 行")
    print(f"窗口 {args.min_date}–{args.max_date}：eligible={len(cands)} / "
          f"有价可算={len(rows)} / 交易日={len(window_calendar)}")
    print(f"模拟数据质量（U13 对称 adj）：adj_symmetric_raw="
          f"{sim_stats['adj_symmetric_raw']} / hold_adj_incomplete="
          f"{sim_stats['hold_adj_incomplete']}")
    print("口径：无 M6 v2 空仓/过热过滤；T日涨停买→T+1开盘卖 20bp；"
          "段日数用于 e6（>=40）")

    print_regime_summary(definitions, window_calendar)
    for definition_name in definitions:
        state_map = definitions[definition_name]
        lines = make_line_predicates(state_map, sentiment_map)
        print_gate_table(
            f"2.{list(definitions).index(definition_name) + 1} "
            f"{definition_name} 的线×regime 门禁表",
            {definition_name: state_map},
            rows,
            lines,
            window_calendar,
        )

    print_down_focus(definitions, rows, sentiment_map, window_calendar)

    if args.output:
        payload = {
            "window": [args.min_date, args.max_date],
            "database": database,
            "n_eligible": len(cands),
            "n_rows": len(rows),
            "n_days": len(window_calendar),
            "sim_stats": sim_stats,
            "regime_days": {
                name: {
                    "total": len(window_calendar),
                    "counts": {
                        state: _segment_days(state_map, window_calendar, state)
                        for state in REGIME_ORDER
                    },
                    "unknown": sum(
                        1 for day in window_calendar
                        if state_map.get(day) == "unknown"
                    ),
                }
                for name, state_map in definitions.items()
            },
            "gate_tables": {
                name: {
                    line: {
                        state: segment_stats(
                            rows, predicate, state_map, window_calendar, state
                        )
                        for state in REGIME_ORDER
                    }
                    for line, predicate in make_line_predicates(
                        state_map, sentiment_map
                    )
                }
                for name, state_map in definitions.items()
            },
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
        )
        os.chmod(args.output, 0o600)
        print(f"\n预检 JSON 已写：{args.output}")


if __name__ == "__main__":
    main()
