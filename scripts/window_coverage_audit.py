#!/usr/bin/env python3
"""window_coverage_audit.py — 研究窗口市场特征覆盖审计（只读 0 写库）。

回答："研究窗口（默认 20250116..20260728，364 交易日）到底覆盖了哪些
典型市场特征？"，为 regime（牛熊制度）研究提供前置证据，并探测数据底库
起点以判断能否扩窗到 3-5 年（完整牛熊周期）。

输出（stdout 表格 + 可选 JSON）：
  1. 窗口概览：交易日数、market_state(up/range/down) 天数分布、连续 up/down
     最长段（判断"半个牛熊"）；sentiment 冷/中/热 分布（冻结候选池 eligible
     三分位，同 s2_5_gated_precheck）。
  2. 情绪周期：涨停家数（优先 raw_kpl_list tag=涨停，覆盖不足回退
     raw_limit_list_d）与最高板（冻结池 max_board_height 列，真实市场高度）的
     波峰-波谷完整轮数（5 日均线平滑，>75 分位入峰、<25 分位出峰）。
  3. 月度指数收益（000001.SH close-to-close）与连续负月最长段。
  4. 数据底库起点探测：daily_price / index_daily / raw_limit_list_d /
     raw_kpl_list / raw_kpl_concept_cons / raw_stk_auction / stock_moneyflow。
  5. 典型市场特征清单：完整主升浪 / 阴跌熊市 / 震荡市 / 急牛脉冲 /
     千股跌停（kpl tag=跌停 优先） / 情绪冰点 / 情绪沸点 / 多轮情绪周期——代理规则逐项标注
     覆盖/部分/缺失（代理指标，非正式 regime 定义）。

口径对齐：market_state 同 s2_5（000001.SH close/close.shift(20)-1，
up>=2% / down<=-2%）；候选池冻结
board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038。

用法：
  venv/bin/python scripts/window_coverage_audit.py --database stock_db \
    [--start-date 20250116] [--end-date 20260728] \
    [--output reports/window_coverage_audit_<start>_<end>_<ts>.json]
"""
from __future__ import annotations

import argparse
import gzip
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent

CANDIDATES = PROJECT_ROOT / "reports" / (
    "board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038"
    "/candidates.csv.gz"
)
SH_UP = 0.02
SH_DOWN = -0.02
KPL_TAGS = ["涨停", "炸板", "跌停", "自然涨停", "竞价"]
RAW_TABLES = [
    "daily_price", "index_daily", "raw_limit_list_d", "raw_kpl_list",
    "raw_kpl_concept_cons", "raw_stk_auction", "stock_moneyflow",
]
PROXY_RULES = [
    # (特征, 代理规则, 命中说明)
    ("完整主升浪牛市", "连续 up 最长天数 >= 40", ">=40 覆盖 / >=20 部分 / 其余缺失"),
    ("阴跌熊市", "连续 down 最长 >= 20 或 连续负月 >= 4", "满足其一覆盖 / 减半部分"),
    ("震荡市", "range 天数占比 >= 40%", ">=40% 覆盖 / >=25% 部分"),
    ("急牛脉冲", "任一月度指数收益 >= 15%", ">=15% 覆盖 / >=10% 部分"),
    ("千股跌停", "任一交易日跌停家数(limit=D) >= 300", ">=300 覆盖 / >=100 部分"),
    ("情绪冰点", "涨停家数 < 30 的天数占比 >= 10%", ">=10% 覆盖 / >=5% 部分"),
    ("情绪沸点", "最高板 >= 7 的天数 >= 5", ">=5 覆盖 / >=2 部分"),
    ("多轮情绪周期", "涨停家数波峰-波谷完整轮数 >= 10", ">=10 覆盖 / >=5 部分"),
]


# ---------------------------------------------------------------------------
# 纯函数（可离线测试）
# ---------------------------------------------------------------------------

def tercile_labels(values: np.ndarray) -> tuple[float, float]:
    """与 s2_5_gated_precheck._tercile_labels 同口径。"""
    ordered = np.sort(values[~np.isnan(values)])
    if len(ordered) < 3:
        return float("nan"), float("nan")
    q33 = ordered[int(round((len(ordered) - 1) * 0.333))]
    q66 = ordered[int(round((len(ordered) - 1) * 0.666))]
    return float(q33), float(q66)


def sentiment_of(count: int, q33: float, q66: float) -> str:
    """每日 eligible 数 → 冷/中/热（同 s2_5）。"""
    if math_isnan(q33):
        return "?"
    if count <= q33:
        return "冷"
    if count <= q66:
        return "中"
    return "热"


def math_isnan(value: float) -> bool:
    try:
        return bool(np.isnan(value))
    except TypeError:
        return True


def cycle_counts(series: pd.Series) -> dict[str, Any]:
    """波峰-波谷完整轮数（5 日均线平滑，>q75 入峰、<q25 出峰）。

    返回 n_cycles（峰→谷完成次数）、n_peaks、峰值/谷值统计与平均周期长度。
    """
    values = pd.to_numeric(series, errors="coerce").dropna()
    if len(values) < 10:
        return {"n": int(len(values)), "n_peaks": 0, "n_cycles": 0,
                "mean_cycle_days": None, "max": None, "min": None}
    smoothed = values.rolling(5, min_periods=1).mean()
    q75 = float(smoothed.quantile(0.75))
    q25 = float(smoothed.quantile(0.25))
    if q75 <= q25:
        return {"n": int(len(values)), "n_peaks": 0, "n_cycles": 0,
                "mean_cycle_days": None, "max": float(smoothed.max()),
                "min": float(smoothed.min())}
    state = 0  # 0=峰区外, 1=峰区内
    n_peaks = 0
    n_cycles = 0
    peak_dates: list[str] = []
    for idx, v in smoothed.items():
        if state == 0 and v >= q75:
            state = 1
            n_peaks += 1
            peak_dates.append(str(idx))
        elif state == 1 and v <= q25:
            state = 0
            n_cycles += 1
    mean_cycle = None
    if n_cycles >= 1 and len(peak_dates) >= 2:
        span = (pd.to_datetime(pd.Series(peak_dates[1:]))
                - pd.to_datetime(pd.Series(peak_dates[:-1]))).dt.days
        mean_cycle = float(span.mean())
    return {
        "n": int(len(values)),
        "n_peaks": n_peaks,
        "n_cycles": n_cycles,
        "mean_cycle_days": mean_cycle,
        "max": float(smoothed.max()),
        "min": float(smoothed.min()),
    }


def monthly_returns(trade_dates: pd.Series, closes: pd.Series) -> pd.DataFrame:
    """按月 close-to-close 收益（月内首末 close）。"""
    frame = pd.DataFrame({"date": pd.to_datetime(trade_dates), "close": pd.to_numeric(closes)})
    frame = frame.dropna().sort_values("date").drop_duplicates("date", keep="last")
    frame["month"] = frame["date"].dt.strftime("%Y-%m")
    first = frame.groupby("month")["close"].transform("first")
    ret = (frame["close"] / first - 1.0).groupby(frame["month"]).last()
    return ret.rename("ret").reset_index()


def filter_month_range(monthly: pd.DataFrame,
                       start_date: str, end_date: str) -> pd.DataFrame:
    """按 YYYYMMDD 起止过滤 YYYY-MM 月度表（含起止月）。"""
    m_start = f"{start_date[:4]}-{start_date[4:6]}"
    m_end = f"{end_date[:4]}-{end_date[4:6]}"
    return monthly[(monthly["month"] >= m_start) & (monthly["month"] <= m_end)]


def longest_consecutive(flags: pd.Series) -> int:
    """布尔序列最长连续 True 段。"""
    best = cur = 0
    for v in flags:
        if v:
            cur += 1
            best = max(best, cur)
        else:
            cur = 0
    return best


def longest_neg_run(monthly: pd.DataFrame) -> int:
    return longest_consecutive(pd.Series(monthly["ret"] < 0))


def check_features(stats: dict[str, Any]) -> list[dict[str, str]]:
    """按代理规则标注典型市场特征覆盖度。stats 键见 collect_stats 汇总。"""
    rows: list[dict[str, str]] = []
    up_long = stats["longest_up_days"]
    down_long = stats["longest_down_days"]
    range_share = stats["range_share"]
    max_month = stats["max_monthly_ret"]
    max_down_cnt = stats["max_limit_down_cnt"]
    ice_share = stats["ice_share"]
    boil_days = stats["boil_days"]
    up_cycles = stats["up_cycles"]

    def add(feature: str, rule: str, hit: str, verdict: str) -> None:
        rows.append({"feature": feature, "proxy_rule": rule,
                     "hit_value": hit, "verdict": verdict})

    hit = f"连续up最长 {up_long} 天"
    add("完整主升浪牛市", PROXY_RULES[0][1], hit,
        "覆盖" if up_long >= 40 else ("部分" if up_long >= 20 else "缺失"))
    hit = f"连续down最长 {down_long} 天 / 连续负月 {stats['longest_neg_month']}"
    ok = down_long >= 20 or stats["longest_neg_month"] >= 4
    part = down_long >= 10 or stats["longest_neg_month"] >= 2
    add("阴跌熊市", PROXY_RULES[1][1], hit,
        "覆盖" if ok else ("部分" if part else "缺失"))
    hit = f"range 占比 {range_share*100:.1f}%"
    add("震荡市", PROXY_RULES[2][1], hit,
        "覆盖" if range_share >= 0.4 else ("部分" if range_share >= 0.25 else "缺失"))
    hit = f"单月最高 {max_month*100:.1f}%"
    add("急牛脉冲", PROXY_RULES[3][1], hit,
        "覆盖" if max_month >= 0.15 else ("部分" if max_month >= 0.10 else "缺失"))
    hit = "单日跌停最多 %d 家（%s，来源 %s）" % (
        max_down_cnt, stats.get("max_limit_down_date", ""),
        stats.get("limit_down_source", "?"))
    add("千股跌停", PROXY_RULES[4][1], hit,
        "覆盖" if max_down_cnt >= 300 else ("部分" if max_down_cnt >= 100 else "缺失"))
    hit = f"涨停<30 天占比 {ice_share*100:.1f}%"
    add("情绪冰点", PROXY_RULES[5][1], hit,
        "覆盖" if ice_share >= 0.10 else ("部分" if ice_share >= 0.05 else "缺失"))
    hit = f"最高板>=7 共 {boil_days} 天"
    add("情绪沸点", PROXY_RULES[6][1], hit,
        "覆盖" if boil_days >= 5 else ("部分" if boil_days >= 2 else "缺失"))
    hit = f"涨停家数完整轮数 {up_cycles}"
    add("多轮情绪周期", PROXY_RULES[7][1], hit,
        "覆盖" if up_cycles >= 10 else ("部分" if up_cycles >= 5 else "缺失"))
    return rows


# ---------------------------------------------------------------------------
# DB 读取（只读，惰性导入 engine）
# ---------------------------------------------------------------------------

def _read_only_conn(database: str) -> Any:
    from stk_auction_availability import engine_for_database
    engine = engine_for_database(database)
    conn = engine.connect()
    conn.exec_driver_sql("SET default_transaction_read_only = on")
    return conn


def load_index_state(conn: Any, start_date: str, end_date: str) -> dict[str, Any]:
    from_ = (pd.Timestamp(start_date) - pd.Timedelta(days=60)).strftime("%Y%m%d")
    sh = pd.read_sql(
        "SELECT trade_date, close FROM index_daily "
        "WHERE ts_code='000001.SH' AND trade_date BETWEEN %(f)s AND %(t)s "
        "ORDER BY trade_date", conn, params={"f": from_, "t": end_date})
    sh["trade_date"] = pd.to_datetime(sh["trade_date"]).dt.strftime("%Y%m%d")
    sh["cum20"] = sh["close"] / sh["close"].shift(20) - 1.0
    state: dict[str, str] = {}
    for d, c in zip(sh["trade_date"], sh["cum20"]):
        if c is None or pd.isna(c):
            state[d] = "unknown"
        elif c >= SH_UP:
            state[d] = "up"
        elif c <= SH_DOWN:
            state[d] = "down"
        else:
            state[d] = "range"
    days = [d for d in sorted(state) if start_date <= d <= end_date]
    counts: dict[str, int] = {}
    for d in days:
        counts[state[d]] = counts.get(state[d], 0) + 1
    flags_up = pd.Series([state[d] == "up" for d in days])
    flags_down = pd.Series([state[d] == "down" for d in days])
    monthly = monthly_returns(
        pd.Series(sh["trade_date"]), pd.Series(sh["close"]))
    monthly = filter_month_range(monthly, start_date, end_date)
    return {
        "n_days": len(days),
        "state_counts": counts,
        "longest_up_days": longest_consecutive(flags_up),
        "longest_down_days": longest_consecutive(flags_down),
        "range_share": counts.get("range", 0) / len(days) if days else 0.0,
        "monthly": monthly.to_dict("records"),
        "max_monthly_ret": float(monthly["ret"].max()) if len(monthly) else 0.0,
        "longest_neg_month": longest_neg_run(monthly),
    }


def load_limit_up_counts(conn: Any, start_date: str, end_date: str) -> dict[str, dict[str, int]]:
    """每日涨停/炸板/跌停家数。kpl 优先，limit_list_d 回退/对照。"""
    out: dict[str, dict[str, int]] = {}
    try:
        kpl = pd.read_sql(
            "SELECT trade_date, ts_code, tag FROM raw_kpl_list "
            "WHERE trade_date BETWEEN %(f)s AND %(t)s", conn,
            params={"f": start_date, "t": end_date})
        kpl["trade_date"] = pd.to_datetime(kpl["trade_date"]).dt.strftime("%Y%m%d")
        for tag in KPL_TAGS:
            sub = kpl[kpl["tag"] == tag]
            grouped = sub.groupby("trade_date")["ts_code"].nunique()
            for d, n in grouped.items():
                out.setdefault(d, {})[f"kpl_{tag}"] = int(n)
    except Exception as exc:  # noqa: BLE001（表缺失/结构变化均降级）
        conn.rollback()
        out.setdefault("_error", {})["kpl"] = str(exc)
    try:
        ll = pd.read_sql(
            "SELECT trade_date, ts_code, limit FROM raw_limit_list_d "
            "WHERE trade_date BETWEEN %(f)s AND %(t)s", conn,
            params={"f": start_date, "t": end_date})
        ll["trade_date"] = pd.to_datetime(ll["trade_date"]).dt.strftime("%Y%m%d")
        for d, g in ll.groupby("trade_date"):
            rec = out.setdefault(d, {})
            rec["ll_all"] = int(g["ts_code"].nunique())
            rec["ll_down"] = int(g[g["limit"].astype(str).str.upper() == "D"]
                                 ["ts_code"].nunique())
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        out.setdefault("_error", {})["ll"] = str(exc)
    return out


def load_candidates_window(
    start_date: str, end_date: str,
) -> tuple[pd.DataFrame | None, list[str]]:
    """冻结候选池（仅 20250116..20260728 覆盖；窗口外返回 None）。"""
    notes: list[str] = []
    if not CANDIDATES.exists():
        return None, ["候选池缺失: " + str(CANDIDATES)]
    pool_start, pool_end = "20250116", "20260728"
    if start_date < pool_start or end_date > pool_end:
        notes.append(
            f"候选池仅覆盖 {pool_start}..{pool_end}；窗口外无 eligible/"
            f"board_streak，sentiment 与最高板只统计池内天数")
    cands = pd.read_csv(gzip.open(CANDIDATES, "rt", encoding="utf-8"),
                        dtype=str, keep_default_na=False)
    cands["trade_date"] = pd.to_datetime(cands["trade_date"]).dt.strftime("%Y%m%d")
    cands = cands[(cands["trade_date"] >= start_date)
                  & (cands["trade_date"] <= end_date)]
    if cands.empty:
        return None, notes + ["窗口内候选池为空"]
    return cands, notes


def probe_data_starts(conn: Any) -> dict[str, dict[str, str | None]]:
    out: dict[str, dict[str, str | None]] = {}
    for table in RAW_TABLES:
        try:
            row = pd.read_sql(
                f"SELECT min(trade_date) AS mn, max(trade_date) AS mx "
                f"FROM {table}", conn).iloc[0]
            out[table] = {"min": str(row["mn"]) if row["mn"] is not None else None,
                          "max": str(row["mx"]) if row["mx"] is not None else None}
        except Exception as exc:  # noqa: BLE001
            out[table] = {"min": None, "max": None, "error": str(exc)[:120]}
    return out


def collect_stats(
    conn: Any, start_date: str, end_date: str,
) -> dict[str, Any]:
    idx = load_index_state(conn, start_date, end_date)
    limit = load_limit_up_counts(conn, start_date, end_date)
    cands, pool_notes = load_candidates_window(start_date, end_date)

    # 涨停家数：kpl 优先，回退 ll_all；记录覆盖来源
    up_series: dict[str, float] = {}
    kpl_days = 0
    for d, rec in sorted(limit.items()):
        if d.startswith("_"):
            continue
        if "kpl_涨停" in rec:
            up_series[d] = float(rec["kpl_涨停"])
            kpl_days += 1
        elif "ll_all" in rec:
            up_series[d] = float(rec["ll_all"])
    up_s = pd.Series(up_series, name="up_count").sort_index()

    height_s: pd.Series = pd.Series(dtype=float)
    sentiment_counts: dict[str, int] = {}
    eligible_series: pd.Series = pd.Series(dtype=float)
    if cands is not None and not cands.empty:
        cands["eligible"] = cands["excluded"].astype(str).str.strip() != "True"
        day_eligible = cands[cands["eligible"]].groupby("trade_date").size()
        height = (pd.to_numeric(cands["max_board_height"], errors="coerce")
                  .groupby(cands["trade_date"]).max())
        height_s = height.sort_index()
        eligible_series = day_eligible.sort_index()
        q33, q66 = tercile_labels(day_eligible.values.astype(float))
        for d, n in day_eligible.items():
            sentiment_counts[sentiment_of(int(n), q33, q66)] = \
                sentiment_counts.get(sentiment_of(int(n), q33, q66), 0) + 1

    down_counts = []
    down_source = "ll_down"
    max_limit_down = 0
    max_limit_down_date = ""
    for d, rec in sorted(limit.items()):
        if d.startswith("_"):
            continue
        if "kpl_跌停" in rec:
            val = rec["kpl_跌停"]
            down_source = "kpl_跌停"
        elif "ll_down" in rec:
            val = rec["ll_down"]
        else:
            continue
        down_counts.append(val)
        if val > max_limit_down:
            max_limit_down = val
            max_limit_down_date = d
    limit_down_source = down_source if down_counts else "无数据"

    up_cycles = cycle_counts(up_s)
    height_cycles = cycle_counts(height_s)

    ice_share = 0.0
    if len(up_s):
        ice_share = float((up_s < 30).sum()) / len(up_s)
    boil_days = int((height_s >= 7).sum()) if len(height_s) else 0

    stats = {
        "window": [start_date, end_date],
        "index": idx,
        "limit_up_source_days": {"kpl": kpl_days, "total": len(up_s)},
        "up_series_len": int(len(up_s)),
        "up_cycles": up_cycles,
        "height_cycles": height_cycles,
        "sentiment_counts": sentiment_counts,
        "eligible_days": int(len(eligible_series)),
        "max_limit_down_cnt": max_limit_down,
        "limit_down_source": limit_down_source,
        "max_limit_down_date": max_limit_down_date,
        "ice_share": ice_share,
        "boil_days": boil_days,
        "pool_notes": pool_notes,
    }
    return stats


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

def fmt_monthly(monthly: list[dict[str, Any]]) -> str:
    lines = []
    for row in monthly:
        lines.append(f"    {row['month']}: {row['ret']*100:+6.2f}%")
    return "\n".join(lines)


def print_report(stats: dict[str, Any]) -> None:
    idx = stats["index"]
    print("== 1) 窗口概览（market_state / sentiment）==")
    print(f"  交易日 {idx['n_days']}（{stats['window'][0]}..{stats['window'][1]}）")
    sc = idx["state_counts"]
    print("  market_state: up=%d / range=%d / down=%d / unknown=%d"
          % (sc.get("up", 0), sc.get("range", 0), sc.get("down", 0),
             sc.get("unknown", 0)))
    print(f"  连续 up 最长 {idx['longest_up_days']} 天 / 连续 down 最长 "
          f"{idx['longest_down_days']} 天 / range 占比 {idx['range_share']*100:.1f}%")
    sent = stats["sentiment_counts"]
    if sent:
        print("  sentiment: " + " / ".join(f"{k}={v}" for k, v in sorted(sent.items()))
              + f"（eligible 天数 {stats['eligible_days']}）")
    else:
        print("  sentiment: 候选池未覆盖窗口（无数据）")

    print("\n== 2) 情绪周期（波峰-波谷轮数，5 日均线平滑）==")
    src = f"kpl {stats['limit_up_source_days']['kpl']} 天 / 共 {stats['limit_up_source_days']['total']} 天"
    print(f"  涨停家数（来源: {src}）: "
          f"n={stats['up_series_len']} 峰值={stats['up_cycles']['n_peaks']} "
          f"轮数={stats['up_cycles']['n_cycles']} "
          f"平均周期={stats['up_cycles']['mean_cycle_days']} 天 "
          f"max={stats['up_cycles']['max']} min={stats['up_cycles']['min']}")
    hc = stats["height_cycles"]
    print(f"  最高板（真实市场高度，池内 max_board_height）: n={hc['n']} 峰值={hc['n_peaks']} "
          f"轮数={hc['n_cycles']} max={hc['max']} min={hc['min']}")
    print(f"  涨停<30 天占比 {stats['ice_share']*100:.1f}% / "
          f"最高板>=7 共 {stats['boil_days']} 天")

    print("\n== 3) 月度指数收益（000001.SH）==")
    print(fmt_monthly(idx["monthly"]))
    print(f"  单月最高 {idx['max_monthly_ret']*100:+.1f}% / "
          f"连续负月最长 {idx['longest_neg_month']} 个月")

    print("\n== 4) 数据底库起点（扩窗可行性）==")
    for table, rec in stats["data_starts"].items():
        err = rec.get("error", "")
        print(f"  {table:<22} {rec['min'] or '-'} .. {rec['max'] or '-'}"
              + (f"  [{err}]" if err else ""))

    print("\n== 5) 典型市场特征清单（代理规则，非正式 regime 定义）==")
    for row in stats["features"]:
        print(f"  [{row['verdict']}] {row['feature']}: {row['proxy_rule']} "
              f"（命中: {row['hit_value']}）")
    for note in stats["pool_notes"]:
        print(f"  * {note}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="研究窗口市场特征覆盖审计（只读 0 写库）")
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--start-date", default="20250116")
    parser.add_argument("--end-date", default="20260728")
    parser.add_argument("--output", default=None,
                        help="JSON 报告路径（默认 reports/window_coverage_audit_*.json）")
    args = parser.parse_args()

    conn = _read_only_conn(args.database)
    try:
        stats = collect_stats(conn, args.start_date, args.end_date)
        stats["data_starts"] = probe_data_starts(conn)
        stats["features"] = check_features({
            "longest_up_days": stats["index"]["longest_up_days"],
            "longest_down_days": stats["index"]["longest_down_days"],
            "range_share": stats["index"]["range_share"],
            "max_monthly_ret": stats["index"]["max_monthly_ret"],
            "longest_neg_month": stats["index"]["longest_neg_month"],
            "max_limit_down_cnt": stats["max_limit_down_cnt"],
            "limit_down_source": stats["limit_down_source"],
            "max_limit_down_date": stats["max_limit_down_date"],
            "ice_share": stats["ice_share"],
            "boil_days": stats["boil_days"],
            "up_cycles": stats["up_cycles"]["n_cycles"],
        })
    finally:
        conn.close()

    print_report(stats)
    print(f"\n口径：market_state=上证20日动量(up≥2%/down≤-2%，同 s2_5)；"
          f"sentiment=冻结池 eligible 三分位；涨停家数优先 kpl tag=涨停；"
          f"只读 0 写库")

    output = args.output
    if output is None:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        output = str(PROJECT_ROOT / "reports" /
                     f"window_coverage_audit_{args.start_date}_{args.end_date}_{ts}.json")
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    Path(output).write_text(
        json.dumps(stats, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    import os
    os.chmod(output, 0o600)
    print(f"审计 JSON 已写：{output}")


if __name__ == "__main__":
    main()
