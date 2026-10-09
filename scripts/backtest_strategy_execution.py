"""Read-only, execution-aware evaluation for versioned strategy signals.

Signals are assumed to be available after the signal-date close.  The first
modeled entry is the next trading day's open, and the first modeled exit is the
following trading day's close.  This matches the stock T+1 constraint better
than the report's legacy close-to-next-close validation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy import text

from runtime import PROJECT_ROOT, get_engine, validate_trade_date


SCRIPT_PATH = Path(__file__).resolve()
DEFAULT_COST_BPS = 20.0
DEFAULT_TOP_N = 1
DEFAULT_SLEEVES = 2


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_state() -> tuple[str, bool]:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=PROJECT_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    dirty = bool(
        subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=PROJECT_ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    )
    return commit, dirty


def validate_parameters(top_n: int, sleeves: int, cost_bps: float) -> None:
    if top_n < 1:
        raise ValueError("top_n 必须大于等于 1")
    if sleeves < 2:
        raise ValueError("T+1 两日持有模型至少需要 2 个资金槽")
    if cost_bps < 0:
        raise ValueError("cost_bps 不能为负数")


def calculate_execution_metrics(frame: pd.DataFrame, cost_bps: float) -> pd.DataFrame:
    """Add buyability, adjusted T+1 return, MAE and MFE columns."""
    required = {
        "trade_date",
        "strategy_name",
        "ts_code",
        "d1_trade_date",
        "d1_open",
        "d1_high",
        "d1_low",
        "d1_close",
        "d1_up_limit",
        "d1_adj_factor",
        "d2_trade_date",
        "d2_pre_close",
        "d2_close",
        "d2_high",
        "d2_low",
        "d2_adj_factor",
    }
    missing = sorted(required - set(frame.columns))
    if missing:
        raise ValueError(f"回测输入缺少字段: {missing}")

    result = frame.copy()
    numeric_columns = [
        "d1_open",
        "d1_high",
        "d1_low",
        "d1_close",
        "d1_up_limit",
        "d1_adj_factor",
        "d2_pre_close",
        "d2_close",
        "d2_high",
        "d2_low",
        "d2_adj_factor",
    ]
    for column in numeric_columns:
        result[column] = pd.to_numeric(result[column], errors="coerce")

    result["one_price_limit_up"] = (
        result["d1_up_limit"].notna()
        & (result["d1_open"] >= result["d1_up_limit"] - 0.01)
    )
    price_columns = ["d1_open", "d1_up_limit", "d1_high", "d1_low", "d1_close", "d2_close", "d2_high", "d2_low"]
    result["has_execution_prices"] = result[price_columns].notna().all(axis=1) & (
        result[price_columns] > 0
    ).all(axis=1)
    result["adjustment_pair_available"] = (
        result["d1_adj_factor"].notna()
        & result["d2_adj_factor"].notna()
        & (result["d1_adj_factor"] > 0)
        & (result["d2_adj_factor"] > 0)
    )
    raw_continuity = (
        result["d2_pre_close"].notna()
        & (result["d2_pre_close"] > 0)
        & ((result["d2_pre_close"] / result["d1_close"] - 1).abs() <= 0.005)
    )
    result["unresolved_corporate_action"] = ~result["adjustment_pair_available"] & ~raw_continuity
    result["evaluable"] = (
        result["has_execution_prices"]
        & ~result["one_price_limit_up"]
        & ~result["unresolved_corporate_action"]
    )

    d1_factor = result["d1_adj_factor"].where(result["adjustment_pair_available"], 1.0)
    d2_factor = result["d2_adj_factor"].where(result["adjustment_pair_available"], 1.0)
    entry = result["d1_open"] * d1_factor
    exit_price = result["d2_close"] * d2_factor
    low_price = pd.concat(
        [result["d1_low"] * d1_factor, result["d2_low"] * d2_factor], axis=1
    ).min(axis=1)
    high_price = pd.concat(
        [result["d1_high"] * d1_factor, result["d2_high"] * d2_factor], axis=1
    ).max(axis=1)

    result["gross_return"] = np.where(result["evaluable"], exit_price / entry - 1, np.nan)
    result["net_return"] = np.where(
        result["evaluable"], result["gross_return"] - cost_bps / 10000.0, np.nan
    )
    result["mae"] = np.where(result["evaluable"], low_price / entry - 1, np.nan)
    result["mfe"] = np.where(result["evaluable"], high_price / entry - 1, np.nan)
    return result


def select_daily_top_n(frame: pd.DataFrame, top_n: int) -> pd.DataFrame:
    """Freeze Top-N on signal-date fields, before future execution outcomes.

    Keep unavailable/unfilled selections: no retrospective replacement.
    """
    eligible = frame.copy()
    if eligible.empty:
        eligible["selection_rank"] = pd.Series(dtype="Int64")
        return eligible
    for column in ("limit_times", "pct_chg", "amount_yi"):
        eligible[column] = pd.to_numeric(eligible[column], errors="coerce").fillna(-np.inf)
    eligible = eligible.sort_values(
        ["strategy_name", "trade_date", "limit_times", "pct_chg", "amount_yi", "ts_code"],
        ascending=[True, True, False, False, False, True],
        kind="mergesort",
    )
    eligible["selection_rank"] = (
        eligible.groupby(["strategy_name", "trade_date"]).cumcount() + 1
    )
    return eligible.loc[eligible["selection_rank"] <= top_n].copy()


def simulate_sleeved_portfolio(frame: pd.DataFrame, sleeves: int) -> dict[str, float | int]:
    """Approximate capital reuse with alternating T+1 sleeves and equal-weight cohorts."""
    if frame.empty:
        return {"cohorts": 0, "total_return": np.nan, "max_drawdown": np.nan}
    known_unfilled = frame.get("one_price_limit_up", pd.Series(False, index=frame.index))
    if (frame["net_return"].isna() & ~known_unfilled).any():
        # Missing exits are unknown holdings, never zero-return cash.
        return {"cohorts": int(frame.trade_date.nunique()),
                "total_return": np.nan, "max_drawdown": np.nan}
    # Only confirmed unfilled slots remain cash. Unknown outcomes returned
    # above with unavailable portfolio metrics, never a fabricated return.
    frame = frame.copy()
    frame["net_return"] = frame["net_return"].fillna(0.0)
    aggregations = {"net_return": "mean"}
    if "trade_ordinal" in frame.columns:
        aggregations["trade_ordinal"] = "first"
    cohorts = (
        frame.groupby(["trade_date", "d2_trade_date"], as_index=False)
        .agg(aggregations)
        .sort_values(["trade_date", "d2_trade_date"])
        .reset_index(drop=True)
    )
    if "trade_ordinal" in cohorts.columns:
        cohorts["sleeve"] = cohorts["trade_ordinal"].astype(int) % sleeves
    else:
        cohorts["sleeve"] = cohorts.index % sleeves
    sleeve_values = np.ones(sleeves, dtype=float)
    equity_values = []
    for row in cohorts.itertuples(index=False):
        sleeve = int(row.sleeve)
        sleeve_values[sleeve] *= 1.0 + float(row.net_return)
        equity_values.append(float(sleeve_values.mean()))
    equity = pd.Series([1.0, *equity_values], dtype=float)
    drawdown = equity / equity.cummax() - 1.0
    return {
        "cohorts": int(len(cohorts)),
        "total_return": float(equity.iloc[-1] - 1.0),
        "max_drawdown": float(drawdown.min()),
    }


def summarize(frame: pd.DataFrame, scope: str, sleeves: int) -> pd.DataFrame:
    rows = []
    for strategy_name, group in frame.groupby("strategy_name", sort=True):
        evaluated = group.loc[group["evaluable"] & group["net_return"].notna()]
        portfolio = simulate_sleeved_portfolio(group, sleeves)
        returns = evaluated["net_return"]
        mae = evaluated["mae"]
        rows.append(
            {
                "scope": scope,
                "execution_status": "research_only_unverified_exits_and_mark_to_market",
                "strategy_name": strategy_name,
                "signals": int(len(group)),
                "trade_dates": int(group["trade_date"].nunique()),
                "evaluable": int(len(evaluated)),
                "one_price_limit_up": int(group["one_price_limit_up"].sum()),
                "missing_execution_prices": int((~group["has_execution_prices"]).sum()),
                "raw_price_fallback": int((~group["adjustment_pair_available"]).sum()),
                "unresolved_corporate_action": int(group["unresolved_corporate_action"].sum()),
                "mean_net_return": returns.mean(),
                "median_net_return": returns.median(),
                "win_rate": (returns > 0).mean(),
                "p10_net_return": returns.quantile(0.10),
                "p05_net_return": returns.quantile(0.05),
                "mean_mae": mae.mean(),
                "p10_mae": mae.quantile(0.10),
                "cohorts": portfolio["cohorts"],
                "sleeved_total_return": portfolio["total_return"],
                "sleeved_max_drawdown": portfolio["max_drawdown"],
            }
        )
    return pd.DataFrame(rows)


def load_run(conn, strategy_version: str | None) -> dict:
    where = "WHERE strategy_version = :version" if strategy_version else ""
    params = {"version": strategy_version} if strategy_version else {}
    row = conn.execute(
        text(
            f"""
            SELECT run_id::text, strategy_version, start_date, end_date, generated_at
            FROM strategy_backfill_runs
            {where}
            ORDER BY generated_at DESC
            LIMIT 1
            """
        ),
        params,
    ).mappings().first()
    if row is None:
        raise RuntimeError("找不到指定的版本化策略运行")
    return dict(row)


def load_signal_frame(conn, strategy_version: str, start_date: str, end_date: str) -> pd.DataFrame:
    from business_rules import open_days
    calendar_end = (datetime.strptime(end_date, "%Y%m%d") + timedelta(days=60)).strftime("%Y%m%d")
    calendar_dates = list(open_days(start_date, calendar_end))
    if not calendar_dates:
        raise RuntimeError("交易日历为空，拒绝根据行情日期推测交易日")
    return pd.read_sql(
        text(
            """
            WITH calendar AS (
                SELECT trade_date,
                       row_number() OVER (ORDER BY trade_date) - 1 AS trade_ordinal,
                       lead(trade_date, 1) OVER (ORDER BY trade_date) AS d1_trade_date,
                       lead(trade_date, 2) OVER (ORDER BY trade_date) AS d2_trade_date
                FROM unnest(CAST(:calendar_dates AS text[])) AS dates(trade_date)
            ), top_events AS (
                SELECT trade_date, ts_code,
                       count(*) AS top_list_event_count,
                       sum(COALESCE(net_buy, 0)) / 100000000.0 AS top_list_net_buy_yi
                FROM top_list
                WHERE trade_date BETWEEN :start_date AND :end_date
                GROUP BY trade_date, ts_code
            )
            SELECT p.trade_date, p.strategy_name, p.ts_code, p.stock_name,
                   sb.industry, sb.market, sb.list_date,
                   d0.close AS signal_close, d0.pct_chg, d0.limit_times,
                   d0.amount / 100000.0 AS amount_yi,
                   db.turnover_rate, db.volume_ratio,
                   db.circ_mv / 10000.0 AS circ_mv_yi,
                   mf.net_mf_amount / 10000.0 AS net_mf_yi,
                   COALESCE(te.top_list_event_count, 0) AS top_list_event_count,
                   COALESCE(te.top_list_net_buy_yi, 0) AS top_list_net_buy_yi,
                   cal.trade_ordinal, cal.d1_trade_date,
                   d1.open AS d1_open, d1.high AS d1_high, d1.low AS d1_low,
                   d1.close AS d1_close, d1.up_limit AS d1_up_limit,
                   d1.adj_factor AS d1_adj_factor,
                   cal.d2_trade_date,
                   d2.open AS d2_open, d2.high AS d2_high, d2.low AS d2_low,
                   d2.pre_close AS d2_pre_close, d2.close AS d2_close,
                   d2.adj_factor AS d2_adj_factor
            FROM strategy_picks_versioned p
            JOIN calendar cal ON cal.trade_date = p.trade_date
            JOIN daily_price d0
              ON d0.trade_date = p.trade_date AND d0.ts_code = p.ts_code
            LEFT JOIN daily_basic db
              ON db.trade_date = p.trade_date AND db.ts_code = p.ts_code
            LEFT JOIN stock_moneyflow mf
              ON mf.trade_date = p.trade_date AND mf.ts_code = p.ts_code
            LEFT JOIN stock_basic sb ON sb.ts_code = p.ts_code
            LEFT JOIN top_events te
              ON te.trade_date = p.trade_date AND te.ts_code = p.ts_code
            LEFT JOIN daily_price d1
              ON d1.trade_date = cal.d1_trade_date AND d1.ts_code = p.ts_code
            LEFT JOIN daily_price d2
              ON d2.trade_date = cal.d2_trade_date AND d2.ts_code = p.ts_code
            WHERE p.strategy_version = :strategy_version
              AND p.trade_date BETWEEN :start_date AND :end_date
            ORDER BY p.trade_date, p.strategy_name, p.ts_code
            """
        ),
        conn,
        params={
            "strategy_version": strategy_version,
            "calendar_dates": calendar_dates,
            "start_date": start_date,
            "end_date": end_date,
        },
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="只读的版本化策略可成交回测")
    parser.add_argument("start_date", nargs="?", help="开始日期 YYYYMMDD；默认使用版本起日")
    parser.add_argument("end_date", nargs="?", help="结束日期 YYYYMMDD；默认使用版本止日")
    parser.add_argument("--strategy-version", help="指定 64 位策略版本；默认使用最新发布版本")
    parser.add_argument("--top-n", type=int, default=DEFAULT_TOP_N, help="每策略每日最多入选数")
    parser.add_argument("--sleeves", type=int, default=DEFAULT_SLEEVES, help="轮换资金槽数量")
    parser.add_argument(
        "--cost-bps",
        type=float,
        default=DEFAULT_COST_BPS,
        help="每笔完整买卖的模拟总成本，单位基点；默认 20",
    )
    parser.add_argument("--output-prefix", type=Path, help="输出路径前缀")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    validate_parameters(args.top_n, args.sleeves, args.cost_bps)
    commit, dirty = git_state()
    engine = get_engine()
    with engine.connect() as conn:
        transaction = conn.begin()
        conn.execute(text("SET TRANSACTION READ ONLY"))
        run = load_run(conn, args.strategy_version)
        start_date = validate_trade_date(args.start_date or str(run["start_date"]))
        end_date = validate_trade_date(args.end_date or str(run["end_date"]))
        if start_date > end_date:
            raise ValueError("开始日期不能晚于结束日期")
        if start_date < str(run["start_date"]) or end_date > str(run["end_date"]):
            raise ValueError("请求日期超出该策略版本的发布范围")
        raw = load_signal_frame(conn, str(run["strategy_version"]), start_date, end_date)
        transaction.rollback()
    engine.dispose()
    if raw.empty:
        raise RuntimeError("指定版本和日期范围没有策略信号")

    evaluated = calculate_execution_metrics(raw, args.cost_bps)
    selected = select_daily_top_n(evaluated, args.top_n)
    summary = pd.concat(
        [
            summarize(evaluated, "all_signals", args.sleeves),
            summarize(selected, f"daily_top_{args.top_n}", args.sleeves),
        ],
        ignore_index=True,
    )

    version_short = str(run["strategy_version"])[:12]
    output_prefix = args.output_prefix or (
        PROJECT_ROOT
        / "reports"
        / f"strategy_execution_{start_date}_{end_date}_{version_short}_top{args.top_n}"
    )
    output_prefix.parent.mkdir(parents=True, exist_ok=True)
    signals_path = Path(f"{output_prefix}_signals.csv.gz")
    summary_path = Path(f"{output_prefix}_summary.csv")
    manifest_path = Path(f"{output_prefix}.json")
    evaluated.to_csv(signals_path, index=False, compression="gzip")
    summary.to_csv(summary_path, index=False)
    manifest = {
        "generated_at": datetime.now().astimezone().isoformat(),
        "database_access": "read_only_transaction",
        "git_commit": commit,
        "git_dirty": dirty,
        "script_sha256": file_sha256(SCRIPT_PATH),
        "run_id": run["run_id"],
        "strategy_version": str(run["strategy_version"]),
        "start_date": start_date,
        "end_date": end_date,
        "signal_count": int(len(evaluated)),
        "trade_date_count": int(evaluated["trade_date"].nunique()),
        "top_n": args.top_n,
        "sleeves": args.sleeves,
        "round_trip_cost_bps": args.cost_bps,
        "entry_rule": "signal D close; enter D+1 open if not one-price limit-up",
        "exit_rule": "exit D+2 close (first modeled stock T+1 exit)",
        "ranking_rule": "limit_times desc, pct_chg desc, amount_yi desc, ts_code asc",
        "signals_csv": signals_path.name,
        "signals_sha256": file_sha256(signals_path),
        "summary_csv": summary_path.name,
        "summary_sha256": file_sha256(summary_path),
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    print(summary.to_string(index=False))
    print(f"\n信号明细：{signals_path}")
    print(f"汇总结果：{summary_path}")
    print(f"运行清单：{manifest_path}")


if __name__ == "__main__":
    main()
