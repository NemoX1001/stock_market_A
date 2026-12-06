"""S2-6 每日信号工具独立验收（只读，不写库）。

对 s26/signals/T_YYYYMMDD.csv 做独立复核：
1. 契约检查：列序（M6 信号列 + A 线列 + row_hash）、业务键唯一、
   row_hash 格式与复算一致（按 --selection 语义重算 is_signal）；
2. 数据库重算：以同一批只读表 + 冻结上游计算独立组装重算，逐行比对
   excluded / exclude_reasons / theme_leader / layer / board_streak /
   up_limit / one_word_t_open / overheat / market_state / market_state_up /
   seal_med / sentiment / is_a1..is_b1 / is_signal；
3. 信号语义：
   - is_a1 == eligible & 封单强(limit_amount_ratio>=seal_med) & 扩散≥3 & 首封早
   - is_a2 == is_a1 & 题材领涨；is_a3 == is_a1 & 情绪热；is_a4 == is_a1 & up
   - is_b1 == eligible & down/range & 扩散≥3 & L1 & 首封早 & 封单强
   - is_signal == eligible & 选择线 & 非一字板（--selection 对应线）
数据库写入：0 行；只读事务。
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

from limit_list_d_publication import (  # noqa: E402
    engine_for_database,
    require_read_only,
    validate_database_name,
)
from board_ladder_v2 import board_streak_from_event  # noqa: E402
from m6_daily_signal import (  # noqa: E402
    assemble_day_signal,
    concept_theme_features,
    event_rows_to_normalized,
    fmt,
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
from s2_6_daily_signal import (  # noqa: E402
    BOOL_COLUMNS,
    BUSINESS_KEYS,
    SIGNAL_COLUMNS,
    SELECTION_CHOICES,
    add_a_line_markers,
    apply_selection,
    sentiment_of,
)
from walk_forward import market_state  # noqa: E402
from walk_forward_s2 import load_contract as load_s2_contract  # noqa: E402

S2_CONTRACT = load_s2_contract()

RECOMPARE_COLUMNS = [
    "excluded", "exclude_reasons", "theme_leader", "layer", "board_streak",
    "up_limit", "one_word_t_open", "overheat", "market_state",
    "market_state_up", "seal_med", "sentiment",
    "is_a1", "is_a2", "is_a3", "is_a4", "is_b1", "is_signal",
]


def rebuild_row_hash(
    frame: pd.DataFrame, columns: list[str] | None = None,
) -> pd.Series:
    if columns is None:
        columns = [c for c in SIGNAL_COLUMNS if c != "row_hash"]
        if "preview" not in frame.columns:
            columns = [c for c in columns if c != "preview"]
    text_frame = frame[columns].astype(object)
    return text_frame.apply(
        lambda row: "|".join(fmt(v) for v in row), axis=1
    ).map(lambda value: hashlib.sha256(value.encode("utf-8")).hexdigest())


def check_schema(frame: pd.DataFrame) -> None:
    expected = SIGNAL_COLUMNS + ["row_hash"]
    had_preview = "preview" in frame.columns
    no_preview = [c for c in expected if c != "preview"]
    if list(frame.columns) == no_preview:
        frame["preview"] = 0
        frame = frame[expected]
    if list(frame.columns) != expected:
        raise RuntimeError("信号 CSV 列序与契约不一致（S2-6 A 线契约）")
    keys = list(zip(*(frame[column] for column in BUSINESS_KEYS)))
    if len(keys) != len(set(keys)):
        raise RuntimeError("信号 CSV 业务键不唯一")
    if not bool(frame["row_hash"].str.fullmatch(r"[0-9a-f]{64}").all()):
        raise RuntimeError("信号 CSV 行哈希格式不合规")
    hash_columns = [c for c in SIGNAL_COLUMNS if c != "row_hash"]
    if not had_preview:
        hash_columns = [c for c in hash_columns if c != "preview"]
    rebuilt = rebuild_row_hash(frame, hash_columns)
    if not (rebuilt == frame["row_hash"]).all():
        raise RuntimeError("信号 CSV 行哈希复算不一致")
    for column in BOOL_COLUMNS:
        if not set(frame[column].dropna().unique()).issubset({True, False}):
            raise RuntimeError(f"信号 CSV 布尔列 {column} 含非布尔值")


def csv_token(value: Any) -> str:
    """CSV 单元格 → 类型化 → 哈希 token（与工具 fmt 一致）。"""
    if value is None or (isinstance(value, str) and value == ""):
        return ""
    if isinstance(value, str) and value in ("True", "False", "1", "0"):
        return fmt(value in ("True", "1"))
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return value
    return fmt(value)


def check_semantics(frame: pd.DataFrame, selection: str) -> None:
    eligible = ~frame["excluded"].astype(bool)
    frame = frame.copy()
    frame["limit_amount_ratio"] = pd.to_numeric(
        frame["limit_amount_ratio"], errors="coerce")
    frame["seal_med"] = pd.to_numeric(frame["seal_med"], errors="coerce")
    seal = frame["limit_amount_ratio"].notna() & frame["seal_med"].notna()
    seal_strong = seal & (frame["limit_amount_ratio"] >= frame["seal_med"])
    early = frame["is_sel_f4"].astype(bool)
    diff = frame["theme_diffusion_ge3"].astype(bool)
    expect_a1 = eligible & seal_strong & diff & early
    if not (expect_a1 == frame["is_a1"].astype(bool)).all():
        raise RuntimeError("is_a1 语义不合规")
    if not ((frame["is_a1"].astype(bool) & frame["theme_leader"].astype(bool))
            == frame["is_a2"].astype(bool)).all():
        raise RuntimeError("is_a2 语义不合规")
    if not ((frame["is_a1"].astype(bool) & (frame["sentiment"] == "热"))
            == frame["is_a3"].astype(bool)).all():
        raise RuntimeError("is_a3 语义不合规")
    if not ((frame["is_a1"].astype(bool) & (frame["market_state"] == "up"))
            == frame["is_a4"].astype(bool)).all():
        raise RuntimeError("is_a4 语义不合规")
    expect_b1 = (
        eligible & frame["market_state"].isin(["down", "range"])
        & diff & (frame["layer"] == "L1") & early & seal_strong
    )
    if not (expect_b1 == frame["is_b1"].astype(bool)).all():
        raise RuntimeError("is_b1 语义不合规")
    line_col = {
        "a1": "is_a1", "a2": "is_a2", "a3": "is_a3",
        "a4": "is_a4", "b1": "is_b1",
    }[selection]
    expect_signal = (
        eligible & frame[line_col].astype(bool)
        & ~frame["one_word_t_open"].astype(bool)
    )
    if not (expect_signal == frame["is_signal"].astype(bool)).all():
        raise RuntimeError("is_signal 语义不合规（非 eligible&线&非一字板）")
    day_count = eligible.groupby(frame["trade_date"]).transform("sum")
    expect_sent = day_count.map(sentiment_of)
    if not (expect_sent == frame["sentiment"]).all():
        raise RuntimeError("sentiment 语义不合规（冻结锚点 冷≤11/热≥20）")


def recompute_frame(
    conn: Any, trade_date: str, selection: str,
    use_substitute: bool = False,
    identity_map=None,
) -> pd.DataFrame:
    days_desc = recent_trading_days(conn, trade_date, 21)
    if not days_desc or days_desc[0] != trade_date:
        raise RuntimeError(f"{trade_date} 不是 daily_price 中的交易日")
    days = list(reversed(days_desc))
    prev_date = days[-2]
    if use_substitute:
        if identity_map is not None:
            raise ValueError("historical identity replay requires complete event inputs")
        from kpl_substitute_preview import substitute_day_artifacts
        frame = substitute_day_artifacts(
            conn, trade_date, days, prev_date, selection="main",
        )["frame"]
        frame = add_a_line_markers(frame)
        frame = apply_selection(frame, selection)
        for column in BOOL_COLUMNS:
            frame[column] = frame[column].astype(bool)
        return frame
    event_source = load_event_sources(conn, prev_date, trade_date)
    events = event_rows_to_normalized(event_source)
    day_events = events[events["trade_date"] == trade_date].copy()
    prev_events = events[events["trade_date"] == prev_date].copy()
    prev_first_board_codes = set(
        str(code) for code in
        prev_events.loc[
            (prev_events["event_type"] == "U")
            & (pd.to_numeric(prev_events["ll_limit_times"], errors="coerce") == 1),
            "ts_code",
        ]
    )
    day_prices = load_day_prices(conn, trade_date)
    promotion_count = 0
    if prev_first_board_codes:
        prev_df = day_prices[day_prices["ts_code"].isin(prev_first_board_codes)]
        promotion_count = int((prev_df["limit_times"] >= 2).sum())
    concept_frame, event_frame = load_concept_sources(conn, trade_date)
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
    for _, event in day_events[day_events["event_type"] == "U"].iterrows():
        streak = board_streak_from_event(event)
        if streak is None or pd.isna(streak) or int(streak) > 4:
            continue
        if str(event["ts_code"]) in dp_index:
            candidate_keys.add((trade_date, str(event["ts_code"])))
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
        position_map=position_map, identity_map=identity_map,
    )
    frame = add_a_line_markers(frame)
    frame = apply_selection(frame, selection)
    for column in BOOL_COLUMNS:
        frame[column] = frame[column].astype(bool)
    return frame


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("signal_csv", type=Path, help="s26/signals/T_YYYYMMDD.csv")
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--selection", choices=SELECTION_CHOICES, default="a1",
                        help="信号 CSV 对应的选择线（与生成时一致）")
    args = parser.parse_args()

    frame = pd.read_csv(args.signal_csv, dtype=str, keep_default_na=False)
    for column in BOOL_COLUMNS:
        frame[column] = frame[column].map(
            lambda v: {"True": True, "False": False, "1": True, "0": False,
                       "": None}.get(v, v))
    trade_date = str(frame["trade_date"].iloc[0])
    if not (frame["trade_date"] == trade_date).all():
        raise RuntimeError("信号 CSV 含多个 trade_date")

    check_schema(frame)
    check_semantics(frame, args.selection)

    database_name = validate_database_name(args.database)
    engine = engine_for_database(database_name)
    with engine.connect() as conn:
        transaction = conn.begin()
        actual_database, database_user = require_read_only(conn)
        if actual_database != database_name:
            raise RuntimeError("实际数据库与验收目标不一致")
        from kpl_substitute_preview import preview_required
        preview_expected = bool(preview_required(conn, trade_date))
        expected = recompute_frame(
            conn, trade_date, args.selection,
            use_substitute=preview_expected,
        )
        read_only = str(conn.execute(
            text("SHOW transaction_read_only")
        ).scalar_one())
        transaction.rollback()

    if read_only != "on":
        raise RuntimeError("验收器必须运行在只读事务中")

    csv_preview = str(frame["preview"].iloc[0]).strip().lower() in ("1", "true")
    if csv_preview != preview_expected:
        raise RuntimeError(
            f"信号 CSV 预览标记与库态不一致：CSV preview={int(csv_preview)} "
            f"vs 库内 kpl 缺席={int(preview_expected)}"
            "（预览信号应在 kpl 缺席时生成，正式信号应在完整口径下生成）"
        )

    if len(expected) != len(frame):
        raise RuntimeError(f"重算行数不一致: CSV={len(frame)} vs 重算={len(expected)}")
    exp_index = expected.set_index(BUSINESS_KEYS)
    for column in RECOMPARE_COLUMNS:
        got = frame.set_index(BUSINESS_KEYS)[column].astype(object).map(csv_token)
        exp = exp_index[column].astype(object).map(fmt)
        mism = (got != exp)
        if bool(mism.any()):
            bad = [(k[0], k[1], got[k], exp[k]) for k in mism[mism].index][:5]
            raise RuntimeError(f"重算比对 {column} 不一致 {int(mism.sum())} 行: {bad}")
    keys = [k for k in exp_index.index if k not in got.index] + \
           [k for k in got.index if k not in exp_index.index]
    if keys:
        raise RuntimeError(f"业务键集合不一致，差 {len(keys)} 个")

    print(f"S2-6 每日信号独立验收通过：{args.signal_csv}")
    print(f"  trade_date={trade_date} / selection={args.selection} / "
          f"pool={len(frame)} / eligible={int((~frame['excluded']).sum())} / "
          f"signals={int(frame['is_signal'].sum())}")
    print(f"  a1={int(frame['is_a1'].sum())} a2={int(frame['is_a2'].sum())} "
          f"a3={int(frame['is_a3'].sum())} a4={int(frame['is_a4'].sum())} "
          f"b1={int(frame['is_b1'].sum())} / sentiment={frame['sentiment'].iloc[0]} "
          f"/ market_state={frame['market_state'].iloc[0]}")
    print(f"  契约与哈希=全部通过 / 数据库重算=全部通过 / 信号语义=全部通过 / "
          f"数据库写入=0 / transaction_read_only={read_only}")


if __name__ == "__main__":
    main()
