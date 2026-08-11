"""只读生成 first_board_scoring v1.1 候选与市场摘要本地研究资产。

设计依据：docs/FIRST_BOARD_SCORING_V1_1_DESIGN.md 与
schemas/first_board_scoring_v1_1.json。本工具没有 --apply，不写数据库，不接入
run_daily.py；只向 reports/ 写本地研究 CSV。输入为三个研究层冻结产物 +
daily_price/limit_details/stock_basic/index_daily/daily_basic/top_list 只读 SQL。
v1.1 = 特征集版本：激活竞价分（D+1 盘前，auction_scope=pre_open）+ 概念缺失惩罚。
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

from first_board_scoring_v1_1 import (
    CONTRACT_PATH,
    candidate_pool_eligible,
    load_contract,
    market_metrics_day,
    rank_and_cut,
    score_components,
    total_score,
)
from limit_list_d_publication import (
    atomic_write_json,
    engine_for_database,
    require_read_only,
    sha256,
    validate_database_name,
)
from runtime import PROJECT_ROOT


SCRIPT_PATH = Path(__file__).resolve()
MODULE_PATH = PROJECT_ROOT / "scripts" / "first_board_scoring_v1_1.py"

EVENT_DEFAULT = (
    "reports/limit_event_normalized_v1_20180102_20260728_1c582f6491be_20260802_212212"
)
CONCEPT_DEFAULT = (
    "reports/kpl_concept_research_dry_run_20241014_20260806_cd2c8dcfee0d_20260807_234604"
)
AUCTION_DEFAULT = (
    "reports/stk_auction_research_dry_run_20250116_20260806_0711cb4530b7_20260811_115551"
)


def git_state() -> tuple[str, bool]:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    dirty = bool(subprocess.run(
        ["git", "status", "--porcelain"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip())
    return commit, dirty


def read_manifest(run_dir: Path) -> dict[str, Any]:
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.exists():
        raise RuntimeError(f"研究层运行目录缺少 manifest.json: {run_dir}")
    with manifest_path.open(encoding="utf-8") as stream:
        manifest = json.load(stream)
    if manifest.get("status") != "complete":
        raise RuntimeError(f"研究层产物非 complete 状态: {run_dir}")
    return manifest


def check_input_dir(name: str, value: str) -> tuple[Path, dict[str, Any]]:
    run_dir = (PROJECT_ROOT / value).resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if run_dir.parent != reports_root or not run_dir.is_dir():
        raise RuntimeError(f"{name} 必须是 reports/ 下的直接子目录: {value}")
    return run_dir, read_manifest(run_dir)


def stream_filter_csv(
    path: Path, candidate_keys: set[tuple[str, str]], code_col: str,
    chunksize: int = 200_000,
) -> pd.DataFrame:
    """流式读 gzip CSV，只保留 (trade_date, code) 命中候选键的行。"""
    kept: list[pd.DataFrame] = []
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for chunk in pd.read_csv(stream, chunksize=chunksize,
                                 dtype={"trade_date": str}):
            keys = list(zip(chunk["trade_date"], chunk[code_col].astype(str)))
            mask = pd.Series(keys, index=chunk.index).isin(candidate_keys)
            sub = chunk.loc[mask]
            if not sub.empty:
                kept.append(sub)
    if not kept:
        return pd.DataFrame()
    return pd.concat(kept, ignore_index=True)


def hash_series(frame: pd.DataFrame, columns: list[str]) -> pd.Series:
    def fmt(value: Any) -> str:
        if value is None or (isinstance(value, float) and pd.isna(value)):
            return ""
        if isinstance(value, bool):
            return "1" if value else "0"
        if isinstance(value, float):
            return f"{value:.10g}"
        return str(value)

    text_frame = frame[columns].astype(object)
    return text_frame.apply(
        lambda row: "|".join(fmt(v) for v in row), axis=1
    ).map(lambda value: hashlib.sha256(value.encode("utf-8")).hexdigest())


def load_daily_price(conn, start_date: str, end_date: str) -> pd.DataFrame:
    warmup = conn.execute(text(
        "SELECT DISTINCT trade_date FROM daily_price "
        "WHERE trade_date <= :start_date "
        "ORDER BY trade_date DESC OFFSET 30 LIMIT 1"
    ), {"start_date": start_date}).scalar()
    warmup = warmup or start_date
    frame = pd.read_sql_query(text(
        "SELECT trade_date, ts_code, open, high, low, close, pre_close, "
        "pct_chg, vol, amount, limit_times, up_limit "
        "FROM daily_price WHERE trade_date BETWEEN :warmup AND :end_date"
    ), conn, params={"warmup": warmup, "end_date": end_date})
    frame["trade_date"] = frame["trade_date"].astype(str)
    return frame


def to_float(value: Any) -> float | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    return float(value)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="只读生成 first_board_scoring v1.1 候选与市场摘要；没有写库入口"
    )
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--event-dir", default=EVENT_DEFAULT)
    parser.add_argument("--concept-dir", default=CONCEPT_DEFAULT)
    parser.add_argument("--auction-dir", default=AUCTION_DEFAULT)
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    database_name = validate_database_name(args.database)

    commit, dirty = git_state()
    if dirty:
        raise RuntimeError("工作树不干净，拒绝生成不可复现的首板评分 dry-run")
    contract = load_contract()

    event_dir, event_manifest = check_input_dir("event-dir", args.event_dir)
    concept_dir, concept_manifest = check_input_dir("concept-dir", args.concept_dir)
    auction_dir, auction_manifest = check_input_dir("auction-dir", args.auction_dir)

    engine = engine_for_database(database_name)
    with engine.connect() as conn:
        transaction = conn.begin()
        actual_database, database_user = require_read_only(conn)
        if actual_database != database_name:
            raise RuntimeError("实际数据库与 dry-run 目标不一致")
        bounds = conn.execute(text(
            "SELECT min(trade_date), max(trade_date) FROM daily_price"
        )).one()
        if bounds.min is None:
            raise RuntimeError("daily_price 为空")
        start_date = args.start_date or max(
            str(bounds.min), event_manifest["start_date"],
            concept_manifest["start_date"], auction_manifest["start_date"],
        )
        end_date = args.end_date or min(
            str(bounds.max), event_manifest["end_date"],
            concept_manifest["end_date"], auction_manifest["end_date"],
        )
        if start_date > end_date:
            raise RuntimeError("start-date 晚于 end-date")
        daily = load_daily_price(conn, start_date, end_date)
        stock_basic = pd.read_sql_query(
            text("SELECT ts_code, name, market, list_date FROM stock_basic"),
            conn,
        )
        index_daily = pd.read_sql_query(text(
            "SELECT ts_code, trade_date, pct_chg, amount FROM index_daily "
            "WHERE ts_code IN ('000001.SH', '399001.SZ') "
            "AND trade_date BETWEEN :start_date AND :end_date"
        ), conn, params={"start_date": start_date, "end_date": end_date})
        index_daily["trade_date"] = index_daily["trade_date"].astype(str)
        daily_basic = pd.read_sql_query(text(
            "SELECT ts_code, trade_date, turnover_rate, volume_ratio, circ_mv "
            "FROM daily_basic WHERE trade_date BETWEEN :start_date AND :end_date"
        ), conn, params={"start_date": start_date, "end_date": end_date})
        daily_basic["trade_date"] = daily_basic["trade_date"].astype(str)
        top_list = pd.read_sql_query(text(
            "SELECT trade_date, ts_code, count(*) AS event_count FROM top_list "
            "WHERE trade_date BETWEEN :start_date AND :end_date "
            "GROUP BY trade_date, ts_code"
        ), conn, params={"start_date": start_date, "end_date": end_date})
        top_list["trade_date"] = top_list["trade_date"].astype(str)
        read_only = str(conn.execute(
            text("SHOW transaction_read_only")
        ).scalar_one())
        transaction.rollback()

    # ---- 事件层：全量读入，过滤区间 ----
    events = pd.read_csv(
        event_dir / "normalized.csv.gz", dtype={"trade_date": str},
        compression="gzip",
    )
    events = events[
        (events["trade_date"] >= start_date)
        & (events["trade_date"] <= end_date)
    ].copy()
    for column in ("ll_limit_times", "ll_first_time", "ll_open_times",
                   "ll_amount", "ll_limit_amount", "ll_float_mv",
                   "ll_total_mv", "ll_turnover_ratio", "ll_fd_amount"):
        events[column] = pd.to_numeric(events[column], errors="coerce")
    event_dates = sorted(events["trade_date"].unique())
    if not len(event_dates):
        raise RuntimeError("事件层在区间内无数据")

    daily = daily.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    grouped = daily.groupby("ts_code", sort=False)
    daily["vol_5_prev"] = (
        grouped["vol"].rolling(5).mean().shift(1).reset_index(0, drop=True)
    )
    daily["close_5_prev"] = (
        grouped["close"].shift(5).reset_index(0, drop=True)
    )
    day_frame = daily[daily["trade_date"] >= start_date].copy()
    basic_lookup = daily_basic.set_index(["trade_date", "ts_code"])
    top_lookup = top_list.set_index(["trade_date", "ts_code"])
    basic_info = stock_basic.set_index("ts_code")
    index_lookup = index_daily.set_index(["trade_date", "ts_code"])
    next_day_map: dict[str, str] = {
        date: event_dates[index + 1] for index, date in enumerate(event_dates[:-1])
    }
    events["_is_first_board"] = (
        (events["event_type"] == "U") & (events["ll_limit_times"] == 1)
    )
    first_board_by_date = events.groupby("trade_date")["ts_code"].apply(
        lambda codes: set(codes)
    ).to_dict()
    events_by_date = {
        date: group for date, group in events.groupby("trade_date")
    }
    day_frame_by_date = {
        date: group for date, group in day_frame.groupby("trade_date")
    }

    market_rows: list[dict[str, Any]] = []
    candidate_rows: list[dict[str, Any]] = []
    candidate_keys: set[tuple[str, str]] = set()

    for date in event_dates:
        day_events = events_by_date.get(date, pd.DataFrame())
        prev_date = next_day_map.get(date)
        prev_date_codes = first_board_by_date.get(prev_date, set()) \
            if prev_date else set()
        prev_codes = first_board_by_date.get(date, set())
        day_dp = day_frame_by_date.get(date, pd.DataFrame())
        promotion_count = 0
        if prev_codes and not day_dp.empty:
            d_limits = day_dp[day_dp["ts_code"].isin(prev_codes)]
            promotion_count = int((d_limits["limit_times"] >= 2).sum())
        m_metrics = market_metrics_day(day_events, prev_date_codes,
                                       promotion_count, contract)
        sh_pct = sz_pct = market_amount_yi = None
        if (date, "000001.SH") in index_lookup.index:
            idx = index_lookup.loc[(date, "000001.SH")]
            sh_pct = to_float(idx["pct_chg"])
            amt = to_float(idx["amount"])
            if amt is not None:
                sz_amt = None
                if (date, "399001.SZ") in index_lookup.index:
                    sz_amt = to_float(index_lookup.loc[(date, "399001.SZ"),
                                                       "amount"])
                total_amt = amt if sz_amt is None else amt + sz_amt
                market_amount_yi = round(total_amt / 100000.0, 4)
        if (date, "399001.SZ") in index_lookup.index:
            sz_pct = to_float(index_lookup.loc[(date, "399001.SZ"), "pct_chg"])
        market_amount_ratio_5d = None
        if market_amount_yi is not None:
            hist = index_daily[
                (index_daily["ts_code"] == "000001.SH")
                & (index_daily["trade_date"] < date)
            ].tail(5)
            if not hist.empty:
                base = float(hist["amount"].mean()) / 100000.0
                if base > 0:
                    market_amount_ratio_5d = round(
                        market_amount_yi / base, 4
                    )
        m_row = {
            "trade_date": date,
            "prev_first_board_count": m_metrics["prev_first_board_count"],
            "broken_count": m_metrics["broken_count"],
            "broken_rate": m_metrics["broken_rate"],
            "max_board_height": m_metrics["max_board_height"],
            "promotion_rate": m_metrics["promotion_rate"],
            "market_amount_yi": market_amount_yi,
            "market_amount_ratio_5d": market_amount_ratio_5d,
            "sh_index_pct": sh_pct,
            "sz_index_pct": sz_pct,
        }
        market_rows.append(m_row)

        first_boards = day_events[day_events["_is_first_board"]]
        if first_boards.empty:
            continue
        day_dp_lookup = day_dp.set_index("ts_code") \
            if not day_dp.empty and "ts_code" in day_dp.columns \
            else pd.DataFrame()
        for _, event in first_boards.iterrows():
            ts_code = str(event["ts_code"])
            if ts_code not in day_dp_lookup.index:
                continue
            dp = day_dp_lookup.loc[ts_code]
            basic = None
            if (date, ts_code) in basic_lookup.index:
                basic = basic_lookup.loc[(date, ts_code)]
            top = None
            if (date, ts_code) in top_lookup.index:
                top = top_lookup.loc[(date, ts_code)]
            info = basic_info.loc[ts_code] if ts_code in basic_info.index \
                else None

            amount = to_float(dp["amount"])
            amount_yi = round(amount / 100000.0, 4) if amount is not None \
                else None
            vol_5_prev = to_float(dp["vol_5_prev"])
            vol = to_float(dp["vol"])
            vol_ratio = None
            if vol is not None and vol_5_prev is not None and vol_5_prev > 0:
                vol_ratio = round(vol / vol_5_prev, 4)
            circ_mv_yi = turnover_rate = None
            if basic is not None:
                circ_mv = to_float(basic["circ_mv"])
                if circ_mv is not None:
                    circ_mv_yi = round(circ_mv / 10000.0, 4)
                turnover_rate = to_float(basic["turnover_rate"])
                if turnover_rate is not None:
                    turnover_rate = round(turnover_rate, 4)
            high = to_float(dp["high"])
            low = to_float(dp["low"])
            open_ = to_float(dp["open"])
            pre_close = to_float(dp["pre_close"])
            close = to_float(dp["close"])
            open_position = None
            if high is not None and low is not None and high > low:
                open_position = round((open_ - low) / (high - low), 4)
            amplitude = None
            if pre_close is not None and pre_close > 0 \
                    and high is not None and low is not None:
                amplitude = round((high - low) / pre_close * 100, 4)
            close_5_prev = to_float(dp["close_5_prev"])
            prev5_pct_chg = None
            if close is not None and close_5_prev is not None \
                    and close_5_prev > 0:
                prev5_pct_chg = round((close / close_5_prev - 1) * 100, 4)
            list_date = info["list_date"] if info is not None else None
            name = info["name"] if info is not None else None
            top_count = 0
            if top is not None:
                top_count = int(top["event_count"])

            row = {
                "trade_date": date, "ts_code": ts_code, "name": name,
                "primary_source": event["primary_source"],
                "event_conflict": bool(event["event_conflict"]),
                "source_gap": bool(event["source_gap"]),
                "ll_limit_times": event["ll_limit_times"],
                "ll_first_time": event["ll_first_time"],
                "ll_open_times": event["ll_open_times"],
                "ll_amount": event["ll_amount"],
                "ll_limit_amount": event["ll_limit_amount"],
                "ll_float_mv": event["ll_float_mv"],
                "ll_total_mv": event["ll_total_mv"],
                "ll_turnover_ratio": event["ll_turnover_ratio"],
                "ll_fd_amount": event["ll_fd_amount"],
                "research_eligible_post_close":
                    bool(event["research_eligible_post_close"]),
                "ll_zero_time_sentinel": bool(event["ll_zero_time_sentinel"]),
                "list_date": list_date,
                "amount_yi": amount_yi,
                "vol_ratio": vol_ratio,
                "circ_mv_yi": circ_mv_yi,
                "turnover_rate": turnover_rate,
                "open_position": open_position,
                "amplitude": amplitude,
                "prev5_pct_chg": prev5_pct_chg,
                "top_list_event_count": top_count,
                "sh_index_pct": sh_pct,
                "sz_index_pct": sz_pct,
                "market_amount_yi": market_amount_yi,
                "market_amount_ratio_5d": market_amount_ratio_5d,
            }
            row.update(m_metrics)
            candidate_rows.append(row)
            candidate_keys.add((date, ts_code))

    candidates = pd.DataFrame(candidate_rows)
    if candidates.empty:
        raise RuntimeError("区间内没有 U 首板事件，无候选输入")

    # ---- 题材特征（流式过滤候选） ----
    concept_day = pd.read_csv(
        concept_dir / "concept_day.csv.gz", dtype={"trade_date": str},
        compression="gzip",
    )
    concept_day = concept_day.set_index(["trade_date", "concept_code"])

    csd = stream_filter_csv(
        concept_dir / "concept_stock_day.csv.gz", candidate_keys, "stock_code",
    )
    if not csd.empty:
        csd = csd.merge(
            concept_day[["u_member_count", "u_market_share", "hot_num"]],
            left_on=["trade_date", "concept_code"],
            right_index=True, how="left",
        )
        csd_group = csd.groupby(["trade_date", "stock_code"]).agg(
            concept_count=("concept_code", "nunique"),
            max_u_member_count=("u_member_count", "max"),
            max_u_market_share=("u_market_share", "max"),
            max_hot_num=("hot_num", "max"),
            max_is_top3_u_member=("is_top3_u_member", "max"),
        )
    else:
        csd_group = pd.DataFrame()

    scd = stream_filter_csv(
        concept_dir / "stock_concept_day.csv.gz", candidate_keys, "stock_code",
    )
    if not scd.empty:
        scd_group = scd.set_index(["trade_date", "stock_code"])[[
            "u_concept_count", "broad_u_concept_count",
            "mean_hot_num", "mean_u_member_ratio",
        ]]
    else:
        scd_group = pd.DataFrame()

    # ---- 竞价特征（D+1 盘前，仅诊断） ----
    auction_keys = {
        (d1_date, ts_code)
        for date, ts_code in candidate_keys
        for d1_date in [next_day_map.get(date)]
        if d1_date
    }
    auction_stock = stream_filter_csv(
        auction_dir / "auction_stock_day.csv.gz", auction_keys, "ts_code",
    )
    auction_market = pd.read_csv(
        auction_dir / "auction_market_day.csv.gz", dtype={"trade_date": str},
        compression="gzip",
    ).set_index("trade_date")
    cands_by_date = {
        date: group for date, group in candidates.groupby("trade_date")
    }
    auction_by_date = {
        date: group for date, group in auction_stock.groupby("trade_date")
    } if not auction_stock.empty else {}
    day_frame_indexed = day_frame.set_index(["trade_date", "ts_code"])

    # ---- 组装特征与评分 ----
    cols = contract["outputs"]["candidates"]["output_columns"]
    m_metrics_keys = ["prev_first_board_count", "broken_count", "broken_rate",
                      "max_board_height", "promotion_rate"]
    out_rows: list[dict[str, Any]] = []
    exclude_counter: dict[str, int] = {}
    top2_total = 0

    for date in event_dates:
        day_cands = cands_by_date.get(date)
        if day_cands is None or day_cands.empty:
            continue
        day_rows: list[dict[str, Any]] = []
        day_cand = day_cands.set_index("ts_code")
        d1_date = next_day_map.get(date)
        auction_day = auction_by_date.get(d1_date)
        if auction_day is not None:
            auction_day = auction_day.set_index("ts_code")
        else:
            auction_day = pd.DataFrame()
        for ts_code, row in day_cand.iterrows():
            rec: dict[str, Any] = {column: None for column in cols}
            rec["trade_date"] = date
            rec["ts_code"] = ts_code
            rec["name"] = row["name"]
            rec["primary_source"] = row["primary_source"]
            rec["event_conflict"] = row["event_conflict"]
            rec["source_gap"] = row["source_gap"]
            rec["ll_first_time"] = row["ll_first_time"]
            rec["ll_open_times"] = row["ll_open_times"]
            rec["ll_amount"] = row["ll_amount"]
            rec["ll_limit_amount"] = row["ll_limit_amount"]
            rec["ll_float_mv"] = row["ll_float_mv"]
            rec["ll_total_mv"] = row["ll_total_mv"]
            rec["ll_turnover_ratio"] = row["ll_turnover_ratio"]
            rec["ll_fd_amount"] = row["ll_fd_amount"]
            rec["limit_amount_ratio"] = None
            fd = to_float(row["ll_fd_amount"])
            amt = to_float(row["ll_amount"])
            if fd is not None and amt is not None and amt > 0:
                rec["limit_amount_ratio"] = round(fd / amt, 6)
            for key in m_metrics_keys:
                rec[key] = row[key]
            rec["sh_index_pct"] = row["sh_index_pct"]
            rec["market_amount_yi"] = row["market_amount_yi"]
            rec["market_amount_ratio_5d"] = row["market_amount_ratio_5d"]
            rec["amount_yi"] = row["amount_yi"]
            rec["vol_ratio"] = row["vol_ratio"]
            rec["circ_mv_yi"] = row["circ_mv_yi"]
            rec["turnover_rate"] = row["turnover_rate"]
            rec["open_position"] = row["open_position"]
            rec["amplitude"] = row["amplitude"]
            rec["prev5_pct_chg"] = row["prev5_pct_chg"]
            rec["top_list_event_count"] = row["top_list_event_count"]

            key = (date, ts_code)
            if not csd_group.empty and key in csd_group.index:
                csd_row = csd_group.loc[key]
                rec["concept_count"] = csd_row["concept_count"]
                rec["max_u_member_count"] = csd_row["max_u_member_count"]
                rec["max_u_market_share"] = csd_row["max_u_market_share"]
                rec["max_hot_num"] = csd_row["max_hot_num"]
                rec["max_is_top3_u_member"] = csd_row["max_is_top3_u_member"]
            if not scd_group.empty and key in scd_group.index:
                scd_row = scd_group.loc[key]
                rec["u_concept_count"] = scd_row["u_concept_count"]
                rec["broad_u_concept_count"] = scd_row["broad_u_concept_count"]
                rec["mean_hot_num"] = scd_row["mean_hot_num"]
                rec["mean_u_member_ratio"] = scd_row["mean_u_member_ratio"]

            if d1_date and not auction_day.empty \
                    and ts_code in auction_day.index:
                arow = auction_day.loc[ts_code]
                rec["d1_gap_pct"] = arow["gap_pct"]
                rec["d1_auction_amount"] = arow["auction_amount"]
                rec["d1_amount_rank"] = arow["amount_rank"]
                rec["d1_volume_ratio"] = arow["volume_ratio"]
                rec["d1_turnover_rate"] = arow["turnover_rate"]
            if d1_date and d1_date in auction_market.index:
                mrow = auction_market.loc[d1_date]
                rec["d1_market_amount_total"] = mrow["amount_total"]
                rec["d1_gap_positive_ratio"] = mrow["gap_positive_ratio"]
                rec["d1_symbol_count"] = mrow["symbol_count"]
            if d1_date:
                d1_key = (d1_date, ts_code)
                if d1_key in day_frame_indexed.index:
                    d1 = day_frame_indexed.loc[d1_key]
                    d1_pre = to_float(d1["pre_close"])
                    d1_high = to_float(d1["high"])
                    d1_low = to_float(d1["low"])
                    d1_open = to_float(d1["open"])
                    if d1_pre is not None and d1_pre > 0:
                        if d1_open is not None:
                            rec["d1_open_pct"] = round(
                                (d1_open / d1_pre - 1) * 100, 4
                            )
                        if d1_high is not None and d1_low is not None:
                            rec["d1_amplitude"] = round(
                                (d1_high - d1_low) / d1_pre * 100, 4
                            )
                    rec["d1_pct_chg"] = d1["pct_chg"]

            eligible, reasons = candidate_pool_eligible(
                {
                    "event_type": "U", "ll_limit_times": 1,
                    "research_eligible_post_close":
                        bool(row["research_eligible_post_close"]),
                    "event_conflict": row["event_conflict"],
                    "source_gap": row["source_gap"],
                    "ts_code": ts_code, "name": row["name"],
                    "trade_date": date, "list_date": row["list_date"],
                    "amount_yi": row["amount_yi"],
                    "ll_first_time": row["ll_first_time"],
                    "ll_zero_time_sentinel": row["ll_zero_time_sentinel"],
                    "d1_gap_pct": rec["d1_gap_pct"],
                },
                contract,
            )
            rec["excluded"] = not eligible
            rec["exclude_reasons"] = ";".join(reasons)
            for reason in reasons:
                exclude_counter[reason] = exclude_counter.get(reason, 0) + 1

            open_times_value = row["ll_open_times"]
            if open_times_value is not None:
                try:
                    open_times_value = None if bool(pd.isna(open_times_value)) \
                        else int(open_times_value)
                except (TypeError, ValueError):
                    open_times_value = None
            features = {
                "primary_source": rec["primary_source"],
                "ll_open_times": open_times_value,
                "ll_first_time": rec["ll_first_time"],
                "limit_amount_ratio": rec["limit_amount_ratio"],
                "max_u_market_share": rec["max_u_market_share"],
                "max_hot_num": rec["max_hot_num"],
                "broad_u_concept_count": rec["broad_u_concept_count"],
                "max_is_top3_u_member": rec["max_is_top3_u_member"],
                "amount_yi": rec["amount_yi"],
                "circ_mv_yi": rec["circ_mv_yi"],
                "vol_ratio": rec["vol_ratio"],
                "turnover_rate": rec["turnover_rate"],
                "top_list_event_count": rec["top_list_event_count"],
                "promotion_rate": rec["promotion_rate"],
                "broken_rate": rec["broken_rate"],
                "market_amount_yi": rec["market_amount_yi"],
                "sh_index_pct": rec["sh_index_pct"],
                "d1_gap_pct": rec["d1_gap_pct"],
                "d1_amount_rank": rec["d1_amount_rank"],
                "d1_volume_ratio": rec["d1_volume_ratio"],
                "d1_gap_positive_ratio": rec["d1_gap_positive_ratio"],
            }
            components, missing, concept_missing = score_components(
                features, contract
            )
            rec.update(components)
            rec["concept_missing_penalty_applied"] = concept_missing
            rec["total_score"] = total_score(
                components, contract, concept_missing
            )
            rec["missing_reason"] = ";".join(missing)
            rec["decision_time_scope"] = "pre_open"
            rec["auction_scope"] = "pre_open"
            day_rows.append(rec)

        if day_rows:
            ranked = rank_and_cut(pd.DataFrame(day_rows), contract)
            rec_by_code = {rec["ts_code"]: rec for rec in day_rows}
            for _, r in ranked.iterrows():
                rec = rec_by_code.get(r["ts_code"])
                if rec is not None:
                    rec["rank_in_day"] = r["rank_in_day"]
                    rec["is_top2"] = bool(r["is_top2"])
            top2_total += int(ranked["is_top2"].sum())
        out_rows.extend(day_rows)

    final = pd.DataFrame(out_rows)
    if final.empty:
        raise RuntimeError("没有输出候选行")
    final = final[cols]
    final = final.sort_values(["trade_date", "ts_code"]).reset_index(drop=True)
    for col in ("event_conflict", "source_gap", "excluded", "is_top2"):
        final[col] = final[col].astype(bool)
    final["row_hash"] = hash_series(final, [c for c in cols if c != "row_hash"])

    summary_rows: list[dict[str, Any]] = []
    count_by_date = final["trade_date"].value_counts().to_dict()
    for m_row in market_rows:
        srow = {column: None for column in
                contract["outputs"]["market_summary"]["output_columns"]}
        srow.update(m_row)
        srow["candidate_count"] = int(
            count_by_date.get(m_row["trade_date"], 0)
        )
        srow["decision_time_scope"] = "pre_open"
        summary_rows.append(srow)
    market_summary = pd.DataFrame(summary_rows)[
        contract["outputs"]["market_summary"]["output_columns"]
    ]
    market_summary["row_hash"] = hash_series(
        market_summary,
        [c for c in contract["outputs"]["market_summary"]["output_columns"]
         if c != "row_hash"],
    )

    # ---- 输出 ----
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = args.output_dir or (
        PROJECT_ROOT / "reports"
        / f"first_board_scoring_v1_1_dry_run_{start_date}_{end_date}_{commit[:12]}_{stamp}"
    )
    output_dir = output_dir.resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if output_dir.parent != reports_root:
        raise RuntimeError("dry-run 输出目录必须直接位于项目 reports/ 下")
    if output_dir.exists():
        raise RuntimeError(f"输出目录已存在，拒绝覆盖: {output_dir}")
    reports_root.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".first_board_scoring_v1_1_",
                                      dir=reports_root))
    os.chmod(temporary, 0o700)

    candidates_path = temporary / "candidates.csv.gz"
    market_path = temporary / "market_summary.csv.gz"
    summary_path = temporary / "summary.csv"
    audit_path = temporary / "audit.json"
    manifest_path = temporary / "manifest.json"
    final.to_csv(candidates_path, index=False, compression="gzip")
    market_summary.to_csv(market_path, index=False, compression="gzip")
    for path in (candidates_path, market_path):
        os.chmod(path, 0o600)

    audit = {
        "inputs": {
            "event_dir": str(event_dir.relative_to(PROJECT_ROOT)),
            "event_manifest_sha256": sha256(event_dir / "manifest.json"),
            "concept_dir": str(concept_dir.relative_to(PROJECT_ROOT)),
            "concept_manifest_sha256": sha256(concept_dir / "manifest.json"),
            "auction_dir": str(auction_dir.relative_to(PROJECT_ROOT)),
            "auction_manifest_sha256": sha256(auction_dir / "manifest.json"),
        },
        "transaction_read_only": read_only,
        "exclude_reason_counts": exclude_counter,
        "total_event_first_boards": len(final),
        "eligible_candidates": int((final["excluded"] == False).sum()),  # noqa: E712
        "top2_rows": top2_total,
        "concept_missing_penalized": int(
            (final["concept_missing_penalty_applied"] == True).sum()  # noqa: E712
        ),
        "trade_dates": len(event_dates),
        "first_board_dates": int(final["trade_date"].nunique()),
    }
    atomic_write_json(audit_path, audit)

    files = [
        {"file": "candidates.csv.gz", "rows": len(final),
         "unique_business_keys": int(
             final[["trade_date", "ts_code"]].drop_duplicates().shape[0]
         ), "sha256": sha256(candidates_path)},
        {"file": "market_summary.csv.gz", "rows": len(market_summary),
         "unique_business_keys": int(
             market_summary[["trade_date"]].drop_duplicates().shape[0]
         ), "sha256": sha256(market_path)},
    ]
    summary = pd.DataFrame([{
        "file": record["file"], "rows": record["rows"],
        "unique_business_keys": record["unique_business_keys"],
    } for record in files])
    summary.to_csv(summary_path, index=False)
    os.chmod(summary_path, 0o600)

    manifest = {
        "schema_version": 1,
        "mode": "first_board_scoring_v1_1_dry_run",
        "status": "complete",
        "started_at": datetime.now().isoformat(),
        "database": database_name,
        "database_user": database_user,
        "transaction_read_only": read_only,
        "start_date": start_date,
        "end_date": end_date,
        "git_commit": commit,
        "git_dirty": dirty,
        "contract": str(CONTRACT_PATH.relative_to(PROJECT_ROOT)),
        "contract_sha256": sha256(CONTRACT_PATH),
        "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
        "script_sha256": sha256(SCRIPT_PATH),
        "module_sha256": sha256(MODULE_PATH),
        "decision_time_policy": contract["decision_time_policy"],
        "scoring": contract["scoring"],
        "audit": audit,
        "files": files,
        "database_rows_modified": 0,
        "strategy_rows_modified": 0,
        "run_daily_modified": False,
    }
    atomic_write_json(manifest_path, manifest)
    manifest_sha = sha256(manifest_path)
    os.rename(temporary, output_dir)
    print(f"first_board_scoring v1.1 dry-run 完成：{output_dir}")
    print(f"  event_first_boards={len(final)} / eligible={audit['eligible_candidates']} "
          f"/ top2_rows={top2_total} / concept_missing_penalized="
          f"{audit['concept_missing_penalized']} / trade_dates={len(event_dates)}")
    print(f"  数据库写入：0 行 / transaction_read_only={read_only}")
    print(f"  manifest_sha256={manifest_sha}")


if __name__ == "__main__":
    main()
