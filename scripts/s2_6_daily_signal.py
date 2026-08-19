"""S2-6 每日信号工具（只读）：A 线 T 收盘决策清单（复用 M6 冻结语义复刻）。

依据：docs/S2_6_FORWARD_DESIGN.md（S2-5 判定：A1 强结构线过 e1–e6，n=1126
+2.26%/PF 7.88/回撤 −12.4%；环境维度=增强项非必要条件）与
docs/S2_3DIM_FACTOR_DIAG.md（封单强×扩散≥3×首封早 为跨网格一致正方向）。

本工具与 m6_daily_signal 同源：直接复用其"冻结语义复刻"（事件/概念/行情/
指数层）与只读数据库装配，仅在选择层换成 A 线标记（不修改 M6 冻结工具）。

选择线（--selection）：
  a1  A1 强结构（判定线，默认）：封单强(当日 eligible 中位) × 题材扩散≥3
      × 首封早(≤111039.0)，全环境交易（无 M6 v2 空仓/过热空仓）
  a2  A2 = A1 × 题材领涨
  a3  A3 = A1 × 情绪热（当日 eligible 数 ≥ 20，冻结锚点）
  a4  A4 = A1 × 大盘 up
  b1  B1 = 弱市(down/range) × 扩散≥3 × L1 × 首封早 × 封单强（对照）

可成交 = eligible ∧ 非一字板（与 S2-5 门禁判定口径一致）；退出 = T+1 开盘卖
（已封口）。输出 s26/signals/T_YYYYMMDD.csv + s26/daily_log.csv（人工字段
留空待填）。数据库写入：0 行；只读事务。
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from m6_daily_signal import (  # noqa: E402（复用冻结语义复刻，不改 M6 工具）
    BOOL_COLUMNS as M6_BOOL_COLUMNS,
    SIGNAL_COLUMNS as M6_SIGNAL_COLUMNS,
    assemble_day_signal,
    concept_theme_features,
    event_rows_to_normalized,
    fmt,
    hash_series,
    load_concept_sources,
    load_day_prices,
    load_event_sources,
    load_position_features,
    load_sh_index,
    load_stock_basic,
    latest_trading_day,
    recent_trading_days,
    sh_cum20_single,
    to_float,
    write_signal_csv,
)
from board_ladder_v2 import board_streak_from_event  # noqa: E402
from limit_list_d_publication import (  # noqa: E402
    engine_for_database,
    require_read_only,
    validate_database_name,
)
from walk_forward import market_state  # noqa: E402
from walk_forward_s2 import load_contract as load_s2_contract  # noqa: E402

S2_CONTRACT = load_s2_contract()

FIRST_SEAL_MEDIAN = 111039.0  # S2_1 冻结中位（首封早），与 m6 is_sel_f4 同阈值
SENTIMENT_COLD_MAX = 11   # 当日 eligible 数 ≤11 → 冷（冻结锚点 20250116..20260728 q33）
SENTIMENT_HOT_MIN = 20    # 当日 eligible 数 ≥20 → 热（冻结锚点 q66=19，热= >19）

SELECTION_CHOICES = ("a1", "a2", "a3", "a4", "b1")

A_LINE_COLUMNS = [
    "seal_med", "sentiment",
    "is_a1", "is_a2", "is_a3", "is_a4", "is_b1",
]
SIGNAL_COLUMNS = [
    c for c in M6_SIGNAL_COLUMNS if c != "row_hash"
] + A_LINE_COLUMNS  # row_hash 由本工具统一在末尾生成
BOOL_COLUMNS = M6_BOOL_COLUMNS + ["is_a1", "is_a2", "is_a3", "is_a4", "is_b1"]
BUSINESS_KEYS = ["trade_date", "ts_code"]

DAILY_LOG_COLUMNS = [
    "trade_date", "selection", "pool", "eligible",
    "a1", "a2", "a3", "a4", "b1",
    "seal_med", "sentiment", "market_state", "market_state_up",
    "max_board_height", "fillable", "filled", "exited", "notes",
]


def sentiment_of(eligible_count: int) -> str:
    """当日情绪档（冻结锚点）：冷 ≤11，热 ≥20，其余 中。"""
    if eligible_count <= SENTIMENT_COLD_MAX:
        return "冷"
    if eligible_count >= SENTIMENT_HOT_MIN:
        return "热"
    return "中"


def add_a_line_markers(frame: pd.DataFrame) -> pd.DataFrame:
    """在 M6 信号帧上追加 A 线标记列（纯函数，可离线测试）。

    封单强 = limit_amount_ratio ≥ 当日 eligible 池中位数（seal_med）；
    首封早 = is_sel_f4（ll_first_time ≤ 111039.0，冻结中位）；
    情绪档 = 当日 eligible 数三分位锚点（冷≤11 / 热≥20 / 中）。
    is_signal 保留原值，由 apply_selection 按选择线覆盖。
    """
    frame = frame.copy()
    frame["seal_med"] = frame.loc[~frame["excluded"]].groupby(
        "trade_date")["limit_amount_ratio"].transform(
            lambda s: s.dropna().median())
    day_count = (~frame["excluded"]).groupby(
        frame["trade_date"]).transform("sum")
    frame["sentiment"] = day_count.map(sentiment_of)
    seal = frame["limit_amount_ratio"].notna() & frame["seal_med"].notna()
    seal_strong = seal & (frame["limit_amount_ratio"] >= frame["seal_med"])
    early = frame["is_sel_f4"].astype(bool)
    diff = frame["theme_diffusion_ge3"].astype(bool)
    eligible = ~frame["excluded"].astype(bool)
    frame["is_a1"] = eligible & seal_strong & diff & early
    frame["is_a2"] = frame["is_a1"] & frame["theme_leader"].astype(bool)
    frame["is_a3"] = frame["is_a1"] & (frame["sentiment"] == "热")
    frame["is_a4"] = frame["is_a1"] & (frame["market_state"] == "up")
    frame["is_b1"] = (
        eligible
        & frame["market_state"].isin(["down", "range"])
        & diff & (frame["layer"] == "L1") & early & seal_strong
    )
    return frame


def apply_selection(frame: pd.DataFrame, selection: str) -> pd.DataFrame:
    """按选择线覆盖 is_signal（可成交 = eligible ∧ 线 ∧ 非一字板）。"""
    frame = frame.copy()
    line_col = {
        "a1": "is_a1", "a2": "is_a2", "a3": "is_a3",
        "a4": "is_a4", "b1": "is_b1",
    }[selection]
    frame["is_signal"] = (
        ~frame["excluded"].astype(bool)
        & frame[line_col].astype(bool)
        & ~frame["one_word_t_open"].astype(bool)
    )
    return frame


def daily_log_row(
    trade_date: str, selection: str, frame: pd.DataFrame,
    market_state_value: str, max_board_height: int,
) -> dict[str, Any]:
    row: dict[str, Any] = {column: "" for column in DAILY_LOG_COLUMNS}
    row["trade_date"] = trade_date
    row["selection"] = selection
    row["pool"] = int(len(frame))
    row["eligible"] = int((~frame["excluded"]).sum())
    row["a1"] = int(frame["is_a1"].sum())
    row["a2"] = int(frame["is_a2"].sum())
    row["a3"] = int(frame["is_a3"].sum())
    row["a4"] = int(frame["is_a4"].sum())
    row["b1"] = int(frame["is_b1"].sum())
    row["seal_med"] = fmt(float(frame["seal_med"].dropna().iloc[0])) \
        if frame["seal_med"].notna().any() else ""
    row["sentiment"] = str(frame["sentiment"].iloc[0]) \
        if len(frame) else ""
    row["market_state"] = market_state_value
    row["market_state_up"] = int(market_state_value == "up")
    row["max_board_height"] = int(max_board_height)
    return row


def update_daily_log(log_path: Path, row: dict[str, Any]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    if log_path.exists():
        existing = pd.read_csv(log_path, dtype=str, keep_default_na=False)
        rows = [
            {column: str(existing.loc[idx, column]) if column in existing.columns else ""
             for column in DAILY_LOG_COLUMNS}
            for idx in existing.index
        ]
    rows = [r for r in rows if r["trade_date"] != row["trade_date"]]
    rows.append({column: str(row[column]) for column in DAILY_LOG_COLUMNS})
    rows.sort(key=lambda r: (r["trade_date"], r["selection"]))
    pd.DataFrame(rows, columns=DAILY_LOG_COLUMNS).to_csv(log_path, index=False)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="只读生成 S2-6 A 线每日信号清单（T 收盘决策）；不写库"
    )
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--date", help="信号日 T（YYYYMMDD）；默认最新交易日")
    parser.add_argument("--output-dir", type=Path,
                        default=PROJECT_ROOT / "s26" / "signals")
    parser.add_argument("--log-path", type=Path,
                        default=PROJECT_ROOT / "s26" / "daily_log.csv")
    parser.add_argument("--selection", choices=SELECTION_CHOICES,
                        default="a1",
                        help="S2-6 A 线选择线（默认 a1=强结构判定线）")
    args = parser.parse_args()
    database_name = validate_database_name(args.database)

    engine = engine_for_database(database_name)
    with engine.connect() as conn:
        transaction = conn.begin()
        actual_database, database_user = require_read_only(conn)
        if actual_database != database_name:
            raise RuntimeError("实际数据库与信号工具目标不一致")
        trade_date = args.date or latest_trading_day(conn)
        days_desc = recent_trading_days(conn, trade_date, 21)
        if not days_desc or days_desc[0] != trade_date:
            raise RuntimeError(f"{trade_date} 不是 daily_price 中的交易日")
        days = list(reversed(days_desc))
        prev_date = days[-2] if len(days) > 1 else None
        if prev_date is None:
            raise RuntimeError(f"{trade_date} 没有前序交易日，无法计算晋级率")

        from kpl_substitute_preview import (
            preview_note,
            preview_required,
            substitute_day_artifacts,
        )
        preview = preview_required(conn, trade_date)
        if preview:
            # kpl 缺席 → 替代口径预览预案（方案 A：T 晚出策略，9:25 复核）
            artifacts = substitute_day_artifacts(
                conn, trade_date, days, prev_date, selection="main",
            )
            frame = artifacts["frame"]
            market_state_value = artifacts["market_state_value"]
            frame = add_a_line_markers(frame)
            frame = apply_selection(frame, args.selection)
        else:
            event_source = load_event_sources(conn, prev_date, trade_date)
            events = event_rows_to_normalized(event_source)
            day_events = events[events["trade_date"] == trade_date].copy()
            prev_events = events[events["trade_date"] == prev_date].copy()
            if day_events.empty:
                raise RuntimeError(f"事件层在 {trade_date} 无数据")

            prev_first_board_codes = set(
                str(code) for code in
                prev_events.loc[
                    (prev_events["event_type"] == "U")
                    & (pd.to_numeric(
                        prev_events["ll_limit_times"], errors="coerce") == 1),
                    "ts_code",
                ]
            )
            day_prices = load_day_prices(conn, trade_date)
            if day_prices.empty:
                raise RuntimeError(f"daily_price 在 {trade_date} 无数据")
            promotion_count = 0
            if prev_first_board_codes:
                prev_df = day_prices[
                    day_prices["ts_code"].isin(prev_first_board_codes)
                ]
                promotion_count = int((prev_df["limit_times"] >= 2).sum())

            concept_frame, event_frame = load_concept_sources(
                conn, trade_date)
            basic_info = load_stock_basic(conn)
            sh_index = load_sh_index(conn, days)
            sh_map = {
                str(row.trade_date): to_float(row.pct_chg)
                for row in sh_index.itertuples(index=False)
            }
            cum20 = sh_cum20_single(sh_map, days)
            market_state_value = market_state(cum20, S2_CONTRACT)
            sh_index_pct = sh_map.get(trade_date)

            candidate_keys: set[tuple[str, str]] = set()
            dp_index = day_prices.set_index("ts_code").index
            for _, event in day_events[
                    day_events["event_type"] == "U"].iterrows():
                streak = board_streak_from_event(event)
                if streak is None or pd.isna(streak) or int(streak) > 4:
                    continue
                ts_code = str(event["ts_code"])
                if ts_code in dp_index:
                    candidate_keys.add((trade_date, ts_code))

            theme_leader_map, csd_group = concept_theme_features(
                concept_frame, event_frame, candidate_keys
            )
            position_map = load_position_features(
                conn, trade_date, [code for _, code in candidate_keys]
            )
            frame = assemble_day_signal(
                day_events, prev_first_board_codes, promotion_count,
                theme_leader_map, csd_group, day_prices, basic_info,
                sh_index_pct, market_state_value, selection="main",
                position_map=position_map,
            )
            frame = add_a_line_markers(frame)
            frame = apply_selection(frame, args.selection)
            frame["preview"] = 0
        for column in BOOL_COLUMNS:
            frame[column] = frame[column].astype(bool)
        frame["row_hash"] = hash_series(
            frame, [c for c in SIGNAL_COLUMNS if c != "row_hash"]
        )
        frame = frame[SIGNAL_COLUMNS + ["row_hash"]]
        # 规范化导出：CSV 单元格 = 哈希 token（fmt），保证哈希可复算
        export = pd.DataFrame(
            {column: [fmt(value) for value in frame[column]]
             for column in frame.columns}
        )
        read_only = str(conn.execute(
            text("SHOW transaction_read_only")
        ).scalar_one())
        transaction.rollback()

    if read_only != "on":
        raise RuntimeError("信号工具必须运行在只读事务中")

    out_path = write_signal_csv(export, args.output_dir, trade_date)
    max_board_height = int(frame["max_board_height"].iloc[0])
    log_row = daily_log_row(
        trade_date, args.selection, frame, market_state_value, max_board_height
    )
    if preview:
        log_row["notes"] = preview_note()
    update_daily_log(args.log_path, log_row)

    tag = "预览" if preview else "正式"
    print(f"S2-6 每日信号（{trade_date}，{args.selection}，{tag}）完成：{out_path}")
    if preview:
        print(f"  ⚠️ kpl_list 缺席：替代口径预览预案，待 9:25 完整口径复核；"
              f"预览≠下单依据")
    print(f"  pool={len(frame)} / eligible={int((~frame['excluded']).sum())} / "
          f"a1={int(frame['is_a1'].sum())} a2={int(frame['is_a2'].sum())} "
          f"a3={int(frame['is_a3'].sum())} a4={int(frame['is_a4'].sum())} "
          f"b1={int(frame['is_b1'].sum())} / signals={int(frame['is_signal'].sum())}")
    print(f"  sentiment={frame['sentiment'].iloc[0]} / "
          f"market_state={market_state_value} / max_board_height={max_board_height}")
    print(f"  数据库写入：0 行 / transaction_read_only={read_only}")


if __name__ == "__main__":
    main()
