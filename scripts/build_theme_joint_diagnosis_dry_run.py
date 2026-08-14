"""只读生成题材联合交互诊断 v1（H1–H4 前置）本地研究资产。

设计依据：docs/THEME_JOINT_DIAGNOSIS_V1_DESIGN.md 与 schemas/theme_joint_diagnosis_v1.json。
本工具纯离线：不连数据库、没有 --apply、不接入 run_daily.py；输入为两个已独立验收
的冻结研究资产（v2 候选 candidates.csv.gz + v1.4 walk-forward pool_survey.csv.gz，
契约 frozen_binding 绑定目录与文件 SHA-256），只向 reports/ 写本地研究 CSV。
要求工作树干净并绑定冻结提交与脚本/契约哈希。
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from limit_list_d_publication import sha256
from runtime import PROJECT_ROOT
from theme_joint_diagnosis import (
    build_all,
    hash_series,
)


SCRIPT_PATH = Path(__file__).resolve()
CORE_PATH = PROJECT_ROOT / "scripts" / "theme_joint_diagnosis.py"
CORE_FD_PATH = PROJECT_ROOT / "scripts" / "feature_diagnosis.py"
CONTRACT_PATH = PROJECT_ROOT / "schemas" / "theme_joint_diagnosis_v1.json"

V2_DIR_DEFAULT = (
    "reports/board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038"
)
V14_DIR_DEFAULT = (
    "reports/walk_forward_v1_4_report_20250116_20260728_d8aac16fa23f_20260812_092947"
)


def git_state() -> tuple[str, bool]:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    dirty = bool(subprocess.run(
        ["git", "status", "--porcelain"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip())
    return commit, dirty


def load_contract() -> dict[str, Any]:
    with CONTRACT_PATH.open(encoding="utf-8") as stream:
        contract = json.load(stream)
    if contract.get("schema_version") != 1:
        raise RuntimeError("theme_joint_diagnosis 契约版本不是 1")
    return contract


def check_input_dir(name: str, value: str) -> tuple[Path, dict[str, Any]]:
    run_dir = (PROJECT_ROOT / value).resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if run_dir.parent != reports_root or not run_dir.is_dir():
        raise RuntimeError(f"{name} 必须是 reports/ 下的直接子目录: {value}")
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.exists():
        raise RuntimeError(f"{name} 缺少 manifest.json: {run_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("status") != "complete":
        raise RuntimeError(f"{name} 非 complete 状态: {run_dir}")
    return run_dir, manifest


def check_contract_binding(
    contract: dict[str, Any],
    v2_dir: Path, v2_manifest: dict[str, Any],
    v14_dir: Path, v14_manifest: dict[str, Any],
) -> None:
    binding = contract["frozen_binding"]
    v2_manifest_path = v2_dir / "manifest.json"
    v14_manifest_path = v14_dir / "manifest.json"
    checks = [
        ("v2 报告提交", v2_manifest.get("git_commit"),
         binding["v2_candidates_commit"]),
        ("v1.4 报告提交", v14_manifest.get("git_commit"),
         binding["v14_report_commit"]),
    ]
    for label, actual, expected in checks:
        if str(actual) != expected:
            raise RuntimeError(f"{label} 与冻结契约不一致: {actual} != {expected}")
    checks2 = [
        ("v2 manifest", sha256(v2_manifest_path),
         binding["v2_report_manifest_sha256"]),
        ("v1.4 manifest", sha256(v14_manifest_path),
         binding["v14_report_manifest_sha256"]),
        ("v2 candidates", sha256(v2_dir / "candidates.csv.gz"),
         binding["v2_candidates_sha256"]),
        ("v1.4 pool_survey", sha256(v14_dir / "pool_survey.csv.gz"),
         binding["v14_pool_survey_sha256"]),
    ]
    for label, actual, expected in checks2:
        if actual != expected:
            raise RuntimeError(f"{label} SHA-256 与冻结契约不一致: {actual}")


def read_csv_gz(path: Path) -> pd.DataFrame:
    return pd.read_csv(
        gzip.open(path, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )


def write_csv_gz(path: Path, frame: pd.DataFrame,
                 spec: dict[str, Any]) -> tuple[int, int]:
    columns = spec["output_columns"]
    hash_columns = [column for column in columns if column != "row_hash"]
    if frame.empty:
        out = pd.DataFrame(columns=hash_columns)
    else:
        missing = [column for column in hash_columns
                   if column not in frame.columns]
        if missing:
            raise RuntimeError(f"输出缺少契约列: {missing}")
        out = frame[hash_columns].copy()
    out["row_hash"] = hash_series(out, hash_columns)
    out = out[columns]
    with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
        out.to_csv(stream, index=False)
    unique = int(len(out.drop_duplicates(spec["business_keys"])))
    return int(len(out)), unique


def main() -> None:
    parser = argparse.ArgumentParser(
        description="只读生成题材联合交互诊断 v1 资产（纯离线，无写库入口）"
    )
    parser.add_argument("--v2-dir", default=V2_DIR_DEFAULT)
    parser.add_argument("--v14-dir", default=V14_DIR_DEFAULT)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()

    commit, dirty = git_state()
    if dirty:
        raise RuntimeError("工作树不干净，拒绝生成不可复现的诊断报告")
    contract = load_contract()
    v2_dir, v2_manifest = check_input_dir("v2-dir", args.v2_dir)
    v14_dir, v14_manifest = check_input_dir("v14-dir", args.v14_dir)
    check_contract_binding(contract, v2_dir, v2_manifest, v14_dir, v14_manifest)

    v2 = read_csv_gz(v2_dir / "candidates.csv.gz")
    pool = read_csv_gz(v14_dir / "pool_survey.csv.gz")
    samples, sample_frame, diagnosis, buckets, windows, tests, interactions = (
        build_all(pool, v2, contract)
    )

    start_date = str(sample_frame["trade_date"].min())
    end_date = str(sample_frame["trade_date"].max())
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = args.output_dir or (
        PROJECT_ROOT / "reports"
        / f"theme_joint_diagnosis_v1_{start_date}_{end_date}_{commit[:12]}_{stamp}"
    )
    output_dir = output_dir.resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if output_dir.parent != reports_root:
        raise RuntimeError("输出目录必须是 reports/ 下的直接子目录")
    temporary = Path(tempfile.mkdtemp(
        prefix=".theme_joint_diagnosis_v1_", dir=reports_root
    ))
    os.chmod(temporary, 0o700)

    written: dict[str, dict[str, Any]] = {}
    for filename, frame in (
        ("sample.csv.gz", sample_frame),
        ("feature_diagnosis.csv.gz", diagnosis),
        ("feature_buckets.csv.gz", buckets),
        ("window_ic.csv.gz", windows),
        ("hypothesis_tests.csv.gz", tests),
        ("interactions.csv.gz", interactions),
    ):
        path = temporary / filename
        rows, unique = write_csv_gz(
            path, frame, contract["outputs"][filename]
        )
        os.chmod(path, 0o600)
        written[filename] = {
            "rows": rows, "unique_business_keys": unique,
            "sha256": sha256(path),
        }

    level_counts = diagnosis["level"].value_counts().to_dict()
    primary_tests = tests[tests["semantics"] == "theme_missing_split"]
    gate_signals = [
        f"{row['layer']}:{row['hypothesis']}"
        for _, row in primary_tests.iterrows()
        if row["gate_positive_signal"]
    ]
    robust_signals = [
        f"{row['layer']}:{row['hypothesis']}"
        for _, row in primary_tests.iterrows()
        if row["robust_positive_signal"]
    ]
    conflict_signals = [
        f"{row['layer']}:{row['hypothesis']}"
        for _, row in primary_tests.iterrows()
        if row["sensitivity_conflict"] is True
    ]
    audit = {
        "mode": "theme_joint_diagnosis_v1_report",
        "frozen_commit": contract["frozen_binding"]["v2_candidates_commit"],
        "current_commit": commit,
        "git_dirty": False,
        "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
        "script_sha256": sha256(SCRIPT_PATH),
        "core": str(CORE_PATH.relative_to(PROJECT_ROOT)),
        "core_sha256": sha256(CORE_PATH),
        "core_feature_diagnosis": str(CORE_FD_PATH.relative_to(PROJECT_ROOT)),
        "core_feature_diagnosis_sha256": sha256(CORE_FD_PATH),
        "contract": str(CONTRACT_PATH.relative_to(PROJECT_ROOT)),
        "contract_sha256": sha256(CONTRACT_PATH),
        "inputs": {
            "v2_dir": str(v2_dir.relative_to(PROJECT_ROOT)),
            "v2_manifest_sha256": sha256(v2_dir / "manifest.json"),
            "v2_candidates_sha256": sha256(v2_dir / "candidates.csv.gz"),
            "v14_dir": str(v14_dir.relative_to(PROJECT_ROOT)),
            "v14_manifest_sha256": sha256(v14_dir / "manifest.json"),
            "v14_pool_survey_sha256": sha256(v14_dir / "pool_survey.csv.gz"),
        },
        "database": {
            "used": False,
            "actual_database": "none",
            "user": "none",
            "transaction_read_only": "on",
            "database_writes": 0,
        },
        "window": {
            "start_date": start_date,
            "end_date": end_date,
            "n_trading_days": int(sample_frame["trade_date"].nunique()),
            "length_trading_days": contract["window"]["length_trading_days"],
            "step_trading_days": contract["window"]["step_trading_days"],
        },
        "counts": {
            "sample_rows": int(len(sample_frame)),
            "sample_rows_by_layer": {
                layer: int((sample_frame["layer"] == layer).sum())
                for layer in ("L1", "L2", "L3")
            },
            "sample_return_ok_by_layer": {
                layer: int(sample_frame.loc[
                    sample_frame["layer"] == layer, "ret"
                ].notna().sum())
                for layer in ("L1", "L2", "L3")
            },
            "diagnosis_rows": int(len(diagnosis)),
            "level_a": int(level_counts.get("a", 0)),
            "level_b": int(level_counts.get("b", 0)),
            "level_none": int(level_counts.get("none", 0)),
            "bucket_rows": int(len(buckets)),
            "window_ic_rows": int(len(windows)),
            "hypothesis_test_rows": int(len(tests)),
            "primary_tests": int(len(primary_tests)),
            "sensitivity_tests": int(len(tests) - len(primary_tests)),
            "gate_positive_signals": gate_signals,
            "robust_positive_signals": robust_signals,
            "sensitivity_conflict_signals": conflict_signals,
            "interaction_rows": int(len(interactions)),
        },
    }
    audit_path = temporary / "audit.json"
    with audit_path.open("w", encoding="utf-8") as stream:
        json.dump(audit, stream, ensure_ascii=False, indent=2, sort_keys=True)
    os.chmod(audit_path, 0o600)
    audit_sha = sha256(audit_path)

    manifest = {
        "mode": "theme_joint_diagnosis_v1_report",
        "status": "complete",
        "start_date": start_date,
        "end_date": end_date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "git_commit": commit,
        "git_dirty": False,
        "frozen_commit": audit["frozen_commit"],
        "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
        "script_sha256": sha256(SCRIPT_PATH),
        "core": str(CORE_PATH.relative_to(PROJECT_ROOT)),
        "core_sha256": sha256(CORE_PATH),
        "core_feature_diagnosis": str(CORE_FD_PATH.relative_to(PROJECT_ROOT)),
        "core_feature_diagnosis_sha256": sha256(CORE_FD_PATH),
        "contract": str(CONTRACT_PATH.relative_to(PROJECT_ROOT)),
        "contract_sha256": sha256(CONTRACT_PATH),
        "inputs": audit["inputs"],
        "outputs": written,
        "audit_sha256": audit_sha,
        "database_writes": 0,
        "transaction_read_only": "on",
    }
    manifest_path = temporary / "manifest.json"
    with manifest_path.open("w", encoding="utf-8") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2, sort_keys=True)
    os.chmod(manifest_path, 0o600)

    if output_dir.exists():
        raise RuntimeError(f"输出目录已存在: {output_dir}")
    temporary.rename(output_dir)

    counts = audit["counts"]
    print(f"theme_joint_diagnosis v1 dry-run 完成：{output_dir}")
    print(
        f"  sample={counts['sample_rows']}（L1={counts['sample_rows_by_layer']['L1']} "
        f"L2={counts['sample_rows_by_layer']['L2']} "
        f"L3={counts['sample_rows_by_layer']['L3']}）"
    )
    print(
        f"  diagnosis={counts['diagnosis_rows']} / level_a={counts['level_a']} "
        f"/ level_b={counts['level_b']} / none={counts['level_none']}"
    )
    print(
        f"  假设检验={counts['hypothesis_test_rows']}（主{counts['primary_tests']} "
        f"+ 敏感性{counts['sensitivity_tests']}）/ gate={counts['gate_positive_signals']} "
        f"/ robust={counts['robust_positive_signals']} "
        f"/ conflict={counts['sensitivity_conflict_signals']}"
    )
    print(
        f"  交互={counts['interaction_rows']} / 交易日={audit['window']['n_trading_days']}"
    )
    print("  数据库写入：0 行 / 纯离线（无 DB）")
    print(f"  manifest_sha256={sha256(output_dir / 'manifest.json')}")


if __name__ == "__main__":
    main()
