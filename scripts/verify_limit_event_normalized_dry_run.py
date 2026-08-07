"""Independently verify persisted limit_event_normalized v1 dry-run assets."""

from __future__ import annotations

import argparse
import hashlib
import json
import stat
import subprocess
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from limit_event_normalized import (
    CONTRACT_PATH,
    SOURCE_SQL_PATH,
    load_contract,
    verify_normalized_row_hash,
)
from limit_list_d_publication import sha256
from runtime import PROJECT_ROOT


SCRIPT_PATH = Path(__file__).resolve()
RUN_DAILY_PATH = PROJECT_ROOT / "run_daily.py"
NORMALIZER_PATH = PROJECT_ROOT / "scripts" / "limit_event_normalized.py"
BUILDER_PATH = PROJECT_ROOT / "scripts" / "build_limit_event_normalized_dry_run.py"
DAILY_COLUMNS = [
    "trade_date", "normalized_rows", "event_type_U", "event_type_D",
    "event_type_Z", "event_type_UNRESOLVED", "research_eligible_post_close",
    "source_gap", "event_conflict", "attribute_conflict",
    "zero_market_placeholder",
]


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


def bool_text(value: Any, field: str) -> bool:
    normalized = str(value).strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise RuntimeError(f"CSV 布尔字段 {field} 非 true/false: {value!r}")


def iter_csv(path: Path, columns: list[str], chunk_size: int) -> Iterable[pd.DataFrame]:
    for frame in pd.read_csv(
        path, dtype=str, keep_default_na=False, chunksize=chunk_size,
        compression="infer",
    ):
        if list(frame.columns) != columns:
            raise RuntimeError(f"CSV 字段契约不匹配: {path}")
        yield frame


def verify_normalized_csv(
    path: Path, contract: dict[str, Any], chunk_size: int = 10000
) -> tuple[Counter[str], dict[str, Counter[str]], list[str]]:
    counts: Counter[str] = Counter()
    daily: dict[str, Counter[str]] = defaultdict(Counter)
    expected_conflict_hashes: list[str] = []
    previous_key: tuple[str, str] | None = None
    for frame in iter_csv(path, contract["output_columns"], chunk_size):
        for row in frame.to_dict("records"):
            key = (row["trade_date"], row["ts_code"])
            if previous_key is not None and key <= previous_key:
                raise RuntimeError("normalized.csv.gz 业务键乱序或重复")
            previous_key = key
            if not verify_normalized_row_hash(row, contract):
                raise RuntimeError(f"规范化行哈希不一致: {key[0]} {key[1]}")
            counts["normalized_rows"] += 1
            counts[f"event_type_{row['event_type']}"] += 1
            counts[f"primary_source_{row['primary_source']}"] += 1
            counts[f"source_presence_{row['source_presence']}"] += 1
            day = daily[row["trade_date"]]
            day["normalized_rows"] += 1
            day[f"event_type_{row['event_type']}"] += 1
            for field in (
                "source_gap", "event_conflict", "attribute_conflict",
                "name_variant", "research_eligible_post_close",
                "pit_safe_historical_claim", "eligible_pre_open",
                "eligible_intraday", "ll_zero_market_placeholder",
                "ll_zero_time_sentinel", "ll_first_time_after_last_time",
            ):
                enabled = bool_text(row[field], field)
                counts[field] += int(enabled)
                if field in {
                    "source_gap", "event_conflict", "attribute_conflict",
                    "research_eligible_post_close", "ll_zero_market_placeholder",
                }:
                    day[field] += int(enabled)
            if (
                bool_text(row["source_gap"], "source_gap")
                or bool_text(row["event_conflict"], "event_conflict")
                or bool_text(row["attribute_conflict"], "attribute_conflict")
                or not bool_text(
                    row["research_eligible_post_close"],
                    "research_eligible_post_close",
                )
            ):
                expected_conflict_hashes.append(row["normalized_row_hash"])
    return counts, daily, expected_conflict_hashes


def verify_conflicts_csv(
    path: Path,
    contract: dict[str, Any],
    expected_hashes: list[str],
    chunk_size: int = 10000,
) -> int:
    actual_hashes: list[str] = []
    previous_key: tuple[str, str] | None = None
    for frame in iter_csv(path, contract["output_columns"], chunk_size):
        for row in frame.to_dict("records"):
            key = (row["trade_date"], row["ts_code"])
            if previous_key is not None and key <= previous_key:
                raise RuntimeError("conflicts.csv.gz 业务键乱序或重复")
            previous_key = key
            if not verify_normalized_row_hash(row, contract):
                raise RuntimeError(f"冲突报告行哈希不一致: {key[0]} {key[1]}")
            actual_hashes.append(row["normalized_row_hash"])
    if actual_hashes != expected_hashes:
        raise RuntimeError("冲突报告不是规范化文件按冲突规则得到的精确有序子集")
    return len(actual_hashes)


def verify_daily_csv(
    path: Path, expected: dict[str, Counter[str]], summary: dict[str, Any]
) -> int:
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    if list(frame.columns) != DAILY_COLUMNS:
        raise RuntimeError("daily_summary.csv 字段契约不匹配")
    dates = frame["trade_date"].tolist()
    if dates != sorted(dates) or len(dates) != len(set(dates)):
        raise RuntimeError("daily_summary.csv 日期乱序或重复")
    if dates != sorted(expected):
        raise RuntimeError("daily_summary.csv 日期集合与规范化事实不一致")
    mapping = {
        "zero_market_placeholder": "ll_zero_market_placeholder",
    }
    for row in frame.to_dict("records"):
        day = expected[row["trade_date"]]
        for column in DAILY_COLUMNS[1:]:
            expected_key = mapping.get(column, column)
            if int(row[column]) != int(day[expected_key]):
                raise RuntimeError(
                    f"daily_summary.csv 汇总不一致: {row['trade_date']} {column}"
                )
    if len(frame) != int(summary["trade_dates"]):
        raise RuntimeError("daily_summary.csv 日期数与 summary.json 不一致")
    return len(frame)


def verify_environment(manifest: dict[str, Any]) -> str:
    dirty = subprocess.run(
        ["git", "status", "--porcelain"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    if dirty:
        raise RuntimeError("工作树不干净，拒绝执行冻结资产验收")
    frozen = manifest.get("git_commit")
    if not frozen or manifest.get("git_dirty") is not False:
        raise RuntimeError("dry-run 冻结提交或 git_dirty 标记不合规")
    exists = subprocess.run(
        ["git", "cat-file", "-e", f"{frozen}^{{commit}}"],
        cwd=PROJECT_ROOT, capture_output=True,
    )
    if exists.returncode != 0:
        raise RuntimeError(f"dry-run 冻结提交 {frozen} 不存在于仓库")
    bindings = {
        "contract_sha256": CONTRACT_PATH,
        "source_sql_sha256": SOURCE_SQL_PATH,
        "script_sha256": BUILDER_PATH,
        "normalizer_sha256": NORMALIZER_PATH,
        "verifier_sha256": SCRIPT_PATH,
        "run_daily_sha256": RUN_DAILY_PATH,
    }
    for field, path in bindings.items():
        rel = path.relative_to(PROJECT_ROOT)
        blob = subprocess.run(
            ["git", "show", f"{frozen}:{rel}"],
            cwd=PROJECT_ROOT, capture_output=True,
        )
        if blob.returncode != 0:
            raise RuntimeError(f"冻结提交中缺少绑定资产: {rel}")
        if hashlib.sha256(blob.stdout).hexdigest() != manifest.get(field):
            raise RuntimeError(f"冻结提交中的绑定资产哈希与清单不一致: {field}")
        if field != "verifier_sha256" and sha256(path) != manifest.get(field):
            raise RuntimeError(f"当前资产哈希与清单不一致（已漂移）: {field}")
    return frozen


def verify_artifact_dir(
    run_dir: Path, *, chunk_size: int = 10000, check_environment: bool = True
) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if run_dir.parent != reports_root or not run_dir.is_dir():
        raise RuntimeError("验收目录必须是 reports/ 下的直接子目录")
    require_mode(run_dir, 0o700)
    manifest_path = run_dir / "manifest.json"
    require_mode(manifest_path, 0o600)
    manifest = read_json(manifest_path)
    if (
        manifest.get("schema_version") != 1
        or manifest.get("mode") != "limit_event_normalized_v1_dry_run"
        or manifest.get("status") != "complete"
    ):
        raise RuntimeError("manifest 身份或状态不合规")
    if check_environment:
        verify_environment(manifest)
    if (
        manifest.get("transaction_read_only") != "on"
        or int(manifest.get("database_rows_modified", -1)) != 0
        or int(manifest.get("strategy_rows_modified", -1)) != 0
        or manifest.get("run_daily_modified") is not False
    ):
        raise RuntimeError("只读/零写入边界声明不合规")

    files: dict[str, Path] = {}
    for name, record in manifest["files"].items():
        path = run_dir / record["file"]
        if path.parent != run_dir or not path.is_file():
            raise RuntimeError(f"清单文件路径不合规: {name}")
        require_mode(path, 0o600)
        if sha256(path) != record["sha256"]:
            raise RuntimeError(f"文件 SHA-256 不一致: {name}")
        files[name] = path

    contract = load_contract()
    summary = read_json(files["summary"])
    if summary != manifest["summary"]:
        raise RuntimeError("summary.json 与 manifest 内嵌摘要不一致")
    counts, daily, conflict_hashes = verify_normalized_csv(
        files["normalized"], contract, chunk_size
    )
    conflict_rows = verify_conflicts_csv(
        files["conflicts"], contract, conflict_hashes, chunk_size
    )
    daily_rows = verify_daily_csv(files["daily_summary"], daily, summary)
    if dict(sorted(counts.items())) != summary["counts"]:
        raise RuntimeError("逐行复算全量计数与 summary.json 不一致")
    expected_rows = {
        "normalized": counts["normalized_rows"],
        "conflicts": conflict_rows,
        "daily_summary": daily_rows,
        "summary": 1,
    }
    for name, rows in expected_rows.items():
        if int(manifest["files"][name]["rows"]) != rows:
            raise RuntimeError(f"清单行数与复算不一致: {name}")
    if conflict_rows != int(summary["conflict_report_rows"]):
        raise RuntimeError("冲突报告行数与 summary.json 不一致")
    gate = summary["future_information_gate"]
    if int(gate["eligible_pre_open"]) or int(gate["eligible_intraday"]):
        raise RuntimeError("未来信息隔离失败：出现盘前或盘中合格历史行")
    return {
        "normalized_rows": counts["normalized_rows"],
        "conflict_rows": conflict_rows,
        "trade_dates": daily_rows,
        "manifest_sha256": sha256(manifest_path),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="独立复核 limit_event_normalized v1 落盘资产；只读且无写库入口"
    )
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--chunk-size", type=int, default=10000)
    args = parser.parse_args()
    if args.chunk_size < 100 or args.chunk_size > 100000:
        raise ValueError("chunk-size 必须在 100–100000 之间")
    result = verify_artifact_dir(args.run_dir, chunk_size=args.chunk_size)
    print("limit_event_normalized v1 独立验收通过")
    print(
        f"  normalized={result['normalized_rows']} / "
        f"conflicts={result['conflict_rows']} / trade_dates={result['trade_dates']}"
    )
    print(f"  manifest_sha256={result['manifest_sha256']}")
    print("  CSV 逐行哈希=全部通过 / 数据库写入=0 / 策略写入=0")


if __name__ == "__main__":
    main()
