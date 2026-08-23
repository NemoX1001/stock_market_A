"""趋势/主升浪 超级周期择时 PRECHECK（只读，0 写库）。

依据：`docs/TREND_MAIN_WAVE_SUPERCYCLE_PRECHECK_DESIGN.md`（2026-08-23 已拍板）。
在 `trend_main_wave_precheck` 的全量锚点（feature_bucket.csv.gz）上，用指数
000001.SH 长周期 regime（慢变量、无 lookahead）定义「超级周期窗口」，检验：
窗口内锚点的真启动率 / 前向收益是否显著更高，且窗口能覆盖大部分真主升浪。
只做 true_rate lift + fwd_ret_60 + 覆盖度 + 逐年分布，不写回测、不定收益门禁。

只读：`SET TRANSACTION READ ONLY`，0 写库；输出到
`reports/trend_main_wave_supercycle_precheck/`。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from stk_auction_availability import engine_for_database  # noqa: E402
from trend_main_wave_annotator import (  # noqa: E402
    build_market_state,
    load_index,
    require_read_only,
)
from trend_main_wave_backtest import (  # noqa: E402
    atomic_write_json,
    parse_label_true,
    read_csv_gz,
    write_gz_csv,
)

DEFAULT_PRECHECK_DIR = (
    PROJECT_ROOT / "reports" / "trend_main_wave_precheck"
    / "20030101_20050101_latest"
)
REGIMES = ["S1", "S2", "S3", "S0"]
MIN_WINDOW_DAYS = 60
POOL_MASKS = {
    "P0": lambda amount: pd.Series(True, index=amount.index),
    "P1": lambda amount: amount >= 2.0,
    "P2": lambda amount: amount >= 5.0,
    "P3": lambda amount: amount < 2.0,
}


def contiguous_windows(
    dates: pd.Series, cond: pd.Series, min_days: int
) -> list[tuple[str, str]]:
    """把连续满足 cond 的段收成窗口，仅保留长度 ≥ min_days 的段。"""
    cond = cond.fillna(False).astype(bool)
    windows: list[tuple[str, str]] = []
    start: int | None = None
    n = len(cond)
    for i in range(n):
        ok = bool(cond.iloc[i])
        if ok and start is None:
            start = i
        elif not ok and start is not None:
            if i - start >= min_days:
                windows.append((str(dates.iloc[start]), str(dates.iloc[i - 1])))
            start = None
    if start is not None and n - start >= min_days:
        windows.append((str(dates.iloc[start]), str(dates.iloc[n - 1])))
    return windows


def build_supercycle_windows(
    index_frame: pd.DataFrame, regime: str = "S1", min_days: int = MIN_WINDOW_DAYS
) -> list[tuple[str, str]]:
    """返回指定 regime 的超级周期窗口 [(start_date, end_date)]。"""
    frame = index_frame.copy()
    close = pd.to_numeric(frame["close"], errors="coerce")
    dates = frame["trade_date"].astype(str)
    if regime in ("S1", "S2", "S3"):
        ma200 = close.rolling(200, min_periods=200).mean()
        if regime == "S1":
            ma50 = close.rolling(50, min_periods=50).mean()
            cond = (close > ma200) & (ma50 > ma200)
        elif regime == "S2":
            ret250 = close / close.shift(250) - 1.0
            cond = (close > ma200) & (ret250 > 0)
        else:  # S3
            ma200_slope = ma200 / ma200.shift(20) - 1.0
            cond = (close > ma200) & (ma200_slope > 0)
    elif regime == "S0":
        state = build_market_state(frame)
        cond = pd.Series(
            [state.get(str(d)) == "up" for d in frame["trade_date"]],
            index=frame.index,
        )
    else:
        raise ValueError(f"未知 regime {regime!r}")
    return contiguous_windows(dates, cond, min_days)


def t0_flag_vector(t0_series: pd.Series, windows: list[tuple[str, str]]) -> pd.Series:
    """向量化：t0 是否落在任一窗口内。"""
    flags = pd.Series(False, index=t0_series.index)
    for start, end in windows:
        flags |= (t0_series >= int(start)) & (t0_series <= int(end))
    return flags


def bucket_flag(
    df: pd.DataFrame, flag_col: str, base_rate: float
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for value, group in df.groupby(flag_col, dropna=False):
        n = int(len(group))
        n_true = int(group["label_true"].sum())
        rate = n_true / n if n else 0.0
        fwd = pd.to_numeric(group["fwd_ret_60"], errors="coerce")
        rows.append({
            "value": int(value) if pd.notna(value) else None,
            "n": n,
            "n_true": n_true,
            "true_rate": round(rate, 6),
            "lift": round(rate / base_rate, 4) if base_rate else None,
            "median_fwd_ret_60": round(float(fwd.median()), 6) if n else None,
        })
    rows.sort(key=lambda r: (r["value"] is None, r["value"] if r["value"] is not None else -1))
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--precheck-dir", type=Path, default=DEFAULT_PRECHECK_DIR)
    parser.add_argument("--outdir", type=Path, default=None)
    args = parser.parse_args()

    outdir = args.outdir or (
        PROJECT_ROOT / "reports" / "trend_main_wave_supercycle_precheck"
        / "20030101_20050101_latest"
    )

    features = read_csv_gz(args.precheck_dir / "feature_bucket.csv.gz")
    features["t0_int"] = pd.to_numeric(features["t0"], errors="coerce").astype("int64")
    features["amount_ma20_yi"] = pd.to_numeric(
        features["amount_ma20_yi"], errors="coerce"
    )
    features["label_true"] = parse_label_true(features["label"])
    features["year"] = features["t0"].astype(str).str[:4]

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        database, user = require_read_only(conn)
        index_frame = load_index(conn, "20030101", "99991231")

    windows = {regime: build_supercycle_windows(index_frame, regime) for regime in REGIMES}
    for regime in REGIMES:
        features[f"{regime}_inside"] = t0_flag_vector(features["t0_int"], windows[regime])

    print(
        f"数据库 {database}（用户 {user}）只读事务；数据库写入 0 行"
    )
    print(
        f"锚点 {len(features)} 条 / regime {REGIMES} / 窗口最短 {MIN_WINDOW_DAYS} 交易日"
    )
    index_t0 = pd.to_numeric(index_frame["trade_date"], errors="coerce").astype("int64")
    for regime in REGIMES:
        ws = windows[regime]
        inside_days = int(sum(
            ((index_t0 >= int(s)) & (index_t0 <= int(e))).sum() for s, e in ws
        ))
        span = f"{ws[0][0]}..{ws[-1][1]}" if ws else "-"
        print(
            f"  {regime}: {len(ws)} 个窗口 / 覆盖 {inside_days} 个指数交易日 / 首尾 {span}"
        )

    summary: dict[str, Any] = {
        "database": database,
        "user": user,
        "min_window_days": MIN_WINDOW_DAYS,
        "windows": {
            regime: [{"start": s, "end": e} for s, e in windows[regime]]
            for regime in REGIMES
        },
        "coverage": {},
        "pools": {},
        "by_year": {},
    }

    # 覆盖度：真启动锚点落在窗口内的比例
    true_mask = features["label_true"]
    for regime in REGIMES:
        inside_true = int((true_mask & features[f"{regime}_inside"]).sum())
        total_true = int(true_mask.sum())
        summary["coverage"][regime] = {
            "true_inside": inside_true,
            "true_total": total_true,
            "coverage": round(inside_true / total_true, 4) if total_true else None,
        }

    # 池 × regime 分桶
    for pool_name, mask_fn in POOL_MASKS.items():
        amount = features["amount_ma20_yi"]
        sub = features[mask_fn(amount)].copy()
        n = int(len(sub))
        n_true = int(sub["label_true"].sum())
        base_rate = n_true / n if n else 0.0
        pool_summary: dict[str, Any] = {
            "n": n,
            "n_true": n_true,
            "base_rate": round(base_rate, 6),
            "regimes": {},
        }
        for regime in REGIMES:
            pool_summary["regimes"][regime] = bucket_flag(
                sub, f"{regime}_inside", base_rate
            )
        summary["pools"][pool_name] = pool_summary
        print(
            f"[{pool_name}] 锚点={n} / 真启动={n_true} / base rate={base_rate:.4f}"
        )
        for regime in REGIMES:
            for row in pool_summary["regimes"][regime]:
                print(
                    f"  --{regime}_inside={row['value']}-- n={row['n']} "
                    f"true_rate={row['true_rate']:.4f} lift={row['lift']} "
                    f"fwd60_med={row['median_fwd_ret_60']}"
                )

    # 逐年分布（主口径 S1）
    for regime in REGIMES:
        years: list[dict[str, Any]] = []
        for year, group in features.groupby("year"):
            inside = group[group[f"{regime}_inside"]]
            outside = group[~group[f"{regime}_inside"]]
            years.append({
                "year": year,
                "inside_n": int(len(inside)),
                "outside_n": int(len(outside)),
                "inside_true_rate": round(float(inside["label_true"].mean()), 6) if len(inside) else None,
                "outside_true_rate": round(float(outside["label_true"].mean()), 6) if len(outside) else None,
            })
        summary["by_year"][regime] = years

    features_path = outdir / "feature_bucket_supercycle.csv.gz"
    summary_path = outdir / "summary.json"
    manifest_path = outdir / "manifest.json"
    write_gz_csv(features_path, features)
    atomic_write_json(summary_path, summary)
    atomic_write_json(manifest_path, {
        "database": database,
        "user": user,
        "precheck_dir": str(args.precheck_dir),
        "outputs": {
            "features_csv": str(features_path),
            "features_rows": int(len(features)),
            "summary_json": str(summary_path),
        },
    })
    print(f"  features -> {features_path}")
    print(f"  summary -> {summary_path}")
    print(f"  manifest -> {manifest_path}")


if __name__ == "__main__":
    main()
