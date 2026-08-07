"""独立验收 kpl_concept_cons 回补 dry-run 落盘资产。

设计依据：docs/KPL_CONCEPT_CONS_BACKFILL_DESIGN.md §7.1。本脚本只读、无写库入口；
从 raw CSV 逐行复算哈希与代码后缀，不信任侧车与清单声明；工作树必须干净且当前提交
必须与冻结提交一致。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

import pandas as pd

from backfill_kpl_concept_cons_dry_run import (
    BUSINESS_KEY,
    CONCEPT_CODE_PATTERN,
    MAX_PAGES,
    PAGE_SIZE,
    SOURCE_ENDPOINT,
    SOURCE_FIELDS,
    TS_CODE_PATTERN,
    source_row_hash,
)
from limit_list_d_publication import sha256
from runtime import PROJECT_ROOT


SCRIPT_PATH = Path(__file__).resolve()
BACKFILL_PATH = PROJECT_ROOT / "scripts" / "backfill_kpl_concept_cons_dry_run.py"
EXPECTED_MODE = "kpl_concept_cons_backfill_dry_run"
HOT_NUM_PATTERN = re.compile(r"^\d+$")
SUMMARY_COLUMNS = [
    "trade_date", "rows", "unique_keys", "pages", "empty",
    "request_count", "file", "file_sha256",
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


def expected_request_parameters(trade_date: str) -> dict[str, Any]:
    return {
        "trade_date": trade_date,
        "limit": PAGE_SIZE,
        "max_pages": MAX_PAGES,
        "fields": SOURCE_FIELDS,
    }


def request_parameters_sha256(parameters: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(
            parameters,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def verify_environment(manifest: dict[str, Any]) -> str:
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
    frozen = manifest.get("git_commit")
    if not frozen or manifest.get("git_dirty") is not False:
        raise RuntimeError("dry-run 冻结提交或 git_dirty 标记不合规")
    exists = subprocess.run(
        ["git", "cat-file", "-e", f"{frozen}^{{commit}}"],
        cwd=PROJECT_ROOT, capture_output=True,
    )
    if exists.returncode != 0:
        raise RuntimeError(f"dry-run 冻结提交 {frozen} 不存在于仓库")
    frozen_blob = subprocess.run(
        ["git", "show", f"{frozen}:{BACKFILL_PATH.relative_to(PROJECT_ROOT)}"],
        cwd=PROJECT_ROOT, capture_output=True,
    )
    if frozen_blob.returncode != 0:
        raise RuntimeError("冻结提交中缺少回补工具脚本")
    if hashlib.sha256(frozen_blob.stdout).hexdigest() != manifest.get("script_sha256"):
        raise RuntimeError("冻结提交中的回补工具脚本哈希与清单不一致")
    if sha256(BACKFILL_PATH) != manifest.get("script_sha256"):
        raise RuntimeError("回补工具脚本 SHA-256 与清单不一致")
    return frozen


def verify_partition(
    partition_dir: Path, metadata: dict[str, Any],
) -> tuple[int, int]:
    trade_date = str(metadata["trade_date"])
    data_path = partition_dir / metadata["file"]
    if not data_path.is_file():
        raise RuntimeError(f"分区数据文件不存在: {data_path}")
    require_mode(data_path, 0o600)
    if sha256(data_path) != metadata["file_sha256"]:
        raise RuntimeError(f"分区文件哈希不一致: {data_path}")
    if int(metadata["database_rows_modified"]) != 0:
        raise RuntimeError(f"分区声称存在数据库写入: {trade_date}")
    if metadata["request_parameters"] != expected_request_parameters(trade_date):
        raise RuntimeError(f"分区请求参数与冻结契约不一致: {trade_date}")
    if metadata["request_parameters_sha256"] != request_parameters_sha256(
        metadata["request_parameters"]
    ):
        raise RuntimeError(f"分区请求参数哈希不一致: {trade_date}")
    if int(metadata["duplicate_keys"]) != 0:
        raise RuntimeError(f"分区元数据报告重复键: {trade_date}")

    frame = pd.read_csv(data_path, dtype=str, keep_default_na=False)
    expected_columns = SOURCE_FIELDS + ["source_row_hash"]
    if frame.columns.tolist() != expected_columns:
        raise RuntimeError(f"分区文件字段不一致: {data_path}")
    if len(frame) != int(metadata["rows"]):
        raise RuntimeError(f"分区文件行数不一致: {data_path}")
    if bool(metadata["empty"]) != (len(frame) == 0):
        raise RuntimeError(f"分区 empty 标记不一致: {data_path}")
    if len(frame):
        if not frame["source_row_hash"].str.fullmatch(r"[0-9a-f]{64}").all():
            raise RuntimeError(f"分区文件存在非法行哈希: {data_path}")
        if not frame["source_row_hash"].equals(
            frame.apply(source_row_hash, axis=1)
        ):
            raise RuntimeError(f"分区文件源行哈希不一致: {data_path}")
        if set(frame["trade_date"]) != {trade_date}:
            raise RuntimeError(f"分区文件包含其他日期: {data_path}")
        if not frame["ts_code"].str.fullmatch(CONCEPT_CODE_PATTERN.pattern).all():
            raise RuntimeError(f"分区文件存在非法概念代码: {data_path}")
        if not frame["con_code"].str.fullmatch(TS_CODE_PATTERN.pattern).all():
            raise RuntimeError(f"分区文件存在非法证券代码: {data_path}")
        if not frame["hot_num"].str.fullmatch(HOT_NUM_PATTERN.pattern).all():
            raise RuntimeError(f"分区文件 hot_num 非非负整数: {data_path}")

    pages = metadata["pages"]
    if not pages or pages[-1].get("complete") is not True:
        raise RuntimeError(f"分区页汇总缺少完整末页: {trade_date}")
    page_rows = sum(int(page["rows"]) for page in pages)
    if page_rows != len(frame):
        raise RuntimeError(f"分区页行数汇总不一致: {trade_date}")
    for index, page in enumerate(pages):
        if int(page["page"]) != index + 1:
            raise RuntimeError(f"分区页序号不连续: {trade_date}")
        if int(page["offset"]) != index * PAGE_SIZE:
            raise RuntimeError(f"分区页偏移不连续: {trade_date}")
        is_last = index == len(pages) - 1
        if page.get("capped") is not (not is_last):
            raise RuntimeError(f"分区页 capped 标记不一致: {trade_date}")
        if page.get("complete") is not is_last:
            raise RuntimeError(f"分区页 complete 标记不一致: {trade_date}")

    keys = {tuple(row) for row in frame[BUSINESS_KEY].itertuples(
        index=False, name=None
    )}
    if len(keys) != len(frame):
        raise RuntimeError(f"分区文件业务键重复: {data_path}")
    if len(keys) != int(metadata["unique_keys"]):
        raise RuntimeError(f"分区元数据唯一键计数不一致: {data_path}")
    ordered_keys = list(frame[BUSINESS_KEY].itertuples(index=False, name=None))
    if ordered_keys != sorted(ordered_keys):
        raise RuntimeError(f"分区文件业务键未按冻结顺序排列: {data_path}")
    return len(frame), len(keys)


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
    if (
        manifest.get("schema_version") != 1
        or manifest.get("mode") != EXPECTED_MODE
        or manifest.get("status") != "complete"
        or manifest.get("error") is not None
    ):
        raise RuntimeError("manifest 身份、状态或错误标记不合规")
    if (
        manifest.get("source_endpoint") != SOURCE_ENDPOINT
        or manifest.get("page_size") != PAGE_SIZE
        or manifest.get("max_pages") != MAX_PAGES
        or manifest.get("source_fields") != SOURCE_FIELDS
        or manifest.get("business_key") != BUSINESS_KEY
    ):
        raise RuntimeError("manifest 冻结契约与当前代码不一致")
    if check_environment:
        frozen_commit = verify_environment(manifest)
    else:
        frozen_commit = manifest.get("git_commit")

    database = manifest.get("database") or {}
    if (
        database.get("transaction_read_only") != "on"
        or int(manifest.get("database_rows_modified", -1)) != 0
    ):
        raise RuntimeError("只读/零写入边界声明不合规")

    run_config = read_json(run_dir / "run.json")
    for field in (
        "run_id", "mode", "source_endpoint", "start_date", "end_date",
        "page_size", "max_pages", "source_fields", "business_key",
        "git_commit", "script_sha256", "history_quality",
    ):
        if run_config.get(field) != manifest.get(field):
            raise RuntimeError(f"run.json 与 manifest 的 {field} 不一致")

    summary_path = run_dir / manifest["summary_csv"]
    require_mode(summary_path, 0o600)
    if sha256(summary_path) != manifest.get("summary_sha256"):
        raise RuntimeError("summary.csv SHA-256 与 manifest 不一致")
    summary = pd.read_csv(summary_path, dtype=str, keep_default_na=False)
    if summary.columns.tolist() != SUMMARY_COLUMNS:
        raise RuntimeError("summary.csv 字段契约不匹配")
    if summary["trade_date"].tolist() != sorted(summary["trade_date"].tolist()):
        raise RuntimeError("summary.csv 日期乱序或重复")

    partition_dir = run_dir / manifest["partitions_directory"]
    if not partition_dir.is_dir():
        raise RuntimeError(f"分区目录不存在: {partition_dir}")
    require_mode(partition_dir, 0o700)

    total_rows = 0
    total_keys = 0
    empty_count = 0
    request_count_total = 0
    metadatas: list[dict[str, Any]] = []
    for row in summary.to_dict("records"):
        trade_date = str(row["trade_date"])
        metadata_path = partition_dir / f"{trade_date}.json"
        if not metadata_path.is_file():
            raise RuntimeError(f"分区侧车不存在: {metadata_path}")
        require_mode(metadata_path, 0o600)
        metadata = read_json(metadata_path)
        if str(metadata["trade_date"]) != trade_date:
            raise RuntimeError(f"侧车日期与 summary 不一致: {trade_date}")
        if metadata["file"] != row["file"]:
            raise RuntimeError(f"summary 文件名与侧车不一致: {trade_date}")
        rows, keys = verify_partition(partition_dir, metadata)
        if str(row["file_sha256"]) != sha256(partition_dir / metadata["file"]):
            raise RuntimeError(f"summary 文件哈希与分区文件不一致: {trade_date}")
        if int(row["rows"]) != rows or int(row["unique_keys"]) != keys:
            raise RuntimeError(f"summary 行数/键数与复算不一致: {trade_date}")
        if int(row["pages"]) != len(metadata["pages"]):
            raise RuntimeError(f"summary 页数与侧车不一致: {trade_date}")
        if (str(row["empty"]) == "True") != bool(metadata["empty"]):
            raise RuntimeError(f"summary empty 与侧车不一致: {trade_date}")
        if int(row["request_count"]) != int(metadata["request_count"]):
            raise RuntimeError(f"summary 请求数与侧车不一致: {trade_date}")
        total_rows += rows
        total_keys += keys
        empty_count += int(bool(metadata["empty"]))
        request_count_total += int(metadata["request_count"])
        metadatas.append(metadata)

    dates = sorted(str(item["trade_date"]) for item in metadatas)
    if len(dates) != len(set(dates)):
        raise RuntimeError("分区日期重复")
    if int(manifest["trade_dates_total"]) != len(dates):
        raise RuntimeError("manifest 总交易日数不一致")
    if int(manifest["trade_dates_completed"]) != len(dates):
        raise RuntimeError("manifest 已完成交易日数不一致")
    if int(manifest["trade_dates_remaining"]) != 0:
        raise RuntimeError("manifest 状态为 complete 但仍有剩余交易日")
    if manifest.get("next_trade_date") is not None:
        raise RuntimeError("manifest 状态为 complete 但 next_trade_date 非空")
    if dates and (
        str(manifest.get("completed_min_date")) != dates[0]
        or str(manifest.get("completed_max_date")) != dates[-1]
    ):
        raise RuntimeError("manifest 完成日期边界不一致")
    if int(manifest["rows"]) != total_rows:
        raise RuntimeError("manifest 全量行数不一致")
    if int(manifest["unique_keys"]) != total_keys:
        raise RuntimeError("manifest 全量唯一键不一致")
    if int(manifest["empty_partition_count"]) != empty_count:
        raise RuntimeError("manifest 空分区计数不一致")
    if int(manifest["partition_request_count_total"]) != request_count_total:
        raise RuntimeError("manifest 分区请求总数不一致")
    session_count = sum(
        int(session.get("request_count", 0)) for session in manifest["sessions"]
    )
    if session_count != int(manifest["request_count_total"]):
        raise RuntimeError("manifest 会话请求总数不一致")

    return {
        "frozen_commit": frozen_commit,
        "trade_dates": len(dates),
        "rows": total_rows,
        "unique_keys": total_keys,
        "empty_partition_count": empty_count,
        "request_count_total": request_count_total,
        "manifest_sha256": sha256(manifest_path),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="独立复核 kpl_concept_cons 回补 dry-run 落盘资产；只读且无写库入口"
    )
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    result = verify_run_dir(args.run_dir)
    print("kpl_concept_cons 回补 dry-run 独立验收通过")
    current = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    print(
        f"  冻结提交={result['frozen_commit']} / 当前提交={current}"
    )
    print(
        f"  trade_dates={result['trade_dates']} / rows={result['rows']} / "
        f"unique_keys={result['unique_keys']} / empty={result['empty_partition_count']}"
    )
    print(f"  requests={result['request_count_total']} / db_writes=0")
    print(f"  manifest_sha256={result['manifest_sha256']}")
    print("  CSV 逐行哈希=全部通过 / 代码后缀与 hot_num=全部通过 / 数据库写入=0")


if __name__ == "__main__":
    main()
