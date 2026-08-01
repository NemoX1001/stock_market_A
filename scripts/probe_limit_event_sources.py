"""Read-only probe for limit-event, theme, and opening-auction sources."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import pandas as pd
from sqlalchemy import text

from runtime import PROJECT_ROOT, get_engine, get_tushare_pro, validate_trade_date


SCRIPT_PATH = Path(__file__).resolve()
SOURCE_START_DATES = {
    "kpl_list": "20180102",
    "limit_list_d": "20191128",
    "kpl_concept_cons": "20241014",
    "stk_auction": "20250116",
}
LIMIT_TYPES = ("U", "D", "Z")
KPL_TAGS = ("涨停", "炸板", "跌停", "自然涨停", "竞价")
DEFAULT_PAGE_SIZE = 3000
DEFAULT_MAX_PAGES = 50
DEFAULT_REQUESTS_PER_MINUTE = 120
DEFAULT_DAILY_REQUEST_BUDGET = 10_000

REQUIRED_COLUMNS = {
    "limit_list_d": [
        "trade_date", "ts_code", "industry", "name", "close", "pct_chg",
        "amount", "limit_amount", "float_mv", "total_mv", "turnover_ratio",
        "fd_amount", "first_time", "last_time", "open_times", "up_stat",
        "limit_times", "limit",
    ],
    "kpl_list": [
        "ts_code", "name", "trade_date", "lu_time", "ld_time", "open_time",
        "last_time", "lu_desc", "tag", "theme", "net_change", "bid_amount",
        "status", "bid_change", "bid_turnover", "lu_bid_vol", "pct_chg",
        "bid_pct_chg", "rt_pct_chg", "limit_order", "amount", "turnover_rate",
        "free_float", "lu_limit_order",
    ],
    "kpl_concept_cons": [
        "ts_code", "name", "con_name", "con_code", "trade_date", "desc",
        "hot_num",
    ],
    "stk_auction": [
        "ts_code", "trade_date", "vol", "price", "amount", "pre_close",
        "turnover_rate", "volume_ratio", "float_share",
    ],
}
KEY_COLUMNS = {
    "limit_list_d": ["trade_date", "ts_code", "limit"],
    "kpl_list": ["trade_date", "ts_code", "tag"],
    "kpl_concept_cons": ["trade_date", "ts_code", "con_code"],
    "stk_auction": ["trade_date", "ts_code"],
}


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_state() -> tuple[str, bool]:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    dirty = bool(
        subprocess.run(
            ["git", "status", "--porcelain"], cwd=PROJECT_ROOT, check=True,
            capture_output=True, text=True,
        ).stdout.strip()
    )
    return commit, dirty


def validate_parameters(
    *, page_size: int, max_pages: int, requests_per_minute: int,
    daily_request_budget: int, max_attempts: int,
) -> None:
    if not 1 <= page_size <= 3000:
        raise ValueError("page_size 必须在 1–3000 之间")
    if max_pages <= 0:
        raise ValueError("max_pages 必须大于 0")
    if not 1 <= requests_per_minute <= 200:
        raise ValueError("requests_per_minute 必须在 1–200 之间")
    if daily_request_budget <= 0:
        raise ValueError("daily_request_budget 必须大于 0")
    if max_attempts <= 0:
        raise ValueError("max_attempts 必须大于 0")


@dataclass
class ApiReader:
    minimum_interval: float
    max_attempts: int
    max_requests: int | None = None
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic
    _last_call_at: float | None = None
    request_count: int = 0

    def call(self, label: str, function: Callable[[], pd.DataFrame]) -> pd.DataFrame:
        for attempt in range(1, self.max_attempts + 1):
            if (
                self.max_requests is not None
                and self.request_count >= self.max_requests
            ):
                raise RuntimeError(
                    f"{label} 请求预算已耗尽: "
                    f"{self.request_count}/{self.max_requests}"
                )
            if self._last_call_at is not None:
                remaining = self.minimum_interval - (
                    self.monotonic() - self._last_call_at
                )
                if remaining > 0:
                    self.sleep(remaining)
            try:
                self.request_count += 1
                result = function()
                self._last_call_at = self.monotonic()
                if not isinstance(result, pd.DataFrame):
                    raise TypeError(f"{label} 未返回 DataFrame")
                return result
            except Exception as exc:
                self._last_call_at = self.monotonic()
                if attempt >= self.max_attempts:
                    raise RuntimeError(
                        f"{label} 连续 {attempt} 次失败：{type(exc).__name__}"
                    ) from exc
                delay = min(8.0, 0.5 * (2 ** (attempt - 1)))
                print(f"  {label} 第 {attempt} 次失败，{delay:.1f}s 后重试")
                self.sleep(delay)
        raise AssertionError("unreachable")


def validate_partition(
    frame: pd.DataFrame, *, endpoint: str, trade_date: str, allow_empty: bool,
) -> pd.DataFrame:
    required = REQUIRED_COLUMNS[endpoint]
    keys = KEY_COLUMNS[endpoint]
    if frame.empty and allow_empty:
        return pd.DataFrame(columns=required)
    missing = sorted(set(required) - set(frame.columns))
    if missing:
        raise RuntimeError(f"{endpoint}/{trade_date} 缺少字段: {missing}")
    result = frame[required].copy()
    if result.empty:
        raise RuntimeError(f"{endpoint}/{trade_date} 返回空集")
    if result[keys].isna().any().any():
        raise RuntimeError(f"{endpoint}/{trade_date} 存在空业务键")
    actual_dates = set(result["trade_date"].astype(str))
    if actual_dates != {trade_date}:
        raise RuntimeError(
            f"{endpoint}/{trade_date} 返回了其他日期: {sorted(actual_dates)}"
        )
    duplicate_count = int(result.duplicated(keys).sum())
    if duplicate_count:
        raise RuntimeError(
            f"{endpoint}/{trade_date} 存在 {duplicate_count} 条重复业务键"
        )
    return result


def key_set(frame: pd.DataFrame, columns: list[str]) -> set[tuple[str, ...]]:
    return {
        tuple(str(value) for value in row)
        for row in frame[columns].itertuples(index=False, name=None)
    }


def frame_summary(
    *, endpoint: str, partition: str, frame: pd.DataFrame,
    page: int | None = None, offset: int | None = None,
    capped: bool = False, complete: bool = True,
) -> dict[str, Any]:
    keys = KEY_COLUMNS[endpoint]
    return {
        "endpoint": endpoint,
        "partition": partition,
        "page": page,
        "offset": offset,
        "rows": int(len(frame)),
        "unique_keys": int(len(key_set(frame, keys))) if len(frame) else 0,
        "duplicate_keys": int(frame.duplicated(keys).sum()) if len(frame) else 0,
        "min_date": str(frame["trade_date"].min()) if len(frame) else None,
        "max_date": str(frame["trade_date"].max()) if len(frame) else None,
        "capped": bool(capped),
        "complete": bool(complete),
    }


def fetch_concept_pages(
    pro, reader: ApiReader, trade_date: str, *, page_size: int, max_pages: int,
) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    frames: list[pd.DataFrame] = []
    summaries: list[dict[str, Any]] = []
    seen: set[tuple[str, ...]] = set()
    complete = False
    for page_index in range(max_pages):
        offset = page_index * page_size
        raw = reader.call(
            f"kpl_concept_cons offset={offset}",
            lambda offset=offset: pro.kpl_concept_cons(
                trade_date=trade_date, limit=page_size, offset=offset
            ),
        )
        frame = validate_partition(
            raw, endpoint="kpl_concept_cons", trade_date=trade_date,
            allow_empty=page_index > 0,
        )
        keys = key_set(frame, KEY_COLUMNS["kpl_concept_cons"])
        overlap = seen & keys
        if overlap:
            raise RuntimeError(
                f"kpl_concept_cons/{trade_date} 第 {page_index + 1} 页与前页"
                f"重叠 {len(overlap)} 个业务键，分页不可靠"
            )
        seen.update(keys)
        is_last_page = len(frame) < page_size
        summaries.append(
            frame_summary(
                endpoint="kpl_concept_cons", partition="all", frame=frame,
                page=page_index + 1, offset=offset,
                capped=len(frame) == page_size, complete=is_last_page,
            )
        )
        if not frame.empty:
            frames.append(frame)
        if is_last_page:
            complete = True
            break
    if not complete:
        raise RuntimeError(
            f"kpl_concept_cons/{trade_date} 达到 max_pages={max_pages} 后仍未结束"
        )
    combined = (
        pd.concat(frames, ignore_index=True)
        if frames else pd.DataFrame(columns=REQUIRED_COLUMNS["kpl_concept_cons"])
    )
    if int(combined.duplicated(KEY_COLUMNS["kpl_concept_cons"]).sum()):
        raise RuntimeError(f"kpl_concept_cons/{trade_date} 合并后业务键重复")
    return combined, summaries


def fetch_probe_sources(
    pro, reader: ApiReader, trade_date: str, *, page_size: int, max_pages: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    summaries: list[dict[str, Any]] = []
    limit_frames: dict[str, pd.DataFrame] = {}
    for limit_type in LIMIT_TYPES:
        raw = reader.call(
            f"limit_list_d {limit_type}",
            lambda limit_type=limit_type: pro.limit_list_d(
                trade_date=trade_date, limit_type=limit_type
            ),
        )
        frame = validate_partition(
            raw, endpoint="limit_list_d", trade_date=trade_date,
            allow_empty=limit_type != "U",
        )
        limit_frames[limit_type] = frame
        summaries.append(frame_summary(
            endpoint="limit_list_d", partition=limit_type, frame=frame,
            capped=len(frame) >= 2500,
        ))

    kpl_frames: dict[str, pd.DataFrame] = {}
    for tag in KPL_TAGS:
        raw = reader.call(
            f"kpl_list {tag}",
            lambda tag=tag: pro.kpl_list(trade_date=trade_date, tag=tag),
        )
        frame = validate_partition(
            raw, endpoint="kpl_list", trade_date=trade_date,
            allow_empty=tag != "涨停",
        )
        kpl_frames[tag] = frame
        summaries.append(frame_summary(
            endpoint="kpl_list", partition=tag, frame=frame,
            capped=len(frame) >= 8000,
        ))
    combined_kpl_keys = pd.concat(
        [
            frame[KEY_COLUMNS["kpl_list"]]
            for frame in kpl_frames.values() if not frame.empty
        ],
        ignore_index=True,
    )
    duplicate_kpl = int(combined_kpl_keys.duplicated().sum())
    if duplicate_kpl:
        raise RuntimeError(
            f"kpl_list/{trade_date} 跨标签存在 {duplicate_kpl} 条重复业务键"
        )

    concepts, concept_summaries = fetch_concept_pages(
        pro, reader, trade_date, page_size=page_size, max_pages=max_pages
    )
    summaries.extend(concept_summaries)
    summaries.append(frame_summary(
        endpoint="kpl_concept_cons", partition="total", frame=concepts
    ))

    raw_auction = reader.call(
        "stk_auction", lambda: pro.stk_auction(trade_date=trade_date)
    )
    auction = validate_partition(
        raw_auction, endpoint="stk_auction", trade_date=trade_date,
        allow_empty=False,
    )
    summaries.append(frame_summary(
        endpoint="stk_auction", partition="all_instruments", frame=auction,
        capped=len(auction) >= 8000,
    ))
    return {
        "limit_list_d": limit_frames,
        "kpl_list": kpl_frames,
        "kpl_concept_cons": concepts,
        "stk_auction": auction,
    }, summaries


def load_reference_data(conn, trade_date: str) -> tuple[pd.DataFrame, set[str]]:
    reference = pd.read_sql(
        text("""
            SELECT p.ts_code, p.close, p.high, p.pre_close, p.up_limit,
                   p.down_limit, p.amount AS daily_amount_thousand,
                   b.circ_mv AS circ_mv_ten_thousand
            FROM daily_price p
            LEFT JOIN daily_basic b USING (ts_code, trade_date)
            WHERE p.trade_date = :trade_date
        """),
        conn,
        params={"trade_date": trade_date},
    )
    if reference.empty:
        raise RuntimeError(f"daily_price/{trade_date} 为空，无法进行单位对账")
    stock_codes = {
        str(value)
        for value in conn.execute(text("SELECT ts_code FROM stock_basic")).scalars()
    }
    return reference, stock_codes


def ratio_stats(left: pd.Series, right: pd.Series) -> dict[str, Any]:
    values = pd.DataFrame({
        "left": pd.to_numeric(left, errors="coerce").to_numpy(),
        "right": pd.to_numeric(right, errors="coerce").to_numpy(),
    }).dropna()
    values = values[(values["left"] > 0) & (values["right"] > 0)]
    ratios = values["left"] / values["right"]
    if ratios.empty:
        return {"sample_count": 0, "median": None, "p05": None, "p95": None}
    return {
        "sample_count": int(len(ratios)),
        "median": round(float(ratios.median()), 8),
        "p05": round(float(ratios.quantile(0.05)), 8),
        "p95": round(float(ratios.quantile(0.95)), 8),
    }


def checked_ratio(
    name: str, left: pd.Series, right: pd.Series, *, expected: float = 1.0,
    tolerance: float = 0.001, minimum_samples: int = 10,
) -> dict[str, Any]:
    result = ratio_stats(left, right)
    result.update({
        "name": name, "expected_ratio": expected, "tolerance": tolerance,
    })
    result["passed"] = bool(
        result["sample_count"] >= minimum_samples
        and result["p05"] is not None and result["p95"] is not None
        and abs(result["p05"] - expected) <= tolerance
        and abs(result["p95"] - expected) <= tolerance
    )
    return result


def require_unit_checks(unit_checks: list[dict[str, Any]]) -> None:
    failed = [
        str(check["name"])
        for check in unit_checks
        if check.get("passed") is False
    ]
    if failed:
        raise RuntimeError(f"必需单位检查失败: {', '.join(failed)}")


def build_quality_report(
    sources: dict[str, Any], reference: pd.DataFrame, stock_codes: set[str],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    limit_up = sources["limit_list_d"]["U"]
    kpl_up = sources["kpl_list"]["涨停"]
    auction = sources["stk_auction"]
    limit_join = limit_up.merge(reference, on="ts_code", how="inner")
    kpl_join = kpl_up.merge(reference, on="ts_code", how="inner")
    auction_join = auction.merge(reference, on="ts_code", how="inner")

    unit_checks = [
        checked_ratio(
            "limit_list_d.amount_yuan", limit_join["amount"],
            limit_join["daily_amount_thousand"] * 1000,
        ),
        checked_ratio(
            "limit_list_d.float_mv_yuan", limit_join["float_mv"],
            limit_join["circ_mv_ten_thousand"] * 10000,
        ),
        checked_ratio(
            "kpl_list.amount_yuan", kpl_join["amount"],
            kpl_join["daily_amount_thousand"] * 1000,
        ),
        checked_ratio(
            "stk_auction.amount_yuan_vol_shares", auction["amount"],
            pd.to_numeric(auction["price"], errors="coerce")
            * pd.to_numeric(auction["vol"], errors="coerce"),
        ),
        checked_ratio(
            "stk_auction.float_share_ten_thousand_shares",
            auction["turnover_rate"],
            pd.to_numeric(auction["vol"], errors="coerce")
            / (pd.to_numeric(auction["float_share"], errors="coerce") * 10000)
            * 100,
        ),
    ]
    kpl_free_float = ratio_stats(
        kpl_join["free_float"], kpl_join["circ_mv_ten_thousand"] * 10000
    )
    kpl_free_float.update({
        "name": "kpl_list.free_float_to_circ_mv_observation",
        "interpretation": (
            "同为元口径但定义不同；free_float 是实际自由流通市值，禁止替代 circ_mv"
        ),
        "passed": None,
    })
    unit_checks.append(kpl_free_float)

    numeric_close = pd.to_numeric(reference["close"], errors="coerce")
    numeric_limit = pd.to_numeric(reference["up_limit"], errors="coerce")
    daily_closed = set(
        reference.loc[
            numeric_limit.notna() & ((numeric_close - numeric_limit).abs() <= 0.0001),
            "ts_code",
        ].astype(str)
    )
    limit_codes = set(limit_up["ts_code"].astype(str))
    kpl_codes = set(kpl_up["ts_code"].astype(str))
    pre_close_left = pd.to_numeric(auction_join["pre_close_x"], errors="coerce")
    pre_close_right = pd.to_numeric(auction_join["pre_close_y"], errors="coerce")
    comparable = pre_close_left.notna() & pre_close_right.notna()
    mismatch = int(
        ((pre_close_left - pre_close_right).abs() > 0.0001)[comparable].sum()
    )
    cross_checks = {
        "daily_closed_limit_count": len(daily_closed),
        "limit_list_d_u_count": len(limit_codes),
        "kpl_list_up_count": len(kpl_codes),
        "daily_closed_not_in_limit_list_d": len(daily_closed - limit_codes),
        "limit_list_d_not_in_daily_closed": len(limit_codes - daily_closed),
        "kpl_not_in_limit_list_d": len(kpl_codes - limit_codes),
        "limit_list_d_not_in_kpl": len(limit_codes - kpl_codes),
        "auction_all_instruments": int(len(auction)),
        "auction_a_share_codes": int(
            auction["ts_code"].astype(str).isin(stock_codes).sum()
        ),
        "auction_pre_close_comparable": int(comparable.sum()),
        "auction_pre_close_mismatch": mismatch,
        "daily_closed_not_in_limit_list_d_codes": sorted(
            daily_closed - limit_codes
        ),
        "limit_list_d_not_in_daily_closed_codes": sorted(
            limit_codes - daily_closed
        ),
        "kpl_not_in_limit_list_d_codes": sorted(kpl_codes - limit_codes),
        "limit_list_d_not_in_kpl_codes": sorted(limit_codes - kpl_codes),
    }
    return unit_checks, cross_checks


def fetch_trade_dates(
    pro, reader: ApiReader, start_date: str, end_date: str,
) -> list[str]:
    frame = reader.call(
        "trade_cal",
        lambda: pro.trade_cal(
            exchange="SSE", start_date=start_date, end_date=end_date,
            is_open="1", fields="cal_date,is_open",
        ),
    )
    if frame.empty or "cal_date" not in frame:
        raise RuntimeError("trade_cal 未返回交易日")
    dates = sorted(set(frame["cal_date"].astype(str)))
    if dates[0] != start_date or dates[-1] != end_date:
        raise RuntimeError(
            "trade_cal 日期覆盖不完整: "
            f"请求 {start_date}–{end_date}，返回 {dates[0]}–{dates[-1]}"
        )
    return dates


def build_call_plan(
    trade_dates: list[str], *, concept_pages_at_probe: int,
    sample_rows: dict[str, int], requests_per_minute: int,
    daily_request_budget: int,
) -> dict[str, Any]:
    counts = {
        endpoint: sum(date >= start for date in trade_dates)
        for endpoint, start in SOURCE_START_DATES.items()
    }
    endpoint_plan = {
        "kpl_list": {
            "trade_dates": counts["kpl_list"],
            "partitions_per_date": len(KPL_TAGS),
            "estimated_requests": counts["kpl_list"] * len(KPL_TAGS),
            "estimated_rows": counts["kpl_list"] * sample_rows["kpl_list"],
        },
        "limit_list_d": {
            "trade_dates": counts["limit_list_d"],
            "partitions_per_date": len(LIMIT_TYPES),
            "estimated_requests": counts["limit_list_d"] * len(LIMIT_TYPES),
            "estimated_rows": counts["limit_list_d"] * sample_rows["limit_list_d"],
        },
        "kpl_concept_cons": {
            "trade_dates": counts["kpl_concept_cons"],
            "pages_per_date_estimate": concept_pages_at_probe,
            "estimated_requests": counts["kpl_concept_cons"] * concept_pages_at_probe,
            "estimated_rows": counts["kpl_concept_cons"] * sample_rows["kpl_concept_cons"],
        },
        "stk_auction": {
            "trade_dates": counts["stk_auction"],
            "partitions_per_date": 1,
            "estimated_requests": counts["stk_auction"],
            "estimated_rows": counts["stk_auction"] * sample_rows["stk_auction"],
        },
    }
    estimated_requests = sum(
        details["estimated_requests"] for details in endpoint_plan.values()
    )
    estimated_rows = sum(details["estimated_rows"] for details in endpoint_plan.values())
    return {
        "basis": "probe_date_row_counts_and_concept_page_count",
        "warning": "历史行数和题材页数会变化，以下仅用于容量规划，不是验收期望值",
        "endpoints": endpoint_plan,
        "estimated_requests": estimated_requests,
        "estimated_rows": estimated_rows,
        "requests_per_minute": requests_per_minute,
        "estimated_minutes_at_rate_limit": round(
            estimated_requests / requests_per_minute, 1
        ),
        "daily_request_budget": daily_request_budget,
        "minimum_request_budget_days": math.ceil(
            estimated_requests / daily_request_budget
        ),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="只读验证涨停事件、题材和集合竞价数据源，生成 CSV/JSON dry-run 清单"
    )
    parser.add_argument("trade_date", help="现有数据库数据完整的交易日 YYYYMMDD")
    parser.add_argument("--output-prefix", type=Path)
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE)
    parser.add_argument("--max-pages", type=int, default=DEFAULT_MAX_PAGES)
    parser.add_argument(
        "--requests-per-minute", type=int, default=DEFAULT_REQUESTS_PER_MINUTE
    )
    parser.add_argument(
        "--daily-request-budget", type=int, default=DEFAULT_DAILY_REQUEST_BUDGET
    )
    parser.add_argument("--max-attempts", type=int, default=3)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    trade_date = validate_trade_date(args.trade_date)
    validate_parameters(
        page_size=args.page_size, max_pages=args.max_pages,
        requests_per_minute=args.requests_per_minute,
        daily_request_budget=args.daily_request_budget,
        max_attempts=args.max_attempts,
    )
    if trade_date < max(SOURCE_START_DATES.values()):
        raise ValueError("探测日期必须不早于四源共同起点 20250116")

    output_prefix = args.output_prefix or (
        PROJECT_ROOT / "reports" / f"limit_event_source_probe_{trade_date}"
    )
    output_prefix.parent.mkdir(parents=True, exist_ok=True)
    summary_path = Path(f"{output_prefix}.csv")
    partial_summary_path = Path(f"{summary_path}.partial")
    manifest_path = Path(f"{output_prefix}.json")
    commit, dirty = git_state()
    started_at = datetime.now().astimezone()
    pro = get_tushare_pro()
    engine = get_engine()
    reader = ApiReader(
        minimum_interval=60.0 / args.requests_per_minute,
        max_attempts=args.max_attempts,
        max_requests=args.daily_request_budget,
    )
    try:
        print(
            f"只读数据源探针：{trade_date}，Git {commit[:12]} "
            f"({'dirty' if dirty else 'clean'})"
        )
        sources, summaries = fetch_probe_sources(
            pro, reader, trade_date, page_size=args.page_size,
            max_pages=args.max_pages,
        )
        with engine.connect() as conn:
            transaction = conn.begin()
            conn.execute(text("SET TRANSACTION READ ONLY"))
            read_only = str(conn.execute(text("SHOW transaction_read_only")).scalar())
            if read_only != "on":
                raise RuntimeError(
                    f"数据库事务未进入只读状态: transaction_read_only={read_only}"
                )
            reference, stock_codes = load_reference_data(conn, trade_date)
            transaction.rollback()
        unit_checks, cross_checks = build_quality_report(
            sources, reference, stock_codes
        )
        require_unit_checks(unit_checks)
        trade_dates = fetch_trade_dates(
            pro, reader, min(SOURCE_START_DATES.values()), trade_date
        )
        concept_summaries = [
            row for row in summaries
            if row["endpoint"] == "kpl_concept_cons" and row["partition"] == "all"
        ]
        limit_frames = sources["limit_list_d"]
        kpl_frames = sources["kpl_list"]
        concepts = sources["kpl_concept_cons"]
        auction = sources["stk_auction"]
        sample_rows = {
            "limit_list_d": sum(len(frame) for frame in limit_frames.values()),
            "kpl_list": sum(len(frame) for frame in kpl_frames.values()),
            "kpl_concept_cons": len(concepts),
            "stk_auction": len(auction),
        }
        call_plan = build_call_plan(
            trade_dates, concept_pages_at_probe=len(concept_summaries),
            sample_rows=sample_rows,
            requests_per_minute=args.requests_per_minute,
            daily_request_budget=args.daily_request_budget,
        )

        summary_frame = pd.DataFrame(summaries)
        summary_frame.to_csv(partial_summary_path, index=False)
        partial_summary_path.replace(summary_path)
        manifest = {
            "mode": "read_only_source_probe",
            "trade_date": trade_date,
            "generated_at": datetime.now().astimezone().isoformat(),
            "started_at": started_at.isoformat(),
            "git_commit": commit,
            "git_dirty": dirty,
            "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
            "script_sha256": file_sha256(SCRIPT_PATH),
            "database_access": "read_only_transaction",
            "transaction_read_only": read_only,
            "database_rows_modified": 0,
            "source_start_dates": SOURCE_START_DATES,
            "probe_request_count": reader.request_count,
            "page_size": args.page_size,
            "concept_pagination": {
                "complete": True,
                "pages": len(concept_summaries),
                "page_rows": [row["rows"] for row in concept_summaries],
                "rows": len(concepts),
                "unique_keys": len(
                    key_set(concepts, KEY_COLUMNS["kpl_concept_cons"])
                ),
            },
            "sample_rows": sample_rows,
            "unit_checks": unit_checks,
            "required_unit_checks_passed": all(
                check["passed"] is True for check in unit_checks
                if check["passed"] is not None
            ),
            "cross_checks": cross_checks,
            "call_plan": call_plan,
            "summary_csv": summary_path.name,
            "summary_sha256": file_sha256(summary_path),
            "warnings": [
                "kpl_list.free_float 与 daily_basic.circ_mv 定义不同，禁止互相替代",
                "历史题材和涨停原因的当时可用时间未知，只能标记 availability_unknown",
                "使用最终集合竞价特征时，禁止假设以同一次 9:25 竞价价格成交",
                "容量估算基于单个探测日，只用于规划",
            ],
        }
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
        )
    finally:
        engine.dispose()

    print(
        f"分页完成：{manifest['concept_pagination']['rows']} 行 / "
        f"{manifest['concept_pagination']['pages']} 页"
    )
    print(f"单位检查：{'通过' if manifest['required_unit_checks_passed'] else '失败'}")
    print(f"估算请求：{manifest['call_plan']['estimated_requests']} 次")
    print(f"分区摘要：{summary_path}")
    print(f"dry-run 清单：{manifest_path}")


if __name__ == "__main__":
    main()
