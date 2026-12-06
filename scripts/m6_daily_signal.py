"""M6 每日信号工具（只读）：T 收盘决策 → 次日信号清单。

设计依据：docs/M6_FORWARD_SIM_DESIGN.md §3（T 收盘后生成次日信号清单）与 §4
（记录表字段）。冻结语义来源：docs/BOARD_LADDER_V2_DESIGN.md（v2 候选池，
构建提交 99cc8b8）+ docs/WALK_FORWARD_S2_DESIGN.md（S2 选择 = 题材领涨
theme_leader + 过热日空仓 + 市场状态空仓 skip=["up"]）。

本工具不从冻结研究 CSV 读取（v2 构建器绑定冻结哈希，无法做单日增量），而是
直接从生产库表复刻冻结语义：
- 事件层：sql/limit_event_normalized_v1_source.sql（raw_limit_list_d ×
  raw_kpl_list）→ limit_event_normalized.normalize_record（冻结 v1 规范化）
- 概念层：raw_kpl_concept_cons × raw_kpl_list →
  kpl_concept_research.stock_event_day / concept_day_metrics /
  compute_concept_stock_day（冻结 v1 计算）
- 行情层：daily_price / stock_basic / index_daily（000001.SH 近 20 日累计，
  market_state 判定）

输出：
- m6/signals/T_YYYYMMDD.csv：当日 v2 候选池（U 事件 N∈[1,4]）逐行标记
  excluded / theme_leader / overheat / market_state_up / is_sel_f4 /
  is_signal，含 up_limit（应挂单价）与 T 日一字板预标记。
- 选择线：--selection main_l1_f4（M6 判定线 v2，2026-08-16 用户拍板：
  L1 题材领涨 且 ll_first_time <= 冻结中位 111039.0）、main（旧判定线 v1：
  题材领涨全层）、sel_f4（题材领涨全层 + 首封早；并行记账线）。
- m6/daily_log.csv：当日信号侧记录（signals/pool/eligible/theme_leaders/
  overheat_skip/market_state/max_board_height），人工字段留空待填。

数据库写入：0 行；只读事务。不接入 run_daily.py 正式产物链。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Mapping

import pandas as pd
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from board_ladder_v2 import (  # noqa: E402
    board_streak_from_event,
    candidate_pool_eligible_v2,
    layer_of,
    load_contract,
)
from walk_forward_s2 import load_contract as load_s2_contract
from first_board_scoring import market_metrics_day  # noqa: E402
from kpl_concept_research import (  # noqa: E402
    compute_concept_stock_day,
    concept_day_metrics,
    load_contract as load_concept_contract,
    stock_event_day,
)
from limit_event_normalized import (  # noqa: E402
    SOURCE_SQL_PATH,
    load_contract as load_event_contract,
    load_read_only_sql,
    normalize_frame,
)
from limit_list_d_publication import (  # noqa: E402
    engine_for_database,
    require_read_only,
    validate_database_name,
)
from walk_forward import market_state, one_word_limit_up  # noqa: E402

CONTRACT = load_contract()
S2_CONTRACT = load_s2_contract()
CONCEPT_CONTRACT = load_concept_contract()
EVENT_CONTRACT = load_event_contract()

S2_1_CONTRACT = json.loads(
    (PROJECT_ROOT / "schemas" / "walk_forward_s2_1.json").read_text(
        encoding="utf-8"
    )
)
SEL_F4_FIRST_TIME_MEDIAN = float(
    S2_1_CONTRACT["selection_layers"]["medians_anchor"][
        "ll_first_time_median"
    ]
)
SELECTION_CHOICES = ("main", "sel_f4", "main_l1_f4")

SIGNAL_COLUMNS = [
    "trade_date", "ts_code", "name", "primary_source", "event_conflict",
    "source_gap", "board_streak", "layer",
    "ll_first_time", "ll_limit_times", "ll_open_times", "ll_amount",
    "ll_fd_amount", "limit_amount_ratio",
    "prev_first_board_count", "broken_count", "broken_rate",
    "max_board_height", "promotion_rate", "sh_index_pct", "amount_yi",
    "concept_count", "max_u_member_count", "max_u_market_share",
    "max_hot_num", "max_is_top3_u_member", "theme_leader",
    "theme_diffusion_ge3", "height_gap",
    "up_limit", "one_word_t_open", "market_state", "market_state_up",
    "overheat", "excluded", "exclude_reasons", "is_sel_f4",
    "price_pct_60", "gain_5d", "low_pos_weak", "is_signal",
    "decision_time_scope", "auction_scope", "preview", "row_hash",
]
POSITION_COLUMNS = ["price_pct_60", "gain_5d", "low_pos_weak"]

BOOL_COLUMNS = [
    "event_conflict", "source_gap", "max_is_top3_u_member", "theme_leader",
    "theme_diffusion_ge3", "one_word_t_open", "market_state_up", "overheat",
    "excluded", "is_sel_f4", "is_signal", "low_pos_weak", "preview",
]
BUSINESS_KEYS = ["trade_date", "ts_code"]

DAILY_LOG_COLUMNS = [
    "trade_date", "pool", "eligible", "theme_leaders", "signals",
    "signals_sel_f4", "overheat_skip", "market_state", "market_state_up",
    "max_board_height", "fillable", "filled", "exited", "notes",
]

ONE_WORD_TOLERANCE = 0.01
OVERHEAT_THRESHOLD = 7


def to_float(value: Any) -> float | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    return float(value)


def fmt(value: Any) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float):
        return f"{value:.10g}"
    return str(value)


def hash_series(frame: pd.DataFrame, columns: list[str]) -> pd.Series:
    text_frame = frame[columns].astype(object)
    return text_frame.apply(
        lambda row: "|".join(fmt(v) for v in row), axis=1
    ).map(lambda value: hashlib.sha256(value.encode("utf-8")).hexdigest())


# ---------------------------------------------------------------------------
# 冻结语义复刻（纯计算，可离线测试）
# ---------------------------------------------------------------------------

def event_rows_to_normalized(source: pd.DataFrame) -> pd.DataFrame:
    """事件层源行（limit_event_normalized_v1_source.sql 输出）→ 冻结 v1 规范化。"""
    return normalize_frame(source, EVENT_CONTRACT)


def compute_day_metrics(
    events_day: pd.DataFrame,
    prev_first_board_codes: set[str],
    promotion_count: int,
) -> dict[str, Any]:
    """D 日市场情绪（收盘后可知），与冻结 v2 构建器 market_metrics_day 一致。"""
    return market_metrics_day(
        events_day, prev_first_board_codes, promotion_count, CONTRACT
    )


def concept_theme_features(
    concept_frame: pd.DataFrame,
    event_frame: pd.DataFrame,
    candidate_keys: set[tuple[str, str]],
) -> tuple[dict[tuple[str, str], bool], pd.DataFrame]:
    """复刻冻结 v2 构建器“题材特征”段：返回 (theme_leader_map, csd_group)。

    theme_leader = 候选属于当日全市场 u_market_share 最大题材且
    concept_u_rank==1（S2 主口径，冻结语义）。
    csd_group 列 = concept_count / max_u_member_count / max_u_market_share /
    max_hot_num / max_is_top3_u_member（与候选行合并用）。
    """
    stock_day = stock_event_day(event_frame)
    concept_day = concept_day_metrics(concept_frame, stock_day)
    day_max_u_market_share = concept_day.groupby("trade_date")[
        "u_market_share"
    ].max().to_dict()
    csd = compute_concept_stock_day(concept_frame, stock_day, CONCEPT_CONTRACT)
    if csd.empty:
        return {}, pd.DataFrame()
    csd = csd.merge(
        concept_day[["trade_date", "concept_code", "u_member_count",
                     "u_market_share", "hot_num"]],
        on=["trade_date", "concept_code"], how="left",
    )
    keys = list(zip(csd["trade_date"], csd["stock_code"]))
    mask = pd.Series(keys, index=csd.index).isin(candidate_keys)
    csd = csd[mask].copy()
    if csd.empty:
        return {}, pd.DataFrame()
    csd["is_top3_u_member"] = csd["is_top3_u_member"].astype(str).eq("true")
    csd_group = csd.groupby(["trade_date", "stock_code"]).agg(
        concept_count=("concept_code", "nunique"),
        max_u_member_count=("u_member_count", "max"),
        max_u_market_share=("u_market_share", "max"),
        max_hot_num=("hot_num", "max"),
        max_is_top3_u_member=("is_top3_u_member", "max"),
    )
    leader_idx = csd.sort_values(
        ["u_market_share", "concept_code"],
        ascending=[False, True], kind="mergesort", na_position="last",
    ).drop_duplicates(["trade_date", "stock_code"], keep="first")
    theme_leader_map: dict[tuple[str, str], bool] = {}
    for _, row in leader_idx.iterrows():
        key = (str(row["trade_date"]), str(row["stock_code"]))
        share = to_float(row["u_market_share"])
        rank = to_float(row["concept_u_rank"])
        theme_leader_map[key] = (
            share is not None
            and share == to_float(day_max_u_market_share.get(str(row["trade_date"])))
            and rank is not None and int(rank) == 1
        )
    return theme_leader_map, csd_group


def assemble_day_signal(
    events_day: pd.DataFrame,
    prev_first_board_codes: set[str],
    promotion_count: int,
    theme_leader_map: Mapping[tuple[str, str], bool],
    csd_group: pd.DataFrame,
    day_prices: pd.DataFrame,
    basic_info: pd.DataFrame,
    sh_index_pct: float | None,
    market_state_value: str,
    selection: str = "main",
    position_map: Mapping[str, dict[str, float | None]] | None = None,
    identity_map: Mapping[str, Mapping[str, Any]] | None = None,
) -> pd.DataFrame:
    """组装单日候选池 → 信号标记（与冻结 v2 构建器单日口径一致）。

    selection：main_l1_f4=L1 题材领涨且首封早（M6 判定线 v2，冻结）；
    main=题材领涨全层（旧判定线 v1）；sel_f4=题材领涨全层且首封早
    （并行记账）。首封早阈值=S2_1 契约 selection_layers.medians_anchor。
    events_day：D 日规范化事件行（已含 board_streak）。
    day_prices：D 日 daily_price（需有 ts_code / amount / open / high / low /
    pre_close / up_limit / limit_times）。
    basic_info：stock_basic，index 为 ts_code。
    返回按 ts_code 排序、含 row_hash 的信号行。
    """
    if selection not in SELECTION_CHOICES:
        raise ValueError(f"未知选择线: {selection}")
    day_prices = day_prices.set_index("ts_code")
    day_dp = day_prices.copy()
    events_day = events_day.copy()
    for column in ("ll_limit_times", "ll_first_time", "ll_open_times",
                   "ll_amount", "ll_limit_amount", "ll_float_mv",
                   "ll_total_mv", "ll_turnover_ratio", "ll_fd_amount"):
        events_day[column] = pd.to_numeric(events_day[column], errors="coerce")
    events_day["board_streak"] = events_day.apply(board_streak_from_event, axis=1)
    m_metrics = compute_day_metrics(
        events_day, prev_first_board_codes, promotion_count
    )
    max_board_height = m_metrics["max_board_height"]
    overheat = bool(max_board_height >= OVERHEAT_THRESHOLD)

    rows: list[dict[str, Any]] = []
    for _, event in events_day[events_day["event_type"] == "U"].iterrows():
        ts_code = str(event["ts_code"])
        streak = event["board_streak"]
        if streak is None or pd.isna(streak) or int(streak) > 4:
            continue
        if ts_code not in day_dp.index:
            continue
        dp = day_dp.loc[ts_code]
        if isinstance(dp, pd.DataFrame):
            dp = dp.iloc[0]
        info = basic_info.loc[ts_code] if ts_code in basic_info.index else None
        amount = to_float(dp["amount"])
        amount_yi = round(amount / 100000.0, 4) if amount is not None else None
        up_limit = to_float(dp["up_limit"])
        one_word_t_open = bool(
            up_limit is not None
            and one_word_limit_up(
                {"open": dp["open"], "low": dp["low"], "up_limit": up_limit},
                ONE_WORD_TOLERANCE,
            )
        )
        rec: dict[str, Any] = {column: None for column in SIGNAL_COLUMNS}
        rec["trade_date"] = str(event["trade_date"])
        rec["ts_code"] = ts_code
        rec["name"] = info["name"] if info is not None else None
        if identity_map is not None:
            # Explicit research override: never fill historical gaps with the
            # current stock_basic name. Audit details live in a sidecar file.
            rec["name"] = identity_map.get(ts_code, {}).get("name")
        rec["primary_source"] = event["primary_source"]
        rec["event_conflict"] = bool(event["event_conflict"])
        rec["source_gap"] = bool(event["source_gap"])
        rec["board_streak"] = int(streak)
        rec["layer"] = layer_of(streak, CONTRACT)
        rec["ll_first_time"] = event["ll_first_time"]
        rec["ll_limit_times"] = event["ll_limit_times"]
        rec["ll_open_times"] = event["ll_open_times"]
        rec["ll_amount"] = event["ll_amount"]
        rec["ll_fd_amount"] = event["ll_fd_amount"]
        fd = to_float(event["ll_fd_amount"])
        amt = to_float(event["ll_amount"])
        rec["limit_amount_ratio"] = round(fd / amt, 6) if (
            fd is not None and amt is not None and amt > 0
        ) else None
        for key in ("prev_first_board_count", "broken_count", "broken_rate",
                    "max_board_height", "promotion_rate"):
            rec[key] = m_metrics[key]
        rec["sh_index_pct"] = sh_index_pct
        rec["amount_yi"] = amount_yi

        key = (str(event["trade_date"]), ts_code)
        if not csd_group.empty and key in csd_group.index:
            csd_row = csd_group.loc[key]
            rec["concept_count"] = csd_row["concept_count"]
            rec["max_u_member_count"] = csd_row["max_u_member_count"]
            rec["max_u_market_share"] = csd_row["max_u_market_share"]
            rec["max_hot_num"] = csd_row["max_hot_num"]
            rec["max_is_top3_u_member"] = bool(csd_row["max_is_top3_u_member"])
        rec["theme_leader"] = bool(theme_leader_map.get(key, False))
        diffusion = to_float(rec["max_u_member_count"])
        rec["theme_diffusion_ge3"] = diffusion is not None and diffusion >= 3
        rec["height_gap"] = round(max_board_height - int(streak), 2)
        first_time = to_float(rec["ll_first_time"])
        rec["is_sel_f4"] = (
            first_time is not None
            and first_time <= SEL_F4_FIRST_TIME_MEDIAN
        )
        pos = (position_map or {}).get(ts_code, {})
        rec["price_pct_60"] = pos.get("price_pct_60")
        rec["gain_5d"] = pos.get("gain_5d")
        pct60 = to_float(rec["price_pct_60"])
        rec["low_pos_weak"] = pct60 is not None and pct60 <= 1 / 3

        rec["up_limit"] = up_limit
        rec["one_word_t_open"] = one_word_t_open
        rec["market_state"] = market_state_value
        rec["market_state_up"] = market_state_value == "up"
        rec["overheat"] = overheat

        eligible, reasons = candidate_pool_eligible_v2(
            {
                "event_type": "U",
                "board_streak": streak,
                "research_eligible_post_close":
                    bool(event["research_eligible_post_close"]),
                "event_conflict": bool(event["event_conflict"]),
                "source_gap": bool(event["source_gap"]),
                "ts_code": ts_code,
                "name": rec["name"],
                "trade_date": str(event["trade_date"]),
                "list_date": info["list_date"] if info is not None else None,
                "amount_yi": amount_yi,
                "ll_first_time": event["ll_first_time"],
                "ll_zero_time_sentinel":
                    bool(event["ll_zero_time_sentinel"]),
            },
            CONTRACT,
        )
        if identity_map is not None:
            identity = identity_map.get(ts_code, {})
            if (identity.get("status") != "name_evidence_consistent"
                    or type(identity.get("st_name_flag")) is not bool):
                reasons.append("historical_identity_conflict" if
                               identity.get("status") == "conflict" else
                               "historical_identity_unknown")
                eligible = False
            elif identity["st_name_flag"]:
                if "st_excluded" not in reasons:
                    reasons.append("st_excluded")
                eligible = False
        rec["excluded"] = not eligible
        rec["exclude_reasons"] = ";".join(reasons)
        if selection == "main":
            selection_ok = True
        elif selection == "sel_f4":
            selection_ok = bool(rec["is_sel_f4"])
        elif selection == "main_l1_f4":
            selection_ok = bool(rec["is_sel_f4"]) and rec["layer"] == "L1"
        else:
            raise ValueError(f"未知选择线: {selection}")
        rec["is_signal"] = bool(
            eligible and rec["theme_leader"]
            and not overheat and market_state_value != "up"
            and selection_ok
        )
        rec["decision_time_scope"] = "post_close"
        rec["auction_scope"] = "post_close_only"
        rows.append(rec)

    if not rows:
        raise RuntimeError("当日没有 N∈[1,4] 的 U 事件候选输入")
    frame = pd.DataFrame(rows)[SIGNAL_COLUMNS]
    frame = frame.sort_values(["trade_date", "ts_code"]).reset_index(drop=True)
    for column in BOOL_COLUMNS:
        frame[column] = frame[column].astype(bool)
    frame["row_hash"] = hash_series(
        frame, [c for c in SIGNAL_COLUMNS if c != "row_hash"]
    )
    return frame


def sh_cum20_single(
    sh_pct: Mapping[str, float | None], trading_days: list[str]
) -> float | None:
    """近 20 个交易日的上证累计涨跌幅（缺失 pct 计 0；全缺 → None）。

    与 walk-forward 各引擎 sh_cum20_map 在单日的口径一致（round 6）。
    """
    values = [sh_pct.get(day) for day in trading_days[-20:]]
    if not any(v is not None for v in values):
        return None
    return round(sum(v for v in values if v is not None), 6)


def daily_log_row(
    trade_date: str,
    frame: pd.DataFrame,
    market_state_value: str,
    max_board_height: int,
    overheat_skip: bool,
) -> dict[str, Any]:
    row: dict[str, Any] = {column: "" for column in DAILY_LOG_COLUMNS}
    row["trade_date"] = trade_date
    row["pool"] = int(len(frame))
    row["eligible"] = int((~frame["excluded"]).sum())
    row["theme_leaders"] = int(frame["theme_leader"].sum())
    row["signals"] = int(frame["is_signal"].sum())  # 随 selection（判定线）变化
    row["signals_sel_f4"] = int((
        (~frame["excluded"])
        & frame["theme_leader"]
        & (~frame["overheat"])
        & (~frame["market_state_up"])
        & frame["is_sel_f4"]
    ).sum())
    row["overheat_skip"] = int(overheat_skip)
    row["market_state"] = market_state_value
    row["market_state_up"] = int(market_state_value == "up")
    row["max_board_height"] = int(max_board_height)
    return row


# ---------------------------------------------------------------------------
# 数据库读取（只读）
# ---------------------------------------------------------------------------

def load_event_sources(conn: Any, start_date: str, end_date: str) -> pd.DataFrame:
    sql = load_read_only_sql(SOURCE_SQL_PATH)
    frame = pd.read_sql_query(
        text(sql), conn, params={"start_date": start_date, "end_date": end_date},
    )
    frame["trade_date"] = frame["trade_date"].astype(str)
    frame["ts_code"] = frame["ts_code"].astype(str)
    return frame


def load_concept_sources(conn: Any, trade_date: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    concept_frame = pd.read_sql_query(text(
        "SELECT trade_date, ts_code, name, con_code, hot_num "
        "FROM raw_kpl_concept_cons WHERE trade_date = :date"
    ), conn, params={"date": trade_date})
    event_frame = pd.read_sql_query(text(
        "SELECT trade_date, ts_code, tag, lu_time, bid_amount, status, "
        "limit_order, lu_limit_order, theme FROM raw_kpl_list "
        "WHERE trade_date = :date"
    ), conn, params={"date": trade_date})
    for frame in (concept_frame, event_frame):
        for column in ("trade_date", "ts_code"):
            if column in frame.columns:
                frame[column] = frame[column].astype(str)
    return concept_frame, event_frame


def load_day_prices(conn: Any, trade_date: str) -> pd.DataFrame:
    frame = pd.read_sql_query(text(
        "SELECT trade_date, ts_code, open, high, low, close, pre_close, "
        "pct_chg, vol, amount, limit_times, up_limit "
        "FROM daily_price WHERE trade_date = :date"
    ), conn, params={"date": trade_date})
    frame["trade_date"] = frame["trade_date"].astype(str)
    frame["ts_code"] = frame["ts_code"].astype(str)
    return frame


def load_position_features(conn: Any, trade_date: str,
                          codes: list[str]) -> dict[str, dict[str, float | None]]:
    """候选股 T-1 收盘时点位置特征（前复权 adj_close，与 S2 位置预检同口径）。

    price_pct_60：T-1 收盘价在近 60 日 [min,max] 的分位（0~1，1=最高位）；
    gain_5d：T-1 相对 T-6 收盘涨幅。仅观察记录，不参与信号判定。
    返回 {ts_code: {"price_pct_60": ..., "gain_5d": ...}}。
    """
    codes = [str(c) for c in codes]
    if not codes:
        return {}
    rows = conn.execute(text(
        "SELECT ts_code, trade_date, close, adj_factor FROM daily_price "
        "WHERE ts_code = ANY(:codes) AND trade_date <= :date "
        "ORDER BY ts_code, trade_date"
    ), {"codes": codes, "date": trade_date}).fetchall()
    if not rows:
        return {}
    frame = pd.DataFrame(rows, columns=[
        "ts_code", "trade_date", "close", "adj_factor"])
    frame["trade_date"] = frame["trade_date"].astype(str)
    frame["adj_close"] = frame["close"].astype(float) * frame["adj_factor"].fillna(1.0)
    out: dict[str, dict[str, float | None]] = {}
    for code, g in frame.groupby("ts_code"):
        if len(g) < 61:  # T-1 + 前60根（price_pct_60 需要）
            continue
        c = g["adj_close"].reset_index(drop=True)
        prev = c.shift(1)
        high60 = prev.rolling(60, min_periods=40).max()
        low60 = prev.rolling(60, min_periods=40).min()
        pct60 = (prev - low60) / (high60 - low60)
        gain5 = prev / c.shift(6) - 1.0
        last = len(g) - 1

        def take(series: pd.Series) -> float | None:
            value = series.iloc[last]
            if value is None or (isinstance(value, float) and pd.isna(value)):
                return None
            return float(value)

        out[str(code)] = {
            "price_pct_60": take(pct60),
            "gain_5d": take(gain5),
        }
    return out


def load_stock_basic(conn: Any) -> pd.DataFrame:
    frame = pd.read_sql_query(text(
        "SELECT ts_code, name, market, list_date FROM stock_basic"
    ), conn)
    frame["ts_code"] = frame["ts_code"].astype(str)
    return frame.set_index("ts_code")


def load_sh_index(conn: Any, trading_days: list[str]) -> pd.DataFrame:
    frame = pd.read_sql_query(text(
        "SELECT trade_date, pct_chg FROM index_daily "
        "WHERE ts_code = '000001.SH' AND trade_date = ANY(:days)"
    ), conn, params={"days": trading_days})
    frame["trade_date"] = frame["trade_date"].astype(str)
    return frame


def recent_trading_days(conn: Any, trade_date: str, limit: int) -> list[str]:
    rows = conn.execute(text(
        "SELECT DISTINCT trade_date FROM daily_price WHERE trade_date <= :date "
        "ORDER BY trade_date DESC LIMIT :limit"
    ), {"date": trade_date, "limit": limit}).scalars().all()
    return [str(day) for day in rows]


def latest_trading_day(conn: Any) -> str:
    day = conn.execute(text(
        "SELECT max(trade_date) FROM daily_price"
    )).scalar()
    if day is None:
        raise RuntimeError("daily_price 为空")
    return str(day)


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

def write_signal_csv(frame: pd.DataFrame, output_dir: Path, trade_date: str) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"T_{trade_date}.csv"
    frame.to_csv(path, index=False, na_rep="")
    return path


def update_daily_log(
    log_path: Path, row: dict[str, Any]
) -> None:
    from trade_record_rules import write_signal_log
    write_signal_log(log_path, row, DAILY_LOG_COLUMNS)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="只读生成 M6 每日信号清单（T 收盘决策）；不写库"
    )
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--date", help="信号日 T（YYYYMMDD）；默认最新交易日")
    parser.add_argument("--output-dir", type=Path,
                        default=PROJECT_ROOT / "m6" / "signals")
    parser.add_argument("--log-path", type=Path,
                        default=PROJECT_ROOT / "m6" / "daily_log.csv")
    parser.add_argument("--selection", choices=SELECTION_CHOICES,
                        default="main",
                        help="M6 冻结选择线（默认 main=题材领涨）")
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
                conn, trade_date, days, prev_date,
                selection=args.selection,
            )
            frame = artifacts["frame"]
            market_state_value = artifacts["market_state_value"]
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
                sh_index_pct, market_state_value, selection=args.selection,
                position_map=position_map,
            )
            frame["preview"] = 0
        read_only = str(conn.execute(
            text("SHOW transaction_read_only")
        ).scalar_one())
        transaction.rollback()

    if read_only != "on":
        raise RuntimeError("信号工具必须运行在只读事务中")

    out_path = write_signal_csv(frame, args.output_dir, trade_date)
    max_board_height = int(frame["max_board_height"].iloc[0])
    overheat_skip = bool(max_board_height >= OVERHEAT_THRESHOLD)
    log_row = daily_log_row(
        trade_date, frame, market_state_value, max_board_height, overheat_skip
    )
    if preview:
        log_row["notes"] = preview_note()
    update_daily_log(args.log_path, log_row)

    tag = "预览" if preview else "正式"
    print(f"M6 每日信号（{trade_date}，{tag}）完成：{out_path}")
    if preview:
        print(f"  ⚠️ kpl_list 缺席：替代口径预览预案，待 9:25 完整口径复核；"
              f"预览≠下单依据")
    print(f"  pool={len(frame)} / eligible={int((~frame['excluded']).sum())} / "
          f"theme_leaders={int(frame['theme_leader'].sum())} / "
          f"signals={int(frame['is_signal'].sum())} / "
          f"selection={args.selection}")
    print(f"  max_board_height={max_board_height} / "
          f"market_state={market_state_value} / overheat_skip={int(overheat_skip)}")
    print(f"  数据库写入：0 行 / transaction_read_only={read_only}")


if __name__ == "__main__":
    main()
