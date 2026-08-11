"""独立验收 v1.4 首板评分（风险过滤 + 中性截断）候选层 dry-run 落盘资产。

设计依据：docs/FIRST_BOARD_SCORING_V1_4_DESIGN.md 与
schemas/first_board_scoring_v1_4.json。本脚本只读、无写库入口；从输入 v1 候选
candidates.csv.gz 独立复算风险过滤（过热/分散）、中性截断（每日 ≤2）与逐行
row_hash（复刻构建器口径但不调用构建器模块），并勾稽 audit/manifest/输入资产
哈希，不信任清单声明。工作树必须干净，报告提交下脚本/模块/契约哈希与清单一致。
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
BUILD_PATH = PROJECT_ROOT / "scripts" / "build_first_board_scoring_v1_4_dry_run.py"
MODULE_PATH = PROJECT_ROOT / "scripts" / "first_board_scoring_v1_4.py"
CONTRACT_PATH = PROJECT_ROOT / "schemas" / "first_board_scoring_v1_4.json"
EXPECTED_MODE = "first_board_scoring_v1_4_report"
EXPECTED_INPUT_MODE = "first_board_scoring_v1_dry_run"
HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")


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
        raise RuntimeError("first_board_scoring v1.4 契约版本不是 1")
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
        ("scripts/build_first_board_scoring_v1_4_dry_run.py",
         manifest.get("script_sha256"), "构建脚本"),
        ("scripts/first_board_scoring_v1_4.py",
         manifest.get("module_sha256"), "计算模块"),
        ("schemas/first_board_scoring_v1_4.json",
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


# ---------------------------------------------------------------------------
# 独立复算（不调用 first_board_scoring_v1_4 模块）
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


def rebuild_row_hash(frame: pd.DataFrame, columns: list[str],
                     bool_columns: set[str]) -> pd.Series:
    if frame.empty:
        return pd.Series([], dtype=object, index=frame.index)
    out = frame[columns].copy()
    for column in bool_columns:
        if column in out:
            series = out[column]
            if pd.api.types.is_bool_dtype(series):
                out[column] = series.map(lambda value: "1" if value else "0")
            else:
                out[column] = series.replace({"True": "1", "False": "0"})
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


def recompute_candidates(
    frame: pd.DataFrame, contract: dict[str, Any]
) -> tuple[pd.DataFrame, dict[str, int]]:
    """v1 候选 CSV → v1.4 候选（独立复算：过滤 + 中性截断 + 行哈希）。"""
    bool_columns = set(contract["bool_columns"])
    out = frame.copy()
    for column in bool_columns:
        if column in out:
            out[column] = out[column].map({"True": True, "False": False})
    out["filter_overheat"] = False
    out["filter_dispersion"] = False
    rules = {rule["id"]: rule for rule in contract["filters"]}
    eligible = out["excluded"] == False  # noqa: E712
    mbh = pd.to_numeric(out["max_board_height"], errors="coerce")
    buc = pd.to_numeric(out["broad_u_concept_count"], errors="coerce")
    overheat = eligible & (mbh >= float(rules["overheat"]["threshold"]))
    dispersion = eligible & buc.notna() & (
        buc >= float(rules["dispersion"]["threshold"])
    )
    out.loc[overheat, "filter_overheat"] = True
    out.loc[dispersion, "filter_dispersion"] = True
    newly = overheat | dispersion
    for idx in out.index[newly]:
        parts: list[str] = []
        if overheat.loc[idx]:
            parts.append(rules["overheat"]["reason"])
        if dispersion.loc[idx]:
            parts.append(rules["dispersion"]["reason"])
        existing = str(out.loc[idx, "exclude_reasons"])
        out.loc[idx, "exclude_reasons"] = ";".join(
            [part for part in [existing] + parts if part]
        )
        out.loc[idx, "excluded"] = True

    selection = contract["selection"]
    out["rank_in_day"] = ""
    out["is_top2"] = False
    eligible_final = ~out["excluded"]
    if eligible_final.any():
        ranked = out.loc[eligible_final].copy()
        ranked["_amount"] = pd.to_numeric(ranked["amount_yi"], errors="coerce")
        sort_columns = [
            "_amount" if rule["column"] == "amount_yi" else rule["column"]
            for rule in selection["sort"]
        ]
        ascending = [bool(rule["ascending"]) for rule in selection["sort"]]
        ranked = ranked.sort_values(
            sort_columns, ascending=ascending,
            kind="mergesort", na_position="last",
        )
        ranked["rank_in_day"] = (
            ranked.groupby("trade_date").cumcount() + 1
        ).astype(str)
        ranked["is_top2"] = (
            ranked["rank_in_day"].astype(int)
            <= int(selection["max_candidates_per_day"])
        )
        out.loc[eligible_final, "rank_in_day"] = ranked["rank_in_day"]
        out.loc[eligible_final, "is_top2"] = ranked["is_top2"]

    columns = contract["outputs"]["candidates.csv.gz"]["output_columns"]
    hash_columns = [column for column in columns if column != "row_hash"]
    out["row_hash"] = rebuild_row_hash(out, hash_columns, bool_columns)
    counts = {
        "pool_rows": int(len(frame)),
        "eligible_v1": int(eligible.sum()),
        "filter_overheat_rows": int(overheat.sum()),
        "filter_dispersion_rows": int(dispersion.sum()),
        "filtered_rows": int(newly.sum()),
        "eligible_final": int(eligible_final.sum()),
        "top2_rows": int(eligible_final.sum() and out.loc[eligible_final, "is_top2"].sum()),
        "trade_dates": int(out.loc[eligible_final, "trade_date"].nunique()),
        "empty_trade_dates": int(
            len(set(out["trade_date"].unique()))
            - len(set(out.loc[eligible_final, "trade_date"].unique()))
        ),
    }
    return out[columns], counts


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
    declared_input_sha = inputs.get("input_candidates_sha256")
    if not isinstance(input_report_value, str) \
            or not isinstance(declared_input_sha, str):
        raise RuntimeError("manifest inputs 声明缺失")
    input_dir = (PROJECT_ROOT / input_report_value).resolve()
    if input_dir.parent != reports_root or not input_dir.is_dir():
        raise RuntimeError("输入目录必须是 reports/ 下的直接子目录")
    input_manifest = read_json(input_dir / "manifest.json")
    if input_manifest.get("mode") != EXPECTED_INPUT_MODE:
        raise RuntimeError("输入报告模式不合规")
    if str(input_manifest.get("git_commit")) != binding.get("input_report_commit"):
        raise RuntimeError("输入报告提交与契约 frozen_binding 不一致")
    if sha256(input_dir / "manifest.json") != binding.get(
            "input_report_manifest_sha256"):
        raise RuntimeError("输入报告清单 SHA-256 与契约不一致")
    input_candidates_path = input_dir / "candidates.csv.gz"
    if sha256(input_candidates_path) != binding.get("input_candidates_sha256"):
        raise RuntimeError("输入 candidates SHA-256 与契约不一致")
    if sha256(input_candidates_path) != declared_input_sha:
        raise RuntimeError("输入 candidates SHA-256 与 manifest 声明不一致")

    if check_environment:
        git_commit, frozen_commit = verify_environment(manifest)
    else:
        git_commit = str(manifest.get("git_commit"))
        frozen_commit = str(manifest.get("frozen_commit"))
    if not re.fullmatch(r"[0-9a-f]{40}", git_commit) \
            or not re.fullmatch(r"[0-9a-f]{40}", frozen_commit):
        raise RuntimeError("清单提交标识格式不合规")
    if binding.get("input_report_commit") != frozen_commit:
        raise RuntimeError("契约 frozen_binding 输入提交与 manifest 不一致")

    files = manifest.get("outputs")
    if not isinstance(files, dict) or set(files) != {"candidates.csv.gz"}:
        raise RuntimeError("manifest 产物文件集合不完整")

    input_frame = read_csv_gz(input_candidates_path)
    expected, counts = recompute_candidates(input_frame, contract)

    record = files["candidates.csv.gz"]
    path = run_dir / "candidates.csv.gz"
    if not path.is_file():
        raise RuntimeError("产物文件缺失: candidates.csv.gz")
    require_mode(path, 0o600)
    if sha256(path) != record.get("sha256"):
        raise RuntimeError("产物文件哈希不一致: candidates.csv.gz")
    frame = read_csv_gz(path)
    if int(record.get("rows", -1)) != len(frame):
        raise RuntimeError("产物行数与 manifest 不一致")
    key_columns = ["trade_date", "ts_code"]
    unique = int(frame[key_columns].drop_duplicates().shape[0])
    if unique != int(record.get("unique_business_keys", -1)):
        raise RuntimeError(f"业务键唯一数与 manifest 不一致: candidates.csv.gz")
    expected_unique = int(
        expected[key_columns].drop_duplicates().shape[0]
    )
    if unique != len(frame) or unique != expected_unique:
        raise RuntimeError("业务键唯一数与复算不一致")
    columns = contract["outputs"]["candidates.csv.gz"]["output_columns"]
    if frame.columns.tolist() != columns:
        raise RuntimeError("产物列与契约不一致")
    bool_columns = set(contract["bool_columns"])
    hash_columns = [column for column in columns if column != "row_hash"]
    rebuilt = rebuild_row_hash(frame, hash_columns, bool_columns)
    if (rebuilt != frame["row_hash"]).any():
        raise RuntimeError("逐行哈希不一致")
    if _frame_equals(expected, frame) != 0:
        raise RuntimeError("candidates.csv.gz 复算不一致")

    # ---- audit 勾稽 ----
    audit_path = run_dir / "audit.json"
    require_mode(audit_path, 0o600)
    audit = read_json(audit_path)
    expected_counts = {
        "pool_rows": counts["pool_rows"],
        "eligible_v1": counts["eligible_v1"],
        "filter_overheat_rows": counts["filter_overheat_rows"],
        "filter_dispersion_rows": counts["filter_dispersion_rows"],
        "filtered_rows": counts["filtered_rows"],
        "eligible_final": counts["eligible_final"],
        "top2_rows": counts["top2_rows"],
        "trade_dates": counts["trade_dates"],
        "empty_trade_dates": counts["empty_trade_dates"],
    }
    counts_audit = audit.get("counts") or {}
    for key, value in expected_counts.items():
        if int(counts_audit.get(key, -1)) != value:
            raise RuntimeError(f"audit counts.{key} 与复算不一致")
    window = audit.get("window") or {}
    if str(window.get("start_date")) != str(manifest.get("start_date")) \
            or str(window.get("end_date")) != str(manifest.get("end_date")):
        raise RuntimeError("audit 窗口边界与 manifest 不一致")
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
        "per_file": {"candidates.csv.gz": (len(frame), unique)},
        "counts": counts,
        "manifest_sha256": manifest_hash,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="独立复核 v1.4 首板评分候选层 dry-run 落盘资产；只读且无写库入口"
    )
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    result = verify_run_dir(args.run_dir)
    counts = result["counts"]
    print("first_board_scoring v1.4 dry-run 独立验收通过")
    current = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    print(
        f"  冻结提交={result['frozen_commit']} / 报告提交={result['git_commit']} "
        f"/ 当前提交={current}"
    )
    print(
        f"  pool={counts['pool_rows']} / eligible_v1={counts['eligible_v1']} "
        f"/ 过滤={counts['filtered_rows']}（过热 {counts['filter_overheat_rows']}"
        f" / 分散 {counts['filter_dispersion_rows']}）"
    )
    print(
        f"  eligible_final={counts['eligible_final']} / top2={counts['top2_rows']} "
        f"/ 交易日={counts['trade_dates']} / 空仓日={counts['empty_trade_dates']}"
    )
    for filename, (rows, keys) in result["per_file"].items():
        print(f"  {filename}: rows={rows} / unique_keys={keys}")
    print(f"  manifest_sha256={result['manifest_sha256']}")
    print(
        "  CSV 逐行哈希=全部通过 / 风险过滤=全部通过 / 中性截断=全部通过 "
        "/ 业务键唯一=全部通过 / 数据库写入=0"
    )


if __name__ == "__main__":
    main()
