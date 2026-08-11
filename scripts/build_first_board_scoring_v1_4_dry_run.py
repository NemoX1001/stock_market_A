"""只读生成 v1.4 首板评分（风险过滤 + 中性截断）候选层本地研究资产。

设计依据：docs/FIRST_BOARD_SCORING_V1_4_DESIGN.md 与
schemas/first_board_scoring_v1_4.json。本工具没有 --apply，不写数据库，不接入
run_daily.py；输入为 v1 候选冻结产物（提交 449f626）的 candidates.csv.gz
（契约 frozen_binding 绑定提交 + manifest SHA-256 + candidates SHA-256），只向
reports/ 写本地研究 CSV。要求工作树干净并绑定冻结提交与脚本/契约哈希。
"""

from __future__ import annotations

import argparse
import gzip
import json
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from first_board_scoring_v1_4 import (
    CONTRACT_PATH,
    build_candidates,
    load_contract,
)
from limit_list_d_publication import sha256
from runtime import PROJECT_ROOT


SCRIPT_PATH = Path(__file__).resolve()
MODULE_PATH = PROJECT_ROOT / "scripts" / "first_board_scoring_v1_4.py"
EXPECTED_INPUT_MODE = "first_board_scoring_v1_dry_run"
INPUT_DIR_DEFAULT = (
    "reports/first_board_scoring_dry_run_20250116_20260728_449f6263e354_20260809_185219"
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


def check_input_dir(
    value: str, contract: dict[str, Any]
) -> tuple[Path, dict[str, Any]]:
    binding = contract["frozen_binding"]
    input_dir = (PROJECT_ROOT / value).resolve()
    if input_dir.parent != (PROJECT_ROOT / "reports").resolve():
        raise RuntimeError("输入目录必须是 reports/ 下的直接子目录")
    manifest_path = input_dir / "manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError(f"输入目录缺少 manifest.json: {input_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("mode") != EXPECTED_INPUT_MODE:
        raise RuntimeError(
            f"输入报告模式不合规: {manifest.get('mode')} != {EXPECTED_INPUT_MODE}"
        )
    if str(manifest.get("git_commit")) != binding["input_report_commit"]:
        raise RuntimeError(
            "输入报告提交与契约 frozen_binding 不一致: "
            f"{manifest.get('git_commit')} != {binding['input_report_commit']}"
        )
    if sha256(manifest_path) != binding["input_report_manifest_sha256"]:
        raise RuntimeError("输入报告 manifest SHA-256 与契约不一致")
    candidates_path = input_dir / "candidates.csv.gz"
    if not candidates_path.is_file():
        raise RuntimeError("输入报告缺少 candidates.csv.gz")
    if sha256(candidates_path) != binding["input_candidates_sha256"]:
        raise RuntimeError("输入 candidates.csv.gz SHA-256 与契约不一致")
    return input_dir, manifest


def read_candidates(path: Path) -> pd.DataFrame:
    return pd.read_csv(
        gzip.open(path, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="只读生成 v1.4 首板评分候选层 dry-run（无 --apply、不写库）"
    )
    parser.add_argument(
        "--input-dir", default=INPUT_DIR_DEFAULT,
        help="v1 候选冻结产物目录（reports/ 下相对路径）",
    )
    args = parser.parse_args()

    contract = load_contract()
    commit, dirty = git_state()
    if dirty:
        raise RuntimeError("工作树不干净，拒绝生成冻结资产")

    input_dir, input_manifest = check_input_dir(args.input_dir, contract)
    input_frame = read_candidates(input_dir / "candidates.csv.gz")
    candidates, counts = build_candidates(input_frame, contract)

    start_date = str(input_manifest["start_date"])
    end_date = str(input_manifest["end_date"])
    eligible = candidates[~candidates["excluded"]]
    trade_dates = int(eligible["trade_date"].nunique())
    all_dates = set(candidates["trade_date"].unique())
    empty_trade_dates = len(all_dates - set(eligible["trade_date"].unique()))
    top2_rows = int(candidates["is_top2"].sum())

    audit = {
        "mode": "first_board_scoring_v1_4_report",
        "frozen_commit": str(contract["frozen_binding"]["input_report_commit"]),
        "current_commit": commit,
        "git_dirty": False,
        "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
        "script_sha256": sha256(SCRIPT_PATH),
        "core": str(MODULE_PATH.relative_to(PROJECT_ROOT)),
        "core_sha256": sha256(MODULE_PATH),
        "contract": str(CONTRACT_PATH.relative_to(PROJECT_ROOT)),
        "contract_sha256": sha256(CONTRACT_PATH),
        "input_report": str(input_dir.relative_to(PROJECT_ROOT)),
        "input_report_manifest_sha256": sha256(input_dir / "manifest.json"),
        "input_candidates_sha256": sha256(input_dir / "candidates.csv.gz"),
        "database": {
            "used": False, "actual_database": "none", "user": "none",
            "transaction_read_only": "on", "database_writes": 0,
        },
        "window": {
            "start_date": start_date, "end_date": end_date,
        },
        "counts": {
            "pool_rows": counts["pool_rows"],
            "eligible_v1": counts["eligible_v1"],
            "filter_overheat_rows": counts["filter_overheat_rows"],
            "filter_dispersion_rows": counts["filter_dispersion_rows"],
            "filtered_rows": counts["filtered_rows"],
            "eligible_final": counts["eligible_final"],
            "top2_rows": top2_rows,
            "trade_dates": trade_dates,
            "empty_trade_dates": empty_trade_dates,
        },
    }

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = PROJECT_ROOT / "reports" / (
        f"first_board_scoring_v1_4_dry_run_{start_date}_{end_date}_"
        f"{commit[:12]}_{stamp}"
    )
    temporary = Path(tempfile.mkdtemp(
        prefix=".first_board_scoring_v1_4_", dir=PROJECT_ROOT / "reports"
    ))
    os_umask_dir(temporary)

    columns = contract["outputs"]["candidates.csv.gz"]["output_columns"]
    candidates_path = temporary / "candidates.csv.gz"
    with gzip.open(candidates_path, "wt", encoding="utf-8", newline="") as stream:
        candidates[columns].to_csv(stream, index=False)
    os_chmod_600(candidates_path)
    written = {
        "candidates.csv.gz": {
            "rows": int(len(candidates)),
            "unique_business_keys": int(
                candidates[["trade_date", "ts_code"]].drop_duplicates().shape[0]
            ),
            "sha256": sha256(candidates_path),
        },
    }

    audit_path = temporary / "audit.json"
    audit_path.write_text(
        json.dumps(audit, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os_chmod_600(audit_path)
    audit_sha = sha256(audit_path)

    manifest = {
        "schema_version": 1,
        "mode": "first_board_scoring_v1_4_report",
        "status": "complete",
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "start_date": start_date,
        "end_date": end_date,
        "git_commit": commit,
        "git_dirty": False,
        "frozen_commit": audit["frozen_commit"],
        "contract": audit["contract"],
        "contract_sha256": audit["contract_sha256"],
        "script": audit["script"],
        "script_sha256": audit["script_sha256"],
        "module_sha256": audit["core_sha256"],
        "inputs": {
            "input_report": audit["input_report"],
            "input_report_manifest_sha256": audit["input_report_manifest_sha256"],
            "input_candidates_sha256": audit["input_candidates_sha256"],
        },
        "outputs": written,
        "audit_sha256": audit_sha,
        "database_writes": 0,
        "transaction_read_only": "on",
    }
    manifest_path = temporary / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os_chmod_600(manifest_path)

    if output_dir.exists():
        raise RuntimeError(f"输出目录已存在: {output_dir}")
    temporary.rename(output_dir)
    print(f"first_board_scoring v1.4 dry-run 完成：{output_dir}")
    print(
        f"  pool={counts['pool_rows']} / eligible_v1={counts['eligible_v1']} "
        f"/ 过滤={counts['filtered_rows']}（过热 {counts['filter_overheat_rows']}"
        f" / 分散 {counts['filter_dispersion_rows']}）"
    )
    print(
        f"  eligible_final={counts['eligible_final']} / top2={top2_rows} "
        f"/ 交易日={trade_dates} / 空仓日={empty_trade_dates}"
    )
    print("  数据库写入：0 行 / 无数据库连接（只读本地资产）")
    print(f"  manifest_sha256={sha256(output_dir / 'manifest.json')}")


def os_umask_dir(path: Path) -> None:
    import os
    os.chmod(path, 0o700)


def os_chmod_600(path: Path) -> None:
    import os
    os.chmod(path, 0o600)


if __name__ == "__main__":
    main()
