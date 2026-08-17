"""题材生命周期特征诊断（纯离线，不连库）。

把 theme_lifecycle_features 的产物 join 到现有冻结 trades.csv.gz（M6/S2 线），
输出每个生命周期特征的单因子方向：Spearman 相关、三分位均值、高-低差与样本量。
本诊断只做方向观察；正式立项仍要套 e1–e6 + 前向验证。
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
from pathlib import Path
from typing import Any

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_TRADES = PROJECT_ROOT / "reports" / (
    "walk_forward_s2_2_report_20250116_20260728_5095c7834f39_20260815_182636"
    "/trades.csv.gz"
)


def load_features(path: Path) -> pd.DataFrame:
    return pd.read_csv(gzip.open(path, "rt", encoding="utf-8"), dtype=str)


def load_trades(path: Path, line: str | None = "main") -> pd.DataFrame:
    frame = pd.read_csv(gzip.open(path, "rt", encoding="utf-8"), dtype=str)
    if line is not None:
        frame = frame[frame["line"] == line]
    return frame[frame["executable"].str.lower() == "true"].copy()


def _num(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce")


def describe_group(nets: pd.Series) -> dict[str, Any]:
    nets = nets.dropna()
    if nets.empty:
        return {"n": 0}
    wins = nets[nets > 0].sum()
    losses = abs(nets[nets < 0].sum())
    return {
        "n": int(len(nets)),
        "mean": round(float(nets.mean()), 6),
        "median": round(float(nets.median()), 6),
        "win_rate": round(float((nets > 0).mean()), 6),
        "profit_factor": round(float(wins / losses), 6) if losses else None,
    }


def diagnose(features: pd.DataFrame, trades: pd.DataFrame) -> list[dict[str, Any]]:
    feature_cols = [
        col for col in features.columns
        if col.startswith("theme_") and col not in ("theme_leader",)
    ]
    merged = trades.merge(
        features,
        left_on=["trade_date", "ts_code"],
        right_on=["trade_date", "ts_code"],
        how="left",
    )
    merged["net_return"] = _num(merged["net_return"])
    rows: list[dict[str, Any]] = []
    for col in feature_cols:
        values = _num(merged[col])
        valid = pd.DataFrame({
            "net_return": merged["net_return"],
            "feature_value": values,
        }).dropna()
        if len(valid) < 10:
            rows.append({
                "feature": col,
                "n": int(valid["net_return"].notna().sum()),
                "note": "sample_too_small",
            })
            continue
        rank_return = valid["net_return"].rank()
        rank_feature = valid["feature_value"].rank()
        corr = rank_return.corr(rank_feature)
        q33 = values.quantile(0.333)
        q66 = values.quantile(0.666)
        low = describe_group(merged.loc[values <= q33, "net_return"])
        mid = describe_group(merged.loc[(values > q33) & (values <= q66), "net_return"])
        high = describe_group(merged.loc[values > q66, "net_return"])
        high_low = None
        if low.get("mean") is not None and high.get("mean") is not None:
            high_low = round(high["mean"] - low["mean"], 6)
        rows.append({
            "feature": col,
            "n": int(valid["net_return"].notna().sum()),
            "spearman_corr": round(float(corr), 6) if not math.isnan(corr) else None,
            "q33": round(float(q33), 6),
            "q66": round(float(q66), 6),
            "low": low,
            "mid": mid,
            "high": high,
            "high_minus_low": high_low,
        })
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", type=Path, required=True)
    parser.add_argument("--trades", type=Path, default=DEFAULT_TRADES)
    parser.add_argument("--line", default="main")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    features = load_features(args.features)
    trades = load_trades(args.trades, line=args.line)
    rows = diagnose(features, trades)
    for row in rows:
        if "note" in row:
            print(f"{row['feature']:<28} n={row['n']:>4} {row['note']}")
            continue
        print(f"{row['feature']:<28} n={row['n']:>4} "
              f"corr={row['spearman_corr'] if row['spearman_corr'] is not None else 'NA':>8} "
              f"low={row['low'].get('mean')} "
              f"mid={row['mid'].get('mean')} "
              f"high={row['high'].get('mean')} "
              f"h-l={row['high_minus_low']}")

    if args.output:
        payload = {
            "features_path": str(args.features),
            "trades_path": str(args.trades),
            "line": args.line,
            "features": rows,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
        print(f"诊断结果已写：{args.output}")


if __name__ == "__main__":
    main()
