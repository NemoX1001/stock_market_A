"""趋势/主升浪 PRECHECK：真启动 vs 假突破 的特征区分度预检（只读，0 写库）。

目标：在 `trend_main_wave_annotator.py` 标注出的 250 日新高锚点 t0 上，
统计启动日收盘可观测特征，比较「真启动（W1 波段起点）」与「假突破
（非重叠未确认锚点）」的分布差异，给出候选门禁阈值；不做完整交易回测。

研究纪律：`SET default_transaction_read_only = on`，仅 SELECT，0 写库；
输出 CSV/JSON 到本地 `reports/trend_main_wave_precheck/`。
"""
from __future__ import annotations

import argparse
import gzip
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
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from stk_auction_availability import engine_for_database  # noqa: E402
from trend_main_wave_annotator import (  # noqa: E402
    build_market_state,
    iter_stock_frames,
    load_index,
    load_stock_basic,
    prepare_stock_frame,
    require_read_only,
)

DEFAULT_ANNOTATOR_DIR = (
    PROJECT_ROOT / "reports" / "trend_main_wave_annotator"
    / "20030101_20050101_latest"
)

FEATURE_COLUMNS = [
    "ts_code", "name", "market", "industry", "t0", "label",
    "amount_ma20_yi", "pool",
    "market_state",
    "ret20", "ret60", "ret120", "ret250",
    "ma20_bias", "ma60_bias", "ma120_bias", "ma250_bias", "ma_align",
    "prior_base_days", "amount_ratio",
    "turnover_rate", "volume_ratio", "circ_mv_yi",
    "industry_ret20_median", "industry_ret60_median", "industry_ret20_spread",
    "fwd_ret_20", "fwd_ret_40", "fwd_ret_60", "fwd_ret_120",
]

NUMERIC_BUCKET_FEATURES = [
    "ret20", "ret60", "ret120", "ret250",
    "ma20_bias", "ma60_bias", "ma120_bias", "ma250_bias",
    "prior_base_days", "amount_ma20_yi", "amount_ratio",
    "turnover_rate", "volume_ratio", "circ_mv_yi",
    "industry_ret20_median", "industry_ret60_median", "industry_ret20_spread",
]

FWD_HORIZONS = [20, 40, 60, 120]


def read_annotator_csv(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype={"ts_code": str, "t0": str, "trade_date": str})


def label_anchors(
    waves: pd.DataFrame, attempts: pd.DataFrame
) -> pd.DataFrame:
    """给每个锚点打 true/false/interior 标签（interior 波内锚点排除）。"""
    wave_keys = set(zip(waves["ts_code"], waves["t0"]))
    out = attempts.copy()
    out["label"] = "false"
    wave_start = out.apply(
        lambda row: (row["ts_code"], row["t0"]) in wave_keys, axis=1
    )
    out.loc[wave_start, "label"] = "true"
    out.loc[out["inside_wave"].fillna(False).astype(bool), "label"] = "interior"
    return out


def assign_pool(amount_ma20_yi: float | None) -> str:
    if amount_ma20_yi is None or pd.isna(amount_ma20_yi):
        return "P0"
    if amount_ma20_yi >= 5.0:
        return "P2"
    if amount_ma20_yi >= 2.0:
        return "P1"
    return "P3"


def _safe_ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator is None:
        return None
    if not np.isfinite(numerator) or not np.isfinite(denominator) or denominator == 0:
        return None
    return float(numerator / denominator - 1.0)


def _ma_series(values: np.ndarray, window: int) -> np.ndarray:
    return (
        pd.Series(values).rolling(window, min_periods=window)
        .mean().to_numpy(dtype="float64")
    )


def compute_stock_features(
    code: str,
    frame: pd.DataFrame,
    anchor_dates: list[str],
    market_state: Mapping[str, str],
    info: Mapping[str, str],
    industry: str | None,
    industry_stats: Mapping[tuple[str, str], tuple[float | None, float | None]],
    basic_map: Mapping[tuple[str, str], Mapping[str, float | None]],
) -> list[dict[str, Any]]:
    """对单只股票在其锚点日计算启动日特征与前向收益，返回锚点级记录。"""
    if not anchor_dates:
        return []
    frame = prepare_stock_frame(frame, info)
    if len(frame) < 2:
        return []

    dates = frame["trade_date"].to_numpy()
    adj = frame["adj_close"].to_numpy(dtype="float64")
    amount = frame["amount"].to_numpy(dtype="float64")
    adj_ffill = pd.Series(adj).ffill().to_numpy(dtype="float64")

    date_to_idx = {str(d): i for i, d in enumerate(dates)}
    ma = {n: _ma_series(adj_ffill, n) for n in (20, 60, 120, 250)}

    out: list[dict[str, Any]] = []
    for t0 in anchor_dates:
        idx = date_to_idx.get(t0)
        if idx is None:
            continue
        t0_close = float(adj[idx]) if np.isfinite(adj[idx]) else None

        def ret(n: int) -> float | None:
            if idx < n:
                return None
            return _safe_ratio(t0_close, adj_ffill[idx - n])

        def ma_bias(n: int) -> float | None:
            return _safe_ratio(t0_close, ma[n][idx])

        align = 0
        if idx >= 250 and all(np.isfinite(ma[n][idx]) for n in (20, 60, 120, 250)):
            if ma[20][idx] > ma[60][idx]:
                align += 1
            if ma[60][idx] > ma[120][idx]:
                align += 1
            if ma[120][idx] > ma[250][idx]:
                align += 1

        prior_slice = adj_ffill[max(0, idx - 250):idx]
        prior_base_days: int | None = None
        if prior_slice.size and np.isfinite(prior_slice).all():
            prior_base_days = int(prior_slice.size - int(np.argmax(prior_slice)))

        amount_window = amount[max(0, idx - 19):idx + 1]
        amount_valid = amount_window[np.isfinite(amount_window)]
        amount_ma20_raw = float(np.mean(amount_valid)) if amount_valid.size else None
        amount_ma20_yi = amount_ma20_raw / 100000.0 if amount_ma20_raw is not None else None
        amount_ratio = (
            float(amount[idx] / amount_ma20_raw) if amount_ma20_raw and np.isfinite(amount[idx]) else None
        )

        basic = basic_map.get((code, t0), {})
        turnover_rate = basic.get("turnover_rate")
        volume_ratio = basic.get("volume_ratio")
        circ_mv_yi = basic.get("circ_mv_yi")

        ind_med20, ind_med60 = industry_stats.get((t0, industry), (None, None)) if industry else (None, None)
        spread = None
        if industry and ind_med20 is not None and np.isfinite(ind_med20) and ret(20) is not None:
            spread = float(ret(20) - ind_med20)

        fwd = {}
        for h in FWD_HORIZONS:
            j = idx + h
            fwd[f"fwd_ret_{h}"] = (
                _safe_ratio(float(adj[j]) if np.isfinite(adj[j]) else None, t0_close)
                if j < len(adj) else None
            )

        out.append({
            "ts_code": code,
            "name": info.get("name", ""),
            "market": info.get("market", ""),
            "industry": industry or "",
            "t0": t0,
            "amount_ma20_yi": amount_ma20_yi,
            "pool": assign_pool(amount_ma20_yi),
            "market_state": market_state.get(t0, "unknown"),
            "ret20": ret(20), "ret60": ret(60), "ret120": ret(120), "ret250": ret(250),
            "ma20_bias": ma_bias(20), "ma60_bias": ma_bias(60),
            "ma120_bias": ma_bias(120), "ma250_bias": ma_bias(250),
            "ma_align": align,
            "prior_base_days": prior_base_days,
            "amount_ratio": amount_ratio,
            "turnover_rate": turnover_rate,
            "volume_ratio": volume_ratio,
            "circ_mv_yi": circ_mv_yi,
            "industry_ret20_median": ind_med20,
            "industry_ret60_median": ind_med60,
            "industry_ret20_spread": spread,
            **fwd,
        })
    return out


def load_industry_map(conn) -> dict[str, str]:
    frame = pd.read_sql_query(
        text("SELECT ts_code, block_name FROM tdx_industries"), conn
    )
    out: dict[str, str] = {}
    for row in frame.itertuples(index=False):
        code = str(row.ts_code)
        if code not in out:
            out[code] = str(row.block_name)
    return out


def load_industry_stats(
    conn, start: str, end: str, t0_dates: list[str]
) -> dict[tuple[str, str], tuple[float | None, float | None]]:
    """返回 {(trade_date, industry): (ret20 中位数, ret60 中位数)}。"""
    if not t0_dates:
        return {}
    raw = conn.connection
    cursor = raw.cursor()
    cursor.execute(
        """
        WITH px AS (
          SELECT ts_code, trade_date,
                 close * adj_factor AS adj_close
          FROM daily_price
          WHERE trade_date BETWEEN %(start)s AND %(end)s
        ),
        feats AS (
          SELECT ts_code, trade_date,
                 adj_close / NULLIF(LAG(adj_close, 20) OVER
                   (PARTITION BY ts_code ORDER BY trade_date), 0) - 1 AS ret20,
                 adj_close / NULLIF(LAG(adj_close, 60) OVER
                   (PARTITION BY ts_code ORDER BY trade_date), 0) - 1 AS ret60
          FROM px
        )
        SELECT f.trade_date, i.block_name AS industry,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY f.ret20) AS ind_ret20_median,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY f.ret60) AS ind_ret60_median
        FROM feats f
        JOIN tdx_industries i ON i.ts_code = f.ts_code
        WHERE f.trade_date = ANY(%(t0_dates)s)
          AND f.ret20 IS NOT NULL AND f.ret60 IS NOT NULL
        GROUP BY f.trade_date, i.block_name
        """,
        {"start": start, "end": end, "t0_dates": list(t0_dates)},
    )
    rows = cursor.fetchall()
    cursor.close()
    out: dict[tuple[str, str], tuple[float | None, float | None]] = {}
    for trade_date, industry, med20, med60 in rows:
        out[(str(trade_date), str(industry))] = (
            float(med20) if med20 is not None else None,
            float(med60) if med60 is not None else None,
        )
    return out


def load_daily_basic_pairs(
    conn, pairs: list[tuple[str, str]], chunk_size: int = 2000
) -> dict[tuple[str, str], Mapping[str, float | None]]:
    """按 (ts_code, trade_date) 精确读 daily_basic，避免全表载入。"""
    pairs = sorted(set(pairs))
    out: dict[tuple[str, str], Mapping[str, float | None]] = {}
    for start in range(0, len(pairs), chunk_size):
        chunk = pairs[start:start + chunk_size]
        placeholders = ", ".join(
            f"(:c{i}, :d{i})" for i in range(len(chunk))
        )
        params: dict[str, Any] = {}
        for i, (code, date) in enumerate(chunk):
            params[f"c{i}"] = code
            params[f"d{i}"] = date
        sql = text(
            "SELECT ts_code, trade_date, turnover_rate, volume_ratio, circ_mv "
            "FROM daily_basic WHERE (ts_code, trade_date) IN "
            f"({placeholders})"
        )
        for row in conn.execute(sql, params).fetchall():
            key = (str(row.ts_code), str(row.trade_date))
            circ_mv = float(row.circ_mv) / 10000.0 if row.circ_mv is not None else None
            out[key] = {
                "turnover_rate": (
                    float(row.turnover_rate) if row.turnover_rate is not None else None
                ),
                "volume_ratio": (
                    float(row.volume_ratio) if row.volume_ratio is not None else None
                ),
                "circ_mv_yi": circ_mv,
            }
    return out


def quantile_bucket_table(
    df: pd.DataFrame, feature: str, n_bins: int = 4
) -> list[dict[str, Any]]:
    """对 pool 内样本按特征四分位分档，输出 true_rate/lift/前向收益。"""
    base = float(df["label"].eq("true").mean()) if len(df) else 0.0
    series = pd.to_numeric(df[feature], errors="coerce")
    valid = df.loc[series.notna()].copy()
    if valid.empty:
        return []
    values = pd.to_numeric(valid[feature], errors="coerce")
    try:
        valid["_bucket"] = pd.qcut(values, n_bins, labels=False, duplicates="drop")
    except ValueError:
        valid["_bucket"] = pd.cut(values, n_bins, labels=False)
    rows: list[dict[str, Any]] = []
    for bucket, group in valid.groupby("_bucket", dropna=True):
        n = int(len(group))
        n_true = int(group["label"].eq("true").sum())
        true_rate = n_true / n if n else 0.0
        rows.append({
            "feature": feature,
            "bucket": int(bucket),
            "n": n,
            "n_true": n_true,
            "true_rate": round(true_rate, 6),
            "lift": round(true_rate / base, 4) if base else None,
            "median_fwd_ret_60": round(
                float(pd.to_numeric(group["fwd_ret_60"], errors="coerce").median()),
                6,
            ) if group["fwd_ret_60"].notna().any() else None,
            "q_min": round(float(values.min()), 6),
            "q_max": round(float(values.max()), 6),
        })
    rows.sort(key=lambda r: r["bucket"])
    return rows


def build_summary(
    features: pd.DataFrame,
    pools: list[str],
    bucket_features: list[str],
    audit: Mapping[str, Any],
) -> dict[str, Any]:
    summary: dict[str, Any] = {"audit": dict(audit), "pools": {}}
    amount = pd.to_numeric(features["amount_ma20_yi"], errors="coerce") if not features.empty else pd.Series(dtype="float64")
    pool_masks = {
        "P0": pd.Series(True, index=features.index),
        "P1": amount >= 2.0,
        "P2": amount >= 5.0,
        "P3": amount < 2.0,
    }
    for pool in pools:
        sub = features[pool_masks[pool]]
        n = int(len(sub))
        n_true = int(sub["label"].eq("true").sum()) if n else 0
        summary["pools"][pool] = {
            "n_anchors": n,
            "n_true": n_true,
            "n_false": n - n_true,
            "base_rate": round(n_true / n, 6) if n else 0.0,
            "buckets": {
                feature: quantile_bucket_table(sub, feature)
                for feature in bucket_features
            },
        }
        if n:
            state_rows = []
            for state, group in sub.groupby("market_state", dropna=False):
                state_rows.append({
                    "market_state": state,
                    "n": int(len(group)),
                    "n_true": int(group["label"].eq("true").sum()),
                    "true_rate": round(float(group["label"].eq("true").mean()), 6),
                })
            summary["pools"][pool]["market_state"] = state_rows
            align_rows = []
            for align, group in sub.groupby("ma_align", dropna=False):
                align_rows.append({
                    "ma_align": int(align) if pd.notna(align) else None,
                    "n": int(len(group)),
                    "n_true": int(group["label"].eq("true").sum()),
                    "true_rate": round(float(group["label"].eq("true").mean()), 6),
                })
            summary["pools"][pool]["ma_align"] = align_rows
    return summary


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


def write_gz_csv(path: Path, frame: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
        frame.to_csv(stream, index=False)
    os.chmod(path, 0o600)


def print_pool_summary(pool: str, summary: Mapping[str, Any]) -> None:
    info = summary["pools"][pool]
    print(
        f"[{pool}] 锚点={info['n_anchors']} / 真启动={info['n_true']} / "
        f"base rate={info['base_rate']:.4f}"
    )
    for state in info.get("market_state", []):
        print(
            f"  大盘 {state['market_state']}: n={state['n']} "
            f"true_rate={state['true_rate']:.4f}"
        )
    for align in info.get("ma_align", []):
        print(
            f"  MA对齐 {align['ma_align']}: n={align['n']} "
            f"true_rate={align['true_rate']:.4f}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--annotator-dir", type=Path, default=DEFAULT_ANNOTATOR_DIR)
    parser.add_argument("--data-start", default="20030101")
    parser.add_argument("--analysis-start", default="20050101")
    parser.add_argument("--end", default="99991231")
    parser.add_argument("--outdir", type=Path, default=None)
    parser.add_argument("--skip-industry", action="store_true")
    parser.add_argument("--skip-basic", action="store_true")
    args = parser.parse_args()

    run_end = "latest" if args.end in ("99991231", "") else args.end
    outdir = args.outdir or (
        PROJECT_ROOT / "reports" / "trend_main_wave_precheck"
        / f"{args.data_start}_{args.analysis_start}_{run_end}"
    )

    waves_path = args.annotator_dir / "wave_events.csv.gz"
    attempts_path = args.annotator_dir / "breakout_attempts.csv.gz"
    waves = read_annotator_csv(waves_path)
    attempts = read_annotator_csv(attempts_path)
    labels = label_anchors(waves, attempts)
    usable = labels[labels["label"] != "interior"].copy()
    pairs = list(zip(usable["ts_code"], usable["t0"]))
    t0_dates = sorted(set(str(d) for _, d in pairs))

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        database, user = require_read_only(conn)
        basics = load_stock_basic(conn)
        index_frame = load_index(conn, args.data_start, args.end)
        industry_map = {} if args.skip_industry else load_industry_map(conn)
        industry_stats = (
            {}
            if args.skip_industry
            else load_industry_stats(conn, args.data_start, args.end, t0_dates)
        )
        basic_map = (
            {}
            if args.skip_basic
            else load_daily_basic_pairs(conn, pairs)
        )
    market_state = build_market_state(index_frame)

    print(
        f"数据库 {database}（用户 {user}）只读事务；数据库写入 0 行"
    )
    print(
        f"锚点标签: true={int((usable['label'] == 'true').sum())} / "
        f"false={int((usable['label'] == 'false').sum())} / "
        f"排除 interior={int((labels['label'] == 'interior').sum())}"
    )

    anchors_by_code: dict[str, list[dict[str, Any]]] = {}
    for row in usable.itertuples(index=False):
        anchors_by_code.setdefault(str(row.ts_code), []).append({
            "t0": str(row.t0),
            "label": str(row.label),
        })

    feature_rows: list[dict[str, Any]] = []
    processed = 0
    with engine.connect() as conn:
        database, user = require_read_only(conn)
        for code, frame in iter_stock_frames(conn, args.data_start, args.end):
            if code not in anchors_by_code:
                continue
            info = basics.get(code, {"name": "", "market": "", "list_date": ""})
            rows = compute_stock_features(
                code, frame, [a["t0"] for a in anchors_by_code[code]],
                market_state, info, industry_map.get(code),
                industry_stats, basic_map,
            )
            t0_to_label = {a["t0"]: a["label"] for a in anchors_by_code[code]}
            for row in rows:
                row["label"] = t0_to_label.get(row["t0"], "false")
            feature_rows.extend(rows)
            processed += 1
            if processed % 500 == 0:
                print(f"  已处理 {processed} 只含锚点个股（只读流式）")

    features = pd.DataFrame(feature_rows, columns=FEATURE_COLUMNS)
    if not features.empty:
        features["industry"] = features["industry"].astype(str)
        features["t0"] = features["t0"].astype(str)
        features["ts_code"] = features["ts_code"].astype(str)

    audit = {
        "attempts_rows": int(len(attempts)),
        "waves_rows": int(len(waves)),
        "usable_anchors": int(len(usable)),
        "features_written": int(len(features)),
        "industry_map_rows": len(industry_map),
        "industry_stats_rows": len(industry_stats),
        "basic_pair_rows": len(basic_map),
        "basic_pair_found_rate": (
            round(len(basic_map) / len(set(pairs)), 6) if pairs else 0.0
        ),
    }

    summary = build_summary(features, ["P1", "P2", "P3", "P0"], NUMERIC_BUCKET_FEATURES, audit)

    features_path = outdir / "feature_bucket.csv.gz"
    summary_path = outdir / "summary.json"
    manifest_path = outdir / "manifest.json"
    write_gz_csv(features_path, features)
    atomic_write_json(summary_path, summary)
    atomic_write_json(manifest_path, {
        "database": database,
        "user": user,
        "data_start": args.data_start,
        "analysis_start": args.analysis_start,
        "end": args.end,
        "skip_industry": args.skip_industry,
        "skip_basic": args.skip_basic,
        "annotator_dir": str(args.annotator_dir),
        "outputs": {
            "features_csv": str(features_path),
            "features_rows": int(len(features)),
            "summary_json": str(summary_path),
        },
    })

    for pool in ["P1", "P2", "P3", "P0"]:
        print_pool_summary(pool, summary)
    print(f"  features -> {features_path}")
    print(f"  summary -> {summary_path}")
    print(f"  manifest -> {manifest_path}")


if __name__ == "__main__":
    main()
