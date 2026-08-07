"""Build local-only kpl_concept_research v1 artifacts from read-only SQL."""

from __future__ import annotations

import argparse
import gzip
import json
import os
import subprocess
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

from kpl_concept_research import (
    CONTRACT_PATH,
    concept_day_metrics,
    compute_concept_day,
    compute_concept_stock_day,
    compute_stock_concept_day,
    load_contract,
    stock_event_day,
)
from limit_list_d_publication import (
    atomic_write_json,
    engine_for_database,
    require_read_only,
    sha256,
    validate_database_name,
)
from runtime import PROJECT_ROOT


SCRIPT_PATH = Path(__file__).resolve()
MODULE_PATH = PROJECT_ROOT / "scripts" / "kpl_concept_research.py"
CONCEPT_COLUMNS = ["trade_date", "ts_code", "name", "con_code", "hot_num"]
EVENT_COLUMNS = [
    "trade_date", "ts_code", "tag", "lu_time", "bid_amount",
    "status", "limit_order", "lu_limit_order", "theme",
]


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


TABLE_QUALITY_PROFILE = {
    "raw_kpl_concept_cons": "documented_history",
    "raw_kpl_list": "availability_unknown",
}


def assert_availability(conn: Any, database: str) -> dict[str, int]:
    """Assert every input row is unknown-quality history with table-expected
    history_quality; return violation counts per table."""
    bad: dict[str, int] = {}
    for table, expected_history in TABLE_QUALITY_PROFILE.items():
        bad[table] = int(conn.execute(text(
            f"SELECT count(*) FROM {table} "
            "WHERE availability_quality <> 'unknown' OR available_at IS NOT NULL "
            "OR history_quality <> :expected_history"
        ), {"expected_history": expected_history}).scalar_one())
    return bad


def theme_coverage(event_frame: pd.DataFrame, concept_names: dict[str, set[str]]) -> dict[str, Any]:
    if event_frame.empty:
        return {"themes_token_total": 0, "themes_matched": 0, "themes_unmatched": 0}
    total = 0
    matched = 0
    unmatched_samples = 0
    seen: set[tuple[str, str]] = set()
    for trade_date, theme in event_frame[["trade_date", "theme"]].itertuples(index=False):
        names = concept_names.get(str(trade_date), set())
        for token in str(theme).replace("，", ",").split(","):
            token = token.strip()
            if not token:
                continue
            key = (str(trade_date), token)
            if key in seen:
                continue
            seen.add(key)
            total += 1
            if token in names:
                matched += 1
            else:
                unmatched_samples += 1
    return {
        "themes_token_total": total,
        "themes_matched": matched,
        "themes_unmatched": unmatched_samples,
    }


def file_record(path: Path, rows: int, unique_keys: int) -> dict[str, Any]:
    return {"file": path.name, "rows": rows, "unique_business_keys": unique_keys, "sha256": sha256(path)}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="只读生成 kpl_concept_research v1 本地研究资产；没有写库入口"
    )
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    database_name = validate_database_name(args.database)

    commit, dirty = git_state()
    if dirty:
        raise RuntimeError("工作树不干净，拒绝生成不可复现的概念研究 dry-run")
    contract = load_contract()

    engine = engine_for_database(database_name)
    start_date: str
    end_date: str
    source_counts: dict[str, int] = {}
    availability: dict[str, int] = {}
    concept_frame: pd.DataFrame
    event_frame: pd.DataFrame
    with engine.connect() as conn:
        transaction = conn.begin()
        actual_database, database_user = require_read_only(conn)
        if actual_database != database_name:
            raise RuntimeError("实际数据库与 dry-run 目标不一致")
        bounds = conn.execute(text(
            "SELECT min(trade_date), max(trade_date) FROM raw_kpl_concept_cons"
        )).one()
        if bounds.min is None:
            raise RuntimeError("raw_kpl_concept_cons 为空，无研究输入")
        start_date = args.start_date or str(bounds.min)
        end_date = args.end_date or str(bounds.max)
        if start_date > end_date:
            raise RuntimeError("start-date 晚于 end-date")
        availability = assert_availability(conn, database_name)
        if any(availability.values()):
            raise RuntimeError("输入表存在非 unknown 质量或非 documented_history 行，拒绝生成")
        for table in ("raw_kpl_concept_cons", "raw_kpl_list"):
            source_counts[table] = int(conn.execute(text(
                f"SELECT count(*) FROM {table} "
                "WHERE trade_date BETWEEN :start_date AND :end_date"
            ), {"start_date": start_date, "end_date": end_date}).scalar_one())
        concept_frame = pd.read_sql_query(
            text(
                "SELECT trade_date, ts_code, name, con_code, hot_num "
                "FROM raw_kpl_concept_cons "
                "WHERE trade_date BETWEEN :start_date AND :end_date "
                "ORDER BY trade_date, ts_code, con_code"
            ),
            conn, params={"start_date": start_date, "end_date": end_date},
        )
        event_frame = pd.read_sql_query(
            text(
                "SELECT trade_date, ts_code, tag, lu_time, bid_amount, status, "
                "limit_order, lu_limit_order, theme FROM raw_kpl_list "
                "WHERE trade_date BETWEEN :start_date AND :end_date "
                "ORDER BY trade_date, ts_code, tag"
            ),
            conn, params={"start_date": start_date, "end_date": end_date},
        )
        read_only = str(conn.execute(text("SHOW transaction_read_only")).scalar_one())
        transaction.rollback()

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = args.output_dir or (
        PROJECT_ROOT / "reports" /
        f"kpl_concept_research_dry_run_{start_date}_{end_date}_{commit[:12]}_{stamp}"
    )
    output_dir = output_dir.resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if output_dir.parent != reports_root:
        raise RuntimeError("dry-run 输出目录必须直接位于项目 reports/ 下")
    if output_dir.exists():
        raise RuntimeError(f"输出目录已存在，拒绝覆盖: {output_dir}")
    reports_root.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(
        prefix=".kpl_concept_research_v1_", dir=reports_root
    ))
    os.chmod(temporary, 0o700)

    concept_day_path = temporary / "concept_day.csv.gz"
    concept_stock_path = temporary / "concept_stock_day.csv.gz"
    stock_concept_path = temporary / "stock_concept_day.csv.gz"
    summary_path = temporary / "summary.csv"
    audit_path = temporary / "audit.json"
    manifest_path = temporary / "manifest.json"

    trade_dates = sorted(concept_frame["trade_date"].unique())
    concept_day_total = concept_stock_total = stock_concept_total = 0
    concept_day_unique = concept_stock_unique = stock_concept_unique = 0
    concepts_without_u = 0
    members_without_event = 0
    with gzip.open(concept_day_path, "wt", encoding="utf-8", newline="") as day_stream, \
         gzip.open(concept_stock_path, "wt", encoding="utf-8", newline="") as stock_stream, \
         gzip.open(stock_concept_path, "wt", encoding="utf-8", newline="") as sc_stream:
        for index, trade_date in enumerate(trade_dates):
            day_members = concept_frame[concept_frame["trade_date"] == trade_date]
            day_events = event_frame[event_frame["trade_date"] == trade_date]
            stock_day = stock_event_day(day_events)
            metrics = concept_day_metrics(day_members, stock_day)
            concept_day = compute_concept_day(day_members, stock_day, contract)
            concept_stock_day = compute_concept_stock_day(day_members, stock_day, contract)
            stock_concept_day = compute_stock_concept_day(concept_stock_day, metrics, contract)
            concept_day.to_csv(day_stream, index=False, header=(index == 0))
            concept_stock_day.to_csv(stock_stream, index=False, header=(index == 0))
            stock_concept_day.to_csv(sc_stream, index=False, header=(index == 0))
            concept_day_total += len(concept_day)
            concept_stock_total += len(concept_stock_day)
            stock_concept_total += len(stock_concept_day)
            concept_day_unique += int(
                concept_day[["trade_date", "concept_code"]].drop_duplicates().shape[0]
            )
            concept_stock_unique += int(
                concept_stock_day[
                    ["trade_date", "stock_code", "concept_code"]
                ].drop_duplicates().shape[0]
            )
            stock_concept_unique += int(
                stock_concept_day[["trade_date", "stock_code"]].drop_duplicates().shape[0]
            )
            concepts_without_u += int((metrics["u_member_count"] == 0).sum())
            members_without_event += int(
                (~concept_stock_day["has_u"].eq("true")
                 & ~concept_stock_day["has_d"].eq("true")
                 & ~concept_stock_day["has_z"].eq("true")).sum()
            )
    for path in (concept_day_path, concept_stock_path, stock_concept_path):
        os.chmod(path, 0o600)

    concept_names: dict[str, set[str]] = {}
    for trade_date, group in concept_frame.groupby("trade_date", sort=False):
        concept_names[str(trade_date)] = set(
            str(v) for v in group["name"].dropna().unique()
        )
    audit = {
        "availability_assert": {
            "required": "availability_quality=unknown AND available_at IS NULL "
                        "AND history_quality=table_profile "
                        "(raw_kpl_concept_cons=documented_history, "
                        "raw_kpl_list=availability_unknown)",
            "violations": availability,
        },
        "theme_mapping": theme_coverage(event_frame, concept_names),
        "concepts_without_u_member": concepts_without_u,
        "members_without_event": members_without_event,
    }
    atomic_write_json(audit_path, audit)

    files = [
        file_record(concept_day_path, concept_day_total, concept_day_unique),
        file_record(concept_stock_path, concept_stock_total, concept_stock_unique),
        file_record(stock_concept_path, stock_concept_total, stock_concept_unique),
    ]
    summary = pd.DataFrame([
        {
            "file": record["file"], "rows": record["rows"],
            "unique_business_keys": record["unique_business_keys"],
        }
        for record in files
    ])
    summary.to_csv(summary_path, index=False)
    os.chmod(summary_path, 0o600)

    manifest = {
        "schema_version": 1,
        "mode": "kpl_concept_research_v1_dry_run",
        "status": "complete",
        "start_date": start_date,
        "end_date": end_date,
        "database": actual_database,
        "transaction_read_only": read_only,
        "git_commit": commit,
        "git_dirty": dirty,
        "contract_sha256": sha256(CONTRACT_PATH),
        "module_sha256": sha256(MODULE_PATH),
        "script_sha256": sha256(SCRIPT_PATH),
        "source_counts": source_counts,
        "decision_time_policy": {
            "decision_time_scope": "post_close_only",
            "eligible_pre_open": False,
            "eligible_intraday": False,
            "eligible_post_close": True,
            "pit_safe_historical_claim": False,
        },
        "files": files,
        "manifest_sha256": "",
        "started_at": datetime.now().astimezone().isoformat(),
    }
    manifest["manifest_sha256"] = ""
    atomic_write_json(manifest_path, manifest)
    manifest["manifest_sha256"] = sha256(manifest_path)
    atomic_write_json(manifest_path, manifest)
    os.rename(temporary, output_dir)
    os.chmod(output_dir, 0o700)
    print(f"kpl_concept_research v1 dry-run 完成：{output_dir}")
    print(
        f"  concept_day={concept_day_total} / concept_stock_day={concept_stock_total} / "
        f"stock_concept_day={stock_concept_total} / trade_dates={len(trade_dates)}"
    )
    print(f"  数据库写入：0 行 / transaction_read_only={read_only}")
    print(f"  manifest_sha256={manifest['manifest_sha256']}")


if __name__ == "__main__":
    main()
