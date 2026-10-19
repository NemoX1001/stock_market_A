"""kpl_list 缺席替代口径：预览预案装配（方案 A，只读库）。

背景：kpl_list（开盘啦涨停池）在 T 日晚经常缺席、次日 9:25 前后才补发，
导致"T 收盘后无法产出当日策略"。用户拍板方案 A（2026-08-19）：
  替代口径在 kpl 缺席时出"预览"信号（标注待 9:25 复核）；
  9:25 完整口径到达后重跑即覆盖为正式信号；实际下单永远以完整口径为准，
  预览≠下单依据。

本模块复用 crossval_kpl_substitute 的 v3 替代口径（run-window NTM 规则 +
日线 is_limit 全市场补齐 has_u，与对拍验证逐字同源），提供：
  kpl_day_row_count(conn, trade_date) -> int
  preview_required(conn, trade_date) -> bool
  substitute_day_artifacts(conn, trade_date, days, prev_date, *,
                           selection="main") -> dict
      —— 单日替代口径完整装配产物（M6 基础信号帧 + 概念/事件事实 + 派生
          上下文），供 m6_daily_signal / s2_6_daily_signal /
          s2_7_daily_signal 三线信号生成器与验收器复用。

数据库写入：0 行；只读事务。本模块被信号工具延迟导入（避免循环依赖）。
"""
from __future__ import annotations

from typing import Any

import pandas as pd
from sqlalchemy import text

from m6_daily_signal import (  # noqa: E402
    SIGNAL_COLUMNS,
    hash_series,
    assemble_day_signal,
    concept_theme_features,
    event_rows_to_normalized,
    load_concept_sources,
    load_day_prices,
    load_event_sources,
    load_position_features,
    load_sh_index,
    load_stock_basic,
    recent_trading_days,
    sh_cum20_single,
    to_float,
)
from walk_forward import market_state  # noqa: E402
from walk_forward_s2 import load_contract as load_s2_contract  # noqa: E402

from board_ladder_v2 import board_streak_from_event  # noqa: E402
from crossval_kpl_substitute import (  # noqa: E402
    apply_kpl_absent_overrides,
    build_substitute_event_source,
    dp_is_limit_codes,
    load_last_gap,
    load_limit_pattern,
    load_trailing_limit_counts,
    substitute_event_frame,
)

S2_CONTRACT = load_s2_contract()
KPL_STREAK_WINDOW = 13  # 与 crossval_kpl_substitute 冻结窗口一致


def kpl_day_row_count(conn: Any, trade_date: str) -> int:
    """raw_kpl_list 在 trade_date 的行数（0 = kpl 缺席）。"""
    return int(conn.execute(text(
        "SELECT count(*) FROM raw_kpl_list WHERE trade_date = :d"
    ), {"d": trade_date}).scalar_one())


def preview_required(conn: Any, trade_date: str) -> bool:
    """kpl 缺席且 limit_list_d 在当日在场 → 应走预览（替代口径）。

    kpl 缺席但 limit_list_d 也缺席 = 真实数据缺口，不得用替代口径兜底
    （替代口径的事件源正是 limit_list_d）。
    """
    if kpl_day_row_count(conn, trade_date) > 0:
        return False
    return int(conn.execute(text(
        "SELECT count(*) FROM raw_limit_list_d WHERE trade_date = :d"
    ), {"d": trade_date}).scalar_one()) > 0


def substitute_day_artifacts(
    conn: Any, trade_date: str, days: list[str], prev_date: str,
    *, selection: str = "main",
) -> dict[str, Any]:
    """替代口径单日完整装配产物（与 crossval run_window 单日逻辑同源）。

    返回键：
      frame                M6 基础信号帧（selection 已应用，含 preview 列=1）
      day_events           T 日替代规范化 U/D/Z 事件行（source_gap 已降级）
      prev_events          T-1 日替代规范化事件行
      concept_frame        T 日题材成分（raw_kpl_concept_cons，原样）
      event_frame          T 日替代概念事件事实（limit_list_d 重建 + dp 补齐）
      concept_frame_prev   T-1 日题材成分
      event_frame_prev     T-1 日替代概念事件事实
      prev_first_board_codes / promotion_count / candidate_keys /
      theme_leader_map / csd_group / position_map / day_prices /
      market_state_value / sh_index_pct
    """
    trade_days = [str(day) for day in conn.execute(text(
        "SELECT DISTINCT trade_date FROM daily_price "
        "WHERE trade_date <= :end ORDER BY trade_date"
    ), {"end": trade_date}).scalars().all()]
    if trade_date not in trade_days:
        raise RuntimeError(f"{trade_date} 不是 daily_price 中的交易日")
    pos = trade_days.index(trade_date)
    if pos == 0:
        raise RuntimeError(f"{trade_date} 没有前序交易日，无法计算晋级率")
    prev_date = trade_days[pos - 1]

    day_prices = load_day_prices(conn, trade_date)
    if day_prices.empty:
        raise RuntimeError(f"daily_price 在 {trade_date} 无数据")
    dp_lt_map = {
        str(code): _pos_int(limit_times)
        for code, limit_times in zip(
            day_prices["ts_code"], day_prices["limit_times"])
    }
    source = load_event_sources(conn, prev_date, trade_date)
    u_codes = [
        str(code) for code in
        source.loc[source["ll_limit"].eq("U"), "ts_code"]
    ]
    window_days = trade_days[max(0, pos - KPL_STREAK_WINDOW + 1):pos + 1]
    map_codes = sorted(set(u_codes) | set(dp_is_limit_codes(day_prices)))
    trailing_map = load_trailing_limit_counts(
        conn, trade_date, map_codes, window_days)
    gap_map = load_last_gap(conn, trade_date, map_codes, window_days)
    pattern_map = load_limit_pattern(
        conn, trade_date, map_codes, window_days)
    sub_source = build_substitute_event_source(
        source, dp_lt_map, trailing_map, gap_map,
        ntm_gap_max=None, ntm_protect_streak=False, ntm_mode="run-window",
        pattern_map=pattern_map,
        dp_is_limit_codes=set(dp_is_limit_codes(day_prices)),
    )
    sub_events = apply_kpl_absent_overrides(
        event_rows_to_normalized(sub_source))
    day_events = sub_events[sub_events["trade_date"] == trade_date].copy()
    prev_events = sub_events[sub_events["trade_date"] == prev_date].copy()

    prev_day_prices = load_day_prices(conn, prev_date)
    prev_u_codes = [
        str(code) for code in
        source.loc[
            (source["trade_date"] == prev_date)
            & source["ll_limit"].eq("U"), "ts_code"
        ]
    ]
    prev_window_days = trade_days[max(0, pos - KPL_STREAK_WINDOW):pos]
    prev_map_codes = sorted(
        set(prev_u_codes) | set(dp_is_limit_codes(prev_day_prices)))
    prev_dp_lt_map = {
        str(code): _pos_int(limit_times)
        for code, limit_times in zip(
            prev_day_prices["ts_code"], prev_day_prices["limit_times"])
    }
    prev_trailing_map = load_trailing_limit_counts(
        conn, prev_date, prev_map_codes, prev_window_days)
    prev_gap_map = load_last_gap(
        conn, prev_date, prev_map_codes, prev_window_days)
    prev_pattern_map = load_limit_pattern(
        conn, prev_date, prev_map_codes, prev_window_days)
    sub_event_frame = substitute_event_frame(
        sub_source,
        day_prices=day_prices,
        dp_limit_times_map=dp_lt_map,
        trailing_count_map=trailing_map,
        last_gap_map=gap_map,
        ntm_gap_max=None,
        ntm_protect_streak=False,
        ntm_mode="run-window",
        pattern_map=pattern_map,
        fill_has_u_from_dp=True,
        trade_date=trade_date,
    )
    prev_sub_event_frame = substitute_event_frame(
        sub_source[sub_source["trade_date"] == prev_date],
        day_prices=prev_day_prices,
        dp_limit_times_map=prev_dp_lt_map,
        trailing_count_map=prev_trailing_map,
        last_gap_map=prev_gap_map,
        ntm_gap_max=None,
        ntm_protect_streak=False,
        ntm_mode="run-window",
        pattern_map=prev_pattern_map,
        fill_has_u_from_dp=True,
        trade_date=prev_date,
    )
    concept_frame, _ = load_concept_sources(conn, trade_date)
    concept_frame_prev, _ = load_concept_sources(conn, prev_date)
    basic_info = load_stock_basic(conn)
    sh_index = load_sh_index(conn, days)
    sh_map = {
        str(row.trade_date): to_float(row.pct_chg)
        for row in sh_index.itertuples(index=False)
    }
    cum20 = sh_cum20_single(sh_map, days)
    market_state_value = market_state(cum20, S2_CONTRACT)
    sh_index_pct = sh_map.get(trade_date)

    prev_first_board_codes = set(
        str(code) for code in
        prev_events.loc[
            (prev_events["event_type"] == "U")
            & (pd.to_numeric(prev_events["ll_limit_times"], errors="coerce") == 1),
            "ts_code",
        ]
    )
    promotion_count = 0
    if prev_first_board_codes:
        prev_df = day_prices[
            day_prices["ts_code"].isin(prev_first_board_codes)
        ]
        promotion_count = int((prev_df["limit_times"] >= 2).sum())

    candidate_keys: set[tuple[str, str]] = set()
    dp_index = day_prices.set_index("ts_code").index
    for _, event in day_events[day_events["event_type"] == "U"].iterrows():
        streak = board_streak_from_event(event)
        if streak is None or pd.isna(streak) or int(streak) > 4:
            continue
        ts_code = str(event["ts_code"])
        if ts_code in dp_index:
            candidate_keys.add((trade_date, ts_code))

    theme_leader_map, csd_group = concept_theme_features(
        concept_frame, sub_event_frame, candidate_keys
    )
    position_map = load_position_features(
        conn, trade_date, [code for _, code in candidate_keys]
    )
    frame = assemble_day_signal(
        day_events, prev_first_board_codes, promotion_count,
        theme_leader_map, csd_group, day_prices, basic_info,
        sh_index_pct, market_state_value, selection=selection,
        position_map=position_map,
    )
    frame = mark_preview(frame)
    return {
        "frame": frame,
        "day_events": day_events,
        "prev_events": prev_events,
        "concept_frame": concept_frame,
        "event_frame": sub_event_frame,
        "concept_frame_prev": concept_frame_prev,
        "event_frame_prev": prev_sub_event_frame,
        "prev_first_board_codes": prev_first_board_codes,
        "promotion_count": promotion_count,
        "candidate_keys": candidate_keys,
        "theme_leader_map": theme_leader_map,
        "csd_group": csd_group,
        "position_map": position_map,
        "day_prices": day_prices,
        "market_state_value": market_state_value,
        "sh_index_pct": sh_index_pct,
    }


def mark_preview(frame: pd.DataFrame) -> pd.DataFrame:
    """Finalize the quality flag before hashing the exported M6 rows."""
    result = frame.copy()
    result["preview"] = 1
    result["row_hash"] = hash_series(
        result, [c for c in SIGNAL_COLUMNS if c != "row_hash"]
    )
    return result


def _pos_int(value: Any) -> int | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number >= 1 and float(number).is_integer():
        return int(number)
    return None


def preview_note() -> str:
    """预览备注文案（信号 CSV / daily_log / Excel / 速览卡共用）。"""
    return "kpl缺席预览：待9:25完整口径复核，预览≠下单依据"


def ensure_preview_column(frame: pd.DataFrame) -> pd.DataFrame:
    """确保信号帧含 preview 列（完整口径=0，替代口径=1；布尔）。"""
    out = frame.copy()
    if "preview" not in out.columns:
        out["preview"] = 0
    out["preview"] = out["preview"].fillna(0).astype(bool)
    return out
