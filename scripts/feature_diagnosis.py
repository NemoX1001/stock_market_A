"""离线可测的 v1.3 信号侧单特征可预测性诊断计算模块（不连库、无 IO）。

设计依据：docs/FIRST_BOARD_SCORING_V1_3_DESIGN.md 与 schemas/feature_diagnosis_v1.json。
本模块对 24 个候选特征逐一输出三类证据：全区间秩相关（Spearman 主 / Pearson 辅，
z ≈ IC×√(n−3)）、三分位分档单调性（含缺失档）、滚动窗口（W=60/H=20）同号占比与
稳定性；并按契约预登记判定规则打 A/B/无证据 等级（规则先于数据，非样本内调参）。
输入为 walk-forward 报告的 pool_survey 全列（字符串口径，含 mother_net_return），
与 v1/v1.2 母样本逐字节一致；只读引用 walk_forward 的 hash_series，不修改冻结件。
"""

from __future__ import annotations

import math
from typing import Any, Mapping

import pandas as pd

from walk_forward import hash_series  # noqa: F401  (read-only 引用)


def to_numeric(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce")


def feature_values(series: pd.Series, is_bool: bool = False) -> pd.Series:
    """bool 特征在 CSV 中为 'True'/'False' 字符串，先映射为 0/1 再数值化。"""
    if is_bool:
        return series.map({"True": 1.0, "False": 0.0}).astype("float64")
    return to_numeric(series)


def _dropna_pair(x: pd.Series, y: pd.Series) -> tuple[pd.Series, pd.Series]:
    mask = x.notna() & y.notna()
    return x[mask], y[mask]


def pearson_ic(x: pd.Series, y: pd.Series, min_n: int = 3) -> float | None:
    a, b = _dropna_pair(to_numeric(x), to_numeric(y))
    if len(a) < min_n or a.std(ddof=0) == 0 or b.std(ddof=0) == 0:
        return None
    corr = a.corr(b)
    if corr is None or math.isnan(corr):
        return None
    return round(float(corr), 6)


def spearman_ic(x: pd.Series, y: pd.Series, min_n: int = 3) -> float | None:
    a, b = _dropna_pair(to_numeric(x), to_numeric(y))
    if len(a) < min_n:
        return None
    rank_a = a.rank()
    rank_b = b.rank()
    if rank_a.std(ddof=0) == 0 or rank_b.std(ddof=0) == 0:
        return None
    corr = rank_a.corr(rank_b)
    if corr is None or math.isnan(corr):
        return None
    return round(float(corr), 6)


def z_score(ic: float | None, n: int) -> float | None:
    """Spearman IC 近似的标准化检验量：ic × sqrt(n − 3)（原假设下近似 N(0,1)）。"""
    if ic is None or n <= 3:
        return None
    return round(float(ic) * math.sqrt(n - 3), 6)


def missing_rate(series: pd.Series) -> float:
    values = to_numeric(series)
    if len(values) == 0:
        return 1.0
    return round(float(values.isna().mean()), 6)


def _monotonic(means: list[float]) -> str:
    if len(means) < 3 or any(value is None for value in means):
        return "insufficient"
    low, mid, high = means
    if low < mid < high:
        return "asc"
    if low > mid > high:
        return "desc"
    if mid > low and mid > high:
        return "inverted_u"
    if mid < low and mid < high:
        return "u"
    return "flat"


def bucket_table(
    frame: pd.DataFrame,
    feature: str,
    ret_column: str = "mother_net_return",
    n_buckets: int = 3,
    min_n_per_bucket: int = 10,
    is_bool: bool = False,
) -> tuple[list[dict[str, Any]], str, dict[str, float | None]]:
    """返回 (分档行, 单调方向, {low, mid, high, missing 四档均值})。

    非缺失样本按特征值等频分档（qcut duplicates='drop'）；缺失样本单独成档，
    只报告不填充。bool 特征直接按 0/1 两档。
    """
    values = feature_values(frame[feature], is_bool)
    ret = to_numeric(frame[ret_column])
    mask = values.notna() & ret.notna()
    buckets: list[dict[str, Any]] = []
    if is_bool:
        groups = frame[mask].copy()
        groups["_f"] = values[mask]
        for value in (0, 1):
            sub = groups[groups["_f"] == value]
            if sub.empty:
                continue
            r = ret[sub.index]
            buckets.append({
                "bucket": str(int(value)),
                "n": int(len(sub)),
                "mean_net": round(float(r.mean()), 6),
                "median_net": round(float(r.median()), 6),
                "sum_net": round(float(r.sum()), 6),
                "win_rate": round(float((r > 0).mean()), 6),
            })
        means = {b["bucket"]: b["mean_net"] for b in buckets}
        if len(means) == 2:
            direction = "binary"
        else:
            direction = "insufficient"
        bucket_means = {
            "low": means.get("0"), "mid": None, "high": means.get("1"),
        }
    else:
        sub = frame[mask].copy()
        sub["_f"] = values[mask]
        if len(sub) < n_buckets * min_n_per_bucket:
            return [], "insufficient", {"low": None, "mid": None,
                                        "high": None, "missing": None}
        try:
            labels = [f"t{i + 1}" for i in range(n_buckets)]
            sub["_tile"] = pd.qcut(
                sub["_f"], n_buckets, labels=labels, duplicates="drop"
            )
        except ValueError:
            return [], "insufficient", {"low": None, "mid": None,
                                        "high": None, "missing": None}
        for label in labels:
            part = sub[sub["_tile"] == label]
            if part.empty:
                continue
            r = ret[part.index]
            buckets.append({
                "bucket": label,
                "n": int(len(part)),
                "mean_net": round(float(r.mean()), 6),
                "median_net": round(float(r.median()), 6),
                "sum_net": round(float(r.sum()), 6),
                "win_rate": round(float((r > 0).mean()), 6),
            })
        means = [b["mean_net"] for b in buckets]
        direction = _monotonic(means) if len(means) == n_buckets else "insufficient"
        bucket_means = {
            "low": means[0] if len(means) >= 1 else None,
            "mid": means[1] if len(means) >= 2 else None,
            "high": means[-1] if len(means) >= 3 else None,
        }
    # 缺失档
    missing_mask = ret.notna() & values.isna()
    if missing_mask.any():
        r = ret[missing_mask]
        buckets.append({
            "bucket": "missing",
            "n": int(len(r)),
            "mean_net": round(float(r.mean()), 6),
            "median_net": round(float(r.median()), 6),
            "sum_net": round(float(r.sum()), 6),
            "win_rate": round(float((r > 0).mean()), 6),
        })
        bucket_means["missing"] = buckets[-1]["mean_net"]
    else:
        bucket_means["missing"] = None
    return buckets, direction, bucket_means


def window_ics(
    frame: pd.DataFrame,
    feature: str,
    calendar: list[str],
    window_cfg: Mapping[str, Any],
    ret_column: str = "mother_net_return",
    is_bool: bool = False,
) -> list[dict[str, Any]]:
    length = int(window_cfg["length_trading_days"])
    step = int(window_cfg["step_trading_days"])
    min_n = int(window_cfg["min_window_n"])
    values = feature_values(frame[feature], is_bool)
    ret = to_numeric(frame[ret_column])
    mask = values.notna() & ret.notna()
    sub = frame[mask].copy()
    sub["_f"] = values[mask]
    sub["_r"] = ret[mask]
    rows: list[dict[str, Any]] = []
    for window_id, start in enumerate(
            range(0, len(calendar) - length + 1, step)):
        days = set(calendar[start:start + length])
        part = sub[sub["trade_date"].isin(days)]
        ic = spearman_ic(part["_f"], part["_r"])
        rows.append({
            "feature": feature,
            "window_id": window_id,
            "start_date": calendar[start],
            "end_date": calendar[start + length - 1],
            "n": int(len(part)),
            "ic_spearman": ic,
            "insufficient": bool(len(part) < min_n),
        })
    return rows


def _direction_consistent(
    ic: float | None,
    monotonic: str,
    bucket_means: Mapping[str, float | None],
    is_bool: bool,
) -> bool:
    if ic is None:
        return False
    if is_bool:
        low = bucket_means.get("low")
        high = bucket_means.get("high")
        if low is None or high is None or monotonic != "binary":
            return False
        return (high > low) == (ic > 0)
    if monotonic == "asc":
        return ic > 0
    if monotonic == "desc":
        return ic < 0
    return False


def diagnose_feature(
    frame: pd.DataFrame,
    meta: Mapping[str, Any],
    window_cfg: Mapping[str, Any],
    bucket_cfg: Mapping[str, Any],
    rules: Mapping[str, Any],
    calendar: list[str],
    ret_column: str = "mother_net_return",
) -> dict[str, Any]:
    feature = str(meta["name"])
    is_bool = bool(meta.get("is_bool", False))
    values = feature_values(frame[feature], is_bool)
    ret = to_numeric(frame[ret_column])
    pair_mask = values.notna() & ret.notna()
    n = int(pair_mask.sum())
    n_ret_missing = int((ret.isna()).sum())

    ic_spearman = spearman_ic(values, ret)
    ic_pearson = pearson_ic(values, ret)
    z = z_score(ic_spearman, n)
    buckets, monotonic, bucket_means = bucket_table(
        frame, feature, ret_column,
        n_buckets=int(bucket_cfg["n_buckets"]),
        min_n_per_bucket=int(bucket_cfg["min_n_per_bucket"]),
        is_bool=is_bool,
    )
    windows = window_ics(
        frame, feature, calendar, window_cfg, ret_column, is_bool=is_bool
    )
    insufficient = sum(1 for row in windows if row["insufficient"])
    valid = [row for row in windows
             if row["ic_spearman"] is not None and not row["insufficient"]]
    pos = sum(1 for row in valid if row["ic_spearman"] > 0)
    neg = sum(1 for row in valid if row["ic_spearman"] < 0)
    same_sign_ratio = (round(max(pos, neg) / len(valid), 6)
                       if valid else None)
    window_median = (round(sorted(row["ic_spearman"] for row in valid)
                           [len(valid) // 2], 6) if valid else None)
    window_min = min((row["ic_spearman"] for row in valid), default=None)
    window_max = max((row["ic_spearman"] for row in valid), default=None)

    level_a = rules.get("level_a") or {}
    min_abs_z = float(level_a["min_abs_z"])
    min_ratio = float(level_a["min_same_sign_window_ratio"])
    min_valid = int(level_a["min_valid_windows"])
    max_missing = float(level_a["max_missing_rate"])

    z_pass = z is not None and abs(z) >= min_abs_z
    window_pass = (len(valid) >= min_valid and same_sign_ratio is not None
                   and same_sign_ratio >= min_ratio)
    direction_ok = _direction_consistent(
        ic_spearman, monotonic, bucket_means, is_bool
    )
    missing_ok = missing_rate(values) < max_missing
    is_a = bool(z_pass and window_pass and direction_ok and missing_ok)
    if is_a:
        level = "a"
    elif z_pass and (window_pass or direction_ok):
        level = "b"
    else:
        level = "none"

    return {
        "feature": feature,
        "group": str(meta.get("group", "")),
        "decision_time": str(meta.get("decision_time", "")),
        "is_bool": bool(is_bool),
        "baseline_only": bool(meta.get("baseline_only", False)),
        "missing_rate": missing_rate(values),
        "n": n,
        "n_excluded_unbuyable": n_ret_missing,
        "ic_spearman": ic_spearman,
        "ic_pearson": ic_pearson,
        "z": z,
        "monotonic_direction": monotonic,
        "direction_consistent": direction_ok,
        "bucket_asc_mean": bucket_means.get("low"),
        "bucket_mid_mean": bucket_means.get("mid"),
        "bucket_desc_mean": bucket_means.get("high"),
        "missing_bucket_mean": bucket_means.get("missing"),
        "window_valid": len(valid),
        "window_pos": pos,
        "window_neg": neg,
        "window_insufficient": insufficient,
        "window_same_sign_ratio": same_sign_ratio,
        "window_median_ic": window_median,
        "window_ic_min": window_min,
        "window_ic_max": window_max,
        "level": level,
    }


def build_calendar(frame: pd.DataFrame) -> list[str]:
    return sorted(str(value) for value in frame["trade_date"].unique())


def eligible_frame(frame: pd.DataFrame) -> pd.DataFrame:
    return frame[frame["excluded"] == "False"].reset_index(drop=True)


def diagnose_all(
    frame: pd.DataFrame,
    contract: Mapping[str, Any],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """对契约 features 清单逐一诊断，返回 (feature_ic, feature_buckets, window_ic)。"""
    pool = eligible_frame(frame)
    calendar = build_calendar(pool)
    window_cfg = contract["window"]
    bucket_cfg = contract["buckets"]
    rules = contract["decision_rules"]
    ic_rows: list[dict[str, Any]] = []
    bucket_rows: list[dict[str, Any]] = []
    window_rows: list[dict[str, Any]] = []
    for meta in contract["features"]:
        ic_row = diagnose_feature(
            pool, meta, window_cfg, bucket_cfg, rules, calendar
        )
        ic_rows.append(ic_row)
        feature = meta["name"]
        buckets, _, _ = bucket_table(
            pool, feature, "mother_net_return",
            n_buckets=int(bucket_cfg["n_buckets"]),
            min_n_per_bucket=int(bucket_cfg["min_n_per_bucket"]),
            is_bool=bool(meta.get("is_bool", False)),
        )
        for row in buckets:
            bucket_rows.append({"feature": feature, **row})
        window_rows.extend(window_ics(
            pool, feature, calendar, window_cfg,
            is_bool=bool(meta.get("is_bool", False)),
        ))
    return (
        pd.DataFrame(ic_rows),
        pd.DataFrame(bucket_rows),
        pd.DataFrame(window_rows),
    )
