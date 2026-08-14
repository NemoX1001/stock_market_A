"""离线可测的题材联合交互诊断 v1 计算模块（不连库、无 IO）。

设计依据：docs/THEME_JOINT_DIAGNOSIS_V1_DESIGN.md 与 schemas/theme_joint_diagnosis_v1.json。
输入为两个冻结研究资产（v2 候选 candidates.csv.gz + v1.4 pool_survey.csv.gz 的
字符串口径），输出三层母样本 + 4 主特征诊断 + 12 假设检验（BH-FDR）+ H1 基线上
交互检验。判定规则复用 v1.3/v1.4 特征诊断口径（A/B/无证据），不调参。
"""

from __future__ import annotations

import hashlib
import math
from typing import Any, Iterable, Mapping

import pandas as pd

from feature_diagnosis import (
    build_calendar,
    bucket_table,
    diagnose_feature,
    missing_rate,
    pearson_ic,
    spearman_ic,
    to_numeric,
    window_ics,
    z_score,
)

RET_COLUMN = "ret"
COST_BPS = 20.0


def hash_series(frame: pd.DataFrame, columns: list[str]) -> pd.Series:
    """与 v2 候选层同约定的规范 fmt 行哈希（bool→1/0、float→%.10g、空→''）。"""
    def fmt(value: Any) -> str:
        if value is None or value is pd.NA                 or (isinstance(value, float) and pd.isna(value)):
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


def _gammln(xx: float) -> float:
    cof = (76.18009172947146, -86.50532032941677, 24.01409824083091,
           -1.231739572450155, 0.1208650973866179e-2, -0.5395239384953e-5)
    x = xx
    y = x
    tmp = x + 5.5
    tmp -= (x + 0.5) * math.log(tmp)
    ser = 1.000000000190015
    for j, c in enumerate(cof):
        y += 1.0
        ser += c / y
    return -tmp + math.log(2.5066282746310005 * ser / x)


def _betacf(a: float, b: float, x: float) -> float:
    max_iter = 200
    eps = 3e-12
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < 1e-30:
        d = 1e-30
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < 1e-30:
            d = 1e-30
        c = 1.0 + aa / c
        if abs(c) < 1e-30:
            c = 1e-30
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < 1e-30:
            d = 1e-30
        c = 1.0 + aa / c
        if abs(c) < 1e-30:
            c = 1e-30
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    """正则化不完全 Beta 函数 I_x(a, b)，用于无 scipy 的学生 t 双侧 p。"""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        _gammln(a + b) - _gammln(a) - _gammln(b)
        + a * math.log(x) + b * math.log1p(-x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def welch_ttest(
    a: pd.Series, b: pd.Series,
) -> tuple[float | None, float | None, float | None]:
    """Welch 双侧 t 检验，返回 (t, df, p)；样本不足或零方差返回 (None, None, None)。"""
    a = pd.to_numeric(a, errors="coerce").dropna()
    b = pd.to_numeric(b, errors="coerce").dropna()
    na, nb = len(a), len(b)
    if na < 2 or nb < 2:
        return None, None, None
    ma, mb = float(a.mean()), float(b.mean())
    va, vb = float(a.var(ddof=1)), float(b.var(ddof=1))
    se2 = va / na + vb / nb
    if se2 <= 0.0:
        return None, None, None
    t = (ma - mb) / math.sqrt(se2)
    df = se2 * se2 / (
        (va / na) ** 2 / (na - 1) + (vb / nb) ** 2 / (nb - 1)
    )
    p = betainc(df / 2.0, 0.5, df / (df + t * t))
    return round(float(t), 6), round(float(df), 6), round(float(p), 6)


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float):
        return pd.isna(value)
    return False


def bh_fdr(p_values: Iterable[float | None]) -> list[float | None]:
    """Benjamini-Hochberg FDR q 值；None/NaN（缺失）保持 None 不参与排名。"""
    values = list(p_values)
    indexed = [(i, p) for i, p in enumerate(values) if not _is_missing(p)]
    m = len(indexed)
    if m == 0:
        return [None] * len(values)
    order = sorted(indexed, key=lambda item: item[1])
    q = [None] * len(values)
    prev = 1.0
    for rank, (i, p) in enumerate(reversed(order), start=1):
        q_i = min(prev, p * m / rank)
        q[i] = q_i
        prev = q_i
    out: list[float | None] = [None] * len(values)
    for (i, _) in order:
        out[i] = q[i]
    return out


def _bool_series(series: pd.Series) -> pd.Series:
    """把 'True'/'False' 文本或 bool/NaN 归一到 bool/pd.NA（object 列）。

    已是 bool 的值原样保留；无法映射的非缺失值转 pd.NA；缺失统一为 pd.NA。
    """

    def convert(value: Any) -> Any:
        if value is None or (isinstance(value, float) and pd.isna(value)):
            return pd.NA
        if isinstance(value, str):
            return {"True": True, "False": False}.get(value, pd.NA)
        return value

    return series.map(convert).astype("object")


def theme_missing_mask(frame: pd.DataFrame) -> pd.Series:
    """题材数据缺失代理：max_u_member_count 为空/NaN（与 u_concept_count 同集）。"""
    values = frame["max_u_member_count"]
    if pd.api.types.is_float_dtype(values.dtype):
        return values.isna()
    return values.isna() | values.eq("")


def _numeric_or_nan(series: pd.Series) -> pd.Series:
    if pd.api.types.is_float_dtype(series.dtype):
        return series
    return to_numeric(series.replace("", None))


def build_layer_samples(
    pool: pd.DataFrame, v2: pd.DataFrame, contract: Mapping[str, Any],
    semantics: str = "theme_missing_split",
) -> dict[str, pd.DataFrame]:
    """构建 L1/L2/L3 三层母样本（返回内存帧，列与契约 sample 输出一致，无 row_hash）。

    semantics="theme_missing_split"：无题材数据行（max_u_member_count 为空）题材
    字段显式置缺失（主口径）；semantics="v2_raw"：保留 v2 候选 CSV 原值（无题材
    数据行 bool 为 False，v2 构建器 astype(bool) 的产物），仅 v2 无匹配行缺失。
    """
    out: dict[str, pd.DataFrame] = {}
    raw = semantics == "v2_raw"
    layers = {layer["id"]: layer for layer in contract["layers"]}

    # ---- L1：v1.4 母样本 + v2 L1 题材字段左联 ----
    l1_pool = pool[pool["excluded"] == "False"].copy()
    l1_pool["_ret"] = _numeric_or_nan(l1_pool["mother_net_return"])
    l1_pool = l1_pool[l1_pool["_ret"].notna()]
    theme = v2[v2["layer"] == "L1"][[
        "trade_date", "ts_code", "board_streak", "theme_leader",
        "theme_diffusion_ge3", "max_is_top3_u_member", "height_gap",
        "u_concept_count", "max_u_member_count", "max_u_market_share",
        "d1_open_pct", "d1_pct_chg", "d1_gap_pct",
    ]].copy()
    merged = l1_pool[["trade_date", "ts_code", "name", "is_top2", "_ret"]].merge(
        theme, on=["trade_date", "ts_code"], how="left"
    )
    merged["board_streak"] = merged["board_streak"].fillna("")
    for col in ("theme_leader", "theme_diffusion_ge3", "max_is_top3_u_member"):
        merged[col] = _bool_series(merged[col])
    if not raw:
        miss = theme_missing_mask(merged)
        for col in ("theme_leader", "theme_diffusion_ge3",
                    "max_is_top3_u_member", "u_concept_count",
                    "max_u_member_count", "max_u_market_share"):
            merged.loc[miss, col] = pd.NA
    for col in ("height_gap", "d1_open_pct", "d1_pct_chg", "d1_gap_pct",
                "u_concept_count", "max_u_member_count", "max_u_market_share"):
        merged[col] = _numeric_or_nan(merged[col])
    merged["layer"] = "L1"
    merged["return_type"] = layers["L1"]["return"]
    merged["ret"] = merged["_ret"]
    merged["d1_limit_open_proxy"] = merged["d1_gap_pct"].ge(9.5).fillna(False)
    merged["is_top2"] = _bool_series(merged["is_top2"]).eq(True)
    out["L1"] = merged

    # ---- L2/L3：v2 合格行 + D+1 竞价买入→收盘 净收益 ----
    for layer_id in ("L2", "L3"):
        g = v2[(v2["layer"] == layer_id) & (v2["excluded"] == "False")].copy()
        gap = _numeric_or_nan(g["d1_gap_pct"])
        chg = _numeric_or_nan(g["d1_pct_chg"])
        ok = gap.notna() & chg.notna()
        g = g[ok].copy()
        g["_gap"] = gap[ok]
        g["_chg"] = chg[ok]
        g["ret"] = (
            (1 + g["_chg"] / 100.0) / (1 + g["_gap"] / 100.0) - 1.0
            - COST_BPS / 10000.0
        ).round(6)
        for col in ("theme_leader", "theme_diffusion_ge3", "max_is_top3_u_member"):
            g[col] = _bool_series(g[col])
        if not raw:
            miss = theme_missing_mask(g)
            for col in ("theme_leader", "theme_diffusion_ge3",
                        "max_is_top3_u_member", "u_concept_count",
                        "max_u_member_count", "max_u_market_share"):
                g.loc[miss, col] = pd.NA
        for col in ("height_gap", "d1_open_pct", "d1_pct_chg",
                    "u_concept_count", "max_u_member_count",
                    "max_u_market_share"):
            g[col] = _numeric_or_nan(g[col])
        g["layer"] = layer_id
        g["return_type"] = layers[layer_id]["return"]
        g["d1_limit_open_proxy"] = gap[ok].ge(9.5).fillna(False)
        g["is_top2"] = _bool_series(g["is_top2"]).eq(True)
        g["board_streak"] = g["board_streak"].fillna("")
        out[layer_id] = g

    columns = contract["outputs"]["sample.csv.gz"]["output_columns"]
    frames = []
    for layer_id in ("L1", "L2", "L3"):
        frame = out[layer_id]
        rec = frame[[c for c in columns if c != "row_hash"]].copy()
        rec = rec[[
            "layer", "trade_date", "ts_code", "name", "board_streak",
            "return_type", "ret", "d1_open_pct", "d1_pct_chg",
            "d1_limit_open_proxy", "is_top2", "theme_leader",
            "theme_diffusion_ge3", "max_is_top3_u_member", "height_gap",
            "u_concept_count", "max_u_member_count", "max_u_market_share",
        ]]
        frames.append(rec)
    sample = pd.concat(frames, ignore_index=True)
    sample = sample.sort_values(
        ["layer", "trade_date", "ts_code"]
    ).reset_index(drop=True)
    return {layer_id: sample[sample["layer"] == layer_id].reset_index(drop=True)
            for layer_id in ("L1", "L2", "L3")}


def _expected_ic_sign(hypothesis: str) -> str:
    return "negative" if hypothesis == "H4" else "positive"


def ic_sign_consistent(
    ic_spearman: float | None,
    monotonic: str,
    bucket_means: Mapping[str, float | None],
    is_bool: bool,
    hypothesis: str,
) -> bool:
    """特征级方向是否与假设登记方向一致（H1–H3 正、H4 负）。"""
    expected = _expected_ic_sign(hypothesis)
    if ic_spearman is None:
        return False
    if is_bool:
        low = bucket_means.get("low")
        high = bucket_means.get("high")
        if low is None or high is None or monotonic != "binary":
            return False
        internal = (high > low) == (ic_spearman > 0)
        hypothesis_ok = (ic_spearman > 0) == (expected == "positive")
        return internal and hypothesis_ok
    if expected == "positive":
        return monotonic == "asc" and ic_spearman > 0
    return monotonic == "desc" and ic_spearman < 0


def _bool_feature_to_string(sample: pd.DataFrame, feature: str) -> pd.Series:
    """bool 特征列转 feature_diagnosis 的字符串口径（'True'/'False'/''）。"""

    def fmt(value: Any) -> str:
        if value is True:
            return "True"
        if value is False:
            return "False"
        return ""

    return sample[feature].apply(fmt)


def diagnose_layer(
    sample: pd.DataFrame, contract: Mapping[str, Any], layer: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """对单层样本逐特征诊断，返回 (diagnosis 行, bucket 行, window 行)。"""
    diag_sample = sample.copy()
    for meta in contract["features"]:
        if bool(meta.get("is_bool", False)):
            diag_sample[meta["name"]] = _bool_feature_to_string(
                sample, str(meta["name"])
            )
    calendar = build_calendar(diag_sample)
    window_cfg = contract["window"]
    bucket_cfg = contract["buckets"]
    rules = contract["decision_rules"]
    ic_rows: list[dict[str, Any]] = []
    bucket_rows: list[dict[str, Any]] = []
    window_rows: list[dict[str, Any]] = []
    for meta in contract["features"]:
        feature = str(meta["name"])
        is_bool = bool(meta.get("is_bool", False))
        row = diagnose_feature(
            diag_sample, meta, window_cfg, bucket_cfg, rules, calendar,
            ret_column=RET_COLUMN,
        )
        sign_ok = ic_sign_consistent(
            row["ic_spearman"], row["monotonic_direction"],
            {
                "low": row["bucket_asc_mean"],
                "mid": row["bucket_mid_mean"],
                "high": row["bucket_desc_mean"],
            },
            is_bool, str(meta.get("hypothesis", "")),
        )
        row.update({
            "layer": layer,
            "role": str(meta.get("role", "")),
            "hypothesis": str(meta.get("hypothesis", "")),
            "ic_sign_consistent_with_hypothesis": sign_ok,
        })
        ic_rows.append(row)
        buckets, _, _ = bucket_table(
            diag_sample, feature, RET_COLUMN,
            n_buckets=int(bucket_cfg["n_buckets"]),
            min_n_per_bucket=int(bucket_cfg["min_n_per_bucket"]),
            is_bool=is_bool,
        )
        for bucket in buckets:
            bucket_rows.append({"layer": layer, "feature": feature, **bucket})
        window_rows.extend([
            {"layer": layer, **row}
            for row in window_ics(
                diag_sample, feature, calendar, window_cfg,
                ret_column=RET_COLUMN, is_bool=is_bool,
            )
        ])
    return ic_rows, bucket_rows, window_rows


def _hypothesis_mask(
    sample: pd.DataFrame, hypothesis: Mapping[str, Any],
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """返回 (treated, untreated, missing) 布尔掩码。"""
    feature = str(hypothesis["feature"])
    if hypothesis["rule"] == "height_gap_in_0_2":
        value = _numeric_or_nan(sample[feature])
        treated = value.ge(0) & value.le(2)
        missing = value.isna()
        untreated = (~treated) & (~missing)
    else:
        flag = _bool_series(sample[feature])
        treated = flag.eq(True)
        untreated = flag.eq(False)
        missing = flag.isna()
    return treated, untreated, missing


def hypothesis_tests(
    samples: Mapping[str, pd.DataFrame], contract: Mapping[str, Any],
    semantics: str = "theme_missing_split",
) -> list[dict[str, Any]]:
    """12 个假设检验（4 假设 x 3 层，每 semantics），raw p 先计算，FDR 由调用方补列。"""
    rows: list[dict[str, Any]] = []
    for layer in ("L1", "L2", "L3"):
        sample = samples[layer]
        ret = _numeric_or_nan(sample[RET_COLUMN])
        for hypothesis in contract["hypotheses"]:
            hyp_id = str(hypothesis["id"])
            feature = str(hypothesis["feature"])
            treated, untreated, missing = _hypothesis_mask(sample, hypothesis)
            n_treated = int(treated.sum())
            n_untreated = int(untreated.sum())
            n_missing = int(missing.sum())
            mean_treated = round(float(ret[treated].mean()), 6) if n_treated else None
            mean_untreated = (
                round(float(ret[untreated].mean()), 6) if n_untreated else None
            )
            mean_missing = round(float(ret[missing].mean()), 6) if n_missing else None
            diff = (
                round(mean_treated - mean_untreated, 6)
                if mean_treated is not None and mean_untreated is not None
                else None
            )
            t_stat, df, p_value = welch_ttest(ret[treated], ret[untreated])
            binary = treated.astype("float64").mask(missing)
            ic_binary = spearman_ic(binary, ret)
            n_pair = int((binary.notna() & ret.notna()).sum())
            z = z_score(ic_binary, n_pair)
            rows.append({
                "layer": layer,
                "hypothesis": hyp_id,
                "feature": feature,
                "rule": str(hypothesis["rule"]),
                "semantics": semantics,
                "n_treated": n_treated,
                "n_untreated": n_untreated,
                "n_missing": n_missing,
                "mean_treated": mean_treated,
                "mean_untreated": mean_untreated,
                "mean_missing": mean_missing,
                "diff": diff,
                "t_stat": t_stat,
                "df": df,
                "p_value": p_value,
                "fdr_q": None,
                "ic_binary": ic_binary,
                "z": z,
                "direction_ok": bool(diff is not None and diff > 0),
                "gate_positive_signal": False,
                "sensitivity_conflict": None,
                "robust_positive_signal": False,
            })
    return rows


def interactions(
    samples: Mapping[str, pd.DataFrame], contract: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """H1 基线上叠加 H2/H3/H4 的探索性交互检验（不做 FDR、不进门禁）。"""
    hyp_by_id = {str(h["id"]): h for h in contract["hypotheses"]}
    rows: list[dict[str, Any]] = []
    for layer in ("L1", "L2", "L3"):
        sample = samples[layer]
        ret = _numeric_or_nan(sample[RET_COLUMN])
        base_flag = _bool_series(sample["theme_leader"])
        for base_value in ("true", "false"):
            base_mask = base_flag.eq(base_value == "true")
            base_sub = sample[base_mask]
            n_base = int(base_sub.shape[0])
            mean_base = (
                round(float(ret[base_mask].mean()), 6)
                if n_base else None
            )
            for added_id in contract["interaction"]["added"]:
                added = hyp_by_id[added_id]
                added_true, added_false, _ = _hypothesis_mask(sample, added)
                treated = base_mask & added_true
                untreated = base_mask & added_false
                n_added = int(treated.sum())
                n_not_added = int(untreated.sum())
                mean_added = round(float(ret[treated].mean()), 6) if n_added else None
                mean_not_added = (
                    round(float(ret[untreated].mean()), 6)
                    if n_not_added else None
                )
                diff = (
                    round(mean_added - mean_not_added, 6)
                    if mean_added is not None and mean_not_added is not None
                    else None
                )
                t_stat, df, p_value = welch_ttest(ret[treated], ret[untreated])
                rows.append({
                    "layer": layer,
                    "base_hypothesis": "H1",
                    "base_value": base_value,
                    "added_hypothesis": added_id,
                    "n_base": n_base,
                    "n_base_added": n_added,
                    "n_base_not_added": n_not_added,
                    "mean_base": mean_base,
                    "mean_base_added": mean_added,
                    "mean_base_not_added": mean_not_added,
                    "diff": diff,
                    "t_stat": t_stat,
                    "df": df,
                    "p_value": p_value,
                })
    return rows


def build_all(
    pool: pd.DataFrame, v2: pd.DataFrame, contract: Mapping[str, Any],
) -> tuple[dict[str, pd.DataFrame], pd.DataFrame, pd.DataFrame,
           pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """入口：返回 (samples, sample_frame, diagnosis, buckets, windows, tests, interactions)。

    tests 含 24 行：主口径（theme_missing_split）12 行做 BH-FDR 与门禁；
    v2_raw 敏感性 12 行只出 raw p/方向，不进 FDR 与门禁；主行附
    sensitivity_conflict（敏感性 p>=0.05 或 diff<=0 时置 True）。
    """
    samples = build_layer_samples(pool, v2, contract, "theme_missing_split")
    raw_samples = build_layer_samples(pool, v2, contract, "v2_raw")
    ic_rows: list[dict[str, Any]] = []
    bucket_rows: list[dict[str, Any]] = []
    window_rows: list[dict[str, Any]] = []
    for layer in ("L1", "L2", "L3"):
        ic, buckets, windows = diagnose_layer(samples[layer], contract, layer)
        ic_rows.extend(ic)
        bucket_rows.extend(buckets)
        window_rows.extend(windows)
    diagnosis = pd.DataFrame(ic_rows)
    buckets = pd.DataFrame(bucket_rows)
    windows = pd.DataFrame(window_rows)
    tests = pd.DataFrame(
        hypothesis_tests(samples, contract, "theme_missing_split")
        + hypothesis_tests(raw_samples, contract, "v2_raw")
    )
    primary = tests["semantics"] == "theme_missing_split"
    tests.loc[primary, "fdr_q"] = bh_fdr(tests.loc[primary, "p_value"].tolist())
    grade_map = {
        (row["layer"], row["feature"]): (row["level"], row["ic_sign_consistent_with_hypothesis"])
        for _, row in diagnosis.iterrows()
    }
    raw_by_key = {
        (row["layer"], row["hypothesis"]): row
        for _, row in tests.iterrows()
        if row["semantics"] == "v2_raw"
    }
    gate_flags: list[bool] = []
    conflict_flags: list[bool | None] = []
    for _, row in tests.iterrows():
        if row["semantics"] != "theme_missing_split":
            gate_flags.append(False)
            conflict_flags.append(None)
            continue
        level, sign_ok = grade_map.get(
            (row["layer"], row["feature"]), ("none", False)
        )
        p_value = row["p_value"]
        gate = bool(
            level == "a" and sign_ok
            and row["direction_ok"]
            and not _is_missing(p_value)
            and p_value < 0.05
        )
        gate_flags.append(gate)
        raw = raw_by_key.get((row["layer"], row["hypothesis"]))
        if raw is None:
            conflict_flags.append(None)
        else:
            raw_p = raw["p_value"]
            conflict = bool(
                gate and (
                    _is_missing(raw_p) or raw_p >= 0.05 or not raw["direction_ok"]
                )
            )
            conflict_flags.append(conflict if gate else None)
    tests["gate_positive_signal"] = gate_flags
    tests["sensitivity_conflict"] = conflict_flags
    tests["robust_positive_signal"] = [
        bool(gate and (conflict is False))
        for gate, conflict in zip(gate_flags, conflict_flags)
    ]
    interactions_frame = pd.DataFrame(interactions(samples, contract))
    sample_frame = pd.concat(
        [samples[layer] for layer in ("L1", "L2", "L3")], ignore_index=True
    ).sort_values(["layer", "trade_date", "ts_code"]).reset_index(drop=True)
    return samples, sample_frame, diagnosis, buckets, windows, tests, interactions_frame
