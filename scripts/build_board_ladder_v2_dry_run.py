"""只读生成 board_ladder v2（连板梯队）候选与市场摘要本地研究资产。

设计依据：docs/BOARD_LADDER_V2_DESIGN.md 与 schemas/board_ladder_v2.json。
本工具没有 --apply，不写数据库，不接入 run_daily.py；只向 reports/ 写本地研究
CSV。输入为三个研究层冻结产物（契约 frozen_binding 绑定目录 + 文件 SHA-256）+
daily_price/stock_basic/index_daily/daily_basic/top_list 只读 SQL。要求工作树
干净并绑定冻结提交与脚本/契约哈希。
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

from board_ladder_v2 import (
    CONTRACT_PATH,
    board_streak_from_event,
    candidate_pool_eligible_v2,
    layer_of,
    load_contract,
    rank_and_cut_per_layer,
)
from first_board_scoring import market_metrics_day
from limit_list_d_publication import (
    engine_for_database,
    require_read_only,
    sha256,
    validate_database_name,
)
from runtime import PROJECT_ROOT


SCRIPT_PATH = Path(__file__).resolve()
MODULE_PATH = PROJECT_ROOT / "scripts" / "board_ladder_v2.py"
CORE_V1_PATH = PROJECT_ROOT / "scripts" / "first_board_scoring.py"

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


def check_contract_binding(contract: dict[str, Any]) -> None:
    binding = contract["frozen_binding"]
    for dir_key in ("event_dir", "concept_dir", "auction_dir"):
        run_dir = (PROJECT_ROOT / binding[dir_key]).resolve()
        if run_dir.parent != (PROJECT_ROOT / "reports").resolve():
            raise RuntimeError(f"frozen_binding {dir_key} 超出 reports/")
    file_keys = {
        "event_normalized_sha256": "normalized.csv.gz",
        "concept_day_sha256": "concept_day.csv.gz",
        "concept_stock_day_sha256": "concept_stock_day.csv.gz",
        "stock_concept_day_sha256": "stock_concept_day.csv.gz",
        "auction_stock_day_sha256": "auction_stock_day.csv.gz",
        "auction_market_day_sha256": "auction_market_day.csv.gz",
    }
    for hash_key, filename in file_keys.items():
        dir_key = "event_dir" if hash_key.startswith("event") else (
            "concept_dir" if hash_key.startswith(("concept_", "stock_"))
            else "auction_dir"
        )
        path = (PROJECT_ROOT / binding[dir_key]) / filename
        if not path.is_file():
            raise RuntimeError(f"frozen_binding 文件缺失: {path}")
        if sha256(path) != binding[hash_key]:
            raise RuntimeError(f"frozen_binding {hash_key} 与 {path} 不一致")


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
        description="只读生成 board_ladder v2 候选与市场摘要；没有写库入口"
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
        raise RuntimeError("工作树不干净，拒绝生成不可复现的 board_ladder v2 dry-run")
    contract = load_contract()
    check_contract_binding(contract)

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
    first_board_by_date = events[events["_is_first_board"]].groupby(
        "trade_date"
    )["ts_code"].apply(lambda codes: set(codes)).to_dict()
    # ---- 板高解析（U 事件，全市场口径）必须早于 events_by_date 物化 ----
    events["board_streak"] = events.apply(board_streak_from_event, axis=1)
    u_events = events[events["event_type"] == "U"]
    streak_parsed = int(u_events["board_streak"].notna().sum())
    streak_gt4 = int((u_events["board_streak"] > 4).sum())
    streak_unparsed = int(u_events["board_streak"].isna().sum())
    prev_day_map: dict[str, str] = {
        date: event_dates[index - 1]
        for index, date in enumerate(event_dates) if index > 0
    }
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
        prev_date = prev_day_map.get(date)
        prev_date_codes = first_board_by_date.get(prev_date, set()) \
            if prev_date else set()
        day_dp = day_frame_by_date.get(date, pd.DataFrame())
        promotion_count = 0
        if prev_date_codes and not day_dp.empty:
            d_limits = day_dp[day_dp["ts_code"].isin(prev_date_codes)]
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

        day_u = day_events[day_events["event_type"] == "U"]
        if day_u.empty:
            continue
        day_dp_lookup = day_dp.set_index("ts_code") \
            if not day_dp.empty and "ts_code" in day_dp.columns \
            else pd.DataFrame()
        for _, event in day_u.iterrows():
            ts_code = str(event["ts_code"])
            streak = event["board_streak"]
            if streak is None or pd.isna(streak) or int(streak) > 4:
                continue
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
                "board_streak": int(streak),
                "layer": layer_of(streak, contract),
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
        raise RuntimeError("区间内没有 N∈[1,4] 的 U 事件，无候选输入")

    # ---- 题材特征（流式过滤候选 + 概念日合并） ----
    concept_day = pd.read_csv(
        concept_dir / "concept_day.csv.gz", dtype={"trade_date": str},
        compression="gzip",
    )
    day_max_u_market_share = concept_day.groupby("trade_date")[
        "u_market_share"
    ].max().to_dict()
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
                and share == to_float(
                    day_max_u_market_share.get(str(row["trade_date"]))
                )
                and rank is not None and int(rank) == 1
            )
    else:
        csd_group = pd.DataFrame()
        theme_leader_map = {}

    scd = stream_filter_csv(
        concept_dir / "stock_concept_day.csv.gz", candidate_keys, "stock_code",
    )
    if not scd.empty:
        scd_group = scd.set_index(["trade_date", "stock_code"])[[
            "u_concept_count", "broad_u_concept_count", "mean_hot_num",
            "mean_u_member_ratio",
        ]]
    else:
        scd_group = pd.DataFrame()

    # ---- 竞价特征（D+1 盘前，审计） ----
    auction_keys: set[tuple[str, str]] = set()
    for date, ts_code in candidate_keys:
        d1_date = next_day_map.get(date)
        if d1_date:
            auction_keys.add((d1_date, ts_code))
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

    # ---- 组装特征与分层中性截断 ----
    cols = contract["outputs"]["candidates.csv.gz"]["output_columns"]
    m_metrics_keys = ["prev_first_board_count", "broken_count", "broken_rate",
                      "max_board_height", "promotion_rate"]
    out_rows: list[dict[str, Any]] = []
    exclude_counter: dict[str, int] = {}
    top2_total = 0
    layer_eligible: dict[str, int] = {"L1": 0, "L2": 0, "L3": 0}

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
            rec["board_streak"] = row["board_streak"]
            rec["layer"] = row["layer"]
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
            rec["theme_leader"] = theme_leader_map.get(key, False)
            diffusion = to_float(rec["max_u_member_count"])
            rec["theme_diffusion_ge3"] = (
                diffusion is not None and diffusion >= 3
            )
            day_max_height = to_float(row["max_board_height"]) or 0
            rec["height_gap"] = round(day_max_height - int(row["board_streak"]), 2)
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

            eligible, reasons = candidate_pool_eligible_v2(
                {
                    "event_type": "U",
                    "board_streak": row["board_streak"],
                    "research_eligible_post_close":
                        bool(row["research_eligible_post_close"]),
                    "event_conflict": row["event_conflict"],
                    "source_gap": row["source_gap"],
                    "ts_code": ts_code, "name": row["name"],
                    "trade_date": date, "list_date": row["list_date"],
                    "amount_yi": row["amount_yi"],
                    "ll_first_time": row["ll_first_time"],
                    "ll_zero_time_sentinel": row["ll_zero_time_sentinel"],
                },
                contract,
            )
            rec["excluded"] = not eligible
            rec["exclude_reasons"] = ";".join(reasons)
            for reason in reasons:
                exclude_counter[reason] = exclude_counter.get(reason, 0) + 1
            rec["missing_reason"] = ""
            rec["decision_time_scope"] = "post_close"
            rec["auction_scope"] = "post_close_only"
            if eligible:
                layer_eligible[row["layer"]] = \
                    layer_eligible.get(row["layer"], 0) + 1
            day_rows.append(rec)

        if day_rows:
            ranked = rank_and_cut_per_layer(pd.DataFrame(day_rows), contract)
            rec_by_code = {
                (rec["ts_code"], rec["layer"]): rec for rec in day_rows
            }
            for _, r in ranked.iterrows():
                rec = rec_by_code.get((r["ts_code"], r["layer"]))
                if rec is not None:
                    rec["rank_in_day"] = r["rank_in_day"]
                    rec["is_top2"] = bool(r["is_top2"])
            top2_total += int(ranked["is_top2"].sum())
        out_rows.extend(day_rows)

    final = pd.DataFrame(out_rows)
    if final.empty:
        raise RuntimeError("没有输出候选行")
    final = final[cols]
    final = final.sort_values(
        ["trade_date", "layer", "ts_code"]
    ).reset_index(drop=True)
    for col in contract["bool_columns"]:
        if col in final.columns:
            final[col] = final[col].astype(bool)
    final["row_hash"] = hash_series(final, [c for c in cols if c != "row_hash"])

    summary_rows: list[dict[str, Any]] = []
    count_by_date = final["trade_date"].value_counts().to_dict()
    for m_row in market_rows:
        srow = {column: None for column in
                contract["outputs"]["market_summary.csv.gz"]["output_columns"]}
        srow.update(m_row)
        srow["day_max_u_market_share"] = day_max_u_market_share.get(
            str(m_row["trade_date"])
        )
        srow["candidate_count"] = int(
            count_by_date.get(m_row["trade_date"], 0)
        )
        srow["decision_time_scope"] = "post_close"
        summary_rows.append(srow)
    market_summary = pd.DataFrame(summary_rows)[
        contract["outputs"]["market_summary.csv.gz"]["output_columns"]
    ]
    market_summary["row_hash"] = hash_series(
        market_summary,
        [c for c in contract["outputs"]["market_summary.csv.gz"]
         ["output_columns"] if c != "row_hash"],
    )

    # ---- 输出 ----
    eligible_rows = int((final["excluded"] == False).sum())  # noqa: E712
    trade_dates = int(final["trade_date"].nunique())
    all_dates = {m["trade_date"] for m in market_rows}
    empty_trade_dates = len(all_dates - set(final["trade_date"].unique()))

    audit = {
        "mode": "board_ladder_v2_report",
        "frozen_commit": commit,
        "current_commit": commit,
        "git_dirty": False,
        "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
        "script_sha256": sha256(SCRIPT_PATH),
        "core": str(MODULE_PATH.relative_to(PROJECT_ROOT)),
        "core_sha256": sha256(MODULE_PATH),
        "core_v1": str(CORE_V1_PATH.relative_to(PROJECT_ROOT)),
        "core_v1_sha256": sha256(CORE_V1_PATH),
        "contract": str(CONTRACT_PATH.relative_to(PROJECT_ROOT)),
        "contract_sha256": sha256(CONTRACT_PATH),
        "inputs": {
            "event_dir": contract["frozen_binding"]["event_dir"],
            "event_manifest_sha256": sha256(event_dir / "manifest.json"),
            "event_normalized_sha256":
                contract["frozen_binding"]["event_normalized_sha256"],
            "concept_dir": contract["frozen_binding"]["concept_dir"],
            "concept_manifest_sha256": sha256(concept_dir / "manifest.json"),
            "concept_day_sha256":
                contract["frozen_binding"]["concept_day_sha256"],
            "concept_stock_day_sha256":
                contract["frozen_binding"]["concept_stock_day_sha256"],
            "stock_concept_day_sha256":
                contract["frozen_binding"]["stock_concept_day_sha256"],
            "auction_dir": contract["frozen_binding"]["auction_dir"],
            "auction_manifest_sha256": sha256(auction_dir / "manifest.json"),
            "auction_stock_day_sha256":
                contract["frozen_binding"]["auction_stock_day_sha256"],
            "auction_market_day_sha256":
                contract["frozen_binding"]["auction_market_day_sha256"],
        },
        "database": {
            "used": True, "actual_database": actual_database,
            "user": database_user,
            "transaction_read_only": read_only, "database_writes": 0,
        },
        "window": {
            "start_date": start_date, "end_date": end_date,
        },
        "counts": {
            "events_u": int(len(u_events)),
            "streak_parsed": streak_parsed,
            "streak_gt4_events": streak_gt4,
            "streak_unparsed_events": streak_unparsed,
            "pool_rows": int(len(final)),
            "eligible_rows": eligible_rows,
            "excluded_rows": int(len(final)) - eligible_rows,
            "top2_rows": top2_total,
            "trade_dates": trade_dates,
            "empty_trade_dates": empty_trade_dates,
            "layer_rows": {
                layer: int((final["layer"] == layer).sum())
                for layer in ("L1", "L2", "L3")
            },
            "layer_eligible": layer_eligible,
        },
        "exclude_reason_counts": exclude_counter,
    }

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = args.output_dir or (
        PROJECT_ROOT / "reports"
        / f"board_ladder_v2_dry_run_{start_date}_{end_date}_{commit[:12]}_{stamp}"
    )
    output_dir = output_dir.resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if output_dir.parent != reports_root:
        raise RuntimeError("输出目录必须是 reports/ 下的直接子目录")
    temporary = Path(tempfile.mkdtemp(
        prefix=".board_ladder_v2_", dir=reports_root
    ))
    os.chmod(temporary, 0o700)

    files: list[dict[str, Any]] = []
    for filename, frame, key_columns in (
        ("candidates.csv.gz", final,
         contract["outputs"]["candidates.csv.gz"]["business_keys"]),
        ("market_summary.csv.gz", market_summary,
         contract["outputs"]["market_summary.csv.gz"]["business_keys"]),
    ):
        path = temporary / filename
        with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
            frame.to_csv(stream, index=False)
        os.chmod(path, 0o600)
        files.append({
            "file": filename,
            "rows": int(len(frame)),
            "unique_business_keys": int(
                frame[key_columns].drop_duplicates().shape[0]
            ),
            "sha256": sha256(path),
        })

    audit_path = temporary / "audit.json"
    audit_path.write_text(
        json.dumps(audit, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.chmod(audit_path, 0o600)
    audit_sha = sha256(audit_path)

    manifest = {
        "schema_version": 1,
        "mode": "board_ladder_v2_report",
        "status": "complete",
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "start_date": start_date,
        "end_date": end_date,
        "git_commit": commit,
        "git_dirty": False,
        "frozen_commit": audit["frozen_commit"],
        "contract": audit["contract"],
        "contract_sha256": audit["contract_sha256"],
        "script": audit["script"],
        "script_sha256": audit["script_sha256"],
        "module_sha256": audit["core_sha256"],
        "decision_time_policy": contract["decision_time_policy"],
        "inputs": audit["inputs"],
        "files": files,
        "audit_sha256": audit_sha,
        "database_rows_modified": 0,
        "strategy_rows_modified": 0,
        "run_daily_modified": False,
        "transaction_read_only": read_only,
    }
    manifest_path = temporary / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.chmod(manifest_path, 0o600)

    if output_dir.exists():
        raise RuntimeError(f"输出目录已存在: {output_dir}")
    temporary.rename(output_dir)

    counts = audit["counts"]
    print(f"board_ladder v2 dry-run 完成：{output_dir}")
    print(
        f"  pool={counts['pool_rows']}（L1={counts['layer_rows']['L1']} "
        f"L2={counts['layer_rows']['L2']} L3={counts['layer_rows']['L3']}）"
    )
    print(
        f"  eligible={counts['eligible_rows']}（L1={layer_eligible.get('L1', 0)} "
        f"L2={layer_eligible.get('L2', 0)} L3={layer_eligible.get('L3', 0)}）"
        f" / top2={counts['top2_rows']}"
    )
    print(
        f"  事件口径：U={counts['events_u']} / 解析={counts['streak_parsed']} "
        f"/ 5板+={counts['streak_gt4_events']} / 未解析={counts['streak_unparsed_events']}"
    )
    print(
        f"  交易日={counts['trade_dates']} / 空仓日={counts['empty_trade_dates']}"
    )
    print(f"  数据库写入：0 行 / transaction_read_only={read_only}")
    print(f"  manifest_sha256={sha256(output_dir / 'manifest.json')}")


if __name__ == "__main__":
    main()
