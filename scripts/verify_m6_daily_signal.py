"""M6 每日信号工具独立验收（只读，不写库）。

对 m6/signals/T_YYYYMMDD.csv 做独立复核：
1. 契约检查：列序、业务键唯一、row_hash 格式与复算一致；
2. 数据库重算：以同一批只读表（事件/概念/行情/指数/基础信息）+ 冻结上游
   计算（normalize_frame / stock_event_day / market_state 等）独立组装重算，
   逐行比对 excluded / exclude_reasons / theme_leader / layer /
   board_streak / up_limit / one_word_t_open / overheat / market_state /
   market_state_up / is_signal；
3. 信号语义：is_signal == ~excluded & theme_leader & ~overheat & ~market_state_up
   （sel_f4 再 & is_sel_f4；main_l1_f4 再 & is_sel_f4 & layer==L1），is_sel_f4 == ll_first_time<=冻结中位；
4. 冻结交叉核对（可选，--frozen-candidates）：当信号日在冻结 v2 候选窗口
   （20250116..20260728）内时，与冻结 candidates.csv.gz 逐行比对 excluded /
   theme_leader / layer / board_streak。

数据库写入：0 行；只读事务。
"""
from __future__ import annotations

import argparse
import hashlib
import sys

import numpy as np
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
    BOOL_COLUMNS,
    BUSINESS_KEYS,
    OVERHEAT_THRESHOLD,
    POSITION_COLUMNS,
    SEL_F4_FIRST_TIME_MEDIAN,
    SIGNAL_COLUMNS,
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
from walk_forward import market_state  # noqa: E402
from walk_forward_s2 import load_contract as load_s2_contract  # noqa: E402


def rebuild_row_hash(frame: pd.DataFrame,
                     columns: list[str] | None = None) -> pd.Series:
    if columns is None:
        columns = [c for c in SIGNAL_COLUMNS if c != "row_hash"]
    text_frame = frame[columns].astype(object)
    return text_frame.apply(
        lambda row: "|".join(fmt(v) for v in row), axis=1
    ).map(lambda value: hashlib.sha256(value.encode("utf-8")).hexdigest())


def check_schema(frame: pd.DataFrame) -> str:
    """校验列契约并返回版本：full=含位置观察列（2026-08-16 起）；
    legacy=旧契约（无位置观察列），保留历史产物可复验，位置列按空填充。"""
    had_preview = "preview" in frame.columns
    legacy = [c for c in SIGNAL_COLUMNS
              if c not in POSITION_COLUMNS and c != "preview"]
    no_preview = [c for c in SIGNAL_COLUMNS if c != "preview"]
    if list(frame.columns) == SIGNAL_COLUMNS:
        contract = "full"
    elif list(frame.columns) == no_preview:
        frame["preview"] = 0
        contract = "full"
    elif list(frame.columns) == legacy:
        for column in POSITION_COLUMNS:
            frame[column] = None
        frame["preview"] = 0
        contract = "legacy"
    else:
        raise RuntimeError(
            "信号 CSV 列序与契约不一致（full / no-preview / legacy）")
    keys = list(zip(*(frame[column] for column in BUSINESS_KEYS)))
    if len(keys) != len(set(keys)):
        raise RuntimeError("信号 CSV 业务键不唯一")
    bad_hash = frame["row_hash"].str.fullmatch(r"[0-9a-f]{64}")
    if not bool(bad_hash.all()):
        raise RuntimeError("信号 CSV 行哈希格式不合规")
    hash_columns = [c for c in SIGNAL_COLUMNS if c != "row_hash"]
    if contract == "legacy":
        hash_columns = [c for c in hash_columns
                        if c not in POSITION_COLUMNS and c != "preview"]
    elif not had_preview:
        hash_columns = [c for c in hash_columns if c != "preview"]
    rebuilt = rebuild_row_hash(frame, hash_columns)
    if not (rebuilt == frame["row_hash"]).all():
        raise RuntimeError("信号 CSV 行哈希复算不一致")
    for column in BOOL_COLUMNS:
        if not set(frame[column].dropna().unique()).issubset({True, False}):
            raise RuntimeError(f"信号 CSV 布尔列 {column} 含非布尔值")
    return contract


def check_signal_semantics(frame: pd.DataFrame, selection: str = "main") -> None:
    if selection not in ("main", "sel_f4", "main_l1_f4"):
        raise ValueError(f"未知选择线: {selection}")
    if "low_pos_weak" in frame.columns and frame["low_pos_weak"].notna().any():
        pct = pd.to_numeric(frame["price_pct_60"], errors="coerce")
        expected_low = pct <= 1 / 3
        if not (expected_low == frame["low_pos_weak"]).all():
            raise RuntimeError("low_pos_weak 语义不合规（非 price_pct_60<=1/3）")
    expected = (
        (~frame["excluded"])
        & frame["theme_leader"]
        & (~frame["overheat"])
        & (~frame["market_state_up"])
    )
    if selection in ("sel_f4", "main_l1_f4"):
        expected = expected & frame["is_sel_f4"]
    if selection == "main_l1_f4":
        expected = expected & frame["layer"].eq("L1")
    if not (expected == frame["is_signal"]).all():
        raise RuntimeError("is_signal 语义不合规（非 合格 & 领涨 & 不过热 & 非 up）")
    first_time = pd.to_numeric(frame["ll_first_time"], errors="coerce")
    expected_f4 = first_time.notna() & (first_time <= SEL_F4_FIRST_TIME_MEDIAN)
    if not (expected_f4 == frame["is_sel_f4"]).all():
        raise RuntimeError("is_sel_f4 语义不合规（非 ll_first_time<=冻结中位）")
    overheat_days = frame.loc[frame["overheat"], "trade_date"].unique()
    for date in overheat_days:
        heights = frame.loc[frame["trade_date"] == date, "max_board_height"]
        if not bool((heights >= OVERHEAT_THRESHOLD).all()):
            raise RuntimeError(f"{date} overheat 与 max_board_height 不一致")
    non_overheat = frame.loc[~frame["overheat"], "trade_date"].unique()
    for date in non_overheat:
        heights = frame.loc[frame["trade_date"] == date, "max_board_height"]
        if not bool((heights < OVERHEAT_THRESHOLD).all()):
            raise RuntimeError(f"{date} 非 overheat 但 max_board_height 越界")


def frozen_cross_check(frame: pd.DataFrame, frozen_path: Path) -> None:
    frozen = pd.read_csv(
        frozen_path, dtype={"trade_date": str, "ts_code": str}
    )
    dates = set(frame["trade_date"].unique())
    frozen = frozen[frozen["trade_date"].isin(dates)]
    if frozen.empty:
        raise RuntimeError("冻结候选窗口不覆盖信号日，无法交叉核对")
    joined = frame.merge(
        frozen[["trade_date", "ts_code", "board_streak", "layer",
                "excluded", "theme_leader"]],
        on=["trade_date", "ts_code"], how="inner", suffixes=("", "_frozen"),
    )
    for column in ("board_streak", "layer", "excluded", "theme_leader"):
        key = f"{column}_frozen"
        mismatches = joined[joined[column] != joined[key]]
        if not mismatches.empty:
            sample = mismatches[["trade_date", "ts_code", column, key]].head(5)
            raise RuntimeError(
                f"冻结交叉核对 {column} 不一致 {len(mismatches)} 行:\n"
                f"{sample.to_string(index=False)}"
            )
    missing = set(zip(frame["trade_date"], frame["ts_code"])) - set(
        zip(frozen["trade_date"], frozen["ts_code"])
    )
    if missing:
        raise RuntimeError(
            f"信号行在冻结候选中缺失 {len(missing)} 行: {sorted(missing)[:5]}"
        )


def recompute_frame(
    conn: Any, trade_date: str, selection: str,
    days: list[str], prev_date: str, use_substitute: bool,
    identity_map=None,
) -> pd.DataFrame:
    """独立重算 T 日信号帧（完整口径 / kpl 缺席替代口径预览）。"""
    if use_substitute:
        if identity_map is not None:
            raise ValueError("historical identity replay requires complete event inputs")
        from kpl_substitute_preview import substitute_day_artifacts
        return substitute_day_artifacts(
            conn, trade_date, days, prev_date, selection=selection,
        )["frame"]
    event_source = load_event_sources(conn, prev_date, trade_date)
    events = event_rows_to_normalized(event_source)
    day_events = events[events["trade_date"] == trade_date].copy()
    prev_events = events[events["trade_date"] == prev_date].copy()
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
    market_state_value = market_state(cum20, load_s2_contract())
    sh_index_pct = sh_map.get(trade_date)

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
        concept_frame, event_frame, candidate_keys
    )
    position_map = load_position_features(
        conn, trade_date, [code for _, code in candidate_keys]
    )
    frame = assemble_day_signal(
        day_events, prev_first_board_codes, promotion_count,
        theme_leader_map, csd_group, day_prices, basic_info,
        sh_index_pct, market_state_value, selection=selection,
        position_map=position_map, identity_map=identity_map,
    )
    frame["preview"] = 0
    return frame


def verify_signal_csv(
    signal_path: Path,
    database: str,
    frozen_path: Path | None,
    selection: str = "main",
) -> dict[str, Any]:
    frame = pd.read_csv(signal_path, dtype={"trade_date": str, "ts_code": str})
    contract = check_schema(frame)
    check_signal_semantics(frame, selection)
    dates = sorted(frame["trade_date"].unique())
    if len(dates) != 1:
        raise RuntimeError("信号 CSV 必须只含单个交易日")

    trade_date = dates[0]
    engine = engine_for_database(database)
    with engine.connect() as conn:
        transaction = conn.begin()
        actual_database, database_user = require_read_only(conn)
        if actual_database != database:
            raise RuntimeError("实际数据库与验收目标不一致")
        days_desc = recent_trading_days(conn, trade_date, 21)
        if not days_desc or days_desc[0] != trade_date:
            raise RuntimeError(f"{trade_date} 不是 daily_price 中的交易日")
        days = list(reversed(days_desc))
        prev_date = days[-2] if len(days) > 1 else None
        if prev_date is None:
            raise RuntimeError(f"{trade_date} 没有前序交易日")

        from kpl_substitute_preview import preview_required
        preview_expected = bool(preview_required(conn, trade_date))
        rebuilt = recompute_frame(
            conn, trade_date, selection, days, prev_date,
            use_substitute=preview_expected,
        )
        market_state_value = str(rebuilt["market_state"].iloc[0]) \
            if len(rebuilt) else ""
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

    compare_columns = [
        "excluded", "theme_leader", "board_streak", "layer", "up_limit",
        "one_word_t_open", "overheat", "market_state", "market_state_up",
        "is_sel_f4", "is_signal",
    ]
    if contract == "full":
        compare_columns += ["price_pct_60", "gain_5d", "low_pos_weak"]
    left = frame.set_index(["trade_date", "ts_code"])
    right = rebuilt.set_index(["trade_date", "ts_code"])
    if list(left.index) != list(right.index):
        raise RuntimeError("重算候选集合与信号 CSV 不一致")
    for column in compare_columns:
        mismatches = left[column] != right[column]
        if column in ("price_pct_60", "gain_5d"):
            # CSV 以 10 位有效数字落盘（fmt），读回与重算存在最后一位精度差，
            # 用容差比较；仅观察列，不改变判定语义
            lv = pd.to_numeric(left[column], errors="coerce").fillna(-1.0)
            rv = pd.to_numeric(right[column], errors="coerce").fillna(-1.0)
            mismatches = ~np.isclose(lv, rv, rtol=1e-6, atol=1e-9)
        elif column in ("up_limit",):
            mismatches = left[column].fillna(-1.0) != right[column].fillna(-1.0)
        elif column in ("market_state", "exclude_reasons"):
            mismatches = left[column].fillna("") != right[column].fillna("")
        if bool(mismatches.any()):
            sample = left.loc[mismatches, [column]]
            sample["expected"] = right.loc[mismatches, column]
            raise RuntimeError(
                f"重算比对 {column} 不一致 {int(mismatches.sum())} 行:\n"
                f"{sample.head(5).to_string()}"
            )
    if (frame["exclude_reasons"].fillna("")
            != rebuilt["exclude_reasons"].fillna("")).any():
        raise RuntimeError("exclude_reasons 与重算不一致")
    if (frame["max_board_height"].fillna(-1.0)
            != rebuilt["max_board_height"].fillna(-1.0)).any():
        raise RuntimeError("max_board_height 与重算不一致")

    if frozen_path is not None:
        frozen_cross_check(frame, frozen_path)

    return {
        "trade_date": trade_date,
        "pool": int(len(frame)),
        "eligible": int((~frame["excluded"]).sum()),
        "theme_leaders": int(frame["theme_leader"].sum()),
        "signals": int(frame["is_signal"].sum()),
        "overheat": int(frame["overheat"].sum()),
        "market_state": market_state_value,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="M6 每日信号工具独立验收（只读）"
    )
    parser.add_argument("signal_csv", type=Path)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--frozen-candidates", type=Path)
    parser.add_argument("--selection", choices=("main", "sel_f4", "main_l1_f4"),
                        default="main")
    args = parser.parse_args()
    database = validate_database_name(args.database)

    if not args.signal_csv.is_file():
        raise RuntimeError(f"信号 CSV 不存在: {args.signal_csv}")
    result = verify_signal_csv(
        args.signal_csv, database, args.frozen_candidates, args.selection
    )
    print(f"M6 每日信号独立验收通过：{args.signal_csv}")
    print(f"  trade_date={result['trade_date']} / pool={result['pool']} / "
          f"eligible={result['eligible']} / theme_leaders={result['theme_leaders']} / "
          f"signals={result['signals']} / overheat_rows={result['overheat']}")
    print(f"  market_state={result['market_state']}")
    print("  契约与哈希=全部通过 / 数据库重算=全部通过 / 信号语义=全部通过 / "
          "数据库写入=0")


if __name__ == "__main__":
    main()
