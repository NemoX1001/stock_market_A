"""主升浪标注器：全市场后视事件标注（只读，0 写库）。

目标（勿迷失）：把「紫金式主升浪」用可复算口径标注出来，输出全市场分布，
验证事件定义是否合理。本步只做后视事件定义与分布统计，不产生交易信号、
不承诺收益。

事件主口径 W1（已拍板，2026-08-20）：
  1. 锚点 t0：前复权收盘 `adj_close = close * adj_factor` 创 250 交易日新高；
  2. 确认窗口 W=60 交易日：t0 后 60 日内 adj_close 涨幅 >= +40%；
  3. 途中回撤：t0 至峰值日 running-peak 最大回撤 <= 15%；
  4. 最短持续：峰值日距 t0 >= 10 交易日；
  5. 波段终点：峰值后收盘跌破 `峰值 * (1 - 15%)`，否则 250 交易日时间止损；
  6. 非重叠：确认波段后，须 t0 > t_end 才允许下一个锚点。
敏感性 S1（120 日新高 / 40 日窗口 / +30%）、S2（W1 + 20 日内 +15% 快速启动）。

数据库：只读事务，0 写库；输出 CSV/JSON 到本地 reports/。
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable, Mapping

import numpy as np
import pandas as pd
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from stk_auction_availability import engine_for_database  # noqa: E402

VARIANT_PARAMS: dict[str, dict[str, Any]] = {
    "w1": {
        "lookback": 250, "window": 60, "amp_target": 0.40,
        "dd_max": 0.15, "min_duration": 10, "exit_dd": 0.15,
        "max_hold": 250, "fast_start_window": None, "fast_start_amp": None,
    },
    "s1": {
        "lookback": 120, "window": 40, "amp_target": 0.30,
        "dd_max": 0.15, "min_duration": 10, "exit_dd": 0.15,
        "max_hold": 250, "fast_start_window": None, "fast_start_amp": None,
    },
    "s2": {
        "lookback": 250, "window": 60, "amp_target": 0.40,
        "dd_max": 0.15, "min_duration": 10, "exit_dd": 0.15,
        "max_hold": 250, "fast_start_window": 20, "fast_start_amp": 0.15,
    },
}

WAVE_COLUMNS = [
    "ts_code", "name", "market", "wave_id", "t0", "t0_close", "peak_date", "peak_close",
    "peak_ret", "first_target_date", "end_date", "end_close", "ret_to_end",
    "duration_days", "max_dd_peak", "exit_time_stop", "amount_ma20_yi",
    "market_state", "pre_20d_ret", "pre_60d_ret", "prior_base_days",
]

ATTEMPT_COLUMNS = [
    "ts_code", "name", "market", "t0", "t0_close", "peak_date", "peak_close",
    "peak_ret", "hit_target", "fast_start_hit", "first_target_date",
    "duration_peak", "max_dd_peak", "inside_wave", "wave_id",
]

AMOUNT_TIERS = [("lt2", "<2亿"), ("2to5", "2–5亿"), ("ge5", "≥5亿")]


def require_read_only(conn) -> tuple[str, str]:
    conn.execute(text("SET TRANSACTION READ ONLY"))
    read_only = str(conn.execute(text("SHOW transaction_read_only")).scalar_one())
    if read_only != "on":
        raise RuntimeError(
            f"数据库事务未进入只读状态: transaction_read_only={read_only}"
        )
    database = str(conn.execute(text("SELECT current_database()")).scalar_one())
    user = str(conn.execute(text("SELECT current_user")).scalar_one())
    return database, user


def load_stock_basic(conn) -> dict[str, dict[str, str]]:
    frame = pd.read_sql_query(
        text("SELECT ts_code, name, market, list_date FROM stock_basic"), conn
    )
    out: dict[str, dict[str, str]] = {}
    for row in frame.itertuples(index=False):
        out[str(row.ts_code)] = {
            "name": "" if row.name is None else str(row.name),
            "market": "" if row.market is None else str(row.market),
            "list_date": "" if row.list_date is None else str(row.list_date),
        }
    return out


def load_index(conn, start: str, end: str) -> pd.DataFrame:
    frame = pd.read_sql_query(
        text(
            "SELECT trade_date, close FROM index_daily "
            "WHERE ts_code = '000001.SH' "
            "AND trade_date BETWEEN :start AND :end ORDER BY trade_date"
        ),
        conn,
        params={"start": start, "end": end},
    )
    frame["trade_date"] = frame["trade_date"].astype(str)
    return frame


def build_market_state(index_frame: pd.DataFrame) -> dict[str, str]:
    frame = index_frame.copy()
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
    frame["cum20"] = frame["close"] / frame["close"].shift(20) - 1.0
    out: dict[str, str] = {}
    for day, value in zip(frame["trade_date"], frame["cum20"]):
        if value is None or pd.isna(value):
            out[day] = "unknown"
        elif value >= 0.02:
            out[day] = "up"
        elif value <= -0.02:
            out[day] = "down"
        else:
            out[day] = "range"
    return out


def iter_stock_frames(
    conn, start: str, end: str, chunksize: int = 500_000
) -> Iterable[tuple[str, pd.DataFrame]]:
    """按 ts_code 流式读取 daily_price，避免全市场长历史一次性入内存。"""
    sql = (
        "SELECT ts_code, trade_date, close, adj_factor, amount FROM daily_price "
        "WHERE trade_date BETWEEN :start AND :end ORDER BY ts_code, trade_date"
    )
    current_code: str | None = None
    parts: list[pd.DataFrame] = []
    for chunk in pd.read_sql_query(
        text(sql), conn, params={"start": start, "end": end}, chunksize=chunksize
    ):
        if chunk.empty:
            continue
        chunk["trade_date"] = chunk["trade_date"].astype(str)
        for code, group in chunk.groupby("ts_code", sort=False):
            code = str(code)
            if current_code is None:
                current_code = code
                parts = [group]
            elif code == current_code:
                parts.append(group)
            else:
                yield current_code, pd.concat(parts, ignore_index=True)
                current_code = code
                parts = [group]
    if current_code is not None:
        yield current_code, pd.concat(parts, ignore_index=True)


def label_stock(
    code: str,
    frame: pd.DataFrame,
    params: Mapping[str, Any],
    analysis_start: str,
    market_state: Mapping[str, str],
    info: Mapping[str, str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """对单只股票的完整有效序列做后视主升浪标注，返回 (waves, attempts)。"""
    lookback = int(params["lookback"])
    window = int(params["window"])
    amp_target = float(params["amp_target"])
    dd_max = float(params["dd_max"])
    min_duration = int(params["min_duration"])
    exit_dd = float(params["exit_dd"])
    max_hold = int(params["max_hold"])
    fast_window = params.get("fast_start_window")
    fast_amp = params.get("fast_start_amp")

    dates = frame["trade_date"].to_numpy()
    adj_close = frame["adj_close"].to_numpy(dtype="float64")
    amount = frame["amount"].to_numpy(dtype="float64")
    n = len(dates)
    waves: list[dict[str, Any]] = []
    attempts: list[dict[str, Any]] = []
    if n < lookback + 1:
        return waves, attempts

    # 前复权序列常有孤立缺失（如单日 adj_factor 缺失/非正）。直接用原始序列
    # 计算 250 日新高，会让一个 NaN 污染整个滚动窗口（min_periods=lookback），
    # 造成该股在之后约一年内都不产生锚点。因此 prior high 用 ffill 后的序列，
    # 只要求「锚点当日 + 前向确认窗口」真实有效；前视窗口仍用原始 adj_close
    # 严格校验，避免用无效复权价确认主升浪。
    adj_ffill = pd.Series(adj_close).ffill().to_numpy(dtype="float64")

    prior_high = (
        pd.Series(adj_ffill).shift(1)
        .rolling(lookback, min_periods=lookback).max().to_numpy(dtype="float64")
    )
    anchor_mask = (
        np.isfinite(prior_high) & np.isfinite(adj_close)
        & (adj_close > prior_high)
        & (pd.Series(dates) >= analysis_start).to_numpy()
    )

    last_end_idx = -1
    current_wave_id = ""
    for anchor in np.flatnonzero(anchor_mask):
        anchor = int(anchor)
        start = anchor - lookback
        end_window = anchor + 1 + window
        if start < 0 or end_window > n:
            continue
        # 红线：锚点当日与前向确认窗口必须全程有效，任一缺失/非正即跳过该锚点。
        if not np.isfinite(adj_close[anchor:end_window]).all():
            continue
        t0_close = float(adj_close[anchor])
        segment = adj_close[anchor + 1:end_window]

        peak_rel = int(np.argmax(segment))
        peak_ret = float(segment[peak_rel] / t0_close - 1.0)
        hit_target = peak_ret >= amp_target

        fast_hit: bool | None = None
        if fast_window is not None and fast_amp is not None:
            fast_segment = segment[: int(fast_window)]
            fast_hit = bool(np.any(fast_segment / t0_close - 1.0 >= float(fast_amp)))

        target_mask = segment / t0_close - 1.0 >= amp_target
        first_target_rel = int(np.argmax(target_mask)) if hit_target else None

        prefix = segment[: peak_rel + 1]
        running_peak = np.maximum.accumulate(prefix)
        max_dd_peak = float(np.min(prefix / running_peak - 1.0))
        duration_peak = peak_rel + 1

        attempt: dict[str, Any] = {
            "ts_code": code,
            "name": info.get("name", ""),
            "market": info.get("market", ""),
            "t0": dates[anchor],
            "t0_close": round(t0_close, 6),
            "peak_date": dates[anchor + 1 + peak_rel],
            "peak_close": round(float(segment[peak_rel]), 6),
            "peak_ret": round(peak_ret, 6),
            "hit_target": bool(hit_target),
            "fast_start_hit": fast_hit,
            "first_target_date": (
                dates[anchor + 1 + first_target_rel]
                if first_target_rel is not None else ""
            ),
            "duration_peak": duration_peak,
            "max_dd_peak": round(max_dd_peak, 6),
            "inside_wave": False,
            "wave_id": "",
        }

        confirmed = (
            hit_target and max_dd_peak >= -dd_max
            and duration_peak >= min_duration
            and (fast_hit is None or fast_hit)
        )
        if confirmed:
            if anchor <= last_end_idx:
                attempt["inside_wave"] = True
                attempt["wave_id"] = current_wave_id
            else:
                peak_global = anchor + 1 + peak_rel
                end_global = peak_global
                exit_time_stop = True
                end_cap = min(anchor + max_hold, n - 1)
                for candidate in range(peak_global + 1, end_cap + 1):
                    if not np.isfinite(adj_close[candidate]):
                        break
                    end_global = candidate
                    if adj_close[candidate] <= adj_close[peak_global] * (1 - exit_dd):
                        exit_time_stop = False
                        break
                last_end_idx = end_global
                wave_id = f"{code}:{dates[anchor]}"
                current_wave_id = wave_id

                amount_window = amount[max(0, anchor - 19):anchor + 1]
                amount_valid = amount_window[np.isfinite(amount_window)]
                amount_ma20_yi = (
                    float(np.mean(amount_valid)) / 100000.0
                    if amount_valid.size else None
                )
                pre_20d = (
                    float(adj_close[anchor] / adj_ffill[anchor - 20] - 1.0)
                    if anchor >= 20 and np.isfinite(adj_ffill[anchor - 20]) else None
                )
                pre_60d = (
                    float(adj_close[anchor] / adj_ffill[anchor - 60] - 1.0)
                    if anchor >= 60 and np.isfinite(adj_ffill[anchor - 60]) else None
                )
                prior_slice = adj_ffill[anchor - lookback:anchor]
                prior_high_rel = int(np.argmax(prior_slice))
                prior_base_days = lookback - prior_high_rel

                wave = {
                    "ts_code": code,
                    "name": info.get("name", ""),
                    "market": info.get("market", ""),
                    "wave_id": wave_id,
                    "t0": dates[anchor],
                    "t0_close": round(t0_close, 6),
                    "peak_date": dates[peak_global],
                    "peak_close": round(float(adj_close[peak_global]), 6),
                    "peak_ret": round(peak_ret, 6),
                    "first_target_date": (
                        dates[anchor + 1 + first_target_rel]
                        if first_target_rel is not None else ""
                    ),
                    "end_date": dates[end_global],
                    "end_close": round(float(adj_close[end_global]), 6),
                    "ret_to_end": round(
                        float(adj_close[end_global] / t0_close - 1.0), 6
                    ),
                    "duration_days": peak_global - anchor,
                    "max_dd_peak": round(max_dd_peak, 6),
                    "exit_time_stop": bool(exit_time_stop),
                    "amount_ma20_yi": (
                        round(amount_ma20_yi, 4) if amount_ma20_yi is not None else None
                    ),
                    "market_state": market_state.get(str(dates[anchor]), "unknown"),
                    "pre_20d_ret": (
                        round(pre_20d, 6) if pre_20d is not None else None
                    ),
                    "pre_60d_ret": (
                        round(pre_60d, 6) if pre_60d is not None else None
                    ),
                    "prior_base_days": prior_base_days,
                }
                waves.append(wave)
                attempt["inside_wave"] = False
                attempt["wave_id"] = wave_id
        else:
            attempt["inside_wave"] = bool(anchor <= last_end_idx)
            attempt["wave_id"] = current_wave_id if anchor <= last_end_idx else ""

        attempts.append(attempt)

    return waves, attempts


def prepare_stock_frame(
    frame: pd.DataFrame, info: Mapping[str, str]
) -> pd.DataFrame:
    list_date = info.get("list_date", "")
    if not list_date:
        return frame.iloc[0:0].copy()
    frame = frame[frame["trade_date"] >= list_date].copy()
    close = pd.to_numeric(frame["close"], errors="coerce")
    adj = pd.to_numeric(frame["adj_factor"], errors="coerce")
    frame["adj_close"] = (close * adj).where(adj > 0)
    frame["amount"] = pd.to_numeric(frame["amount"], errors="coerce")
    return frame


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
        lambda row: "|".join(fmt(value) for value in row), axis=1
    ).map(lambda value: hashlib.sha256(value.encode("utf-8")).hexdigest())


def _quantiles(series: pd.Series) -> dict[str, float | None]:
    series = pd.to_numeric(series, errors="coerce").dropna()
    if series.empty:
        return {"n": 0}
    qs = series.quantile([0.25, 0.5, 0.75])
    return {
        "n": int(series.size),
        "mean": round(float(series.mean()), 6),
        "p25": round(float(qs.loc[0.25]), 6),
        "p50": round(float(qs.loc[0.5]), 6),
        "p75": round(float(qs.loc[0.75]), 6),
    }


def build_summary(
    waves: pd.DataFrame,
    attempts: pd.DataFrame,
    params: Mapping[str, Any],
    analysis_start: str,
    end: str,
    adj_audit: Mapping[str, list[int]],
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "params": dict(params),
        "window": [analysis_start, end],
        "counts": {
            "waves": int(len(waves)),
            "attempts": int(len(attempts)),
            "stocks_with_waves": int(waves["ts_code"].nunique()) if not waves.empty else 0,
            "stocks_with_attempts": int(attempts["ts_code"].nunique()) if not attempts.empty else 0,
        },
        "adj_coverage_by_year": {
            year: {"total": counts[0], "valid_adj": counts[1]}
            for year, counts in sorted(adj_audit.items())
        },
    }
    if not waves.empty:
        by_year = (
            waves.assign(year=waves["t0"].astype(str).str[:4])
            .groupby("year", as_index=False)
            .agg(
                n_waves=("ts_code", "size"),
                n_stocks=("ts_code", "nunique"),
                median_peak_ret=("peak_ret", "median"),
                median_duration=("duration_days", "median"),
                median_max_dd=("max_dd_peak", "median"),
            )
        )
        summary["by_year"] = by_year.to_dict(orient="records")

        summary["distributions"] = {
            "peak_ret": _quantiles(waves["peak_ret"]),
            "duration_days": _quantiles(waves["duration_days"]),
            "max_dd_peak": _quantiles(waves["max_dd_peak"]),
            "ret_to_end": _quantiles(waves["ret_to_end"]),
            "amount_ma20_yi": _quantiles(waves["amount_ma20_yi"]),
            "pre_20d_ret": _quantiles(waves["pre_20d_ret"]),
            "pre_60d_ret": _quantiles(waves["pre_60d_ret"]),
            "prior_base_days": _quantiles(waves["prior_base_days"]),
        }
        summary["market_state_at_t0"] = waves["market_state"].value_counts().to_dict()
        amount = pd.to_numeric(waves["amount_ma20_yi"], errors="coerce")
        summary["amount_tier_counts"] = {
            key: int(((amount < 2.0) if key == "lt2"
                      else ((amount >= 2.0) & (amount < 5.0)) if key == "2to5"
                      else (amount >= 5.0)).sum())
            for key, _ in AMOUNT_TIERS
        }
        zijin = waves[waves["ts_code"] == "601899.SH"]
        summary["zijin_sample"] = zijin[WAVE_COLUMNS].to_dict(orient="records")
    return summary


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".partial", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, default=str)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def write_gz_csv(path: Path, frame: pd.DataFrame, columns: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
        frame[columns].to_csv(stream, index=False)
    os.chmod(path, 0o600)


def print_report(
    variant: str,
    summary: Mapping[str, Any],
) -> None:
    print(f"\n=== 主升浪标注 {variant.upper()} ===")
    print(
        f"波段={summary['counts']['waves']} / "
        f"锚点尝试={summary['counts']['attempts']} / "
        f"含波段个股={summary['counts']['stocks_with_waves']}"
    )
    if "distributions" in summary:
        dist = summary["distributions"]
        for name, label in [
            ("peak_ret", "峰值涨幅"), ("duration_days", "持续交易日"),
            ("max_dd_peak", "峰值前最大回撤"), ("ret_to_end", "波段终点收益"),
            ("amount_ma20_yi", "启动日20日均额(亿)"),
        ]:
            value = dist[name]
            print(
                f"  {label:<14} n={value.get('n', 0):>6} "
                f"中位={value.get('p50', float('nan')):+.4f} "
                f"均值={value.get('mean', float('nan')):+.4f} "
                f"[p25={value.get('p25', float('nan')):+.4f}, "
                f"p75={value.get('p75', float('nan')):+.4f}]"
            )
        print(
            "  启动日大盘状态: "
            + " ".join(f"{k}={v}" for k, v in summary["market_state_at_t0"].items())
        )
        print(
            "  启动日流动性分层(<2/2–5/≥5亿): "
            + " / ".join(str(summary["amount_tier_counts"][key])
                         for key, _ in AMOUNT_TIERS)
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--data-start", default="20030101")
    parser.add_argument("--analysis-start", default="20050101")
    parser.add_argument("--end", default="99991231")
    parser.add_argument(
        "--variant", choices=["w1", "s1", "s2", "all"], default="w1"
    )
    parser.add_argument("--outdir", type=Path, default=None)
    args = parser.parse_args()

    run_end = "latest" if args.end in ("99991231", "") else args.end
    outdir = args.outdir or (
        PROJECT_ROOT / "reports" / "trend_main_wave_annotator"
        / f"{args.data_start}_{args.analysis_start}_{run_end}"
    )

    variants: list[str] = (
        ["w1", "s1", "s2"] if args.variant == "all" else [args.variant]
    )
    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        database, user = require_read_only(conn)
        basics = load_stock_basic(conn)
        index_frame = load_index(conn, args.data_start, args.end)
    market_state = build_market_state(index_frame)

    print(
        f"数据库 {database}（用户 {user}）只读事务；数据库写入 0 行"
    )
    print(
        f"数据 {args.data_start}..{args.end} / 分析锚点 >= {args.analysis_start} / "
        f"变体 {variants}"
    )

    accum: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {
        variant: ([], []) for variant in variants
    }
    audit_by_year: dict[str, list[int]] = {}
    processed_stocks = 0
    skipped_no_list_date = 0

    with engine.connect() as conn:
        database, user = require_read_only(conn)
        for code, frame in iter_stock_frames(conn, args.data_start, args.end):
            info = basics.get(code)
            if info is None or not info.get("list_date"):
                skipped_no_list_date += 1
                continue
            prepared = prepare_stock_frame(frame, info)
            if len(prepared) < 2:
                continue
            valid_adj = pd.to_numeric(prepared["adj_factor"], errors="coerce") > 0
            for year, group in prepared.groupby(prepared["trade_date"].str[:4]):
                counts = audit_by_year.setdefault(str(year), [0, 0])
                counts[0] += int(len(group))
                counts[1] += int(valid_adj.loc[group.index].sum())
            for variant in variants:
                waves, attempts = label_stock(
                    code, prepared, VARIANT_PARAMS[variant],
                    args.analysis_start, market_state, info,
                )
                accum[variant][0].extend(waves)
                accum[variant][1].extend(attempts)
            processed_stocks += 1
            if processed_stocks % 500 == 0:
                print(f"  已处理 {processed_stocks} 只（只读流式）")

    print(f"处理个股 {processed_stocks} / 无上市日跳过 {skipped_no_list_date}")

    manifest: dict[str, Any] = {
        "database": database,
        "user": user,
        "data_start": args.data_start,
        "analysis_start": args.analysis_start,
        "end": args.end,
        "variants": variants,
        "outputs": {},
    }
    for variant in variants:
        waves, attempts = accum[variant]
        waves_df = pd.DataFrame(waves, columns=WAVE_COLUMNS)
        attempts_df = pd.DataFrame(attempts, columns=ATTEMPT_COLUMNS)
        if not waves_df.empty:
            waves_df["row_hash"] = hash_series(waves_df, WAVE_COLUMNS)
        stem = "" if variant == "w1" else f"{variant}_"
        waves_path = outdir / f"{stem}wave_events.csv.gz"
        attempts_path = outdir / f"{stem}breakout_attempts.csv.gz"
        summary_path = outdir / f"{stem}summary.json"

        write_gz_csv(waves_path, waves_df, WAVE_COLUMNS + ["row_hash"])
        write_gz_csv(attempts_path, attempts_df, ATTEMPT_COLUMNS)
        summary = build_summary(
            waves_df, attempts_df, VARIANT_PARAMS[variant],
            args.analysis_start, args.end, audit_by_year,
        )
        atomic_write_json(summary_path, summary)
        manifest["outputs"][variant] = {
            "waves_csv": str(waves_path),
            "waves_rows": int(len(waves_df)),
            "waves_sha256": sha256_file(waves_path),
            "attempts_csv": str(attempts_path),
            "attempts_rows": int(len(attempts_df)),
            "attempts_sha256": sha256_file(attempts_path),
            "summary_json": str(summary_path),
        }
        print_report(variant, summary)
        print(f"  waves -> {waves_path}")
        print(f"  attempts -> {attempts_path}")
        print(f"  summary -> {summary_path}")

    manifest_path = outdir / "manifest.json"
    atomic_write_json(manifest_path, manifest)
    print(f"\nmanifest -> {manifest_path}")


if __name__ == "__main__":
    main()
