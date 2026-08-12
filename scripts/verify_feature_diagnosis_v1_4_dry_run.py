"""独立验收 v1.4 单特征可预测性诊断 dry-run 落盘资产（过滤后母样本重跑）。

设计依据：docs/FEATURE_DIAGNOSIS_V1_4_DESIGN.md 与 schemas/feature_diagnosis_v1_4.json。
本脚本只读、无写库入口；从输入 pool_survey.csv.gz 独立复算每特征的全区间 IC/z、
三分位分档、滚动窗口与 A/B/无证据 判定（复刻构建器口径但不调用构建器模块），
并逐行复算 row_hash、业务键唯一、audit/manifest/输入资产哈希勾稽，不信任清单声明。
工作树必须干净，且报告提交（git_commit）下的构建脚本/计算模块/契约哈希与清单一致
（以哈希绑定，而非 HEAD 相等）；候选/输入报告冻结件以契约 frozen_binding 绑定。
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
BUILD_PATH = PROJECT_ROOT / "scripts" / "run_feature_diagnosis_v1_4_dry_run.py"
MODULE_PATH = PROJECT_ROOT / "scripts" / "feature_diagnosis.py"
CONTRACT_PATH = PROJECT_ROOT / "schemas" / "feature_diagnosis_v1_4.json"
EXPECTED_MODE = "feature_diagnosis_v1_4_report"
EXPECTED_INPUT_MODE = "walk_forward_v1_4_report"
HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")

FILES = {
    "feature_ic.csv.gz": ("feature_ic", ["feature"]),
    "feature_buckets.csv.gz": ("feature_buckets", ["feature", "bucket"]),
    "window_ic.csv.gz": ("window_ic", ["feature", "window_id"]),
}

BOOL_CSV_COLUMNS = {
    "feature_ic.csv.gz": {
        "is_bool", "baseline_only", "direction_consistent",
    },
    "window_ic.csv.gz": {"insufficient"},
}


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


def load_contract(path: Path | None = None) -> dict[str, Any]:
    target = CONTRACT_PATH if path is None else path
    payload = read_json(target)
    if payload.get("schema_version") != 1:
        raise RuntimeError("feature_diagnosis 契约版本不是 1")
    return payload


def _blob_sha(commit: str, relative: str) -> str:
    blob = subprocess.run(
        ["git", "show", f"{commit}:{relative}"],
        cwd=PROJECT_ROOT, capture_output=True,
    )
    if blob.returncode != 0:
        raise RuntimeError(f"提交 {commit} 中缺少 {relative}")
    return hashlib.sha256(blob.stdout).hexdigest()


def verify_environment(manifest: dict[str, Any]) -> tuple[str, str]:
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
    git_commit = manifest.get("git_commit")
    frozen_commit = manifest.get("frozen_commit")
    if manifest.get("git_dirty") is not False:
        raise RuntimeError("dry-run git_dirty 标记不合规")
    for label, value in (("git_commit", git_commit), ("frozen_commit", frozen_commit)):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
            raise RuntimeError(f"清单 {label} 格式不合规")
        exists = subprocess.run(
            ["git", "cat-file", "-e", f"{value}^{{commit}}"],
            cwd=PROJECT_ROOT, capture_output=True,
        )
        if exists.returncode != 0:
            raise RuntimeError(f"清单 {label} {value} 不存在于仓库")
    for relative, expected, label in (
        ("scripts/run_feature_diagnosis_v1_4_dry_run.py",
         manifest.get("script_sha256"), "构建脚本"),
        ("scripts/feature_diagnosis.py",
         manifest.get("core_sha256"), "计算模块"),
        ("schemas/feature_diagnosis_v1_4.json",
         manifest.get("contract_sha256"), "研究契约"),
    ):
        if _blob_sha(git_commit, relative) != expected:
            raise RuntimeError(f"报告提交中的{label}哈希与清单不一致")
        if sha256(PROJECT_ROOT / relative) != expected:
            raise RuntimeError(f"本地{label} SHA-256 与清单不一致")
    return git_commit, frozen_commit


def read_csv_gz(path: Path) -> pd.DataFrame:
    return pd.read_csv(
        gzip.open(path, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )


def rebuild_row_hash(frame: pd.DataFrame, columns: list[str],
                     bool_columns: set[str]) -> pd.Series:
    if frame.empty:
        return pd.Series([], dtype=object, index=frame.index)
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


# ---------------------------------------------------------------------------
# 独立复算（不调用 feature_diagnosis 模块）
# ---------------------------------------------------------------------------

def _to_float(value: Any) -> float | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    text = str(value)
    if text == "":
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _feature_values(series: pd.Series, is_bool: bool = False) -> pd.Series:
    if is_bool:
        return series.map({"True": 1.0, "False": 0.0}).astype("float64")
    return pd.to_numeric(series, errors="coerce")


def _spearman_ic(x: pd.Series, y: pd.Series, min_n: int = 3) -> float | None:
    mask = x.notna() & y.notna()
    a, b = x[mask], y[mask]
    if len(a) < min_n:
        return None
    ra, rb = a.rank(), b.rank()
    if ra.std(ddof=0) == 0 or rb.std(ddof=0) == 0:
        return None
    corr = ra.corr(rb)
    if corr is None or math.isnan(corr):
        return None
    return round(float(corr), 6)


def _pearson_ic(x: pd.Series, y: pd.Series, min_n: int = 3) -> float | None:
    mask = x.notna() & y.notna()
    a, b = x[mask], y[mask]
    if len(a) < min_n or a.std(ddof=0) == 0 or b.std(ddof=0) == 0:
        return None
    corr = a.corr(b)
    if corr is None or math.isnan(corr):
        return None
    return round(float(corr), 6)


def _z(ic: float | None, n: int) -> float | None:
    if ic is None or n <= 3:
        return None
    return round(float(ic) * math.sqrt(n - 3), 6)


def _missing_rate(values: pd.Series) -> float:
    if len(values) == 0:
        return 1.0
    return round(float(values.isna().mean()), 6)


def _monotonic(means: list[float | None]) -> str:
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


def _buckets(pool: pd.DataFrame, feature: str, meta: dict[str, Any],
             contract: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    n_buckets = int(contract["buckets"]["n_buckets"])
    min_n_per = int(contract["buckets"]["min_n_per_bucket"])
    is_bool = bool(meta.get("is_bool", False))
    values = _feature_values(pool[feature], is_bool)
    ret = pd.to_numeric(pool["mother_net_return"], errors="coerce")
    mask = values.notna() & ret.notna()
    rows: list[dict[str, Any]] = []
    if is_bool:
        for value in (0, 1):
            sub_mask = mask & (values == value)
            r = ret[sub_mask]
            if r.empty:
                continue
            rows.append(_bucket_row(str(int(value)), r))
        direction = "binary" if len(rows) == 2 else "insufficient"
    else:
        sub = pool[mask].copy()
        sub["_f"] = values[mask]
        if len(sub) < n_buckets * min_n_per:
            return [], "insufficient"
        try:
            labels = [f"t{i + 1}" for i in range(n_buckets)]
            sub["_tile"] = pd.qcut(
                sub["_f"], n_buckets, labels=labels, duplicates="drop"
            )
        except ValueError:
            return [], "insufficient"
        for label in labels:
            part = sub[sub["_tile"] == label]
            if part.empty:
                continue
            r = ret[part.index]
            rows.append(_bucket_row(label, r))
        means = [row["mean_net"] for row in rows]
        direction = _monotonic(means) if len(rows) == n_buckets \
            else "insufficient"
    missing_mask = ret.notna() & values.isna()
    if missing_mask.any():
        rows.append(_bucket_row("missing", ret[missing_mask]))
    return rows, direction


def _bucket_row(bucket: str, r: pd.Series) -> dict[str, Any]:
    return {
        "bucket": bucket,
        "n": int(len(r)),
        "mean_net": round(float(r.mean()), 6),
        "median_net": round(float(r.median()), 6),
        "sum_net": round(float(r.sum()), 6),
        "win_rate": round(float((r > 0).mean()), 6),
    }


def _window_ics(pool: pd.DataFrame, feature: str, calendar: list[str],
                contract: dict[str, Any],
                is_bool: bool = False) -> list[dict[str, Any]]:
    length = int(contract["window"]["length_trading_days"])
    step = int(contract["window"]["step_trading_days"])
    min_n = int(contract["window"]["min_window_n"])
    values = _feature_values(pool[feature], is_bool)
    ret = pd.to_numeric(pool["mother_net_return"], errors="coerce")
    mask = values.notna() & ret.notna()
    rows: list[dict[str, Any]] = []
    for window_id, start in enumerate(
            range(0, len(calendar) - length + 1, step)):
        days = set(calendar[start:start + length])
        part_mask = mask & pool["trade_date"].isin(days)
        ic = _spearman_ic(values[part_mask], ret[part_mask])
        rows.append({
            "feature": feature,
            "window_id": window_id,
            "start_date": calendar[start],
            "end_date": calendar[start + length - 1],
            "n": int(part_mask.sum()),
            "ic_spearman": ic,
            "insufficient": bool(int(part_mask.sum()) < min_n),
        })
    return rows


def _direction_consistent(ic: float | None, monotonic: str,
                          bucket_means: dict[str, float | None],
                          is_bool: bool) -> bool:
    if ic is None:
        return False
    if is_bool:
        low, high = bucket_means.get("0"), bucket_means.get("1")
        if low is None or high is None or monotonic != "binary":
            return False
        return (high > low) == (ic > 0)
    if monotonic == "asc":
        return ic > 0
    if monotonic == "desc":
        return ic < 0
    return False


def recompute_diagnosis(
    pool: pd.DataFrame, contract: dict[str, Any],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    calendar = sorted(str(value) for value in pool["trade_date"].unique())
    ret = pd.to_numeric(pool["mother_net_return"], errors="coerce")
    n_ret_missing = int(ret.isna().sum())
    rules = contract["decision_rules"]["level_a"]
    ic_rows: list[dict[str, Any]] = []
    bucket_rows: list[dict[str, Any]] = []
    window_rows: list[dict[str, Any]] = []
    for meta in contract["features"]:
        feature = str(meta["name"])
        is_bool = bool(meta.get("is_bool", False))
        values = _feature_values(pool[feature], is_bool)
        mask = values.notna() & ret.notna()
        n = int(mask.sum())
        ic = _spearman_ic(values, ret)
        pc = _pearson_ic(values, ret)
        z = _z(ic, n)
        buckets, monotonic = _buckets(pool, feature, meta, contract)
        means: dict[str, float | None] = {}
        for row in buckets:
            means[row["bucket"]] = row["mean_net"]
        if is_bool:
            bucket_asc = means.get("0")
            bucket_mid = None
            bucket_desc = means.get("1")
        else:
            bucket_list = [
                row["mean_net"] for row in buckets
                if row["bucket"] != "missing"
            ]
            bucket_asc = bucket_list[0] if len(bucket_list) >= 1 else None
            bucket_mid = bucket_list[1] if len(bucket_list) >= 2 else None
            bucket_desc = bucket_list[-1] if len(bucket_list) >= 3 else None
        windows = _window_ics(
            pool, feature, calendar, contract, is_bool=is_bool
        )
        valid = [row for row in windows
                 if row["ic_spearman"] is not None and not row["insufficient"]]
        insufficient = sum(1 for row in windows if row["insufficient"])
        pos = sum(1 for row in valid if row["ic_spearman"] > 0)
        neg = sum(1 for row in valid if row["ic_spearman"] < 0)
        same_sign = (round(max(pos, neg) / len(valid), 6)
                     if valid else None)
        med = (round(sorted(row["ic_spearman"] for row in valid)
                     [len(valid) // 2], 6) if valid else None)
        min_ic = min((row["ic_spearman"] for row in valid), default=None)
        max_ic = max((row["ic_spearman"] for row in valid), default=None)

        z_pass = z is not None and abs(z) >= float(rules["min_abs_z"])
        window_pass = (len(valid) >= int(rules["min_valid_windows"])
                       and same_sign is not None
                       and same_sign >= float(rules["min_same_sign_window_ratio"]))
        direction_ok = _direction_consistent(
            ic, monotonic, means, is_bool
        )
        missing_ok = _missing_rate(values) < float(rules["max_missing_rate"])
        if z_pass and window_pass and direction_ok and missing_ok:
            level = "a"
        elif z_pass and (window_pass or direction_ok):
            level = "b"
        else:
            level = "none"

        ic_rows.append({
            "feature": feature,
            "group": str(meta.get("group", "")),
            "decision_time": str(meta.get("decision_time", "")),
            "is_bool": bool(is_bool),
            "baseline_only": bool(meta.get("baseline_only", False)),
            "missing_rate": _missing_rate(values),
            "n": n,
            "n_excluded_unbuyable": n_ret_missing,
            "ic_spearman": ic,
            "ic_pearson": pc,
            "z": z,
            "monotonic_direction": monotonic,
            "direction_consistent": direction_ok,
            "bucket_asc_mean": bucket_asc,
            "bucket_mid_mean": bucket_mid,
            "bucket_desc_mean": bucket_desc,
            "missing_bucket_mean": means.get("missing"),
            "window_valid": len(valid),
            "window_pos": pos,
            "window_neg": neg,
            "window_insufficient": insufficient,
            "window_same_sign_ratio": same_sign,
            "window_median_ic": med,
            "window_ic_min": min_ic,
            "window_ic_max": max_ic,
            "level": level,
        })
        for row in buckets:
            bucket_rows.append({"feature": feature, **row})
        window_rows.extend(windows)
    return (
        pd.DataFrame(ic_rows),
        pd.DataFrame(bucket_rows),
        pd.DataFrame(window_rows),
    )


def _frame_equals(expected: pd.DataFrame, actual: pd.DataFrame,
                  tolerance: float = 1e-9) -> int:
    expected = expected.drop(columns=["row_hash"], errors="ignore")
    actual = actual.drop(columns=["row_hash"], errors="ignore")
    if expected.columns.tolist() != actual.columns.tolist():
        return 1
    bad = 0
    for column in expected.columns:
        exp = expected[column].reset_index(drop=True)
        act = actual[column].reset_index(drop=True)
        if exp.dtype == bool:
            exp = exp.map({True: "1", False: "0"})
            act = act.replace({"True": "1", "False": "0"})
        if exp.dtype == object:
            exp = exp.replace("", None)
        if act.dtype == object:
            act = act.replace("", None)
        exp_num = pd.to_numeric(exp, errors="coerce")
        act_num = pd.to_numeric(act, errors="coerce")
        both_numeric = exp_num.notna() & act_num.notna()
        if both_numeric.any():
            bad += int(((exp_num[both_numeric] - act_num[both_numeric])
                        .abs() > tolerance).sum())
            bad += int((exp.isna() != act.isna()).sum())
        else:
            bad += int((exp.fillna("") != act.fillna("")).sum())
    return bad


# ---------------------------------------------------------------------------
# 主验收流程
# ---------------------------------------------------------------------------

def verify_run_dir(
    run_dir: Path, *, check_environment: bool = True,
) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if run_dir.parent != reports_root or not run_dir.is_dir():
        raise RuntimeError("验收目录必须是 reports/ 下的直接子目录")
    require_mode(run_dir, 0o700)
    manifest_path = run_dir / "manifest.json"
    require_mode(manifest_path, 0o600)
    manifest = read_json(manifest_path)
    if (manifest.get("mode") != EXPECTED_MODE
            or manifest.get("status") != "complete"
            or manifest.get("error") is not None):
        raise RuntimeError("manifest 身份、状态或错误标记不合规")
    if str(manifest.get("transaction_read_only")) != "on":
        raise RuntimeError("manifest 未声明只读事务")
    if int(manifest.get("database_writes", -1)) != 0:
        raise RuntimeError("manifest 声明了数据库写入")

    contract = load_contract()
    binding = contract.get("frozen_binding") or {}
    inputs = manifest.get("inputs") or {}
    input_report_value = inputs.get("input_report")
    declared_pool_sha = inputs.get("input_pool_survey_sha256")
    if not isinstance(input_report_value, str) \
            or not isinstance(declared_pool_sha, str):
        raise RuntimeError("manifest inputs 声明缺失")
    input_report = (PROJECT_ROOT / input_report_value).resolve()
    if input_report.parent != reports_root or not input_report.is_dir():
        raise RuntimeError("输入报告目录必须是 reports/ 下的直接子目录")
    input_manifest_path = input_report / "manifest.json"
    input_manifest = read_json(input_manifest_path)
    if input_manifest.get("mode") != EXPECTED_INPUT_MODE:
        raise RuntimeError("输入报告模式不合规")
    if str(input_manifest.get("git_commit")) != binding.get("input_report_commit"):
        raise RuntimeError("输入报告提交与契约 frozen_binding 不一致")
    if sha256(input_manifest_path) != binding.get("input_report_manifest_sha256"):
        raise RuntimeError("输入报告清单 SHA-256 与契约不一致")
    pool_path = input_report / "pool_survey.csv.gz"
    pool_sha = sha256(pool_path)
    if pool_sha != binding.get("input_pool_survey_sha256"):
        raise RuntimeError("输入 pool_survey SHA-256 与契约不一致")
    if pool_sha != declared_pool_sha:
        raise RuntimeError("输入 pool_survey SHA-256 与 manifest 声明不一致")

    if check_environment:
        git_commit, frozen_commit = verify_environment(manifest)
    else:
        git_commit = str(manifest.get("git_commit"))
        frozen_commit = str(manifest.get("frozen_commit"))
    if not re.fullmatch(r"[0-9a-f]{40}", git_commit) \
            or not re.fullmatch(r"[0-9a-f]{40}", frozen_commit):
        raise RuntimeError("清单提交标识格式不合规")
    if binding.get("candidate_builder_commit") != frozen_commit:
        raise RuntimeError("契约 frozen_binding 候选提交与 manifest 不一致")

    files = manifest.get("outputs")
    if not isinstance(files, dict) or set(files) != set(FILES):
        raise RuntimeError("manifest 产物文件集合不完整")

    pool = read_csv_gz(pool_path)
    eligible = pool[pool["excluded"] == "False"].reset_index(drop=True)
    expected_ic, expected_buckets, expected_window = recompute_diagnosis(
        eligible, contract
    )
    expected_frames = {
        "feature_ic.csv.gz": expected_ic,
        "feature_buckets.csv.gz": expected_buckets,
        "window_ic.csv.gz": expected_window,
    }

    per_file: dict[str, tuple[int, int]] = {}
    frames: dict[str, pd.DataFrame] = {}
    for filename, (output_name, key_columns) in FILES.items():
        record = files[filename]
        path = run_dir / filename
        if not path.is_file():
            raise RuntimeError(f"产物文件缺失: {filename}")
        require_mode(path, 0o600)
        if sha256(path) != record.get("sha256"):
            raise RuntimeError(f"产物文件哈希不一致: {filename}")
        frame = read_csv_gz(path)
        if int(record.get("rows", -1)) != len(frame):
            raise RuntimeError(f"产物行数与 manifest 不一致: {filename}")
        unique = int(frame[key_columns].drop_duplicates().shape[0])
        if unique != int(record.get("unique_business_keys", -1)):
            raise RuntimeError(f"业务键唯一数与 manifest 不一致: {filename}")
        expected_unique = int(
            expected_frames[filename][key_columns].drop_duplicates().shape[0]
        )
        if unique != len(frame) or unique != expected_unique:
            raise RuntimeError(f"业务键唯一数与复算不一致: {filename}")
        columns = contract["outputs"][output_name]["output_columns"]
        if frame.columns.tolist() != columns:
            raise RuntimeError(f"产物列与契约不一致: {filename}")
        hash_columns = [column for column in columns if column != "row_hash"]
        rebuilt = rebuild_row_hash(
            frame, hash_columns, BOOL_CSV_COLUMNS.get(filename, set())
        )
        if (rebuilt != frame["row_hash"]).any():
            raise RuntimeError(f"逐行哈希不一致: {filename}")
        per_file[filename] = (len(frame), unique)
        frames[filename] = frame

    for filename, expected in expected_frames.items():
        if _frame_equals(expected, frames[filename]) != 0:
            raise RuntimeError(f"{filename} 复算不一致")

    # ---- audit 勾稽 ----
    audit_path = run_dir / "audit.json"
    require_mode(audit_path, 0o600)
    audit = read_json(audit_path)
    expected_counts = {
        "pool_rows": len(pool),
        "eligible": len(eligible),
        "mother_sample": int(pd.to_numeric(
            eligible["mother_net_return"], errors="coerce"
        ).notna().sum()),
        "features": len(expected_ic),
        "level_a": int((expected_ic["level"] == "a").sum()),
        "level_b": int((expected_ic["level"] == "b").sum()),
        "level_none": int((expected_ic["level"] == "none").sum()),
        "buckets": len(expected_buckets),
        "window_ic_rows": len(expected_window),
    }
    counts = audit.get("counts") or {}
    for key, value in expected_counts.items():
        if int(counts.get(key, -1)) != value:
            raise RuntimeError(f"audit counts.{key} 与复算不一致")
    window = audit.get("window") or {}
    if str(window.get("start_date")) != str(manifest.get("start_date")) \
            or str(window.get("end_date")) != str(manifest.get("end_date")):
        raise RuntimeError("audit 窗口边界与 manifest 不一致")
    if int(window.get("n_trading_days", -1)) != \
            int(eligible["trade_date"].nunique()):
        raise RuntimeError("audit 交易日数与复算不一致")
    database = audit.get("database") or {}
    if str(database.get("transaction_read_only")) != "on" \
            or int(database.get("database_writes", -1)) != 0:
        raise RuntimeError("audit 未声明只读且零写入")
    if sha256(audit_path) != manifest.get("audit_sha256"):
        raise RuntimeError("manifest audit_sha256 与 audit.json 不一致")
    manifest_hash = sha256(manifest_path)
    return {
        "git_commit": git_commit,
        "frozen_commit": frozen_commit,
        "per_file": per_file,
        "eligible": expected_counts["eligible"],
        "mother_sample": expected_counts["mother_sample"],
        "features": expected_counts["features"],
        "level_a": expected_counts["level_a"],
        "level_b": expected_counts["level_b"],
        "trade_dates": int(eligible["trade_date"].nunique()),
        "manifest_sha256": manifest_hash,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="独立复核 v1.4 单特征诊断 dry-run 落盘资产；只读且无写库入口"
    )
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    result = verify_run_dir(args.run_dir)
    print("feature_diagnosis v1.4 dry-run 独立验收通过")
    current = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    print(
        f"  冻结提交={result['frozen_commit']} / 报告提交={result['git_commit']} "
        f"/ 当前提交={current}"
    )
    print(
        f"  eligible={result['eligible']} / mother_sample={result['mother_sample']} "
        f"/ features={result['features']} / level_a={result['level_a']} "
        f"/ level_b={result['level_b']} / trade_dates={result['trade_dates']}"
    )
    for filename, (rows, keys) in result["per_file"].items():
        print(f"  {filename}: rows={rows} / unique_keys={keys}")
    print(f"  manifest_sha256={result['manifest_sha256']}")
    print(
        "  CSV 逐行哈希=全部通过 / 全区间 IC 与分档=全部通过 / 滚动窗口=全部通过 "
        "/ 判定等级=全部通过 / 数据库写入=0"
    )


if __name__ == "__main__":
    main()
