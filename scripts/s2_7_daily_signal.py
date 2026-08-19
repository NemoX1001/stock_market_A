"""S2-7 每日信号工具（只读）：BC1 线 T 收盘决策清单。

BC1 = A1 × B_SHARE × C_LG_NEG：
  A1     封单强(当日 eligible 中位) × 题材扩散≥3 × 首封早(≤111039.0)
  B_SHARE 领涨题材 u_market_share 日变化 ≥ 冻结阈值 0.0161
  C_LG_NEG 大单净卖压（buy_lg_amount−sell_lg_amount）/总和 ≤ 0

买点/卖出沿用封口口径：T 日 up_limit 排队买 → T+1 开盘卖，20bp；一字板不可买。
候选层=board_ladder v2 单日复刻；全环境交易（无 M6 空仓/过热空仓）。
数据库写入 0 行，只读事务。
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from typing import Any, Mapping

import pandas as pd
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from m6_daily_signal import (  # noqa: E402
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
from s2_6_daily_signal import (  # noqa: E402
    A_LINE_COLUMNS,
    add_a_line_markers,
)
from board_ladder_v2 import board_streak_from_event  # noqa: E402
from kpl_concept_research import (  # noqa: E402
    concept_day_metrics,
    stock_event_day,
)
from limit_list_d_publication import (  # noqa: E402
    engine_for_database,
    require_read_only,
    validate_database_name,
)
from walk_forward import market_state  # noqa: E402
from walk_forward_s2 import load_contract as load_s2_contract  # noqa: E402

S2_CONTRACT = load_s2_contract()

B_SHARE_THRESHOLD = 0.0161  # 全候选 theme_lead_share_delta median（20250116..20260728）

BC1_COLUMNS = ["theme_lead_share_delta", "lg_imb", "is_bc1"]
SIGNAL_COLUMNS = [
    c for c in M6_SIGNAL_COLUMNS if c != "row_hash"
] + A_LINE_COLUMNS + BC1_COLUMNS
BOOL_COLUMNS = M6_BOOL_COLUMNS + ["is_a1", "is_a2", "is_a3", "is_a4", "is_b1", "is_bc1"]
BUSINESS_KEYS = ["trade_date", "ts_code"]

DAILY_LOG_COLUMNS = [
    "trade_date", "selection", "pool", "eligible",
    "a1", "bc1", "seal_med", "sentiment", "market_state",
    "market_state_up", "max_board_height", "b_share_threshold",
    "fillable", "filled", "exited", "notes",
]


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def concept_share_delta_map(
    concept_frame: pd.DataFrame,
    event_frame: pd.DataFrame,
    concept_frame_prev: pd.DataFrame,
    event_frame_prev: pd.DataFrame,
) -> dict[tuple[str, str], float | None]:
    """按股票-日选择 hot_num 最大题材，返回其 u_market_share 的日变化。"""
    current_day = concept_day_metrics(concept_frame, stock_event_day(event_frame))
    prev_day = concept_day_metrics(concept_frame_prev, stock_event_day(event_frame_prev))
    share_now = current_day.set_index("concept_code")["u_market_share"].to_dict()
    share_prev = prev_day.set_index("concept_code")["u_market_share"].to_dict()
    out: dict[tuple[str, str], float | None] = {}
    for stock, group in concept_frame.groupby("con_code", sort=False):
        if group.empty:
            continue
        group = group.copy()
        group["hot_num"] = pd.to_numeric(group["hot_num"], errors="coerce")
        lead = group.sort_values("hot_num", ascending=False,
                                 na_position="last").iloc[0]
        concept_code = str(lead["ts_code"])
        now = to_float(share_now.get(concept_code))
        prev = to_float(share_prev.get(concept_code))
        date = str(group.iloc[0]["trade_date"])
        if now is not None and prev is not None:
            out[(date, str(stock))] = round(now - prev, 8)
        else:
            out[(date, str(stock))] = None
    return out


def load_lg_imbalance(conn: Any, trade_date: str,
                      codes: list[str]) -> dict[str, float | None]:
    codes = [str(code) for code in codes]
    if not codes:
        return {}
    rows = conn.execute(text("""
        SELECT ts_code, buy_lg_amount, sell_lg_amount
        FROM stock_moneyflow
        WHERE trade_date = :date AND ts_code = ANY(:codes)
    """), {"date": trade_date, "codes": codes}).fetchall()
    out: dict[str, float | None] = {}
    for row in rows:
        buy = to_float(row.buy_lg_amount)
        sell = to_float(row.sell_lg_amount)
        buy = buy if buy is not None else 0.0
        sell = sell if sell is not None else 0.0
        denom = buy + sell
        out[str(row.ts_code)] = round((buy - sell) / denom, 8) if denom else None
    return out


def bc1_mask(a1: pd.Series, share_delta: pd.Series, lg_imb: pd.Series) -> pd.Series:
    share_ok = share_delta.notna() & (share_delta >= B_SHARE_THRESHOLD)
    lg_ok = lg_imb.notna() & (lg_imb <= 0)
    return a1.astype(bool) & share_ok & lg_ok


def add_bc1_markers(
    frame: pd.DataFrame,
    share_delta_map: Mapping[tuple[str, str], float | None],
    lg_imb_map: Mapping[str, float | None],
) -> pd.DataFrame:
    """在 M6 信号帧上追加 A 线标记 + BC1 标记（纯函数，可离线测试）。"""
    frame = add_a_line_markers(frame)
    frame["theme_lead_share_delta"] = [
        share_delta_map.get((str(r.trade_date), str(r.ts_code)))
        for r in frame.itertuples(index=False)
    ]
    frame["lg_imb"] = [lg_imb_map.get(str(r.ts_code))
                       for r in frame.itertuples(index=False)]
    frame["is_bc1"] = bc1_mask(
        frame["is_a1"], frame["theme_lead_share_delta"], frame["lg_imb"]
    )
    return frame


def apply_selection_bc1(frame: pd.DataFrame) -> pd.DataFrame:
    frame = frame.copy()
    frame["is_signal"] = (
        ~frame["excluded"].astype(bool)
        & frame["is_bc1"].astype(bool)
        & ~frame["one_word_t_open"].astype(bool)
    )
    return frame


def daily_log_row(
    trade_date: str, frame: pd.DataFrame, market_state_value: str,
    max_board_height: int,
) -> dict[str, Any]:
    row: dict[str, Any] = {column: "" for column in DAILY_LOG_COLUMNS}
    row["trade_date"] = trade_date
    row["selection"] = "bc1"
    row["pool"] = int(len(frame))
    row["eligible"] = int((~frame["excluded"]).sum())
    row["a1"] = int(frame["is_a1"].sum())
    row["bc1"] = int(frame["is_bc1"].sum())
    row["seal_med"] = fmt(float(frame["seal_med"].dropna().iloc[0])) \
        if frame["seal_med"].notna().any() else ""
    row["sentiment"] = str(frame["sentiment"].iloc[0]) if len(frame) else ""
    row["market_state"] = market_state_value
    row["market_state_up"] = int(market_state_value == "up")
    row["max_board_height"] = int(max_board_height)
    row["b_share_threshold"] = fmt(B_SHARE_THRESHOLD)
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
        description="只读生成 S2-7 BC1 线每日信号清单（T 收盘决策）；不写库"
    )
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--date", help="信号日 T（YYYYMMDD）；默认最新交易日")
    parser.add_argument("--output-dir", type=Path,
                        default=PROJECT_ROOT / "s27" / "signals")
    parser.add_argument("--log-path", type=Path,
                        default=PROJECT_ROOT / "s27" / "daily_log.csv")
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
            raise RuntimeError(f"{trade_date} 没有前序交易日，无法计算 B 特征")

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
            concept_frame = artifacts["concept_frame"]
            event_frame = artifacts["event_frame"]
            concept_frame_prev = artifacts["concept_frame_prev"]
            event_frame_prev = artifacts["event_frame_prev"]
            candidate_keys = artifacts["candidate_keys"]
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
            concept_frame_prev, event_frame_prev = load_concept_sources(
                conn, prev_date)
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
            frame["preview"] = 0
        share_delta_map = concept_share_delta_map(
            concept_frame, event_frame, concept_frame_prev, event_frame_prev
        )
        lg_imb_map = load_lg_imbalance(
            conn, trade_date, [code for _, code in candidate_keys]
        )
        frame = add_bc1_markers(frame, share_delta_map, lg_imb_map)
        frame = apply_selection_bc1(frame)
        for column in BOOL_COLUMNS:
            frame[column] = frame[column].astype(bool)
        frame["row_hash"] = hash_series(
            frame, [c for c in SIGNAL_COLUMNS if c != "row_hash"]
        )
        frame = frame[SIGNAL_COLUMNS + ["row_hash"]]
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
        trade_date, frame, market_state_value, max_board_height
    )
    if preview:
        log_row["notes"] = preview_note()
    update_daily_log(args.log_path, log_row)

    tag = "预览" if preview else "正式"
    print(f"S2-7 每日信号（{trade_date}，bc1，{tag}）完成：{out_path}")
    if preview:
        print(f"  ⚠️ kpl_list 缺席：替代口径预览预案，待 9:25 完整口径复核；"
              f"预览≠下单依据")
    print(f"  pool={len(frame)} / eligible={int((~frame['excluded']).sum())} / "
          f"a1={int(frame['is_a1'].sum())} / bc1={int(frame['is_bc1'].sum())} / "
          f"signals={int(frame['is_signal'].sum())}")
    print(f"  market_state={market_state_value} / max_board_height={max_board_height}")
    print(f"  数据库写入：0 行 / transaction_read_only={read_only}")


if __name__ == "__main__":
    main()
