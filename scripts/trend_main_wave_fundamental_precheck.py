#!/usr/bin/env python3
"""趋势/主升浪 基本面+商品周期共振 PRECHECK（只读，0 写库）。

目标：在 `trend_main_wave_precheck` 的技术锚点（`feature_bucket.csv.gz`）上，
叠加「业绩共振（`fina_indicator` 点对点）」与「商品周期共振（`fut_daily`
沪金/沪铜）」特征，检验能否进一步压低假突破率；只做 true_rate lift 预检，
不进入回测、不定收益门禁。

研究纪律：`SET TRANSACTION READ ONLY`，仅 SELECT，0 写库；输出 CSV/JSON 到
本地 `reports/trend_main_wave_fundamental_precheck/`（0600）。
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from stk_auction_availability import engine_for_database  # noqa: E402
from trend_main_wave_annotator import require_read_only  # noqa: E402
from trend_main_wave_precheck import (  # noqa: E402
    atomic_write_json,
    quantile_bucket_table,
    write_gz_csv,
)

DEFAULT_PRECHECK_DIR = (
    PROJECT_ROOT / "reports" / "trend_main_wave_precheck"
    / "20030101_20050101_latest"
)
DEFAULT_MIN_T0 = "20190101"
FUT_CODES = ("AU.SHF", "CU.SHF")

RESOURCE_INDUSTRIES = {
    "黄金", "小金属", "铅锌", "矿物制品",
    "煤炭开采", "焦炭加工", "石油开采", "石油加工", "石油贸易",
    "普钢", "特种钢", "钢加工",
}

FUND_SOURCE_COLUMNS = [
    "ts_code", "ann_date", "end_date", "netprofit_yoy", "tr_yoy", "roe",
]
FUND_OUT_COLUMNS = [
    "fund_end_date", "fund_ann_date", "fund_netprofit_yoy",
    "fund_tr_yoy", "fund_roe", "fund_age_days",
]
COMMODITY_OUT_COLUMNS = [
    "au_ret20", "au_ret60", "au_ma60_up",
    "cu_ret20", "cu_ret60", "cu_ma60_up",
]
FLAG_COLUMNS = ["is_resource", "commodity_up", "resource_commodity_up"]

NUMERIC_BUCKET_FEATURES = [
    "fund_netprofit_yoy", "fund_tr_yoy", "fund_roe", "fund_age_days",
    "au_ret20", "au_ret60", "cu_ret20", "cu_ret60",
]
FLAG_FEATURES = [
    "is_resource", "au_ma60_up", "cu_ma60_up",
    "commodity_up", "resource_commodity_up",
]


# ---------------------------------------------------------------------------
# 纯函数（可离线测试）
# ---------------------------------------------------------------------------

def is_resource_industry(industry: Any) -> bool:
    return str(industry or "") in RESOURCE_INDUSTRIES


def age_days(t0: Any, ann_date: Any) -> int | None:
    """t0 与 ann_date 的日历天数差（ann_date 缺失返回 None）。"""
    if ann_date is None or (isinstance(ann_date, float) and pd.isna(ann_date)):
        return None
    ann = str(int(ann_date))
    return int(
        (pd.to_datetime(str(t0), format="%Y%m%d")
         - pd.to_datetime(ann, format="%Y%m%d")).days
    )


def prepare_fina(fina: pd.DataFrame) -> pd.DataFrame:
    """整理 fina_indicator 为点对点右表：ann_date 数值化、去空、去重、排序。"""
    out = fina[FUND_SOURCE_COLUMNS].copy()
    out["ts_code"] = out["ts_code"].astype(str)
    out["end_date"] = out["end_date"].astype(str)
    out["ann_date"] = pd.to_numeric(out["ann_date"], errors="coerce")
    for col in ("netprofit_yoy", "tr_yoy", "roe"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.dropna(subset=["ann_date"])
    out["ann_date"] = out["ann_date"].astype("int64")
    out = out.sort_values(["ts_code", "ann_date", "end_date"]).drop_duplicates(
        subset=["ts_code", "ann_date"], keep="last",
    )
    return out.sort_values(["ts_code", "ann_date"]).reset_index(drop=True)


def build_fut_wide(fut: pd.DataFrame) -> pd.DataFrame:
    """把 AU/CU 日线转成宽表：每 trade_date 一行，列含 au_/cu_ 的 ret20/60 与 MA60 上方旗标。"""
    if fut.empty:
        return pd.DataFrame(columns=["trade_date"])
    fut = fut[fut["ts_code"].isin(FUT_CODES)].copy()
    fut["trade_date"] = pd.to_numeric(fut["trade_date"], errors="coerce")
    fut["close"] = pd.to_numeric(fut["close"], errors="coerce")
    fut = fut.dropna(subset=["trade_date", "close"])
    fut["trade_date"] = fut["trade_date"].astype("int64")
    fut = fut.sort_values(["ts_code", "trade_date"])

    frames: dict[str, pd.DataFrame] = {}
    for code, group in fut.groupby("ts_code"):
        group = group.sort_values("trade_date")
        prefix = "au" if code == "AU.SHF" else "cu"
        close = group["close"]
        ma60 = close.rolling(60, min_periods=60).mean()
        group = group.assign(
            **{
                f"{prefix}_ret20": close.pct_change(20),
                f"{prefix}_ret60": close.pct_change(60),
            }
        )
        group[f"{prefix}_ma60_up"] = np.where(
            ma60.notna(), (close > ma60).astype(float), np.nan,
        )
        frames[code] = group[
            ["trade_date", f"{prefix}_ret20", f"{prefix}_ret60", f"{prefix}_ma60_up"]
        ]
    if not frames:
        return pd.DataFrame(columns=["trade_date"])

    wide = None
    for _, frame in frames.items():
        wide = frame if wide is None else wide.merge(frame, on="trade_date", how="outer")
    return wide.sort_values("trade_date").reset_index(drop=True)


def merge_fina_asof(anchors: pd.DataFrame, fina_pt: pd.DataFrame) -> pd.DataFrame:
    """按 ts_code 后向 merge_asof：取 ann_date ≤ t0 的最近一期。"""
    # merge_asof 要求左/右的 on 键全局单调（by 分组由内部处理）
    left = anchors.sort_values("t0_int").reset_index(drop=True)
    right = (
        fina_pt.rename(columns={"ann_date": "_ann_date"})
        .sort_values("_ann_date")
        .reset_index(drop=True)
    )
    return pd.merge_asof(
        left, right, left_on="t0_int", right_on="_ann_date", by="ts_code",
        direction="backward", allow_exact_matches=True,
    )


def merge_fut_asof(anchors: pd.DataFrame, fut_wide: pd.DataFrame) -> pd.DataFrame:
    """市场级后向 merge_asof：取 trade_date ≤ t0 的最近期货 bar。"""
    left = anchors.sort_values("t0_int").reset_index(drop=True)
    if fut_wide.empty:
        for col in COMMODITY_OUT_COLUMNS:
            left[col] = np.nan
        return left
    right = fut_wide.sort_values("trade_date").reset_index(drop=True)
    return pd.merge_asof(
        left, right, left_on="t0_int", right_on="trade_date",
        direction="backward", allow_exact_matches=True,
    )


def add_flags(features: pd.DataFrame) -> pd.DataFrame:
    """派生资源板块 / 商品周期 / 交互旗标。"""
    out = features.copy()
    out["is_resource"] = out["industry"].fillna("").map(is_resource_industry).astype(int)
    au_up = pd.to_numeric(out["au_ma60_up"], errors="coerce").fillna(0.0)
    cu_up = pd.to_numeric(out["cu_ma60_up"], errors="coerce").fillna(0.0)
    out["commodity_up"] = ((au_up > 0.5) | (cu_up > 0.5)).astype(int)
    out["resource_commodity_up"] = (
        out["is_resource"].astype(int) * out["commodity_up"].astype(int)
    )
    return out


def build_flag_table(df: pd.DataFrame, flag: str) -> list[dict[str, Any]]:
    """按 0/1 旗标分组输出 true_rate/lift。"""
    if df.empty:
        return []
    base = float(df["label"].eq("true").mean())
    rows: list[dict[str, Any]] = []
    for value, group in df.groupby(flag, dropna=False):
        n = int(len(group))
        n_true = int(group["label"].eq("true").sum())
        rate = n_true / n if n else 0.0
        rows.append({
            "flag": flag,
            "value": int(value) if pd.notna(value) else None,
            "n": n,
            "n_true": n_true,
            "true_rate": round(rate, 6),
            "lift": round(rate / base, 4) if base else None,
        })
    rows.sort(key=lambda r: (r["value"] is None, r["value"] if r["value"] is not None else -1))
    return rows


def build_summary(
    features: pd.DataFrame,
    pools: list[str],
    numeric_features: list[str],
    flag_features: list[str],
    audit: dict[str, Any],
) -> dict[str, Any]:
    summary: dict[str, Any] = {"audit": dict(audit), "pools": {}}
    amount = pd.to_numeric(features["amount_ma20_yi"], errors="coerce") \
        if not features.empty else pd.Series(dtype="float64")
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
                for feature in numeric_features
            },
            "flags": {
                feature: build_flag_table(sub, feature)
                for feature in flag_features
            },
        }
    return summary


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

def print_pool_summary(pool: str, summary: dict[str, Any]) -> None:
    info = summary["pools"][pool]
    print(
        f"[{pool}] 锚点={info['n_anchors']} / 真启动={info['n_true']} / "
        f"base rate={info['base_rate']:.4f}"
    )
    for flag in ("is_resource", "commodity_up", "resource_commodity_up"):
        print(f"  --{flag}--")
        for row in info["flags"].get(flag, []):
            print(
                f"    value={row['value']} n={row['n']} "
                f"true_rate={row['true_rate']:.4f} lift={row['lift']}"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--precheck-dir", type=Path, default=DEFAULT_PRECHECK_DIR)
    parser.add_argument("--min-t0", default=DEFAULT_MIN_T0,
                        help="分析锚点下限 YYYYMMDD（默认 20190101）")
    parser.add_argument("--outdir", type=Path, default=None)
    args = parser.parse_args()

    if not (len(args.min_t0) == 8 and args.min_t0.isdigit()):
        raise SystemExit(f"--min-t0 须为 YYYYMMDD，收到 {args.min_t0!r}")
    min_t0 = int(args.min_t0)

    outdir = args.outdir or (
        PROJECT_ROOT / "reports" / "trend_main_wave_fundamental_precheck"
        / "20030101_20050101_latest"
    )

    features_path = args.precheck_dir / "feature_bucket.csv.gz"
    bucket = pd.read_csv(features_path, dtype=str)
    bucket["t0_int"] = pd.to_numeric(bucket["t0"], errors="coerce")
    anchors = bucket[bucket["t0_int"] >= min_t0].copy()
    anchors["t0_int"] = anchors["t0_int"].astype("int64")
    anchors["amount_ma20_yi"] = pd.to_numeric(anchors["amount_ma20_yi"], errors="coerce")
    anchors = anchors.sort_values(["ts_code", "t0_int"]).reset_index(drop=True)

    engine = engine_for_database(args.database)
    with engine.connect() as conn:
        database, user = require_read_only(conn)
        fina = pd.read_sql(
            text(
                "SELECT ts_code, ann_date, end_date, netprofit_yoy, tr_yoy, roe "
                "FROM fina_indicator"
            ),
            conn,
        )
        fut = pd.read_sql(
            text("SELECT ts_code, trade_date, close FROM fut_daily"), conn,
        )

    fina_pt = prepare_fina(fina)
    fut_wide = build_fut_wide(fut)

    merged = merge_fina_asof(anchors, fina_pt)
    merged = merged.rename(columns={
        "_ann_date": "fund_ann_date",
        "end_date": "fund_end_date",
        "netprofit_yoy": "fund_netprofit_yoy",
        "tr_yoy": "fund_tr_yoy",
        "roe": "fund_roe",
    })
    merged = merge_fut_asof(merged, fut_wide)
    merged["fund_age_days"] = [
        age_days(t, a) for t, a in zip(merged["t0"], merged["fund_ann_date"])
    ]
    merged["fund_ann_date"] = [
        None if pd.isna(x) else str(int(x)) for x in merged["fund_ann_date"]
    ]
    merged = add_flags(merged)

    print(
        f"数据库 {database}（用户 {user}）只读事务；数据库写入 0 行"
    )
    print(
        f"锚点 t0>={args.min_t0}：{len(merged)} 条（全量 {len(bucket)} 条）"
    )

    out_columns = (
        [c for c in anchors.columns if c != "t0_int"]
        + FUND_OUT_COLUMNS + COMMODITY_OUT_COLUMNS + FLAG_COLUMNS
    )
    features = merged[out_columns].copy()
    features["ts_code"] = features["ts_code"].astype(str)
    features["t0"] = features["t0"].astype(str)
    features["industry"] = features["industry"].fillna("").astype(str)

    audit = {
        "bucket_rows": int(len(bucket)),
        "anchors_used": int(len(merged)),
        "min_t0": args.min_t0,
        "fina_rows": int(len(fina)),
        "fina_pt_rows": int(len(fina_pt)),
        "fut_rows": int(len(fut)),
        "fut_wide_rows": int(len(fut_wide)),
        "fund_missing_rate": round(
            float(features["fund_netprofit_yoy"].isna().mean()), 6,
        ) if len(features) else 0.0,
    }
    summary = build_summary(
        features, ["P1", "P2", "P3", "P0"],
        NUMERIC_BUCKET_FEATURES, FLAG_FEATURES, audit,
    )

    features_path = outdir / "feature_bucket_fund.csv.gz"
    summary_path = outdir / "summary.json"
    manifest_path = outdir / "manifest.json"
    write_gz_csv(features_path, features)
    atomic_write_json(summary_path, summary)
    atomic_write_json(manifest_path, {
        "database": database,
        "user": user,
        "min_t0": args.min_t0,
        "precheck_dir": str(args.precheck_dir),
        "outputs": {
            "features_csv": str(features_path),
            "features_rows": int(len(features)),
            "summary_json": str(summary_path),
        },
    })

    for pool in ("P1", "P2", "P3", "P0"):
        print_pool_summary(pool, summary)
    print(f"  features -> {features_path}")
    print(f"  summary -> {summary_path}")
    print(f"  manifest -> {manifest_path}")


if __name__ == "__main__":
    main()
