"""上证指数长历史 regime 标定审计（只读 0 写库）。

目标（勿迷失）：regime_split_precheck 显示当前 18 个月窗口内 `mom20_pct` 是短周期
摆动态，不是宏观牛熊。本脚本只读 `index_daily`（000001.SH）长历史，对比多套
regime 定义的连续段长度、切换频率、单日段占比，并与已知 A 股阶段对拍，回答：
哪套定义能稳定识别真牛/熊周期。

定义（均为后视可解释、可迁移到实盘的日频状态）：
  mom20_pct      上证 20 日累计涨跌 ±2%（生产口径）
  ma60           close 对 MA60 的位置 + MA60 近 20 日斜率
  ma250          close 对 MA250 的位置（二分类，无 range）
  ma250_slope    close 对 MA250 的位置 + MA250 近 20 日斜率
  ma60_ma250     close / MA60 / MA250 三线方向对齐

数据库：只读事务，0 写库；可选输出本地 JSON（0600）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from limit_list_d_publication import (  # noqa: E402
    engine_for_database,
    require_read_only,
)
from regime_split_precheck import (  # noqa: E402
    ma60_regime,
    production_market_state,
)

STATES = ("up", "range", "down", "unknown")

KNOWN_PHASES: list[tuple[str, str, str]] = [
    ("2014-15牛", "20140601", "20150612"),
    ("2015-16熊", "20150615", "20160128"),
    ("2018熊", "20180129", "20190103"),
    ("2019-21结构牛", "20190104", "20210218"),
    ("2021-24调整", "20210219", "20240923"),
    ("2024-25修复", "20240924", "20260728"),
]


def _series(close: Mapping[str, float], dates: list[str]) -> pd.Series:
    return pd.Series(
        [close.get(day) for day in dates], index=dates, dtype="float64"
    ).replace([np.inf, -np.inf], np.nan)


def ma250_regime(
    close: Mapping[str, float], dates: list[str]
) -> dict[str, str]:
    series = _series(close, dates)
    ma = series.rolling(250, min_periods=250).mean()
    out: dict[str, str] = {}
    for day in dates:
        price = series.get(day)
        ma_value = ma.get(day)
        if price is None or pd.isna(price) or ma_value is None or pd.isna(ma_value):
            out[day] = "unknown"
        elif price >= ma_value:
            out[day] = "up"
        else:
            out[day] = "down"
    return out


def ma250_filtered_regime(
    close: Mapping[str, float],
    dates: list[str],
    min_run: int = 10,
) -> dict[str, str]:
    """ma250 二分类 + 最小连续段过滤（默认 10 日）。

    原始 close vs MA250 会在均线附近反复抖动；过滤规则=只有同一新状态
    连续出现 min_run 个交易日才切换，其余时间保持旧状态。
    """
    raw = ma250_regime(close, dates)
    known = [day for day in dates if raw.get(day) not in ("unknown", None)]
    current = raw.get(known[0], "unknown") if known else "unknown"
    window: list[str] = []
    out: dict[str, str] = {}
    for day in dates:
        state = raw.get(day, "unknown")
        if state == "unknown":
            out[day] = current
            continue
        window.append(state)
        if len(window) >= min_run and len(set(window[-min_run:])) == 1:
            current = window[-1]
        out[day] = current
    return out


def ma250_slope_regime(
    close: Mapping[str, float], dates: list[str]
) -> dict[str, str]:
    series = _series(close, dates)
    ma = series.rolling(250, min_periods=250).mean()
    slope = ma / ma.shift(20) - 1.0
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
        elif price >= ma_value and slope_value >= 0.0:
            out[day] = "up"
        elif price < ma_value and slope_value < 0.0:
            out[day] = "down"
        else:
            out[day] = "range"
    return out


def ma60_ma250_regime(
    close: Mapping[str, float], dates: list[str]
) -> dict[str, str]:
    series = _series(close, dates)
    ma60 = series.rolling(60, min_periods=60).mean()
    ma250 = series.rolling(250, min_periods=250).mean()
    out: dict[str, str] = {}
    for day in dates:
        price = series.get(day)
        v60 = ma60.get(day)
        v250 = ma250.get(day)
        if (
            price is None or pd.isna(price)
            or v60 is None or pd.isna(v60)
            or v250 is None or pd.isna(v250)
        ):
            out[day] = "unknown"
        elif price > v60 > v250:
            out[day] = "up"
        elif price < v60 < v250:
            out[day] = "down"
        else:
            out[day] = "range"
    return out


def build_definitions(
    sh: pd.DataFrame,
) -> dict[str, dict[str, str]]:
    dates = sh["trade_date"].tolist()
    close = dict(zip(sh["trade_date"], pd.to_numeric(sh["close"], errors="coerce")))
    index_frame = sh[["ts_code", "trade_date", "pct_chg"]].copy()
    index_frame["pct_chg"] = pd.to_numeric(index_frame["pct_chg"], errors="coerce")
    return {
        "mom20_pct": production_market_state(index_frame, dates),
        "ma60": ma60_regime(close, dates),
        "ma250": ma250_regime(close, dates),
        "ma250_slope": ma250_slope_regime(close, dates),
        "ma60_ma250": ma60_ma250_regime(close, dates),
    }


def episode_table(
    state_map: Mapping[str, str], dates: list[str]
) -> list[dict[str, Any]]:
    episodes: list[dict[str, Any]] = []
    for day in dates:
        state = state_map.get(day, "unknown")
        if not episodes or episodes[-1]["state"] != state:
            episodes.append({
                "state": state,
                "start": day,
                "end": day,
                "days": 1,
            })
        else:
            episodes[-1]["end"] = day
            episodes[-1]["days"] += 1
    return episodes


def summary_of_definition(
    state_map: Mapping[str, str], dates: list[str]
) -> dict[str, Any]:
    counts = {state: 0 for state in STATES}
    for day in dates:
        state = state_map.get(day, "unknown")
        counts[state] = counts.get(state, 0) + 1
    episodes = episode_table(state_map, dates)
    episode_stats: dict[str, dict[str, float | int]] = {}
    for state in STATES:
        lengths = [ep["days"] for ep in episodes if ep["state"] == state]
        episode_stats[state] = {
            "episodes": len(lengths),
            "median_days": float(np.median(lengths)) if lengths else 0.0,
            "max_days": max(lengths) if lengths else 0,
            "single_day_share": (
                sum(1 for length in lengths if length == 1) / len(lengths)
                if lengths else 0.0
            ),
        }
    return {
        "counts": counts,
        "transitions": max(0, len(episodes) - 1),
        "episodes": episode_stats,
    }


def phase_overlap(
    state_map: Mapping[str, str],
    phase: tuple[str, str, str],
    dates: list[str],
) -> dict[str, Any]:
    name, start, end = phase
    days = [day for day in dates if start <= day <= end]
    counts = {state: 0 for state in ("up", "range", "down")}
    for day in days:
        state = state_map.get(day)
        if state in counts:
            counts[state] += 1
    dominant = max(counts, key=counts.get) if days else "—"
    return {
        "phase": name,
        "days": len(days),
        "up": counts["up"],
        "range": counts["range"],
        "down": counts["down"],
        "dominant": dominant,
    }


def print_report(
    sh: pd.DataFrame, definitions: Mapping[str, Mapping[str, str]]
) -> None:
    dates = sh["trade_date"].tolist()
    total = len(dates)
    print(f"上证指数长历史 {dates[0]}–{dates[-1]}，共 {total} 个交易日")
    print("0 写库；所有定义均基于 close / pct_chg 后视可解释状态。\n")

    print("=== 1. 状态分布 ===")
    print(f"  {'定义':<14} {'up':>8} {'range':>8} {'down':>8} {'unknown':>8}")
    for name, state_map in definitions.items():
        summary = summary_of_definition(state_map, dates)
        counts = summary["counts"]
        print(
            f"  {name:<14} "
            f"{counts['up']:>6}({counts['up']/total:>5.1%}) "
            f"{counts['range']:>6}({counts['range']/total:>5.1%}) "
            f"{counts['down']:>6}({counts['down']/total:>5.1%}) "
            f"{counts['unknown']:>6}"
        )

    print("\n=== 2. 连续段统计（只看 up/range/down） ===")
    for name, state_map in definitions.items():
        summary = summary_of_definition(state_map, dates)
        print(f"\n--- {name} / 切换 {summary['transitions']} 次 ---")
        for state in ("up", "range", "down"):
            ep = summary["episodes"][state]
            print(
                f"  {state:<6} 段数={ep['episodes']:>3} "
                f"中位={ep['median_days']:>6.1f}日 "
                f"最长={ep['max_days']:>5}日 "
                f"单日段占比={ep['single_day_share']:.1%}"
            )

    print("\n=== 3. 已知阶段对拍（主导状态） ===")
    header = "  " + "".join(f"{name:>10}" for name in definitions)
    print(header)
    for phase in KNOWN_PHASES:
        cells = []
        for name, state_map in definitions.items():
            overlap = phase_overlap(state_map, phase, dates)
            cells.append(
                f"{overlap['dominant']}:{overlap['up']}/{overlap['range']}/{overlap['down']}"
            )
        print(f"  {phase[0]:<14}" + "".join(f"{cell:>12}" for cell in cells))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--start", default="20140101")
    parser.add_argument("--end", default="99991231")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument(
        "--dump-tags",
        type=Path,
        nargs="?",
        const=PROJECT_ROOT / "reports" / "index_regime_tags.csv",
        default=None,
        help="导出 trade_date/close/pct_chg/mom20_pct/ma60/ma250/ma250_filtered 到本地 CSV",
    )
    args = parser.parse_args()

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        database, user = require_read_only(conn)
        sh = pd.read_sql_query(
            text(
                "SELECT ts_code, trade_date, pct_chg, close FROM index_daily "
                "WHERE ts_code = '000001.SH' "
                "AND trade_date BETWEEN :start AND :end "
                "ORDER BY trade_date"
            ),
            conn,
            params={"start": args.start, "end": args.end},
        )
        conn.rollback()

    sh["trade_date"] = sh["trade_date"].astype(str)
    sh = sh.drop_duplicates("trade_date", keep="last").sort_values(
        "trade_date"
    ).reset_index(drop=True)
    if sh.empty:
        raise RuntimeError("index_daily 上证指数长历史为空，请检查 --start/--end")

    definitions = build_definitions(sh)
    if args.dump_tags:
        close_map = dict(zip(sh["trade_date"], pd.to_numeric(sh["close"], errors="coerce")))
        dates = sh["trade_date"].tolist()
        dump = pd.DataFrame({
            "trade_date": dates,
            "close": [close_map.get(day) for day in dates],
            "pct_chg": [
                pd.to_numeric(sh.loc[sh["trade_date"] == day, "pct_chg"].iloc[0], errors="coerce")
                for day in dates
            ],
            "mom20_pct": [definitions["mom20_pct"].get(day) for day in dates],
            "ma60": [definitions["ma60"].get(day) for day in dates],
            "ma250": [definitions["ma250"].get(day) for day in dates],
            "ma250_filtered": [
                ma250_filtered_regime(close_map, dates).get(day)
                for day in dates
            ],
        })
        args.dump_tags.parent.mkdir(parents=True, exist_ok=True)
        dump.to_csv(args.dump_tags, index=False)
        os.chmod(args.dump_tags, 0o600)
        print(f"regime 标签 CSV 已写：{args.dump_tags}\n")
    print(f"数据库 {database}（用户 {user}）只读事务；数据库写入 0 行\n")
    print_report(sh, definitions)

    if args.output:
        payload = {
            "window": [sh["trade_date"].iloc[0], sh["trade_date"].iloc[-1]],
            "definitions": {
                name: summary_of_definition(state_map, sh["trade_date"].tolist())
                for name, state_map in definitions.items()
            },
            "phases": {
                phase[0]: {
                    name: phase_overlap(
                        state_map, phase, sh["trade_date"].tolist()
                    )
                    for name, state_map in definitions.items()
                }
                for phase in KNOWN_PHASES
            },
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
        )
        os.chmod(args.output, 0o600)
        print(f"\n审计 JSON 已写：{args.output}")


if __name__ == "__main__":
    main()
