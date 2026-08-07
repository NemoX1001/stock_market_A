"""独立验收 stk_auction_research v1 dry-run 落盘资产。

设计依据：docs/STK_AUCTION_RESEARCH_V1.md。本脚本只读、无写库入口；从 gzip CSV
逐行复算行哈希、业务键与决策时点字段，不信任清单声明；工作树必须干净，且冻结提交下的
构建脚本/计算模块哈希与清单一致、当前脚本未漂移（以脚本哈希绑定，而非 HEAD 相等）。
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

import pandas as pd

from limit_list_d_publication import sha256
from runtime import PROJECT_ROOT
from stk_auction_research import (
    DECISION_VALUES,
    GAP_SIGN_NEGATIVE,
    GAP_SIGN_POSITIVE,
    GAP_SIGN_UNKNOWN,
    GAP_SIGN_ZERO,
    canonical_text,
    load_contract,
)


SCRIPT_PATH = Path(__file__).resolve()
BUILD_PATH = PROJECT_ROOT / "scripts" / "build_stk_auction_research_dry_run.py"
MODULE_PATH = PROJECT_ROOT / "scripts" / "stk_auction_research.py"
CONTRACT_PATH = PROJECT_ROOT / "schemas" / "stk_auction_research_v1.json"
EXPECTED_MODE = "stk_auction_research_v1_dry_run"
HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
CHUNK_SIZE = 200_000
SUMMARY_COLUMNS = ["file", "rows", "unique_business_keys"]
GAP_SIGNS = {GAP_SIGN_POSITIVE, GAP_SIGN_ZERO, GAP_SIGN_NEGATIVE, GAP_SIGN_UNKNOWN}

FILES = {
    "auction_stock_day.csv.gz": {
        "output_name": "auction_stock_day",
        "key_columns": ["trade_date", "ts_code"],
    },
    "auction_market_day.csv.gz": {
        "output_name": "auction_market_day",
        "key_columns": ["trade_date"],
    },
}

DECISION_CSV_VALUES = {
    field: ("true" if value is True else "false" if value is False else str(value))
    for field, value in DECISION_VALUES.items()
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
    for relative, expected, label in (
        ("scripts/build_stk_auction_research_dry_run.py",
         manifest.get("script_sha256"), "构建脚本"),
        ("scripts/stk_auction_research.py",
         manifest.get("module_sha256"), "计算模块"),
    ):
        blob = subprocess.run(
            ["git", "show", f"{frozen}:{relative}"],
            cwd=PROJECT_ROOT, capture_output=True,
        )
        if blob.returncode != 0:
            raise RuntimeError(f"冻结提交中缺少{label}")
        if hashlib.sha256(blob.stdout).hexdigest() != expected:
            raise RuntimeError(f"冻结提交中的{label}哈希与清单不一致")
        if sha256(PROJECT_ROOT / relative) != expected:
            raise RuntimeError(f"{label} SHA-256 与清单不一致")
    if sha256(CONTRACT_PATH) != manifest.get("contract_sha256"):
        raise RuntimeError("研究契约 SHA-256 与清单不一致")
    return frozen


def verify_file(run_dir: Path, record: dict[str, Any]) -> tuple[int, int, dict[str, int]]:
    filename = record["file"]
    if filename not in FILES:
        raise RuntimeError(f"manifest 包含未知产物文件: {filename}")
    spec = FILES[filename]
    path = run_dir / filename
    if not path.is_file():
        raise RuntimeError(f"产物文件不存在: {path}")
    require_mode(path, 0o600)
    if sha256(path) != record.get("sha256"):
        raise RuntimeError(f"产物文件哈希不一致: {path}")

    columns = load_contract(CONTRACT_PATH)["outputs"][spec["output_name"]][
        "output_columns"
    ]
    key_columns = spec["key_columns"]
    rows = 0
    keys: set[tuple[str, ...]] = set()
    dates: set[str] = set()
    per_date_symbol_count: dict[str, int] = {}
    hash_bad = 0
    decision_bad = 0
    invariant_bad = 0
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for chunk in pd.read_csv(
            stream, dtype=str, keep_default_na=False, chunksize=CHUNK_SIZE
        ):
            if chunk.columns.tolist() != columns:
                raise RuntimeError(f"产物文件字段不一致: {path}")
            rows += len(chunk)
            keys.update(zip(*(chunk[field] for field in key_columns)))
            dates.update(chunk["trade_date"].unique())
            if not chunk["row_hash"].str.fullmatch(HASH_PATTERN.pattern).all():
                raise RuntimeError(f"产物文件存在非法行哈希: {path}")
            recomputed = canonical_text(chunk, columns).map(
                lambda text: hashlib.sha256(text.encode("utf-8")).hexdigest()
            )
            hash_bad += int((recomputed != chunk["row_hash"]).sum())
            for field, expected in DECISION_CSV_VALUES.items():
                decision_bad += int((chunk[field] != expected).sum())
            if spec["output_name"] == "auction_stock_day":
                price = pd.to_numeric(chunk["price"], errors="coerce")
                pre_close = pd.to_numeric(chunk["pre_close"], errors="coerce")
                invalid = price.isna() | price.le(0) | pre_close.isna() | pre_close.le(0)
                invariant_bad += int(
                    (chunk["gap_pct"].eq("") != invalid).sum()
                )
                invariant_bad += int(
                    (~chunk["gap_sign"].isin(GAP_SIGNS)).sum()
                )
                invariant_bad += int(
                    (~chunk["amount_rank"].str.fullmatch(r"\d+")).sum()
                )
                day_max = chunk.groupby("trade_date")[
                    "auction_symbol_count"
                ].transform("max")
                invariant_bad += int(
                    (chunk["auction_symbol_count"] != day_max).sum()
                )
                for trade_date, count in chunk.groupby("trade_date")[
                    "auction_symbol_count"
                ].max().items():
                    previous = per_date_symbol_count.get(str(trade_date))
                    if previous is not None and previous != int(count):
                        raise RuntimeError(f"auction_symbol_count 跨块不一致: {trade_date}")
                    per_date_symbol_count[str(trade_date)] = int(count)
            elif spec["output_name"] == "auction_market_day":
                counts = chunk[
                    ["gap_positive_count", "gap_negative_count", "gap_zero_count"]
                ].astype(int)
                if (counts < 0).any().any():
                    raise RuntimeError(f"gap 计数为负: {path}")
                total = counts.sum(axis=1)
                ratio = pd.to_numeric(chunk["gap_positive_ratio"], errors="coerce")
                zero_total = total.eq(0)
                invariant_bad += int(
                    (chunk["gap_positive_ratio"].eq("") != zero_total).sum()
                )
                nonzero = ~zero_total
                if nonzero.any():
                    expected = (counts["gap_positive_count"][nonzero]
                                / total[nonzero]).round(6)
                    invariant_bad += int(
                        (ratio[nonzero] - expected).abs().gt(1e-9).sum()
                    )
                if ratio[~chunk["gap_positive_ratio"].eq("")].between(0, 1).all() is False:
                    invariant_bad += int(1)
                for trade_date, count in chunk[
                    ["trade_date", "symbol_count"]
                ].itertuples(index=False, name=None):
                    previous = per_date_symbol_count.get(str(trade_date))
                    if previous is not None and previous != int(count):
                        raise RuntimeError(f"symbol_count 跨块不一致: {trade_date}")
                    per_date_symbol_count[str(trade_date)] = int(count)
    if hash_bad:
        raise RuntimeError(f"逐行哈希不一致: {path}")
    if decision_bad:
        raise RuntimeError(f"决策时点字段不合规: {path}")
    if invariant_bad:
        raise RuntimeError(f"业务不变量不合规: {path}")
    if len(keys) != rows:
        raise RuntimeError(f"业务键重复: {path}")
    if rows != int(record["rows"]):
        raise RuntimeError(f"产物文件行数不一致: {path}")
    if len(keys) != int(record["unique_business_keys"]):
        raise RuntimeError(f"唯一业务键计数不一致: {path}")
    return rows, len(keys), per_date_symbol_count


def verify_manifest_self_hash(manifest_path: Path, manifest: dict[str, Any]) -> None:
    placeholder = dict(manifest)
    placeholder["manifest_sha256"] = ""
    canonical = (json.dumps(
        placeholder, ensure_ascii=False, indent=2
    ) + "\n").encode("utf-8")
    if hashlib.sha256(canonical).hexdigest() != manifest.get("manifest_sha256"):
        raise RuntimeError("manifest 自引用哈希不一致")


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
    if str(manifest.get("transaction_read_only")) != "on":
        raise RuntimeError("manifest 未声明只读事务")
    if manifest.get("decision_time_policy") != DECISION_VALUES:
        raise RuntimeError("manifest 决策时点策略与契约不一致")
    if check_environment:
        frozen_commit = verify_environment(manifest)
    else:
        frozen_commit = str(manifest.get("git_commit"))

    files = manifest.get("files")
    if not isinstance(files, list) or len(files) != len(FILES):
        raise RuntimeError("manifest 产物文件集合不完整")
    seen: set[str] = set()
    total_rows = 0
    total_keys = 0
    dates: set[str] = set()
    per_file: dict[str, tuple[int, int]] = {}
    symbol_counts: dict[str, dict[str, int]] = {}
    for record in files:
        filename = record.get("file")
        if not isinstance(filename, str) or filename in seen:
            raise RuntimeError("manifest 产物文件重复或缺失")
        seen.add(filename)
        rows, keys, per_date_counts = verify_file(run_dir, record)
        total_rows += rows
        total_keys += keys
        dates.update(per_date_counts)
        per_file[filename] = (rows, keys)
        symbol_counts[filename] = per_date_counts
    if set(per_file) != set(FILES):
        raise RuntimeError("manifest 产物文件集合与冻结契约不一致")

    stock_counts = symbol_counts.get("auction_stock_day.csv.gz", {})
    market_counts = symbol_counts.get("auction_market_day.csv.gz", {})
    if set(stock_counts) != set(market_counts):
        raise RuntimeError("两个产物文件的交易日集合不一致")
    for trade_date in stock_counts:
        if stock_counts[trade_date] != market_counts[trade_date]:
            raise RuntimeError(f"auction_symbol_count 与 market symbol_count 不一致: {trade_date}")

    summary_path = run_dir / "summary.csv"
    require_mode(summary_path, 0o600)
    summary = pd.read_csv(summary_path, dtype=str, keep_default_na=False)
    if summary.columns.tolist() != SUMMARY_COLUMNS or len(summary) != len(FILES):
        raise RuntimeError("summary 字段或行数不合规")
    summary_pairs = {
        (str(row.file), int(row.rows), int(row.unique_business_keys))
        for row in summary.itertuples(index=False)
    }
    if len(summary_pairs) != len(FILES):
        raise RuntimeError("summary 文件记录重复")
    for record in files:
        pair = (
            str(record["file"]), int(record["rows"]),
            int(record["unique_business_keys"]),
        )
        if pair not in summary_pairs:
            raise RuntimeError("summary 与 manifest 文件记录不一致")
        if per_file[record["file"]] != (int(record["rows"]),
                                        int(record["unique_business_keys"])):
            raise RuntimeError("manifest 与复算行数/键数不一致")

    audit_path = run_dir / "audit.json"
    require_mode(audit_path, 0o600)
    audit = read_json(audit_path)
    violations = (audit.get("availability_assert") or {}).get("violations") or {}
    if any(int(value) != 0 for value in violations.values()):
        raise RuntimeError("audit 输入表质量断言存在违规")

    ordered_dates = sorted(dates)
    if len(ordered_dates) != len(dates):
        raise RuntimeError("产物文件日期重复")
    start_date = str(manifest.get("start_date"))
    end_date = str(manifest.get("end_date"))
    if any(date < start_date or date > end_date for date in ordered_dates):
        raise RuntimeError("产物文件日期超出 manifest 声明区间")
    if ordered_dates and (
        ordered_dates[0] != start_date or ordered_dates[-1] != end_date
    ):
        raise RuntimeError("产物文件日期边界与 manifest 不一致")
    if int(manifest.get("source_counts", {}).get("raw_stk_auction", 0)) != total_keys - len(market_counts):
        raise RuntimeError("manifest 源行数与复算结果不一致")

    verify_manifest_self_hash(manifest_path, manifest)
    return {
        "frozen_commit": frozen_commit,
        "trade_dates": len(dates),
        "rows": total_rows,
        "unique_keys": total_keys,
        "manifest_sha256": manifest.get("manifest_sha256"),
        "per_file": per_file,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="独立复核 stk_auction_research v1 dry-run 落盘资产；只读且无写库入口"
    )
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    result = verify_run_dir(args.run_dir)
    print("stk_auction_research v1 dry-run 独立验收通过")
    current = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    print(
        f"  冻结提交={result['frozen_commit']} / 当前提交={current}"
    )
    print(
        f"  trade_dates={result['trade_dates']} / rows={result['rows']} / "
        f"unique_keys={result['unique_keys']}"
    )
    for filename, (rows, keys) in result["per_file"].items():
        print(f"  {filename}: rows={rows} / unique_keys={keys}")
    print(f"  manifest_sha256={result['manifest_sha256']}")
    print("  CSV 逐行哈希=全部通过 / 决策时点=全部通过 / 数据库写入=0")


if __name__ == "__main__":
    main()
