"""只读生成 first_board_scoring v1.4 walk-forward 报告本地研究资产（市场状态空仓）。

设计依据：docs/WALK_FORWARD_V1_4_DESIGN.md、docs/FIRST_BOARD_SCORING_V1_4_DESIGN.md
与 schemas/walk_forward_v1_4.json。
本工具没有 --apply，不写数据库，不接入 run_daily.py；只向 reports/ 写本地研究 CSV。
输入为候选构建器冻结产物（eb33675，manifest SHA-256 06f6c5d5...eae1c，v1.4 风险过滤 +
中性截断）+ daily_price/index_daily/strategy_picks_versioned 只读 SQL。要求工作树干净
并绑定冻结提交与脚本/契约哈希。
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

from limit_list_d_publication import (
    engine_for_database,
    require_read_only,
    sha256,
    validate_database_name,
)
from runtime import PROJECT_ROOT
from walk_forward_v1_4 import (
    CONTRACT_PATH,
    has_prices,
    calmar_ratio,
    compute_gates,
    group_performance,
    hash_series,
    index_benchmark,
    load_contract,
    mother_signal_returns,
    one_word_limit_down,
    one_word_limit_up,
    rolling_windows,
    simulate_main_account,
    unresolved_corporate_action,
)


SCRIPT_PATH = Path(__file__).resolve()
CORE_PATH = PROJECT_ROOT / "scripts" / "walk_forward_v1_4.py"
CANDIDATES_DEFAULT = (
    "reports/first_board_scoring_v1_4_dry_run_20250116_20260728_eb33675d18ca_20260811_234011"
)
INDEX_CODES = ("000001.SH", "399001.SZ", "399006.SZ")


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


def to_float(value: Any) -> float | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    return float(value)


# ---------------------------------------------------------------------------
# 候选数据加载与规范化
# ---------------------------------------------------------------------------

NUMERIC_COLUMNS = [
    "ll_first_time", "ll_open_times", "limit_amount_ratio", "amount_yi",
    "vol_ratio", "circ_mv_yi", "turnover_rate", "prev_first_board_count",
    "broken_rate", "max_board_height", "promotion_rate", "sh_index_pct",
    "market_amount_yi", "concept_count", "broad_u_concept_count",
    "max_u_market_share", "d1_gap_pct", "d1_auction_amount",
    "score_event", "score_theme", "score_fund", "score_market",
    "total_score",
]
BOOL_COLUMNS = [
    "event_conflict", "source_gap", "excluded", "is_top2",
    "max_is_top3_u_member", "filter_overheat", "filter_dispersion",
]


def load_candidates(path: Path) -> pd.DataFrame:
    frame = pd.read_csv(
        gzip.open(path, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )
    for column in BOOL_COLUMNS:
        frame[column] = frame[column] == "True"
    for column in NUMERIC_COLUMNS:
        frame[column] = pd.to_numeric(
            frame[column].replace("", float("nan")), errors="coerce"
        )
    frame["rank_in_day"] = pd.to_numeric(
        frame["rank_in_day"].replace("", float("nan")), errors="coerce"
    )
    return frame


# ---------------------------------------------------------------------------
# SQL 加载
# ---------------------------------------------------------------------------

def load_calendar(conn, start_date: str, end_date: str) -> list[str]:
    rows = conn.execute(text(
        "SELECT DISTINCT trade_date FROM daily_price "
        "WHERE trade_date BETWEEN :start AND :end ORDER BY trade_date"
    ), {"start": start_date, "end": end_date}).scalars().all()
    return [str(value) for value in rows]


def load_day_prices(conn, start_date: str, end_date: str) -> pd.DataFrame:
    frame = pd.read_sql_query(text(
        "SELECT trade_date, ts_code, open, high, low, close, pre_close, "
        "up_limit, down_limit, adj_factor FROM daily_price "
        "WHERE trade_date BETWEEN :start AND :end"
    ), conn, params={"start": start_date, "end": end_date})
    frame["trade_date"] = frame["trade_date"].astype(str)
    return frame


def load_index_daily(conn, start_date: str, end_date: str) -> pd.DataFrame:
    codes = ", ".join(f"'{code}'" for code in INDEX_CODES)
    frame = pd.read_sql_query(text(
        "SELECT ts_code, trade_date, pct_chg FROM index_daily "
        f"WHERE ts_code IN ({codes}) "
        "AND trade_date BETWEEN :start AND :end"
    ), conn, params={"start": start_date, "end": end_date})
    frame["trade_date"] = frame["trade_date"].astype(str)
    return frame


def load_legacy_signals(conn, version_prefix: str,
                        start_date: str, end_date: str) -> pd.DataFrame:
    """旧口径锚点（基准 track A）：strategy_picks_versioned 指定版本信号。"""
    frame = pd.read_sql_query(text(
        "SELECT trade_date, ts_code FROM strategy_picks_versioned "
        "WHERE strategy_version LIKE :prefix "
        "AND trade_date BETWEEN :start AND :end "
        "ORDER BY trade_date, ts_code"
    ), conn, params={
        "prefix": f"{version_prefix}%", "start": start_date, "end": end_date,
    })
    if not frame.empty:
        frame["trade_date"] = frame["trade_date"].astype(str)
    return frame


def day_price_map(frame: pd.DataFrame) -> dict[tuple[str, str], dict[str, Any]]:
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for row in frame.itertuples(index=False):
        out[(row.trade_date, row.ts_code)] = {
            "open": to_float(row.open), "high": to_float(row.high),
            "low": to_float(row.low), "close": to_float(row.close),
            "pre_close": to_float(row.pre_close),
            "up_limit": to_float(row.up_limit),
            "down_limit": to_float(row.down_limit),
            "adj_factor": to_float(row.adj_factor),
        }
    return out


def sh_cum20_map(index_frame: pd.DataFrame,
                 calendar: list[str]) -> dict[str, float | None]:
    subset = index_frame[index_frame["ts_code"] == "000001.SH"].copy()
    subset["pct_chg"] = pd.to_numeric(subset["pct_chg"], errors="coerce")
    subset = subset.sort_values("trade_date")
    values = subset.set_index("trade_date")["pct_chg"]
    out: dict[str, float | None] = {}
    cumulative: list[float] = []
    for date in calendar:
        pct = values.get(date)
        cumulative.append(pct if pct is not None else 0.0)
        if len(cumulative) > 20:
            cumulative.pop(0)
        if pct is None and not any(v is not None for v in cumulative):
            out[date] = None
        else:
            out[date] = round(sum(
                v for v in cumulative if v is not None
            ), 6)
    return out


# ---------------------------------------------------------------------------
# 输出写入
# ---------------------------------------------------------------------------

def write_csv_gz(path: Path, frame: pd.DataFrame,
                 spec: dict[str, Any]) -> tuple[int, int]:
    columns = spec["output_columns"]
    hash_columns = [column for column in columns if column != "row_hash"]
    if frame.empty:
        out = pd.DataFrame(columns=hash_columns)
    else:
        missing = [column for column in hash_columns
                   if column not in frame.columns]
        if missing:
            raise RuntimeError(f"输出缺少契约列: {missing}")
        out = frame[hash_columns].copy()
    out["row_hash"] = hash_series(out, hash_columns)
    out = out[columns]
    out.to_csv(path, index=False, compression="gzip")
    unique = int(len(out.drop_duplicates(spec["grain"])))
    return int(len(out)), unique


def build_pool_survey(
    cands: pd.DataFrame,
    day_map: dict[tuple[str, str], dict[str, Any]],
    calendar: list[str],
    mother: dict[tuple[str, str], dict[str, Any]],
    contract: dict[str, Any],
) -> pd.DataFrame:
    """全事件走查：候选列 + D+1 可撮合判定 + 母样本净收益（母样本只对合格行有值）。"""
    tolerance = float(contract["execution"]["one_word_tolerance"])
    continuity = float(contract["execution"]
                       ["corporate_action_continuity_tolerance"])
    rows: list[dict[str, Any]] = []
    for row in cands.itertuples(index=False):
        d1_date, d2_date = _d1_d2(row.trade_date, calendar)
        d1 = day_map.get((d1_date, row.ts_code)) if d1_date else None
        d2 = day_map.get((d2_date, row.ts_code)) if d2_date else None
        mother_record = mother.get((row.trade_date, row.ts_code), {})
        rows.append({
            "trade_date": row.trade_date,
            "ts_code": row.ts_code,
            "name": row.name,
            "primary_source": row.primary_source,
            "event_conflict": row.event_conflict,
            "source_gap": row.source_gap,
            "ll_first_time": row.ll_first_time,
            "ll_open_times": row.ll_open_times,
            "limit_amount_ratio": row.limit_amount_ratio,
            "amount_yi": row.amount_yi,
            "vol_ratio": row.vol_ratio,
            "circ_mv_yi": row.circ_mv_yi,
            "turnover_rate": row.turnover_rate,
            "prev_first_board_count": row.prev_first_board_count,
            "broken_rate": row.broken_rate,
            "max_board_height": row.max_board_height,
            "promotion_rate": row.promotion_rate,
            "sh_index_pct": row.sh_index_pct,
            "market_amount_yi": row.market_amount_yi,
            "concept_count": row.concept_count,
            "broad_u_concept_count": row.broad_u_concept_count,
            "max_u_market_share": row.max_u_market_share,
            "max_is_top3_u_member": row.max_is_top3_u_member,
            "d1_gap_pct": row.d1_gap_pct,
            "d1_auction_amount": row.d1_auction_amount,
            "score_event": row.score_event,
            "score_theme": row.score_theme,
            "score_fund": row.score_fund,
            "score_market": row.score_market,
            "total_score": row.total_score,
            "missing_reason": row.missing_reason,
            "excluded": row.excluded,
            "exclude_reasons": row.exclude_reasons,
            "rank_in_day": row.rank_in_day,
            "is_top2": row.is_top2,
            "filter_overheat": row.filter_overheat,
            "filter_dispersion": row.filter_dispersion,
            "has_d1_price": bool(d1 is not None and has_prices(d1)),
            "d1_one_word_up": bool(
                d1 and one_word_limit_up(d1, tolerance)),
            "d1_one_word_down": bool(
                d1 and one_word_limit_down(d1, tolerance)),
            "corporate_action_unresolved": bool(
                d1 and d2 and unresolved_corporate_action(d1, d2, continuity)),
            "mother_net_return": mother_record.get("mother_net_return"),
        })
    return pd.DataFrame(rows)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="只读生成 first_board_scoring v1.4 walk-forward 报告（市场状态空仓）；没有写库入口"
    )
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--candidates-dir", default=CANDIDATES_DEFAULT)
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    database_name = validate_database_name(args.database)

    commit, dirty = git_state()
    if dirty:
        raise RuntimeError("工作树不干净，拒绝生成不可复现的 walk-forward 报告")
    contract = load_contract()
    candidates_dir, candidates_manifest = check_input_dir(
        "candidates-dir", args.candidates_dir
    )
    candidates_sha = sha256(candidates_dir / "manifest.json")
    binding = contract["frozen_binding"]
    if candidates_sha != binding["candidates_manifest_sha256"]:
        raise RuntimeError(
            "候选构建器产物 manifest SHA-256 与冻结契约不一致: "
            f"{candidates_sha}"
        )
    frozen_commit = binding["candidate_builder_commit"]
    manifest_commit = candidates_manifest.get("git_commit")
    if manifest_commit and manifest_commit != frozen_commit:
        raise RuntimeError(
            "候选构建器产物冻结提交与契约不一致: "
            f"{manifest_commit} != {frozen_commit}"
        )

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
        start_date = args.start_date or str(candidates_manifest["start_date"])
        end_date = args.end_date or str(candidates_manifest["end_date"])
        if start_date > end_date:
            raise RuntimeError("start-date 晚于 end-date")
        calendar_full = load_calendar(conn, start_date, str(bounds.max))
        if not calendar_full:
            raise RuntimeError("区间内无交易日")
        if end_date not in calendar_full:
            prior = [day for day in calendar_full if day <= end_date]
            if not prior:
                raise RuntimeError(
                    f"end-date {end_date} 早于区间内第一个交易日"
                )
            end_date = prior[-1]
        end_index = calendar_full.index(end_date)
        d2_end = calendar_full[min(end_index + 2, len(calendar_full) - 1)]
        d2_end_index = calendar_full.index(d2_end)
        sim_calendar = calendar_full[:d2_end_index + 1]
        trade_calendar = calendar_full[:end_index + 1]
        warmup = (datetime.strptime(start_date, "%Y%m%d")
                  - timedelta(days=60)).strftime("%Y%m%d")
        day_frame = load_day_prices(conn, start_date, d2_end)
        index_frame = load_index_daily(conn, warmup, d2_end)
        legacy = load_legacy_signals(
            conn, str(contract["benchmarks"]["legacy_strategy_version"]),
            start_date, end_date,
        )
        read_only = str(conn.execute(
            text("SHOW transaction_read_only")
        ).scalar_one())
        transaction.rollback()

    day_map = day_price_map(day_frame)
    cum20 = sh_cum20_map(index_frame, calendar_full)

    cands = load_candidates(candidates_dir / "candidates.csv.gz")
    cands = cands[(cands["trade_date"] >= start_date)
                  & (cands["trade_date"] <= end_date)].reset_index(drop=True)
    eligible = cands[~cands["excluded"]].reset_index(drop=True)
    mother = mother_signal_returns(eligible, day_map, sim_calendar, contract)

    # ---- 主账户 Top1 回放 ----
    main_cands = cands[
        (~cands["excluded"]) & cands["is_top2"]
        & (cands["rank_in_day"] == 1)
    ].reset_index(drop=True)
    trades, equity_rows = simulate_main_account(
        main_cands, day_map, sim_calendar, contract,
        sh_cum20=cum20,
    )
    executable_trades = [t for t in trades if t["executable"]]

    # ---- 走查与聚合 ----
    survey = build_pool_survey(cands, day_map, sim_calendar, mother, contract)

    # ---- 滚动窗口 / 分组 / 门禁 ----
    window_rows = rolling_windows(
        cands, eligible, mother, trades, trade_calendar, contract
    )
    group_rows = group_performance(
        executable_trades, eligible, cum20, contract
    )
    mother_returns = [
        float(v["mother_net_return"]) for v in mother.values()
        if v.get("mother_net_return") is not None
    ]
    mother_stats = {
        "n": len(mother_returns),
        "mean": _mean(mother_returns),
        "median": _median(mother_returns),
        "p10": _quantile(mother_returns, 0.10),
    }
    gate_rows = compute_gates(
        executable_trades, trades, equity_rows, mother_stats,
        group_rows, contract,
    )
    index_benchmarks = [
        index_benchmark(index_frame, code, contract) for code in INDEX_CODES
    ]
    calmar = calmar_ratio(equity_rows)

    # ---- 旧口径锚点（track A，尽力而为并披露） ----
    legacy_stats: dict[str, Any] = {"available": False, "reason": ""}
    if legacy.empty:
        legacy_stats["reason"] = "no_rows_in_range"
    else:
        legacy_returns = [
            float(v["mother_net_return"]) for v in
            mother_signal_returns(legacy, day_map, sim_calendar,
                                  contract).values()
            if v.get("mother_net_return") is not None
        ]
        if not legacy_returns:
            legacy_stats["reason"] = "no_executable_rows"
        else:
            legacy_stats = {
                "available": True,
                "n": len(legacy_returns),
                "mean": _mean(legacy_returns),
                "median": _median(legacy_returns),
                "p10": _quantile(legacy_returns, 0.10),
            }

    # ---- 输出 ----
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = args.output_dir or (
        PROJECT_ROOT / "reports"
        / f"walk_forward_v1_4_report_{start_date}_{end_date}_{commit[:12]}_{stamp}"
    )
    output_dir = output_dir.resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if output_dir.parent != reports_root:
        raise RuntimeError("dry-run 输出目录必须直接位于项目 reports/ 下")
    if output_dir.exists():
        raise RuntimeError(f"输出目录已存在，拒绝覆盖: {output_dir}")
    reports_root.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".walk_forward_v1_4_",
                                      dir=reports_root))
    os.chmod(temporary, 0o700)

    outputs = contract["outputs"]
    written: dict[str, dict[str, Any]] = {}
    for filename, spec in (
        ("pool_survey.csv.gz", outputs["pool_survey"]),
        ("survey_summary.csv.gz", outputs["survey_summary"]),
        ("rolling_windows.csv.gz", outputs["rolling_windows"]),
        ("group_performance.csv.gz", outputs["group_performance"]),
        ("trades.csv.gz", outputs["trades"]),
        ("equity.csv.gz", outputs["equity"]),
        ("gates.csv.gz", outputs["gates"]),
    ):
        if filename == "pool_survey.csv.gz":
            frame = survey
        elif filename == "survey_summary.csv.gz":
            frame = build_survey_summary(cands, eligible)
        elif filename == "rolling_windows.csv.gz":
            frame = pd.DataFrame(window_rows)
        elif filename == "group_performance.csv.gz":
            frame = pd.DataFrame(group_rows)
        elif filename == "trades.csv.gz":
            frame = pd.DataFrame(trades)
        elif filename == "equity.csv.gz":
            frame = pd.DataFrame(equity_rows)
        else:
            frame = pd.DataFrame(gate_rows)
        path = temporary / filename
        rows, unique = write_csv_gz(path, frame, spec)
        os.chmod(path, 0o600)
        written[filename] = {
            "rows": rows, "unique_business_keys": unique,
            "sha256": sha256(path),
        }

    audit = {
        "mode": "walk_forward_v1_4_report",
        "frozen_commit": frozen_commit,
        "current_commit": commit,
        "git_dirty": False,
        "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
        "script_sha256": sha256(SCRIPT_PATH),
        "core": str(CORE_PATH.relative_to(PROJECT_ROOT)),
        "core_sha256": sha256(CORE_PATH),
        "contract": str(CONTRACT_PATH.relative_to(PROJECT_ROOT)),
        "contract_sha256": sha256(CONTRACT_PATH),
        "candidates_dir": str(candidates_dir.relative_to(PROJECT_ROOT)),
        "candidates_manifest_sha256": candidates_sha,
        "database": {
            "actual_database": actual_database,
            "user": database_user,
            "transaction_read_only": read_only,
            "database_writes": 0,
        },
        "window": {
            "start_date": start_date,
            "end_date": end_date,
            "n_trading_days": len(trade_calendar),
            "d2_end_date": d2_end,
        },
        "assumptions": {
            "buy_price_proxy": "d1_open",
            "stop_anchor_proxy": "d1_open",
            "stop_fill": "min(trigger*(1-slippage), d1_low)",
            "cost_bps": contract["execution"]["cost_bps"],
            "sleeves": contract["execution"]["sleeves"],
            "equity_mark": "open positions marked to close, cost at exit",
        },
        "counts": {
            "event_rows": int(len(survey)),
            "eligible": int(len(eligible)),
            "top2": int(eligible["is_top2"].sum()),
            "main_trades": int(len(trades)),
            "executable_trades": int(len(executable_trades)),
            "one_word_up_unbuyable": int(sum(
                t["one_word_limit_up_unbuyable"] for t in trades)),
            "no_d1_price": int(sum(t["no_d1_price"] for t in trades)),
            "held_over": int(sum(t["held_over"] for t in trades)),
            "lockout_skipped": int(sum(
                t["circuit_breaker_skip"] for t in trades)),
            "market_state_skip": int(sum(
                t["market_state_skip"] for t in trades)),
            "mother_executable": mother_stats["n"],
            "rolling_windows": len(window_rows),
        },
        "data_quality": {
            "d1_price_missing": int((~survey["has_d1_price"]).sum()),
            "d1_price_missing_rate": round(
                float((~survey["has_d1_price"]).mean()), 6),
            "auction_gap_missing_eligible": int(
                eligible["d1_gap_pct"].isna().sum()),
        },
        "benchmarks": {
            "mother": mother_stats,
            "legacy_track_a": legacy_stats,
            "index": index_benchmarks,
            "calmar": calmar,
        },
        "gates": gate_rows,
    }
    audit_path = temporary / "audit.json"
    with audit_path.open("w", encoding="utf-8") as stream:
        json.dump(audit, stream, ensure_ascii=False, indent=2, sort_keys=True)
    os.chmod(audit_path, 0o600)
    audit_sha = sha256(audit_path)

    manifest = {
        "mode": "walk_forward_v1_4_report",
        "status": "complete",
        "start_date": start_date,
        "end_date": end_date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "git_commit": commit,
        "git_dirty": False,
        "frozen_commit": frozen_commit,
        "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
        "script_sha256": sha256(SCRIPT_PATH),
        "core": str(CORE_PATH.relative_to(PROJECT_ROOT)),
        "core_sha256": sha256(CORE_PATH),
        "contract": str(CONTRACT_PATH.relative_to(PROJECT_ROOT)),
        "contract_sha256": sha256(CONTRACT_PATH),
        "inputs": {
            "candidates_dir": str(candidates_dir.relative_to(PROJECT_ROOT)),
            "candidates_manifest_sha256": candidates_sha,
        },
        "outputs": written,
        "audit_sha256": audit_sha,
        "database_writes": 0,
        "transaction_read_only": read_only,
    }
    manifest_path = temporary / "manifest.json"
    with manifest_path.open("w", encoding="utf-8") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2, sort_keys=True)
    os.chmod(manifest_path, 0o600)
    if list(temporary.rglob("*.partial")):
        raise RuntimeError("输出目录仍存在临时文件")
    os.replace(temporary, output_dir)

    print(f"walk_forward v1.4 report 完成：{output_dir}")
    print(f"  eligible={audit['counts']['eligible']} / top2={audit['counts']['top2']} "
          f"/ main_trades={audit['counts']['main_trades']} "
          f"/ executable={audit['counts']['executable_trades']}")
    print(f"  trade_dates={audit['window']['n_trading_days']} "
          f"/ mother_executable={audit['counts']['mother_executable']}")
    print(f"  数据库写入：0 行 / transaction_read_only={read_only}")
    print(f"  manifest_sha256={sha256(output_dir / 'manifest.json')}")


def _d1_d2(trade_date: str, calendar: list[str]) -> tuple[str | None, str | None]:
    try:
        index = calendar.index(trade_date)
    except ValueError:
        return None, None
    d1 = calendar[index + 1] if index + 1 < len(calendar) else None
    d2 = calendar[index + 2] if index + 2 < len(calendar) else None
    return d1, d2


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 6) if values else None


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    result = (ordered[middle] if len(ordered) % 2
              else (ordered[middle - 1] + ordered[middle]) / 2.0)
    return round(result, 6)


def _quantile(values: list[float], quantile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = quantile * (len(ordered) - 1)
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    fraction = position - low
    if low == high:
        return round(ordered[low], 6)
    return round(ordered[low] * (1 - fraction) + ordered[high] * fraction, 6)


def build_survey_summary(cands: pd.DataFrame,
                         eligible: pd.DataFrame) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for date in sorted(cands["trade_date"].unique()):
        day = cands[cands["trade_date"] == date]
        day_eligible = eligible[eligible["trade_date"] == date]
        rows.append({
            "summary_type": "day",
            "summary_key": date,
            "value": f"eligible={int(len(day_eligible))};"
                     f"top2={int(day_eligible['is_top2'].sum())};"
                     f"events={int(len(day))}",
        })
    for month in sorted(cands["trade_date"].str[:6].unique()):
        month_eligible = eligible[eligible["trade_date"].str[:6] == month]
        rows.append({
            "summary_type": "month",
            "summary_key": month,
            "value": f"eligible={int(len(month_eligible))};"
                     f"top2={int(month_eligible['is_top2'].sum())}",
        })
    reason_counts = (
        cands["exclude_reasons"].str.split(";").explode()
        .replace("", pd.NA).dropna().value_counts().items()
    )
    for reason, count in reason_counts:
        rows.append({
            "summary_type": "reason", "summary_key": str(reason),
            "value": str(int(count)),
        })
    missing_counts = (
        cands["missing_reason"].str.split(";").explode()
        .replace("", pd.NA).dropna().value_counts().items()
    )
    for feature, count in missing_counts:
        rows.append({
            "summary_type": "feature", "summary_key": str(feature),
            "value": f"missing={int(count)};rate="
                     f"{count / len(cands) if len(cands) else 0:.6f}",
        })
    return pd.DataFrame(rows)


if __name__ == "__main__":
    main()
