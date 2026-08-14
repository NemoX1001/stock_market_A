"""独立验收题材联合交互诊断 v1（H1–H4 前置）dry-run 落盘资产。

设计依据：docs/THEME_JOINT_DIAGNOSIS_V1_DESIGN.md 与 schemas/theme_joint_diagnosis_v1.json。
本脚本只读、无写库入口；从两个冻结输入（v2 候选 candidates.csv.gz + v1.4
pool_survey.csv.gz）独立复算分层母样本、每层×特征 A/B 等级、24 行假设检验
（主口径 BH-FDR + v2_raw 敏感性）、18 行交互检验与 6 文件逐行 row_hash，不调用
构建器/计算模块（只读引用冻结契约与输入资产）。工作树必须干净，且报告提交
（git_commit）下的构建脚本/计算模块/契约哈希与清单一致（以哈希绑定）。
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

import pandas as pd

from limit_list_d_publication import sha256
from runtime import PROJECT_ROOT


SCRIPT_PATH = Path(__file__).resolve()
BUILD_PATH = PROJECT_ROOT / "scripts" / "build_theme_joint_diagnosis_dry_run.py"
MODULE_PATH = PROJECT_ROOT / "scripts" / "theme_joint_diagnosis.py"
CORE_FD_PATH = PROJECT_ROOT / "scripts" / "feature_diagnosis.py"
CONTRACT_PATH = PROJECT_ROOT / "schemas" / "theme_joint_diagnosis_v1.json"
EXPECTED_MODE = "theme_joint_diagnosis_v1_report"

FILES = {
    "sample.csv.gz": (["layer", "trade_date", "ts_code"],
                      {"theme_leader", "theme_diffusion_ge3",
                       "max_is_top3_u_member", "d1_limit_open_proxy",
                       "is_top2"}),
    "feature_diagnosis.csv.gz": (["layer", "feature"],
                                 {"is_bool", "direction_consistent",
                                  "ic_sign_consistent_with_hypothesis"}),
    "feature_buckets.csv.gz": (["layer", "feature", "bucket"], set()),
    "window_ic.csv.gz": (["layer", "feature", "window_id"],
                         {"insufficient"}),
    "hypothesis_tests.csv.gz": (["layer", "hypothesis", "semantics"],
                                {"direction_ok", "gate_positive_signal",
                                 "sensitivity_conflict",
                                 "robust_positive_signal"}),
    "interactions.csv.gz": (["layer", "base_hypothesis", "base_value",
                             "added_hypothesis"], set()),
}
NUMERIC_SAMPLE_COLS = ["ret", "d1_open_pct", "d1_pct_chg", "height_gap",
                       "u_concept_count", "max_u_member_count",
                       "max_u_market_share"]


def read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError(f"JSON 顶层必须是对象: {path}")
    return payload


def require_mode(path: Path, expected: int) -> None:
    actual = stat.S_IMODE(path.stat().st_mode)
    if actual != expected:
        raise RuntimeError(
            f"权限不合规: {path} 为 {oct(actual)}，预期 {oct(expected)}"
        )


def load_contract() -> dict[str, Any]:
    payload = read_json(CONTRACT_PATH)
    if payload.get("schema_version") != 1:
        raise RuntimeError("theme_joint_diagnosis 契约版本不是 1")
    return payload


def _blob_sha(commit: str, relative: str) -> str:
    blob = subprocess.run(
        ["git", "show", f"{commit}:{relative}"],
        cwd=PROJECT_ROOT, capture_output=True,
    )
    if blob.returncode != 0:
        raise RuntimeError(f"提交 {commit} 中缺少 {relative}")
    return hashlib.sha256(blob.stdout).hexdigest()


def verify_environment(manifest: dict[str, Any]) -> None:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "status", "--porcelain"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    if dirty:
        raise RuntimeError("工作树不干净，拒绝执行冻结资产验收")
    if manifest.get("git_dirty") is not False:
        raise RuntimeError("dry-run git_dirty 标记不合规")
    git_commit = manifest.get("git_commit")
    frozen_commit = manifest.get("frozen_commit")
    for label, value in (("git_commit", git_commit),
                         ("frozen_commit", frozen_commit)):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
            raise RuntimeError(f"清单 {label} 格式不合规")
        exists = subprocess.run(
            ["git", "cat-file", "-e", f"{value}^{{commit}}"],
            cwd=PROJECT_ROOT, capture_output=True,
        )
        if exists.returncode != 0:
            raise RuntimeError(f"清单 {label} {value} 不存在于仓库")
    for relative, expected, label in (
        ("scripts/build_theme_joint_diagnosis_dry_run.py",
         manifest.get("script_sha256"), "构建脚本"),
        ("scripts/theme_joint_diagnosis.py",
         manifest.get("core_sha256"), "计算模块"),
        ("scripts/feature_diagnosis.py",
         manifest.get("core_feature_diagnosis_sha256"), "共享诊断模块"),
        ("schemas/theme_joint_diagnosis_v1.json",
         manifest.get("contract_sha256"), "研究契约"),
    ):
        if _blob_sha(git_commit, relative) != expected:
            raise RuntimeError(f"报告提交中的{label}哈希与清单不一致")
        if sha256(PROJECT_ROOT / relative) != expected:
            raise RuntimeError(f"本地{label} SHA-256 与清单不一致")


def check_frozen_inputs(manifest: dict[str, Any],
                        contract: dict[str, Any]) -> tuple[Path, Path]:
    binding = contract["frozen_binding"]
    inputs = manifest.get("inputs", {})
    v2_dir = (PROJECT_ROOT / inputs["v2_dir"]).resolve()
    v14_dir = (PROJECT_ROOT / inputs["v14_dir"]).resolve()
    for run_dir in (v2_dir, v14_dir):
        if run_dir.parent != (PROJECT_ROOT / "reports").resolve():
            raise RuntimeError("输入目录超出 reports/")
    checks = [
        ("v2 candidates", v2_dir / "candidates.csv.gz",
         inputs["v2_candidates_sha256"], binding["v2_candidates_sha256"]),
        ("v1.4 pool_survey", v14_dir / "pool_survey.csv.gz",
         inputs["v14_pool_survey_sha256"], binding["v14_pool_survey_sha256"]),
        ("v2 manifest", v2_dir / "manifest.json",
         inputs["v2_manifest_sha256"], binding["v2_report_manifest_sha256"]),
        ("v1.4 manifest", v14_dir / "manifest.json",
         inputs["v14_manifest_sha256"], binding["v14_report_manifest_sha256"]),
    ]
    for label, path, manifest_sha, binding_sha in checks:
        if not path.is_file():
            raise RuntimeError(f"冻结输入缺失: {path}")
        actual = sha256(path)
        if actual != manifest_sha or actual != binding_sha:
            raise RuntimeError(f"{label} SHA-256 与清单/契约不一致")
    return v2_dir, v14_dir


def read_csv_gz(path: Path) -> pd.DataFrame:
    return pd.read_csv(
        gzip.open(path, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )


def to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(parsed):
        return None
    return parsed


def rebuild_row_hash(frame: pd.DataFrame, columns: list[str],
                     bool_columns: set[str]) -> pd.Series:
    out = frame[columns].copy()
    for column in bool_columns:
        if column in out:
            out[column] = out[column].replace({"True": "1", "False": "0"})
    for column in columns:
        if column in bool_columns:
            continue
        numeric = pd.to_numeric(out[column], errors="coerce")
        formatted = numeric.map(
            lambda value: "" if pd.isna(value) else f"{value:.10g}"
        )
        out[column] = formatted.mask(numeric.isna(), out[column])
    text = out.agg("|".join, axis=1)
    return text.map(
        lambda value: hashlib.sha256(value.encode("utf-8")).hexdigest()
    )


def check_rows_and_hashes(run_dir: Path, manifest: dict[str, Any]) -> None:
    outputs = manifest.get("outputs", {})
    for filename, (keys, bool_columns) in FILES.items():
        path = run_dir / filename
        if not path.is_file():
            raise RuntimeError(f"报告缺少文件: {filename}")
        record = outputs.get(filename)
        if record is None:
            raise RuntimeError(f"清单缺少 {filename} 记录")
        frame = read_csv_gz(path)
        if len(frame) != record.get("rows"):
            raise RuntimeError(
                f"{filename} 行数不一致: {len(frame)} != {record.get('rows')}"
            )
        if keys:
            unique = int(frame[keys].drop_duplicates().shape[0])
            if unique != record.get("unique_business_keys"):
                raise RuntimeError(
                    f"{filename} 业务键唯一数不一致: "
                    f"{unique} != {record.get('unique_business_keys')}"
                )
        if sha256(path) != record.get("sha256"):
            raise RuntimeError(f"{filename} SHA-256 与清单不一致")
        columns = [column for column in frame.columns if column != "row_hash"]
        rebuilt = rebuild_row_hash(frame, columns, bool_columns)
        if not (rebuilt == frame["row_hash"]).all():
            raise RuntimeError(f"{filename} 逐行 row_hash 不一致")


# ---------------------------------------------------------------------------
# 独立复算（不调用构建器/计算模块）
# ---------------------------------------------------------------------------

def _spearman(a: pd.Series, b: pd.Series) -> float | None:
    mask = a.notna() & b.notna()
    a, b = a[mask], b[mask]
    if len(a) < 3:
        return None
    rank_a, rank_b = a.rank(), b.rank()
    if rank_a.std(ddof=0) == 0 or rank_b.std(ddof=0) == 0:
        return None
    corr = rank_a.corr(rank_b)
    if corr is None or math.isnan(corr):
        return None
    return round(float(corr), 6)


def _pearson(a: pd.Series, b: pd.Series) -> float | None:
    mask = a.notna() & b.notna()
    a, b = a[mask], b[mask]
    if len(a) < 3 or a.std(ddof=0) == 0 or b.std(ddof=0) == 0:
        return None
    corr = a.corr(b)
    if corr is None or math.isnan(corr):
        return None
    return round(float(corr), 6)


def _z(ic: float | None, n: int) -> float | None:
    if ic is None or n <= 3:
        return None
    return round(float(ic) * math.sqrt(n - 3), 6)


def _gammln(xx: float) -> float:
    cof = (76.18009172947146, -86.50532032941677, 24.01409824083091,
           -1.231739572450155, 0.1208650973866179e-2, -0.5395239384953e-5)
    x, y = xx, xx
    tmp = x + 5.5
    tmp -= (x + 0.5) * math.log(tmp)
    ser = 1.000000000190015
    for c in cof:
        y += 1.0
        ser += c / y
    return -tmp + math.log(2.5066282746310005 * ser / x)


def _betacf(a: float, b: float, x: float) -> float:
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < 1e-30:
        d = 1e-30
    d = 1.0 / d
    h = d
    for m in range(1, 201):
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
        if abs(delta - 1.0) < 3e-12:
            break
    return h


def _betainc(a: float, b: float, x: float) -> float:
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


def _welch(a: pd.Series, b: pd.Series) -> tuple[float | None, float | None,
                                                float | None]:
    a = pd.to_numeric(a, errors="coerce").dropna()
    b = pd.to_numeric(b, errors="coerce").dropna()
    if len(a) < 2 or len(b) < 2:
        return None, None, None
    ma, mb = float(a.mean()), float(b.mean())
    va, vb = float(a.var(ddof=1)), float(b.var(ddof=1))
    se2 = va / len(a) + vb / len(b)
    if se2 <= 0.0:
        return None, None, None
    t = (ma - mb) / math.sqrt(se2)
    df = se2 * se2 / (
        (va / len(a)) ** 2 / (len(a) - 1) + (vb / len(b)) ** 2 / (len(b) - 1)
    )
    p = _betainc(df / 2.0, 0.5, df / (df + t * t))
    return round(float(t), 6), round(float(df), 6), round(float(p), 6)


def _bh_fdr(p_values: list[float | None]) -> list[float | None]:
    values = list(p_values)
    indexed = [(i, p) for i, p in enumerate(values)
               if p is not None and not (isinstance(p, float)
                                         and math.isnan(p))]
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
    return q


def _bool_col(series: pd.Series) -> pd.Series:
    return series.map(
        lambda v: {"True": True, "False": False}.get(v, v)
    ).astype("object")


def _theme_missing(frame: pd.DataFrame) -> pd.Series:
    return frame["max_u_member_count"].isna() | (
        frame["max_u_member_count"].eq("")
    )


def _numeric(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series.replace("", None), errors="coerce")


def build_samples(v2: pd.DataFrame, pool: pd.DataFrame,
                  contract: dict[str, Any],
                  semantics: str) -> dict[str, pd.DataFrame]:
    raw = semantics == "v2_raw"
    out: dict[str, pd.DataFrame] = {}
    theme_cols = ["theme_leader", "theme_diffusion_ge3",
                  "max_is_top3_u_member", "height_gap", "u_concept_count",
                  "max_u_member_count", "max_u_market_share"]
    null_on_missing = ["theme_leader", "theme_diffusion_ge3",
                       "max_is_top3_u_member", "u_concept_count",
                       "max_u_member_count", "max_u_market_share"]
    l1_pool = pool[pool["excluded"] == "False"].copy()
    l1_pool["_ret"] = _numeric(l1_pool["mother_net_return"])
    l1_pool = l1_pool[l1_pool["_ret"].notna()]
    theme = v2[v2["layer"] == "L1"][[
        "trade_date", "ts_code", "board_streak", "theme_leader",
        "theme_diffusion_ge3", "max_is_top3_u_member", "height_gap",
        "u_concept_count", "max_u_member_count", "max_u_market_share",
        "d1_open_pct", "d1_pct_chg", "d1_gap_pct",
    ]].copy()
    merged = l1_pool[["trade_date", "ts_code", "name", "is_top2",
                      "_ret"]].merge(
        theme, on=["trade_date", "ts_code"], how="left"
    )
    merged["board_streak"] = merged["board_streak"].fillna("")
    for col in ("theme_leader", "theme_diffusion_ge3", "max_is_top3_u_member"):
        merged[col] = _bool_col(merged[col])
    if not raw:
        miss = _theme_missing(merged)
        for col in null_on_missing:
            merged.loc[miss, col] = pd.NA
    for col in theme_cols[3:] + ["height_gap", "d1_open_pct", "d1_pct_chg",
                                 "d1_gap_pct"]:
        merged[col] = _numeric(merged[col])
    merged["layer"] = "L1"
    merged["return_type"] = "mother_net_return"
    merged["ret"] = merged["_ret"]
    merged["d1_limit_open_proxy"] = merged["d1_gap_pct"].ge(9.5).fillna(False)
    merged["is_top2"] = _bool_col(merged["is_top2"]).eq(True)
    out["L1"] = merged
    for layer_id in ("L2", "L3"):
        g = v2[(v2["layer"] == layer_id) & (v2["excluded"] == "False")].copy()
        gap = _numeric(g["d1_gap_pct"])
        chg = _numeric(g["d1_pct_chg"])
        ok = gap.notna() & chg.notna()
        g = g[ok].copy()
        g["ret"] = (
            (1 + chg[ok] / 100.0) / (1 + gap[ok] / 100.0) - 1.0 - 0.002
        ).round(6)
        for col in ("theme_leader", "theme_diffusion_ge3",
                    "max_is_top3_u_member"):
            g[col] = _bool_col(g[col])
        if not raw:
            miss = _theme_missing(g)
            for col in null_on_missing:
                g.loc[miss, col] = pd.NA
        for col in theme_cols[3:] + ["height_gap", "d1_open_pct",
                                     "d1_pct_chg"]:
            g[col] = _numeric(g[col])
        g["layer"] = layer_id
        g["return_type"] = "d1_auction_net_return"
        g["d1_limit_open_proxy"] = gap[ok].ge(9.5).fillna(False)
        g["is_top2"] = _bool_col(g["is_top2"]).eq(True)
        g["board_streak"] = g["board_streak"].fillna("")
        out[layer_id] = g
    return out


def _norm(value: Any) -> str:
    if value is None or value is pd.NA \
            or (isinstance(value, float) and pd.isna(value)):
        return ""
    if isinstance(value, bool):
        return "True" if value else "False"
    return str(value)


def compare_sample(report: pd.DataFrame, rebuilt: dict[str, pd.DataFrame],
                   contract: dict[str, Any]) -> None:
    expected_rows = sum(len(frame) for frame in rebuilt.values())
    if len(report) != expected_rows:
        raise RuntimeError(
            f"sample 行数不一致: 报告 {len(report)} != 独立复算 {expected_rows}"
        )
    rebuilt_all = pd.concat(
        [rebuilt[layer] for layer in ("L1", "L2", "L3")], ignore_index=True
    )
    key_cols = ["layer", "trade_date", "ts_code"]
    rep = report.set_index(key_cols)
    reb = rebuilt_all.set_index(key_cols)
    if len(rep.index.difference(reb.index)):
        raise RuntimeError("sample 业务键与独立复算不一致")
    for col in ["name", "board_streak", "return_type"]:
        for key in reb.index:
            if str(rep.loc[key, col]) != str(reb.loc[key, col]):
                raise RuntimeError(f"sample {col} 不一致: {key}")
    for col in NUMERIC_SAMPLE_COLS:
        for key in reb.index:
            a = to_float(rep.loc[key, col])
            b = to_float(reb.loc[key, col])
            if a is None or b is None:
                if a != b:
                    raise RuntimeError(f"sample {col} 缺失不一致: {key}")
                continue
            if abs(a - b) > 1e-6:
                raise RuntimeError(f"sample {col} 不一致: {key} {a} != {b}")
    for col in ("theme_leader", "theme_diffusion_ge3", "max_is_top3_u_member",
                "d1_limit_open_proxy", "is_top2"):
        for key in reb.index:
            if _norm(rep.loc[key, col]) != _norm(reb.loc[key, col]):
                raise RuntimeError(f"sample {col} 不一致: {key}")


def compare_frame(report: pd.DataFrame, rebuilt: pd.DataFrame,
                  columns: list[str], tolerance: float = 1e-6,
                  label: str = "") -> None:
    if list(report.columns) != columns + ["row_hash"]:
        raise RuntimeError(f"{label} 列顺序与契约不一致")
    if len(report) != len(rebuilt):
        raise RuntimeError(
            f"{label} 行数不一致: 报告 {len(report)} != 复算 {len(rebuilt)}"
        )
    numeric_columns = {
        "n", "n_excluded_unbuyable", "missing_rate", "ic_spearman",
        "ic_pearson", "z", "bucket_asc_mean", "bucket_mid_mean",
        "bucket_desc_mean", "missing_bucket_mean", "window_valid",
        "window_pos", "window_neg", "window_insufficient",
        "window_same_sign_ratio", "window_median_ic", "window_ic_min",
        "window_ic_max", "n_treated", "n_untreated", "n_missing",
        "mean_treated", "mean_untreated", "mean_missing", "diff", "t_stat",
        "df", "p_value", "fdr_q", "ic_binary",
        "n_base", "n_base_added", "n_base_not_added", "mean_base",
        "mean_base_added", "mean_base_not_added",
    }
    rep = report.reset_index(drop=True)
    reb = rebuilt.reset_index(drop=True)
    for i in range(len(rep)):
        for column in columns:
            a = rep.loc[i, column]
            b = reb.loc[i, column]
            if column in numeric_columns:
                fa = to_float(a)
                if fa is None:
                    if _norm(b) != "":
                        raise RuntimeError(
                            f"{label} 列 {column} 第 {i} 行缺失不一致"
                        )
                    continue
                fb = to_float(str(b))
                if fb is None or abs(fa - fb) > tolerance:
                    raise RuntimeError(
                        f"{label} 列 {column} 第 {i} 行不一致: "
                        f"{a!r} != {b!r}"
                    )
            else:
                if _norm(a) != _norm(b):
                    raise RuntimeError(
                        f"{label} 列 {column} 第 {i} 行不一致: "
                        f"{_norm(a)!r} != {_norm(b)!r}"
                    )


def recompute_diagnosis(
    samples: dict[str, pd.DataFrame], contract: dict[str, Any],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    window_cfg = contract["window"]
    bucket_cfg = contract["buckets"]
    rules = contract["decision_rules"]
    level_a = rules["level_a"]
    diag_rows: list[dict[str, Any]] = []
    bucket_rows: list[dict[str, Any]] = []
    window_rows: list[dict[str, Any]] = []
    for layer in ("L1", "L2", "L3"):
        sample = samples[layer]
        ret = _numeric(sample["ret"])
        calendar = sorted(sample["trade_date"].unique())
        for meta in contract["features"]:
            feature = meta["name"]
            is_bool = bool(meta.get("is_bool", False))
            if is_bool:
                values = _bool_col(sample[feature]).map(
                    {True: 1.0, False: 0.0}
                )
            else:
                values = _numeric(sample[feature])
            pair_mask = values.notna() & ret.notna()
            n = int(pair_mask.sum())
            ic = _spearman(values, ret)
            ic_p = _pearson(values, ret)
            z = _z(ic, n)
            missing = round(float(values.isna().mean()), 6) \
                if len(values) else 1.0
            buckets: list[dict[str, Any]] = []
            bucket_means: dict[str, float | None] = {}
            if is_bool:
                sub = sample[pair_mask].copy()
                sub["_f"] = values[pair_mask]
                groups: dict[str, tuple[int, float, float, float, float]] = {}
                for value, bucket in ((0.0, "0"), (1.0, "1")):
                    part = sub[sub["_f"] == value]
                    r = ret[part.index]
                    groups[bucket] = (len(part), r.mean(), r.median(),
                                      r.sum(), (r > 0).mean())
                if len(groups) == 2:
                    buckets = [
                        {"bucket": bucket, "n": int(g[0]),
                         "mean_net": round(float(g[1]), 6),
                         "median_net": round(float(g[2]), 6),
                         "sum_net": round(float(g[3]), 6),
                         "win_rate": round(float(g[4]), 6)}
                        for bucket, g in groups.items()
                    ]
                    bucket_means = {"low": buckets[0]["mean_net"],
                                    "mid": None, "high": buckets[1]["mean_net"]}
                    direction = "binary"
                else:
                    direction = "insufficient"
            else:
                sub = sample[pair_mask].copy()
                sub["_f"] = values[pair_mask]
                sub["_r"] = ret[pair_mask]
                direction = "insufficient"
                if len(sub) >= bucket_cfg["n_buckets"] * bucket_cfg["min_n_per_bucket"]:
                    try:
                        labels = [f"t{i + 1}" for i in range(bucket_cfg["n_buckets"])]
                        sub["_tile"] = pd.qcut(
                            sub["_f"], bucket_cfg["n_buckets"], labels=labels,
                            duplicates="drop",
                        )
                        means: list[float] = []
                        for label in labels:
                            part = sub[sub["_tile"] == label]
                            if part.empty:
                                continue
                            r = part["_r"]
                            buckets.append({
                                "bucket": label, "n": int(len(part)),
                                "mean_net": round(float(r.mean()), 6),
                                "median_net": round(float(r.median()), 6),
                                "sum_net": round(float(r.sum()), 6),
                                "win_rate": round(float((r > 0).mean()), 6),
                            })
                            means.append(float(r.mean()))
                        if len(buckets) == bucket_cfg["n_buckets"]:
                            low, mid, high = means
                            if low < mid < high:
                                direction = "asc"
                            elif low > mid > high:
                                direction = "desc"
                            elif mid > low and mid > high:
                                direction = "inverted_u"
                            elif mid < low and mid < high:
                                direction = "u"
                            else:
                                direction = "flat"
                            bucket_means = {"low": low, "mid": mid,
                                            "high": high}
                    except ValueError:
                        direction = "insufficient"
            missing_mask = ret.notna() & values.isna()
            if missing_mask.any():
                r = ret[missing_mask]
                buckets.append({
                    "bucket": "missing", "n": int(len(r)),
                    "mean_net": round(float(r.mean()), 6),
                    "median_net": round(float(r.median()), 6),
                    "sum_net": round(float(r.sum()), 6),
                    "win_rate": round(float((r > 0).mean()), 6),
                })
                bucket_means["missing"] = buckets[-1]["mean_net"]
            pair_frame = sample[pair_mask].copy()
            pair_frame["_f"] = values[pair_mask]
            pair_frame["_r"] = ret[pair_mask]
            window_rows_local: list[dict[str, Any]] = []
            for window_id, start in enumerate(
                range(0, len(calendar) - window_cfg["length_trading_days"] + 1,
                      window_cfg["step_trading_days"])
            ):
                days = set(calendar[start:start + window_cfg["length_trading_days"]])
                part = pair_frame[pair_frame["trade_date"].isin(days)]
                ic_w = _spearman(part["_f"], part["_r"])
                window_rows_local.append({
                    "layer": layer, "feature": feature,
                    "window_id": window_id,
                    "start_date": calendar[start],
                    "end_date": calendar[start + window_cfg["length_trading_days"] - 1],
                    "n": int(len(part)),
                    "ic_spearman": ic_w,
                    "insufficient": bool(
                        len(part) < window_cfg["min_window_n"]
                    ),
                })
            valid = [w for w in window_rows_local
                     if w["ic_spearman"] is not None and not w["insufficient"]]
            pos = sum(1 for w in valid if w["ic_spearman"] > 0)
            neg = sum(1 for w in valid if w["ic_spearman"] < 0)
            ratio = (round(max(pos, neg) / len(valid), 6) if valid else None)
            median_ic = (round(sorted(w["ic_spearman"] for w in valid)
                               [len(valid) // 2], 6) if valid else None)
            if is_bool:
                low, high = bucket_means.get("low"), bucket_means.get("high")
                internal = (direction == "binary" and low is not None
                            and high is not None and ic is not None
                            and (high > low) == (ic > 0))
            elif ic is not None and ic > 0:
                internal = direction == "asc"
            else:
                internal = direction == "desc" and ic is not None and ic < 0
            hypothesis = str(meta.get("hypothesis", ""))
            expected_pos = hypothesis != "H4"
            if is_bool:
                low, high = bucket_means.get("low"), bucket_means.get("high")
                hyp_ok = (low is not None and high is not None
                          and direction == "binary" and ic is not None
                          and (ic > 0) == expected_pos
                          and (high > low) == (ic > 0))
            elif expected_pos:
                hyp_ok = direction == "asc" and ic is not None and ic > 0
            else:
                hyp_ok = direction == "desc" and ic is not None and ic < 0
            z_pass = z is not None and abs(z) >= level_a["min_abs_z"]
            win_pass = (len(valid) >= level_a["min_valid_windows"]
                        and ratio is not None
                        and ratio >= level_a["min_same_sign_window_ratio"])
            missing_ok = missing < level_a["max_missing_rate"]
            level = "none"
            if z_pass and win_pass and internal and missing_ok:
                level = "a"
            elif z_pass and (win_pass or internal):
                level = "b"
            diag_rows.append({
                "layer": layer, "feature": feature,
                "role": meta.get("role", ""), "hypothesis": hypothesis,
                "is_bool": is_bool, "decision_time": "post_close",
                "missing_rate": missing, "n": n,
                "n_excluded_unbuyable": 0,
                "ic_spearman": ic, "ic_pearson": ic_p, "z": z,
                "monotonic_direction": direction,
                "direction_consistent": internal,
                "ic_sign_consistent_with_hypothesis": hyp_ok,
                "bucket_asc_mean": bucket_means.get("low"),
                "bucket_mid_mean": bucket_means.get("mid"),
                "bucket_desc_mean": bucket_means.get("high"),
                "missing_bucket_mean": bucket_means.get("missing"),
                "window_valid": len(valid), "window_pos": pos,
                "window_neg": neg,
                "window_insufficient": sum(
                    1 for w in window_rows_local if w["insufficient"]
                ),
                "window_same_sign_ratio": ratio,
                "window_median_ic": median_ic,
                "window_ic_min": min((w["ic_spearman"] for w in valid),
                                     default=None),
                "window_ic_max": max((w["ic_spearman"] for w in valid),
                                     default=None),
                "level": level,
            })
            for bucket in buckets:
                bucket_rows.append({"layer": layer, "feature": feature,
                                    **bucket})
            window_rows.extend(window_rows_local)
    return (pd.DataFrame(diag_rows), pd.DataFrame(bucket_rows),
            pd.DataFrame(window_rows))


def recompute_tests(
    samples: dict[str, pd.DataFrame],
    raw_samples: dict[str, pd.DataFrame],
    contract: dict[str, Any],
    diag: pd.DataFrame,
) -> pd.DataFrame:
    test_rows: list[dict[str, Any]] = []
    for semantics, sample_map in (("theme_missing_split", samples),
                                  ("v2_raw", raw_samples)):
        for layer in ("L1", "L2", "L3"):
            sample = sample_map[layer]
            ret = _numeric(sample["ret"])
            for hypothesis in contract["hypotheses"]:
                feature = hypothesis["feature"]
                if hypothesis["rule"] == "height_gap_in_0_2":
                    value = _numeric(sample[feature])
                    treated = value.ge(0) & value.le(2)
                    missing = value.isna()
                    untreated = (~treated) & (~missing)
                else:
                    flag = _bool_col(sample[feature])
                    treated = flag.eq(True)
                    untreated = flag.eq(False)
                    missing = flag.isna()
                n_t = int(treated.sum())
                n_u = int(untreated.sum())
                n_m = int(missing.sum())
                m_t = round(float(ret[treated].mean()), 6) if n_t else None
                m_u = round(float(ret[untreated].mean()), 6) if n_u else None
                m_m = round(float(ret[missing].mean()), 6) if n_m else None
                diff = (round(m_t - m_u, 6)
                        if m_t is not None and m_u is not None else None)
                t_stat, df, p_value = _welch(ret[treated], ret[untreated])
                binary = treated.astype("float64").mask(missing)
                ic_binary = _spearman(binary, ret)
                n_pair = int((binary.notna() & ret.notna()).sum())
                z = _z(ic_binary, n_pair)
                test_rows.append({
                    "layer": layer, "hypothesis": hypothesis["id"],
                    "feature": feature, "rule": hypothesis["rule"],
                    "semantics": semantics, "n_treated": n_t,
                    "n_untreated": n_u, "n_missing": n_m,
                    "mean_treated": m_t, "mean_untreated": m_u,
                    "mean_missing": m_m, "diff": diff, "t_stat": t_stat,
                    "df": df, "p_value": p_value, "fdr_q": None,
                    "ic_binary": ic_binary, "z": z,
                    "direction_ok": bool(diff is not None and diff > 0),
                    "gate_positive_signal": False,
                    "sensitivity_conflict": None,
                    "robust_positive_signal": False,
                })
    tests = pd.DataFrame(test_rows)
    primary_mask = tests["semantics"] == "theme_missing_split"
    tests.loc[primary_mask, "fdr_q"] = _bh_fdr(
        tests.loc[primary_mask, "p_value"].tolist()
    )
    grade_map = {
        (row["layer"], row["feature"]): (row["level"],
                                         row["ic_sign_consistent_with_hypothesis"])
        for _, row in diag.iterrows()
    }
    raw_by_key = {
        (row["layer"], row["hypothesis"]): row
        for _, row in tests.iterrows()
        if row["semantics"] == "v2_raw"
    }
    for i, row in tests.iterrows():
        if row["semantics"] != "theme_missing_split":
            continue
        level, sign_ok = grade_map.get((row["layer"], row["feature"]),
                                       ("none", False))
        p = row["p_value"]
        gate = bool(level == "a" and sign_ok and row["direction_ok"]
                    and p is not None and not (isinstance(p, float)
                                               and math.isnan(p)) and p < 0.05)
        tests.at[i, "gate_positive_signal"] = gate
        raw = raw_by_key.get((row["layer"], row["hypothesis"]))
        if raw is None:
            tests.at[i, "sensitivity_conflict"] = None
        else:
            raw_p = raw["p_value"]
            conflict = bool(gate and (raw_p is None or raw_p >= 0.05
                                      or not raw["direction_ok"]))
            tests.at[i, "sensitivity_conflict"] = conflict if gate else None
        tests.at[i, "robust_positive_signal"] = bool(
            gate and tests.at[i, "sensitivity_conflict"] is False
        )
    return tests


def recompute_interactions(
    samples: dict[str, pd.DataFrame], contract: dict[str, Any],
) -> pd.DataFrame:
    hyp_by_id = {h["id"]: h for h in contract["hypotheses"]}
    inter_rows: list[dict[str, Any]] = []
    for layer in ("L1", "L2", "L3"):
        sample = samples[layer]
        ret = _numeric(sample["ret"])
        base_flag = _bool_col(sample["theme_leader"])
        for base_value in ("true", "false"):
            base_mask = base_flag.eq(base_value == "true")
            n_base = int(base_mask.sum())
            m_base = (round(float(ret[base_mask].mean()), 6)
                      if n_base else None)
            for added_id in contract["interaction"]["added"]:
                added = hyp_by_id[added_id]
                if added["rule"] == "height_gap_in_0_2":
                    value = _numeric(sample[added["feature"]])
                    a_true = value.ge(0) & value.le(2)
                    a_false = (~a_true) & value.notna()
                else:
                    flag = _bool_col(sample[added["feature"]])
                    a_true = flag.eq(True)
                    a_false = flag.eq(False)
                treated = base_mask & a_true
                untreated = base_mask & a_false
                n_a = int(treated.sum())
                n_na = int(untreated.sum())
                m_a = round(float(ret[treated].mean()), 6) if n_a else None
                m_na = round(float(ret[untreated].mean()), 6) if n_na else None
                diff = (round(m_a - m_na, 6)
                        if m_a is not None and m_na is not None else None)
                t_stat, df, p_value = _welch(ret[treated], ret[untreated])
                inter_rows.append({
                    "layer": layer, "base_hypothesis": "H1",
                    "base_value": base_value, "added_hypothesis": added_id,
                    "n_base": n_base, "n_base_added": n_a,
                    "n_base_not_added": n_na, "mean_base": m_base,
                    "mean_base_added": m_a, "mean_base_not_added": m_na,
                    "diff": diff, "t_stat": t_stat, "df": df,
                    "p_value": p_value,
                })
    return pd.DataFrame(inter_rows)


def recompute_all(v2: pd.DataFrame, pool: pd.DataFrame,
                  contract: dict[str, Any]) -> dict[str, Any]:
    samples = build_samples(v2, pool, contract, "theme_missing_split")
    raw_samples = build_samples(v2, pool, contract, "v2_raw")
    diag, buckets, windows = recompute_diagnosis(samples, contract)
    tests = recompute_tests(samples, raw_samples, contract, diag)
    interactions = recompute_interactions(samples, contract)
    primary = tests[tests["semantics"] == "theme_missing_split"]
    return {
        "samples": samples,
        "raw_samples": raw_samples,
        "diag": diag,
        "buckets": buckets,
        "windows": windows,
        "tests": tests,
        "interactions": interactions,
        "gate_signals": sorted(
            f"{row['layer']}:{row['hypothesis']}"
            for _, row in primary.iterrows() if row["gate_positive_signal"]
        ),
        "robust_signals": sorted(
            f"{row['layer']}:{row['hypothesis']}"
            for _, row in primary.iterrows() if row["robust_positive_signal"]
        ),
        "level_counts": diag["level"].value_counts().to_dict(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="独立验收题材联合交互诊断 v1 dry-run 落盘资产（只读）"
    )
    parser.add_argument("run_dir", help="theme_joint_diagnosis v1 报告目录")
    args = parser.parse_args()

    run_dir = (PROJECT_ROOT / args.run_dir).resolve()
    if run_dir.parent != (PROJECT_ROOT / "reports").resolve():
        raise RuntimeError("run_dir 必须是 reports/ 下的直接子目录")
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError(f"报告缺少 manifest.json: {run_dir}")
    manifest = read_json(manifest_path)
    if manifest.get("mode") != EXPECTED_MODE:
        raise RuntimeError(
            f"报告模式 {manifest.get('mode')} != {EXPECTED_MODE}"
        )
    if manifest.get("status") != "complete":
        raise RuntimeError("报告非 complete 状态")
    verify_environment(manifest)
    contract = load_contract()
    v2_dir, v14_dir = check_frozen_inputs(manifest, contract)
    check_rows_and_hashes(run_dir, manifest)

    v2 = read_csv_gz(v2_dir / "candidates.csv.gz")
    pool = read_csv_gz(v14_dir / "pool_survey.csv.gz")
    recomputed = recompute_all(v2, pool, contract)
    samples = recomputed["samples"]

    compare_sample(read_csv_gz(run_dir / "sample.csv.gz"), samples, contract)
    for filename, key, label in (
        ("feature_diagnosis.csv.gz", "diag", "feature_diagnosis"),
        ("feature_buckets.csv.gz", "buckets", "feature_buckets"),
        ("window_ic.csv.gz", "windows", "window_ic"),
        ("hypothesis_tests.csv.gz", "tests", "hypothesis_tests"),
        ("interactions.csv.gz", "interactions", "interactions"),
    ):
        columns = [c for c in contract["outputs"][filename]["output_columns"]
                   if c != "row_hash"]
        compare_frame(
            read_csv_gz(run_dir / filename), recomputed[key], columns,
            label=label,
        )

    audit_path = run_dir / "audit.json"
    if sha256(audit_path) != manifest.get("audit_sha256"):
        raise RuntimeError("audit.json SHA-256 与清单不一致")
    audit = read_json(audit_path)
    counts = audit["counts"]
    if counts["sample_rows"] != len(read_csv_gz(run_dir / "sample.csv.gz")):
        raise RuntimeError("audit counts.sample_rows 与文件不一致")
    if counts["diagnosis_rows"] != len(recomputed["diag"]):
        raise RuntimeError("audit counts.diagnosis_rows 与复算不一致")
    if counts["primary_tests"] != 12 or counts["sensitivity_tests"] != 12:
        raise RuntimeError("audit counts 假设检验行数不合规")
    if counts["interaction_rows"] != 18:
        raise RuntimeError("audit counts.interaction_rows 不合规")
    if sorted(counts["gate_positive_signals"]) != recomputed["gate_signals"]:
        raise RuntimeError("audit gate_positive_signals 与复算不一致")
    if sorted(counts["robust_positive_signals"]) != recomputed["robust_signals"]:
        raise RuntimeError("audit robust_positive_signals 与复算不一致")

    current_commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    print("theme_joint_diagnosis v1 dry-run 独立验收通过")
    print(f"  冻结提交={manifest.get('frozen_commit')} / "
          f"报告提交={manifest.get('git_commit')} / "
          f"当前提交={current_commit}")
    print(
        f"  sample={counts['sample_rows']}"
        f"（L1={counts['sample_rows_by_layer']['L1']} "
        f"L2={counts['sample_rows_by_layer']['L2']} "
        f"L3={counts['sample_rows_by_layer']['L3']}）"
    )
    print(
        f"  diagnosis={counts['diagnosis_rows']} / "
        f"level_a={counts['level_a']} / level_b={counts['level_b']} "
        f"/ none={counts['level_none']}"
    )
    print(
        f"  假设检验=24（主12+敏感性12）/ gate={counts['gate_positive_signals']} "
        f"/ robust={counts['robust_positive_signals']} "
        f"/ conflict={counts['sensitivity_conflict_signals']}"
    )
    print(f"  交互=18 / 交易日={counts['window']['n_trading_days']}")
    print("  6 文件逐行哈希=全部通过 / 独立复算=全部通过 / 数据库写入=0")


if __name__ == "__main__":
    main()
