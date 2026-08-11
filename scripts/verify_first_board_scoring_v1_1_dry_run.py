"""独立验收 first_board_scoring v1.1 dry-run 落盘资产。

设计依据：docs/FIRST_BOARD_SCORING_V1_1_DESIGN.md 与
schemas/first_board_scoring_v1_1.json。本脚本只读、无写库入口；从 gzip CSV
逐行复算行哈希（复刻构建器 hash_series 的内存值格式化规则）、业务键、决策时点、
排除原因、评分分量（含竞价分与概念缺失惩罚）与 top2 排名，不信任清单声明；
工作树必须干净，且冻结提交下的构建脚本/计算模块哈希与清单一致（以脚本哈希绑定，
而非 HEAD 相等）。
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

from first_board_scoring_v1_1 import (
    load_contract,
    score_components,
    total_score,
)
from limit_list_d_publication import sha256
from runtime import PROJECT_ROOT


SCRIPT_PATH = Path(__file__).resolve()
BUILD_PATH = PROJECT_ROOT / "scripts" / "build_first_board_scoring_v1_1_dry_run.py"
MODULE_PATH = PROJECT_ROOT / "scripts" / "first_board_scoring_v1_1.py"
CONTRACT_PATH = PROJECT_ROOT / "schemas" / "first_board_scoring_v1_1.json"
EXPECTED_MODE = "first_board_scoring_v1_1_dry_run"
HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
CHUNK_SIZE = 100_000
SUMMARY_COLUMNS = ["file", "rows", "unique_business_keys"]

FILES = {
    "candidates.csv.gz": {
        "output_name": "candidates",
        "key_columns": ["trade_date", "ts_code"],
    },
    "market_summary.csv.gz": {
        "output_name": "market_summary",
        "key_columns": ["trade_date"],
    },
}

BOOL_CSV_COLUMNS = (
    "event_conflict", "source_gap", "excluded", "is_top2",
    "concept_missing_penalty_applied",
)
KNOWN_EXCLUDE_REASONS = {
    "event_type_not_U", "not_first_board", "not_research_eligible_post_close",
    "event_conflict", "source_gap", "not_main_board", "st_excluded",
    "listed_below_60_days", "amount_below_5_yi", "first_limit_time_unreliable",
    "one_word_board_open_instant", "one_word_open_gap_risk",
}
MISSING_FEATURE_MAP = {
    "missing_primary_source": "primary_source",
    "missing_open_times": "ll_open_times",
    "missing_first_time": "ll_first_time",
    "missing_limit_amount_ratio": "limit_amount_ratio",
    "missing_u_market_share": "max_u_market_share",
    "missing_hot_num": "max_hot_num",
    "missing_broad_u_concept_count": "broad_u_concept_count",
    "missing_is_top3": "max_is_top3_u_member",
    "missing_amount_yi": "amount_yi",
    "missing_circ_mv_yi": "circ_mv_yi",
    "missing_vol_ratio": "vol_ratio",
    "missing_turnover_rate": "turnover_rate",
    "missing_top_list": "top_list_event_count",
    "missing_promotion_rate": "promotion_rate",
    "missing_broken_rate": "broken_rate",
    "missing_market_amount_yi": "market_amount_yi",
    "missing_sh_index_pct": "sh_index_pct",
    "missing_d1_gap_pct": "d1_gap_pct",
    "missing_d1_amount_rank": "d1_amount_rank",
    "missing_d1_volume_ratio": "d1_volume_ratio",
    "missing_d1_gap_positive_ratio": "d1_gap_positive_ratio",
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
        ("scripts/build_first_board_scoring_v1_1_dry_run.py",
         manifest.get("script_sha256"), "构建脚本"),
        ("scripts/first_board_scoring_v1_1.py",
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

    复刻 build_first_board_scoring_dry_run.hash_series：内存值经 fmt 后以
    "|" 连接并 sha256。CSV 读回文本与内存值的差异在此归一化：
    - 数值文本按 %.10g 格式化（整值浮点 "6.0" -> "6"、大数进科学计数法）；
    - excluded 等四列经 astype(bool) 后为 Python bool，fmt 为 "1"/"0"；
    - max_is_top3_u_member 在内存中是 numpy bool_，str 为 "True"/"False"；
    - 被排除行 rank_in_day 在内存中是 pd.NA，str 为 "<NA>"（CSV 写空）。
    """
    out = frame[columns].copy()
    if "rank_in_day" in out:
        out["rank_in_day"] = out["rank_in_day"].replace("", "<NA>")
    for column in BOOL_CSV_COLUMNS:
        if column in out:
            out[column] = out[column].replace({"True": "1", "False": "0"})
    for column in columns:
        if column in BOOL_CSV_COLUMNS or column in ("rank_in_day",
                                                   "max_is_top3_u_member"):
            continue
        numeric = pd.to_numeric(out[column], errors="coerce")
        formatted = numeric.map(
            lambda value: "" if pd.isna(value) else f"{value:.10g}"
        )
        out[column] = formatted.mask(numeric.isna(), out[column])
    text = out.agg("|".join, axis=1)
    return text.map(lambda value: hashlib.sha256(value.encode("utf-8")).hexdigest())


def _to_float(value: str) -> float | None:
    return None if value == "" else float(value)


def _to_int(value: str) -> int | None:
    return None if value == "" else int(float(value))


def _to_bool(value: str) -> bool | None:
    if value == "":
        return None
    return value == "True"


def candidate_feature_map(row: pd.Series) -> dict[str, Any]:
    return {
        "primary_source": row["primary_source"],
        "ll_open_times": _to_int(row["ll_open_times"]),
        "ll_first_time": _to_float(row["ll_first_time"]),
        "limit_amount_ratio": _to_float(row["limit_amount_ratio"]),
        "max_u_market_share": _to_float(row["max_u_market_share"]),
        "max_hot_num": _to_float(row["max_hot_num"]),
        "broad_u_concept_count": _to_float(row["broad_u_concept_count"]),
        "max_is_top3_u_member": _to_bool(row["max_is_top3_u_member"]),
        "amount_yi": _to_float(row["amount_yi"]),
        "circ_mv_yi": _to_float(row["circ_mv_yi"]),
        "vol_ratio": _to_float(row["vol_ratio"]),
        "turnover_rate": _to_float(row["turnover_rate"]),
        "top_list_event_count": _to_int(row["top_list_event_count"]),
        "promotion_rate": _to_float(row["promotion_rate"]),
        "broken_rate": _to_float(row["broken_rate"]),
        "market_amount_yi": _to_float(row["market_amount_yi"]),
        "sh_index_pct": _to_float(row["sh_index_pct"]),
        "d1_gap_pct": _to_float(row["d1_gap_pct"]),
        "d1_amount_rank": _to_float(row["d1_amount_rank"]),
        "d1_volume_ratio": _to_float(row["d1_volume_ratio"]),
        "d1_gap_positive_ratio": _to_float(row["d1_gap_positive_ratio"]),
    }


def check_candidate_invariants(
    frame: pd.DataFrame, contract: dict[str, Any],
) -> int:
    bad = 0
    bad += int((frame["decision_time_scope"] != "pre_open").sum())
    bad += int((frame["auction_scope"] != "pre_open").sum())
    for column in ("score_event", "score_theme", "score_fund", "score_market",
                   "score_auction"):
        score = pd.to_numeric(frame[column], errors="coerce")
        bad += int(score.isna().sum() + ((score < 0) | (score > 1)).sum())

    excluded = frame["excluded"].eq("True")
    bad += int((excluded != frame["exclude_reasons"].ne("")).sum())
    for value in frame["exclude_reasons"].unique():
        for reason in value.split(";") if value else []:
            if reason not in KNOWN_EXCLUDE_REASONS:
                bad += 1
    for label, column in MISSING_FEATURE_MAP.items():
        has_label = frame["missing_reason"].str.contains(label, regex=False)
        empty = frame[column].eq("")
        bad += int((has_label != empty).sum())

    eligible = ~excluded
    rank = frame["rank_in_day"]
    bad += int((eligible & rank.eq("")).sum())
    bad += int((~eligible & rank.ne("")).sum())
    if eligible.any():
        numeric_rank = pd.to_numeric(rank[eligible], errors="coerce")
        bad += int((numeric_rank <= 0).sum())

    scoring = contract["scoring"]
    for _, row in frame.iterrows():
        features = candidate_feature_map(row)
        components, missing, concept_missing = score_components(features, contract)
        for key, value in components.items():
            if abs(value - float(row[key])) > 1e-9:
                bad += 1
        if ";".join(missing) != row["missing_reason"]:
            bad += 1
        penalty_applied = row["concept_missing_penalty_applied"] == "True"
        if penalty_applied != concept_missing:
            bad += 1
        if abs(total_score(components, contract, concept_missing)
               - float(row["total_score"])) > 1e-9:
            bad += 1
        if row["is_top2"] == "True":
            if row["excluded"] != "False":
                bad += 1
            if float(row["total_score"]) < scoring["min_total_score"]:
                bad += 1
    return bad


def verify_file(
    run_dir: Path, record: dict[str, Any], contract: dict[str, Any],
) -> tuple[int, int, set[str], dict[str, int]]:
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

    columns = contract["outputs"][spec["output_name"]]["output_columns"]
    key_columns = spec["key_columns"]
    rows = 0
    keys: set[tuple[str, ...]] = set()
    dates: set[str] = set()
    invariant_bad = 0
    candidate_by_date: dict[str, int] = {}
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for chunk in pd.read_csv(
            stream, dtype=str, keep_default_na=False, chunksize=CHUNK_SIZE
        ):
            if chunk.columns.tolist() != columns:
                raise RuntimeError(f"产物文件字段不一致: {path}")
            if not chunk["row_hash"].str.fullmatch(HASH_PATTERN.pattern).all():
                raise RuntimeError(f"产物文件存在非法行哈希: {path}")
            recomputed = rebuild_row_hash(
                chunk, [column for column in columns if column != "row_hash"]
            )
            if (recomputed != chunk["row_hash"]).any():
                raise RuntimeError(f"逐行哈希不一致: {path}")
            rows += len(chunk)
            keys.update(zip(*(chunk[field] for field in key_columns)))
            dates.update(chunk["trade_date"].unique())
            if spec["output_name"] == "candidates":
                invariant_bad += check_candidate_invariants(chunk, contract)
                counts = chunk.groupby("trade_date").size().to_dict()
                for trade_date, count in counts.items():
                    candidate_by_date[str(trade_date)] = (
                        candidate_by_date.get(str(trade_date), 0) + count
                    )
            else:
                if (chunk["decision_time_scope"] != "pre_open").any():
                    invariant_bad += 1
                candidate = pd.to_numeric(chunk["candidate_count"],
                                          errors="coerce")
                invariant_bad += int(candidate.isna().sum()
                                     + (candidate < 0).sum())
    if invariant_bad:
        raise RuntimeError(f"业务不变量不合规: {path}")
    if len(keys) != rows:
        raise RuntimeError(f"业务键重复: {path}")
    if rows != int(record["rows"]):
        raise RuntimeError(f"产物文件行数不一致: {path}")
    if len(keys) != int(record["unique_business_keys"]):
        raise RuntimeError(f"唯一业务键计数不一致: {path}")
    return rows, len(keys), dates, candidate_by_date


def check_per_day_top2(frame: pd.DataFrame, contract: dict[str, Any]) -> int:
    scoring = contract["scoring"]
    bad = 0
    for _, day in frame.groupby("trade_date"):
        top2 = day[day["is_top2"] == "True"]
        if len(top2) > scoring["max_candidates_per_day"]:
            bad += 1
        eligible = day[day["excluded"] == "False"]
        ranks = sorted(
            int(value) for value in eligible["rank_in_day"] if value != ""
        )
        if ranks != list(range(1, len(eligible) + 1)):
            bad += 1
        eligible_scores = pd.to_numeric(eligible["total_score"],
                                        errors="coerce")
        expected = set(eligible.loc[
            eligible["rank_in_day"].isin(["1", "2"])
            & (eligible_scores >= scoring["min_total_score"]),
            "ts_code",
        ])
        actual = set(top2["ts_code"])
        if expected != actual:
            bad += 1
        if (day[day["excluded"] == "True"]["rank_in_day"] != "").any():
            bad += 1
    return bad


def verify_manifest_hash(manifest_path: Path, manifest: dict[str, Any]) -> str:
    """返回 manifest 文件自身 SHA-256。

    first_board_scoring 构建器不写自引用 manifest_sha256 字段（打印值即文件
    哈希）；若未来清单包含该字段，则按自引用约定校验。
    """
    actual = sha256(manifest_path)
    declared = manifest.get("manifest_sha256")
    if declared is not None:
        placeholder = dict(manifest)
        placeholder["manifest_sha256"] = ""
        canonical = (json.dumps(
            placeholder, ensure_ascii=False, indent=2
        ) + "\n").encode("utf-8")
        if hashlib.sha256(canonical).hexdigest() != declared:
            raise RuntimeError("manifest 自引用哈希不一致")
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
    candidate_by_date: dict[str, int] = {}
    for record in files:
        filename = record.get("file")
        if not isinstance(filename, str) or filename in seen:
            raise RuntimeError("manifest 产物文件重复或缺失")
        seen.add(filename)
        rows, keys, file_dates, cand_counts = verify_file(
            run_dir, record, contract
        )
        total_rows += rows
        total_keys += keys
        dates.update(file_dates)
        per_file[filename] = (rows, keys)
        candidate_by_date.update(cand_counts)
    if set(per_file) != set(FILES):
        raise RuntimeError("manifest 产物文件集合与冻结契约不一致")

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

    candidates_path = run_dir / "candidates.csv.gz"
    candidates = pd.read_csv(
        gzip.open(candidates_path, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )
    top2_bad = check_per_day_top2(candidates, contract)
    if top2_bad:
        raise RuntimeError("单日 top2/排名不变量不合规")

    audit_path = run_dir / "audit.json"
    require_mode(audit_path, 0o600)
    audit = read_json(audit_path)
    expected_reason_counts = {
        str(reason): int(count) for reason, count in
        candidates["exclude_reasons"].str.split(";").explode()
        .replace("", pd.NA).dropna().value_counts().items()
    }
    audit_reason_counts = audit.get("exclude_reason_counts") or {}
    if expected_reason_counts != audit_reason_counts:
        raise RuntimeError("audit 排除原因计数与 CSV 不一致")
    eligible = int((candidates["excluded"] == "False").sum())
    top2 = int((candidates["is_top2"] == "True").sum())
    first_board_dates = int(candidates["trade_date"].nunique())
    if int(audit.get("total_event_first_boards", -1)) != len(candidates):
        raise RuntimeError("audit 首板事件总数与 CSV 不一致")
    if int(audit.get("eligible_candidates", -1)) != eligible:
        raise RuntimeError("audit 合格候选数与 CSV 不一致")
    if int(audit.get("top2_rows", -1)) != top2:
        raise RuntimeError("audit top2 行数与 CSV 不一致")
    concept_penalized = int(
        (candidates["concept_missing_penalty_applied"] == "True").sum()
    )
    if int(audit.get("concept_missing_penalized", -1)) != concept_penalized:
        raise RuntimeError("audit 概念缺失惩罚计数与 CSV 不一致")
    if int(audit.get("first_board_dates", -1)) != first_board_dates:
        raise RuntimeError("audit 首板日期数与 CSV 不一致")
    if "exclude_reason_counts" not in audit:
        raise RuntimeError("audit 缺少排除原因计数")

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
    if not market_dates or market_dates[0] != start_date \
            or market_dates[-1] != end_date \
            or len(market_dates) != len(set(market_dates)):
        raise RuntimeError("市场摘要日期边界与 manifest 不一致")
    if len(ordered_dates) != len(dates):
        raise RuntimeError("产物文件日期重复")
    if int(audit.get("trade_dates", -1)) != len(market_dates):
        raise RuntimeError("audit 交易日数与市场摘要不一致")

    inputs = audit.get("inputs") or {}
    for key in ("event_dir", "concept_dir", "auction_dir"):
        input_dir = inputs.get(key)
        manifest_hash = inputs.get(f"{key.split('_')[0]}_manifest_sha256")
        if not isinstance(input_dir, str) or not isinstance(manifest_hash, str):
            raise RuntimeError(f"audit 输入 {key} 声明缺失")
        resolved = (PROJECT_ROOT / input_dir).resolve()
        if not str(resolved).startswith(str(PROJECT_ROOT.resolve())):
            raise RuntimeError(f"audit 输入 {key} 超出项目目录")
        actual = sha256(resolved / "manifest.json")
        if actual != manifest_hash:
            raise RuntimeError(f"audit 输入 {key} manifest 哈希不一致")
    if str(audit.get("transaction_read_only")) != "on":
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
        "concept_missing_penalized": concept_penalized,
        "first_board_dates": first_board_dates,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="独立复核 first_board_scoring v1.1 dry-run 落盘资产；只读且无写库入口"
    )
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    result = verify_run_dir(args.run_dir)
    print("first_board_scoring v1.1 dry-run 独立验收通过")
    current = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    print(
        f"  冻结提交={result['frozen_commit']} / 当前提交={current}"
    )
    print(
        f"  event_first_boards={result['rows']} / eligible={result['eligible']} / "
        f"top2={result['top2']} / concept_missing_penalized="
        f"{result['concept_missing_penalized']} / trade_dates={result['trade_dates']} / "
        f"first_board_dates={result['first_board_dates']}"
    )
    for filename, (rows, keys) in result["per_file"].items():
        print(f"  {filename}: rows={rows} / unique_keys={keys}")
    print(f"  manifest_sha256={result['manifest_sha256']}")
    print(
        "  CSV 逐行哈希=全部通过 / 决策时点=全部通过 / 评分与排名=全部通过 / "
        "数据库写入=0"
    )


if __name__ == "__main__":
    main()
