"""独立验收 board_ladder v2 dry-run 落盘资产。

设计依据：docs/BOARD_LADDER_V2_DESIGN.md 与 schemas/board_ladder_v2.json。
本脚本只读、无写库入口；从 gzip CSV 逐行复算行哈希（复刻构建器 hash_series 的
内存值格式化规则）、业务键、分层与板高一致性、决策时点、排除原因、每层 top2 排名，
并从事件层独立重解析连板数交叉核对，不信任清单声明；工作树必须干净，且冻结提交下
的构建脚本/计算模块哈希与清单一致（以脚本哈希绑定，而非 HEAD 相等）。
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

from board_ladder_v2 import (
    board_streak_from_event,
    load_contract,
)
from limit_list_d_publication import sha256
from runtime import PROJECT_ROOT


SCRIPT_PATH = Path(__file__).resolve()
BUILD_PATH = PROJECT_ROOT / "scripts" / "build_board_ladder_v2_dry_run.py"
MODULE_PATH = PROJECT_ROOT / "scripts" / "board_ladder_v2.py"
CONTRACT_PATH = PROJECT_ROOT / "schemas" / "board_ladder_v2.json"
EXPECTED_MODE = "board_ladder_v2_report"
HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
CHUNK_SIZE = 100_000

FILES = {
    "candidates.csv.gz": {
        "output_name": "candidates",
        "key_columns": ["trade_date", "ts_code", "layer"],
    },
    "market_summary.csv.gz": {
        "output_name": "market_summary",
        "key_columns": ["trade_date"],
    },
}

BOOL_CSV_COLUMNS = (
    "event_conflict", "source_gap", "excluded", "is_top2",
    "max_is_top3_u_member", "theme_leader", "theme_diffusion_ge3",
)
KNOWN_EXCLUDE_REASONS = {
    "event_type_not_U", "board_streak_unparsed", "board_streak_below_1",
    "board_streak_gt_4", "not_research_eligible_post_close",
    "event_conflict", "source_gap", "not_main_board", "st_excluded",
    "listed_below_60_days", "amount_below_5_yi", "first_limit_time_unreliable",
    "one_word_board_open_instant",
}
MAIN_BOARD_PREFIXES = {"600", "601", "603", "605", "000", "001", "002"}
LAYER_STREAK_RANGE = {"L1": (1, 1), "L2": (2, 2), "L3": (3, 4)}


def read_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def require_mode(path: Path, expected: int) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode != expected:
        raise RuntimeError(f"文件权限不合规（期望 {expected:o}，实际 {mode:o}）: {path}")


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
        ("scripts/build_board_ladder_v2_dry_run.py",
         manifest.get("script_sha256"), "构建脚本"),
        ("scripts/board_ladder_v2.py",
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


def rebuild_row_hash(frame: pd.DataFrame, columns: list[str]) -> pd.Series:
    """从 CSV 字符串帧重建构建器内存 fmt 文本并复算 row_hash。

    复刻 build_board_ladder_v2_dry_run.hash_series：内存值经 fmt 后以 "|"
    连接并 sha256。CSV 读回文本与内存值的差异在此归一化：
    - 数值文本按 %.10g 格式化；
    - bool 列（含 max_is_top3_u_member/theme_leader/theme_diffusion_ge3）
      CSV 为 "True"/"False"，内存 fmt 为 "1"/"0"；
    - 字符串列（board_streak/layer/ts_code 等）按原文。
    """
    out = frame[columns].copy()
    for column in BOOL_CSV_COLUMNS:
        if column in out:
            out[column] = out[column].replace({"True": "1", "False": "0"})
    for column in columns:
        if column in BOOL_CSV_COLUMNS:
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


def _to_float(value: str) -> float | None:
    if value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def check_candidate_invariants(frame: pd.DataFrame, contract: dict[str, Any]) -> int:
    """候选不变量：分层/板高一致性、决策时点、排除原因、合格行硬条件。"""
    bad = 0
    for _, row in frame.iterrows():
        layer = str(row["layer"])
        if layer not in LAYER_STREAK_RANGE:
            bad += 1
            continue
        streak = _to_float(str(row["board_streak"]))
        low, high = LAYER_STREAK_RANGE[layer]
        if streak is None or not (low <= streak <= high):
            bad += 1
            continue
        if str(row["decision_time_scope"]) != "post_close":
            bad += 1
        if str(row["auction_scope"]) != "post_close_only":
            bad += 1
        reasons = [part for part in str(row["exclude_reasons"]).split(";")
                   if part]
        if str(row["excluded"]) == "True":
            if not reasons:
                bad += 1
        else:
            if reasons:
                bad += 1
                continue
            # 合格行硬条件复核（CSV 可见维度；listed_days 依赖 stock_basic，
            # 由排除原因一致性间接覆盖）
            prefix = str(row["ts_code"])[:3]
            if prefix not in MAIN_BOARD_PREFIXES:
                bad += 1
            if "ST" in str(row["name"]).upper():
                bad += 1
            amount = _to_float(str(row["amount_yi"]))
            if amount is None or amount <= 5.0:
                bad += 1
            first_time = _to_float(str(row["ll_first_time"]))
            if first_time is None or first_time <= 94500.0:
                bad += 1
        unknown = set(reasons) - KNOWN_EXCLUDE_REASONS
        if unknown:
            bad += 1
    return bad


def check_per_day_top2(frame: pd.DataFrame, contract: dict[str, Any]) -> int:
    """每 (trade_date, layer) 的 top2/排名不变量：仅合格行参与，排名为组内
    1..k 的排列（k = 组内合格行数），is_top2 = 前 min(k, 2) 只；被排除行
    不允许有排名。"""
    bad = 0
    selection = contract["selection"]
    max_top = int(selection["max_candidates_per_day_per_layer"])
    eligible = frame[frame["excluded"] == "False"].copy()
    if eligible.empty:
        return 0
    for _, group in eligible.groupby(["trade_date", "layer"]):
        ranked = group["rank_in_day"].astype(str).tolist()
        try:
            ranks = sorted(int(value) for value in ranked)
        except ValueError:
            bad += 1
            continue
        expected = list(range(1, len(ranks) + 1))
        if ranks != expected:
            bad += 1
        top2_count = int((group["is_top2"] == "True").sum())
        if top2_count != min(len(ranks), max_top):
            bad += 1
    # 被排除行不允许有排名
    excluded = frame[frame["excluded"] == "True"]
    if (excluded["rank_in_day"].astype(str) != "").any():
        bad += 1
    return bad


def verify_streak_cross_check(
    run_dir: Path, candidates: pd.DataFrame, contract: dict[str, Any]
) -> int:
    """从事件层独立重解析连板数并与候选 CSV 逐行比对（板高是新前提的核心维度）。"""
    binding = contract["frozen_binding"]
    event_dir = (PROJECT_ROOT / binding["event_dir"]).resolve()
    normalized = event_dir / "normalized.csv.gz"
    if not normalized.is_file():
        raise RuntimeError("事件层 normalized.csv.gz 缺失，无法交叉核对")
    expected = {
        (str(row.trade_date), str(row.ts_code)): int(row.board_streak)
        for row in candidates.itertuples(index=False)
    }
    mismatches = 0
    found = 0
    with gzip.open(normalized, "rt", encoding="utf-8") as stream:
        for chunk in pd.read_csv(
            stream, chunksize=CHUNK_SIZE,
            usecols=["trade_date", "ts_code", "event_type",
                     "kpl_statuses_json", "ll_up_stat"],
            dtype={"trade_date": str},
        ):
            chunk = chunk[chunk["event_type"] == "U"]
            if chunk.empty:
                continue
            for row in chunk.itertuples(index=False):
                key = (str(row.trade_date), str(row.ts_code))
                if key not in expected:
                    continue
                found += 1
                actual = board_streak_from_event({
                    "kpl_statuses_json": row.kpl_statuses_json,
                    "ll_up_stat": row.ll_up_stat,
                })
                if actual is None or actual != expected[key]:
                    mismatches += 1
    if found != len(expected):
        raise RuntimeError(
            f"事件层交叉核对覆盖率不足：{found}/{len(expected)}"
        )
    return mismatches


def event_dates_in_window(
    contract: dict[str, Any], start_date: str, end_date: str,
) -> list[str]:
    """事件层在 [start_date, end_date] 窗口内的交易日（升序）。市场摘要按
    构建器口径只覆盖事件日，end-date 非交易日时被自然吸附。"""
    binding = contract["frozen_binding"]
    event_dir = (PROJECT_ROOT / binding["event_dir"]).resolve()
    normalized = event_dir / "normalized.csv.gz"
    if not normalized.is_file():
        raise RuntimeError("事件层 normalized.csv.gz 缺失，无法核对市场日期")
    dates: set[str] = set()
    with gzip.open(normalized, "rt", encoding="utf-8") as stream:
        for chunk in pd.read_csv(
            stream, chunksize=CHUNK_SIZE, usecols=["trade_date"],
            dtype={"trade_date": str},
        ):
            chunk = chunk[
                (chunk["trade_date"] >= start_date)
                & (chunk["trade_date"] <= end_date)
            ]
            if chunk.empty:
                continue
            dates.update(chunk["trade_date"].unique().tolist())
    if not dates:
        raise RuntimeError("事件层在窗口内无交易日")
    return sorted(dates)


def verify_market_metrics_cross_check(
    market_summary: pd.DataFrame, contract: dict[str, Any],
    start_date: str, end_date: str,
) -> int:
    """从事件层独立复算 D-1 首板数，与 market_summary 逐日核对（v2 修正口径：
    prev_first_board_count = 上一交易日 U 且 ll_limit_times==1 的事件代码数）。
    与构建器同口径：仅统计 [start_date, end_date] 窗口内日期。"""
    binding = contract["frozen_binding"]
    event_dir = (PROJECT_ROOT / binding["event_dir"]).resolve()
    normalized = event_dir / "normalized.csv.gz"
    if not normalized.is_file():
        raise RuntimeError("事件层 normalized.csv.gz 缺失，无法核对市场情绪")
    event_dates: set[str] = set()
    window_codes: dict[str, set[str]] = {}
    with gzip.open(normalized, "rt", encoding="utf-8") as stream:
        for chunk in pd.read_csv(
            stream, chunksize=CHUNK_SIZE,
            usecols=["trade_date", "ts_code", "event_type", "ll_limit_times"],
            dtype={"trade_date": str},
        ):
            chunk = chunk[
                (chunk["trade_date"] >= start_date)
                & (chunk["trade_date"] <= end_date)
            ]
            if chunk.empty:
                continue
            event_dates.update(
                chunk["trade_date"].astype(str).unique().tolist()
            )
            first = chunk[
                (chunk["event_type"] == "U")
                & (pd.to_numeric(chunk["ll_limit_times"],
                                 errors="coerce") == 1)
            ]
            for date, codes in first.groupby("trade_date")["ts_code"]:
                window_codes.setdefault(str(date), set()).update(codes)
    dates = sorted(event_dates)
    prev_by_date = {
        date: dates[index - 1]
        for index, date in enumerate(dates) if index > 0
    }
    mismatches = 0
    summary = market_summary.set_index("trade_date")
    for date in sorted(summary.index):
        prev = prev_by_date.get(str(date))
        want = len(window_codes.get(prev, set())) if prev else 0
        raw = summary.loc[str(date), "prev_first_board_count"]
        got = 0 if str(raw) == "" else int(float(raw))
        if got != want:
            mismatches += 1
    return mismatches


def verify_file(
    run_dir: Path, record: dict[str, Any], contract: dict[str, Any]
) -> tuple[int, int, set[str]]:
    filename = record["file"]
    path = run_dir / filename
    require_mode(path, 0o600)
    spec = FILES[filename]
    frame = pd.read_csv(
        gzip.open(path, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )
    columns = contract["outputs"][filename]["output_columns"]
    if frame.columns.tolist() != columns:
        raise RuntimeError(f"{filename} 列序与契约不一致")
    if int(len(frame)) != int(record["rows"]):
        raise RuntimeError(f"{filename} 行数与清单不一致")
    keys = frame[spec["key_columns"]]
    if int(keys.drop_duplicates().shape[0]) != int(len(frame)):
        raise RuntimeError(f"{filename} 业务键不唯一")
    if int(record["unique_business_keys"]) != int(len(frame)):
        raise RuntimeError(f"{filename} 清单唯一键数与复算不一致")
    rebuilt = rebuild_row_hash(frame, [c for c in columns if c != "row_hash"])
    if not (rebuilt == frame["row_hash"]).all():
        raise RuntimeError(f"{filename} 存在行哈希不一致")
    if not rebuilt.map(lambda value: bool(HASH_PATTERN.match(value))).all():
        raise RuntimeError(f"{filename} 行哈希格式不合规")
    dates = set(frame["trade_date"].astype(str))
    return len(frame), len(frame), dates


def verify_manifest_hash(manifest_path: Path, manifest: dict[str, Any]) -> str:
    actual = sha256(manifest_path)
    expected = manifest.get("manifest_sha256")
    if expected:
        if actual != expected:
            raise RuntimeError("manifest 自引用 SHA-256 不一致")
    return actual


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
    if int(manifest.get("database_rows_modified", -1)) != 0:
        raise RuntimeError("manifest 声明了数据库写入")
    if int(manifest.get("strategy_rows_modified", -1)) != 0:
        raise RuntimeError("manifest 声明了策略表写入")
    if manifest.get("run_daily_modified") is not False:
        raise RuntimeError("manifest 声明 run_daily 被修改")

    contract = load_contract(CONTRACT_PATH)
    if manifest.get("decision_time_policy") != contract["decision_time_policy"]:
        raise RuntimeError("manifest 决策时点策略与契约不一致")
    if check_environment:
        frozen_commit = verify_environment(manifest)
    else:
        frozen_commit = str(manifest.get("git_commit"))
    if not re.fullmatch(r"[0-9a-f]{40}", frozen_commit):
        raise RuntimeError("冻结提交格式不合规")

    files = manifest.get("files")
    if not isinstance(files, list) or len(files) != len(FILES):
        raise RuntimeError("manifest 产物文件集合不完整")
    seen: set[str] = set()
    total_rows = 0
    total_keys = 0
    dates: set[str] = set()
    per_file: dict[str, tuple[int, int]] = {}
    for record in files:
        filename = record.get("file")
        if not isinstance(filename, str) or filename in seen:
            raise RuntimeError("manifest 产物文件重复或缺失")
        seen.add(filename)
        rows, keys, file_dates = verify_file(run_dir, record, contract)
        total_rows += rows
        total_keys += keys
        dates.update(file_dates)
        per_file[filename] = (rows, keys)
    if set(per_file) != set(FILES):
        raise RuntimeError("manifest 产物文件集合与冻结契约不一致")

    candidates_path = run_dir / "candidates.csv.gz"
    candidates = pd.read_csv(
        gzip.open(candidates_path, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )
    invariant_bad = check_candidate_invariants(candidates, contract)
    if invariant_bad:
        raise RuntimeError("候选分层/板高/排除不变量不合规")
    top2_bad = check_per_day_top2(candidates, contract)
    if top2_bad:
        raise RuntimeError("每层每日 top2/排名不变量不合规")
    streak_mismatches = verify_streak_cross_check(
        run_dir, candidates, contract
    )
    if streak_mismatches:
        raise RuntimeError("候选 board_streak 与事件层独立重解析不一致")

    audit_path = run_dir / "audit.json"
    require_mode(audit_path, 0o600)
    audit = read_json(audit_path)
    expected_reason_counts = {
        str(reason): int(count) for reason, count in
        candidates["exclude_reasons"].str.split(";").explode()
        .replace("", pd.NA).dropna().value_counts().items()
    }
    if audit.get("exclude_reason_counts") != expected_reason_counts:
        raise RuntimeError("audit 排除原因计数与 CSV 不一致")
    counts = audit.get("counts") or {}
    eligible = int((candidates["excluded"] == "False").sum())
    top2 = int((candidates["is_top2"] == "True").sum())
    if int(counts.get("pool_rows", -1)) != len(candidates):
        raise RuntimeError("audit pool_rows 与 CSV 不一致")
    if int(counts.get("eligible_rows", -1)) != eligible:
        raise RuntimeError("audit eligible_rows 与 CSV 不一致")
    if int(counts.get("top2_rows", -1)) != top2:
        raise RuntimeError("audit top2_rows 与 CSV 不一致")
    layer_rows = counts.get("layer_rows") or {}
    for layer, expected_rows in (
        (layer, int((candidates["layer"] == layer).sum()))
        for layer in ("L1", "L2", "L3")
    ):
        if int(layer_rows.get(layer, -1)) != expected_rows:
            raise RuntimeError(f"audit layer_rows[{layer}] 与 CSV 不一致")

    market_path = run_dir / "market_summary.csv.gz"
    market_summary = pd.read_csv(
        gzip.open(market_path, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )
    market_dates = sorted(market_summary["trade_date"].unique())
    ordered_dates = sorted(dates)
    start_date = str(manifest.get("start_date"))
    end_date = str(manifest.get("end_date"))
    if any(date < start_date or date > end_date for date in ordered_dates):
        raise RuntimeError("产物文件日期超出 manifest 声明区间")
    if market_dates != event_dates_in_window(contract, start_date, end_date):
        raise RuntimeError("市场摘要日期集合与事件层不一致")
    if len(ordered_dates) != len(dates):
        raise RuntimeError("产物文件日期重复")
    trade_dates_count = int(counts.get("trade_dates", -1))
    empty_dates_count = int(counts.get("empty_trade_dates", -1))
    if trade_dates_count != len(set(candidates["trade_date"])):
        raise RuntimeError("audit 交易日数与候选 CSV 不一致")
    if trade_dates_count + empty_dates_count != len(market_dates):
        raise RuntimeError("audit 交易日数与市场摘要不一致")
    market_mismatches = verify_market_metrics_cross_check(
        market_summary, contract, start_date, end_date,
    )
    if market_mismatches:
        raise RuntimeError("市场摘要 prev_first_board_count 与事件层不一致")

    inputs = audit.get("inputs") or {}
    binding = contract["frozen_binding"]
    for dir_key in ("event_dir", "concept_dir", "auction_dir"):
        input_dir = inputs.get(dir_key)
        manifest_hash = inputs.get(f"{dir_key.split('_')[0]}_manifest_sha256")
        if not isinstance(input_dir, str) or not isinstance(manifest_hash, str):
            raise RuntimeError(f"audit 输入 {dir_key} 声明缺失")
        resolved = (PROJECT_ROOT / input_dir).resolve()
        if not str(resolved).startswith(str(PROJECT_ROOT.resolve())):
            raise RuntimeError(f"audit 输入 {dir_key} 超出项目目录")
        actual = sha256(resolved / "manifest.json")
        if actual != manifest_hash:
            raise RuntimeError(f"audit 输入 {dir_key} manifest 哈希不一致")
    for hash_key in (
        "event_normalized_sha256", "concept_day_sha256",
        "concept_stock_day_sha256", "stock_concept_day_sha256",
        "auction_stock_day_sha256", "auction_market_day_sha256",
    ):
        if inputs.get(hash_key) != binding[hash_key]:
            raise RuntimeError(f"audit 输入 {hash_key} 与契约不一致")
    database_audit = audit.get("database") or {}
    if str(database_audit.get("transaction_read_only")) != "on":
        raise RuntimeError("audit 未声明只读事务")

    manifest_hash = verify_manifest_hash(manifest_path, manifest)
    return {
        "frozen_commit": frozen_commit,
        "trade_dates": len(market_dates),
        "rows": total_rows,
        "unique_keys": total_keys,
        "manifest_sha256": manifest_hash,
        "per_file": per_file,
        "eligible": eligible,
        "top2": top2,
        "layer_rows": {layer: int(layer_rows.get(layer, 0))
                       for layer in ("L1", "L2", "L3")},
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="独立验收 board_ladder v2 dry-run（只读）"
    )
    parser.add_argument("run_dir")
    parser.add_argument(
        "--skip-environment", action="store_true",
        help="跳过 git 环境与冻结提交脚本哈希校验（供测试/开发）",
    )
    args = parser.parse_args()

    result = verify_run_dir(
        Path(args.run_dir), check_environment=not args.skip_environment,
    )
    current_commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT,
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    print("board_ladder v2 dry-run 独立验收通过")
    print(f"  冻结提交={result['frozen_commit']} / 当前提交={current_commit}")
    print(
        f"  pool={result['rows']} / eligible={result['eligible']} "
        f"/ top2={result['top2']} / 交易日={result['trade_dates']}"
    )
    layer_rows = result["layer_rows"]
    print(
        f"  L1={layer_rows['L1']} / L2={layer_rows['L2']} "
        f"/ L3={layer_rows['L3']}"
    )
    for filename, (rows, keys) in result["per_file"].items():
        print(f"  {filename}: rows={rows} / unique_keys={keys}")
    print(f"  manifest_sha256={result['manifest_sha256']}")
    print(
        "  CSV 逐行哈希=全部通过 / 分层与板高=全部通过 / 决策时点=全部通过 "
        "/ 事件层板高交叉核对=全部通过 / 数据库写入=0"
    )


if __name__ == "__main__":
    main()
