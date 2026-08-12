"""只读生成 v1.4 信号侧单特征可预测性诊断本地研究资产（过滤后母样本重跑）。

设计依据：docs/FEATURE_DIAGNOSIS_V1_4_DESIGN.md 与 schemas/feature_diagnosis_v1_4.json。
本工具没有 --apply，不写数据库，不接入 run_daily.py；输入为 walk-forward v1.4 已验收
报告的 pool_survey.csv.gz（冻结绑定：报告提交 d8aac16、报告清单 SHA-256 3eb579d2...、
pool_survey SHA-256 c3d470ce...），只向 reports/ 写本地研究 CSV。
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
from feature_diagnosis import (
    diagnose_all,
    hash_series,
)


SCRIPT_PATH = Path(__file__).resolve()
CORE_PATH = PROJECT_ROOT / "scripts" / "feature_diagnosis.py"
CONTRACT_PATH = PROJECT_ROOT / "schemas" / "feature_diagnosis_v1_4.json"
EXPECTED_INPUT_MODE = "walk_forward_v1_4_report"
INPUT_REPORT_DEFAULT = (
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


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        contract = json.load(stream)
    if contract.get("schema_version") != 1:
        raise RuntimeError("feature_diagnosis 契约版本不是 1")
    return contract


def check_input_report(value: str, contract: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    report_dir = (PROJECT_ROOT / value).resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if report_dir.parent != reports_root or not report_dir.is_dir():
        raise RuntimeError(f"输入报告目录必须是 reports/ 下的直接子目录: {value}")
    manifest_path = report_dir / "manifest.json"
    if not manifest_path.exists():
        raise RuntimeError(f"输入报告缺少 manifest.json: {report_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    binding = contract["frozen_binding"]
    if manifest.get("mode") != EXPECTED_INPUT_MODE:
        raise RuntimeError(
            f"输入报告模式 {manifest.get('mode')} != {EXPECTED_INPUT_MODE}"
        )
    if str(manifest.get("git_commit")) != binding["input_report_commit"]:
        raise RuntimeError(
            "输入报告提交与冻结契约不一致: "
            f"{manifest.get('git_commit')} != {binding['input_report_commit']}"
        )
    if sha256(manifest_path) != binding["input_report_manifest_sha256"]:
        raise RuntimeError("输入报告清单 SHA-256 与冻结契约不一致")
    record = manifest.get("outputs", {}).get("pool_survey.csv.gz")
    if record is None:
        raise RuntimeError("输入报告缺少 pool_survey.csv.gz 记录")
    pool_path = report_dir / "pool_survey.csv.gz"
    if not pool_path.is_file():
        raise RuntimeError(f"输入报告缺少文件: {pool_path}")
    actual = sha256(pool_path)
    if actual != binding["input_pool_survey_sha256"]:
        raise RuntimeError(
            "pool_survey.csv.gz SHA-256 与冻结契约不一致: "
            f"{actual} != {binding['input_pool_survey_sha256']}"
        )
    if actual != record.get("sha256"):
        raise RuntimeError("pool_survey.csv.gz 哈希与输入报告清单不一致")
    return report_dir, manifest


def read_pool_survey(path: Path) -> pd.DataFrame:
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
    out.to_csv(path, index=False, compression="gzip")
    unique = int(len(out.drop_duplicates(spec["grain"])))
    return int(len(out)), unique


def main() -> None:
    parser = argparse.ArgumentParser(
        description="只读生成 v1.4 单特征可预测性诊断资产（过滤后母样本）；没有写库入口"
    )
    parser.add_argument("--input-report", default=INPUT_REPORT_DEFAULT)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()

    commit, dirty = git_state()
    if dirty:
        raise RuntimeError("工作树不干净，拒绝生成不可复现的诊断报告")
    contract = load_contract()
    report_dir, report_manifest = check_input_report(
        args.input_report, contract
    )
    pool = read_pool_survey(report_dir / "pool_survey.csv.gz")

    eligible = pool[pool["excluded"] == "False"]
    ret = pd.to_numeric(eligible["mother_net_return"], errors="coerce")
    mother_sample = int(ret.notna().sum())
    ic_frame, bucket_frame, window_frame = diagnose_all(pool, contract)

    start_date = str(pool["trade_date"].min())
    end_date = str(pool["trade_date"].max())
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = args.output_dir or (
        PROJECT_ROOT / "reports"
        / f"feature_diagnosis_v1_4_{start_date}_{end_date}_{commit[:12]}_{stamp}"
    )
    temporary = Path(tempfile.mkdtemp(
        prefix=".feature_diagnosis_v1_4_", dir=PROJECT_ROOT / "reports"
    ))
    os.chmod(temporary, 0o700)

    written: dict[str, dict[str, Any]] = {}
    for filename, output_name in (
        ("feature_ic.csv.gz", "feature_ic"),
        ("feature_buckets.csv.gz", "feature_buckets"),
        ("window_ic.csv.gz", "window_ic"),
    ):
        frame = {
            "feature_ic": ic_frame,
            "feature_buckets": bucket_frame,
            "window_ic": window_frame,
        }[output_name]
        path = temporary / filename
        rows, unique = write_csv_gz(path, frame, contract["outputs"][output_name])
        os.chmod(path, 0o600)
        written[filename] = {
            "rows": rows, "unique_business_keys": unique,
            "sha256": sha256(path),
        }

    level_counts = ic_frame["level"].value_counts().to_dict()
    audit = {
        "mode": "feature_diagnosis_v1_4_report",
        "frozen_commit": contract["frozen_binding"]["candidate_builder_commit"],
        "current_commit": commit,
        "git_dirty": False,
        "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
        "script_sha256": sha256(SCRIPT_PATH),
        "core": str(CORE_PATH.relative_to(PROJECT_ROOT)),
        "core_sha256": sha256(CORE_PATH),
        "contract": str(CONTRACT_PATH.relative_to(PROJECT_ROOT)),
        "contract_sha256": sha256(CONTRACT_PATH),
        "input_report": str(report_dir.relative_to(PROJECT_ROOT)),
        "input_report_manifest_sha256": sha256(report_dir / "manifest.json"),
        "input_pool_survey_sha256": sha256(report_dir / "pool_survey.csv.gz"),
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
            "n_trading_days": len(eligible["trade_date"].unique()),
            "length_trading_days": contract["window"]["length_trading_days"],
            "step_trading_days": contract["window"]["step_trading_days"],
        },
        "counts": {
            "pool_rows": int(len(pool)),
            "eligible": int(len(eligible)),
            "mother_sample": mother_sample,
            "features": int(len(ic_frame)),
            "level_a": int(level_counts.get("a", 0)),
            "level_b": int(level_counts.get("b", 0)),
            "level_none": int(level_counts.get("none", 0)),
            "buckets": int(len(bucket_frame)),
            "window_ic_rows": int(len(window_frame)),
        },
    }
    audit_path = temporary / "audit.json"
    with audit_path.open("w", encoding="utf-8") as stream:
        json.dump(audit, stream, ensure_ascii=False, indent=2, sort_keys=True)
    os.chmod(audit_path, 0o600)
    audit_sha = sha256(audit_path)

    manifest = {
        "mode": "feature_diagnosis_v1_4_report",
        "status": "complete",
        "start_date": start_date,
        "end_date": end_date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "git_commit": commit,
        "git_dirty": False,
        "frozen_commit": contract["frozen_binding"]["candidate_builder_commit"],
        "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
        "script_sha256": sha256(SCRIPT_PATH),
        "core": str(CORE_PATH.relative_to(PROJECT_ROOT)),
        "core_sha256": sha256(CORE_PATH),
        "contract": str(CONTRACT_PATH.relative_to(PROJECT_ROOT)),
        "contract_sha256": sha256(CONTRACT_PATH),
        "inputs": {
            "input_report": str(report_dir.relative_to(PROJECT_ROOT)),
            "input_report_manifest_sha256": sha256(report_dir / "manifest.json"),
            "input_pool_survey_sha256": sha256(report_dir / "pool_survey.csv.gz"),
        },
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
    print(f"feature_diagnosis v1.4 dry-run 完成：{output_dir}")
    print(
        f"  pool={audit['counts']['pool_rows']} / eligible="
        f"{audit['counts']['eligible']} / mother_sample="
        f"{audit['counts']['mother_sample']}"
    )
    print(
        f"  features={audit['counts']['features']} "
        f"/ level_a={audit['counts']['level_a']} "
        f"/ level_b={audit['counts']['level_b']} "
        f"/ level_none={audit['counts']['level_none']}"
    )
    print(
        f"  trade_dates={audit['window']['n_trading_days']} "
        f"/ buckets={audit['counts']['buckets']} "
        f"/ window_ic={audit['counts']['window_ic_rows']}"
    )
    print("  数据库写入：0 行 / 无数据库连接（只读本地资产）")
    print(f"  manifest_sha256={sha256(output_dir / 'manifest.json')}")


if __name__ == "__main__":
    main()
