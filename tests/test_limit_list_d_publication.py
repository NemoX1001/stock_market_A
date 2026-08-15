import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault(
    "STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test"
)
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from backfill_limit_list_d_dry_run import (  # noqa: E402
    LIMIT_TYPES,
    SCRIPT_PATH as BACKFILL_SCRIPT,
    SOURCE_FIELDS,
    build_manifest,
    create_run_config,
    normalize_source_frame,
    persist_manifest,
    source_row_hash,
    write_partition,
)
from limit_list_d_publication import (  # noqa: E402
    PARTITION_TABLE,
    RAW_TABLE,
    RUN_TABLE,
    load_verified_run,
    partition_publication_totals,
    publication_mode,
    read_plan,
    require_incremental_append,
    require_initial_target_empty,
    sha256,
    verify_backup,
    write_empty_gzip_csv,
)
from publish_limit_list_d import require_apply_confirmation  # noqa: E402
from rollback_limit_list_d_publication import (  # noqa: E402
    require_rollback_confirmation,
)


EMPTY_TARGET = {
    "raw_rows": 0,
    "raw_trade_dates": 0,
    "partition_rows": 0,
    "overlapping_run_rows": 0,
    "same_manifest_rows": 0,
    "same_run_id_rows": 0,
    "published_max_trade_date": None,
}


def source_frame(trade_date: str) -> pd.DataFrame:
    row = {name: "" for name in SOURCE_FIELDS}
    row.update({
        "trade_date": trade_date,
        "ts_code": "000001.SZ",
        "industry": "银行",
        "name": "平安银行",
        "close": "10",
        "pct_chg": "10",
        "amount": "1000000",
        "limit_amount": "100000",
        "float_mv": "2000000000",
        "total_mv": "3000000000",
        "turnover_ratio": "5",
        "fd_amount": "50000",
        "first_time": "093000",
        "last_time": "145500",
        "open_times": "1",
        "up_stat": "1/1",
        "limit_times": "1",
        "limit": "U",
    })
    frame = normalize_source_frame(pd.DataFrame([row], columns=SOURCE_FIELDS))
    frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
    return frame


def single_fetch_details() -> dict[str, dict[str, object]]:
    return {
        limit_type: {
            "mode": "single",
            "request_count": 1,
            "unpartitioned_rows": int(limit_type == "U"),
            "unpartitioned_request_count": 1,
            "exchange_rows": {},
            "exchange_request_counts": {},
        }
        for limit_type in LIMIT_TYPES
    }


def build_complete_run(root: Path) -> Path:
    script_hash = hashlib.sha256(BACKFILL_SCRIPT.read_bytes()).hexdigest()
    inheritance = {
        "source_run_dir": "/tmp/schema-v4-source",
        "source_run_id": "11111111-1111-1111-1111-111111111111",
        "source_schema_version": 4,
        "source_git_commit": "b" * 40,
        "source_manifest_sha256": "c" * 64,
        "source_status": "complete",
        "inherited_partitions": 2,
        "inherited_rows": 2,
        "database_rows_modified": 0,
    }
    config = create_run_config(
        start_date="20191128",
        end_date="20260728",
        commit="a" * 40,
        script_hash=script_hash,
        dependencies={},
        database={"database": "stock_db", "database_rows_modified": 0},
        inheritance=inheritance,
    )
    run_path = root / "run.json"
    run_path.write_text(
        json.dumps(config, ensure_ascii=False), encoding="utf-8"
    )
    run_path.chmod(0o600)
    partitions = []
    for trade_date in ("20191128", "20260728"):
        metadata = write_partition(
            root,
            trade_date=trade_date,
            frame=source_frame(trade_date),
            type_rows={"U": 1, "D": 0, "Z": 0},
            fetch_details=single_fetch_details(),
            fetched_at="2026-08-01T00:00:00+08:00",
            request_count=3,
        )
        metadata["inherited_from"] = {
            "run_id": inheritance["source_run_id"],
            "schema_version": 4,
            "git_commit": inheritance["source_git_commit"],
            "source_manifest_sha256": inheritance["source_manifest_sha256"],
            "source_metadata_sha256": "d" * 64,
            "source_file_sha256": metadata["file_sha256"],
        }
        metadata_path = root / "partitions" / f"{trade_date}.json"
        metadata_path.write_text(
            json.dumps(metadata, ensure_ascii=False), encoding="utf-8"
        )
        metadata_path.chmod(0o600)
        partitions.append(metadata)
    manifest, summary = build_manifest(
        config=config,
        trade_dates=["20191128", "20260728"],
        partitions=partitions,
        sessions=[{"request_count": 1, "status": "complete"}],
        database={"transaction_read_only": "on", "target_rows_before": 0},
        status="complete",
    )
    persist_manifest(root, manifest, summary)
    return root


def build_incremental_run(root: Path) -> Path:
    script_hash = hashlib.sha256(BACKFILL_SCRIPT.read_bytes()).hexdigest()
    config = create_run_config(
        start_date="20260729",
        end_date="20260730",
        commit="a" * 40,
        script_hash=script_hash,
        dependencies={},
        database={"database": "stock_db", "database_rows_modified": 0},
        inheritance=None,
    )
    run_path = root / "run.json"
    run_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    run_path.chmod(0o600)
    partitions = []
    for trade_date in ("20260729", "20260730"):
        metadata = write_partition(
            root,
            trade_date=trade_date,
            frame=source_frame(trade_date),
            type_rows={"U": 1, "D": 0, "Z": 0},
            fetch_details=single_fetch_details(),
            fetched_at="2026-08-02T00:00:00+08:00",
            request_count=3,
        )
        partitions.append(metadata)
    manifest, summary = build_manifest(
        config=config,
        trade_dates=["20260729", "20260730"],
        partitions=partitions,
        sessions=[{"request_count": 1, "status": "complete"}],
        database={"transaction_read_only": "on", "target_rows_before": 0},
        status="complete",
    )
    persist_manifest(root, manifest, summary)
    return root


def make_plan(run_dir: Path) -> dict:
    config, manifest, partitions = load_verified_run(run_dir)
    return {
        "schema_version": 1,
        "mode": "limit_list_d_publication_plan",
        "status": "validated",
        "created_at": "2026-08-01T00:00:00+08:00",
        "target_database": "stock_db",
        "publication_mode": publication_mode(manifest),
        "publication_run_id": "22222222-2222-2222-2222-222222222222",
        "publication_git_commit": "e" * 40,
        "script_sha256": {},
        "run_dir": str(run_dir),
        "dry_run_manifest_sha256": sha256(run_dir / "manifest.json"),
        "dry_run_summary_sha256": manifest["summary_sha256"],
        "dry_run_git_commit": manifest["git_commit"],
        "start_date": config["start_date"],
        "end_date": config["end_date"],
        "trade_dates": manifest["trade_dates_total"],
        "raw_rows": manifest["rows"],
        "unique_keys": manifest["unique_keys"],
        "partition_request_count": manifest["partition_request_count_total"],
        "session_request_count": manifest["request_count_total"],
        "source_quality_counts": manifest["source_quality_counts"],
        **partition_publication_totals(partitions),
        "expected_database_writes": {
            RUN_TABLE: 1,
            PARTITION_TABLE: 2,
            RAW_TABLE: 2,
            "total_rows": 5,
        },
        "target_before": dict(EMPTY_TARGET),
    }


class LimitListDPublicationTests(unittest.TestCase):
    def test_complete_schema_v5_run_is_revalidated(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            _, manifest, partitions = load_verified_run(
                build_complete_run(Path(temp_dir))
            )
            self.assertEqual(manifest["rows"], 2)
            self.assertEqual(len(partitions), 2)

    def test_publication_revalidation_detects_partition_tampering(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = build_complete_run(Path(temp_dir))
            with (run_dir / "partitions/20260728.csv.gz").open("ab") as stream:
                stream.write(b"tampered")
            with self.assertRaisesRegex(RuntimeError, "哈希不一致"):
                load_verified_run(run_dir)

    def test_publication_rejects_incomplete_inheritance(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = build_complete_run(Path(temp_dir))
            manifest_path = run_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["inheritance"]["source_status"] = "failed"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "继承证明不完整"):
                load_verified_run(run_dir)

    def test_incremental_run_without_inheritance_revalidates(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config, manifest, partitions = load_verified_run(
                build_incremental_run(Path(temp_dir))
            )
            self.assertEqual(publication_mode(manifest), "incremental")
            self.assertEqual(config["start_date"], "20260729")
            self.assertEqual(manifest["rows"], 2)
            self.assertEqual(len(partitions), 2)

    def test_incremental_rejects_partition_provenance(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = build_incremental_run(Path(temp_dir))
            metadata_path = run_dir / "partitions/20260730.json"
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            metadata["inherited_from"] = {
                "run_id": "11111111-1111-1111-1111-111111111111",
                "schema_version": 4,
                "git_commit": "b" * 40,
                "source_manifest_sha256": "c" * 64,
                "source_metadata_sha256": "d" * 64,
                "source_file_sha256": metadata["file_sha256"],
            }
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            metadata_path.chmod(0o600)
            with self.assertRaisesRegex(RuntimeError, "不得携带"):
                load_verified_run(run_dir)

    def test_incremental_rejects_manifest_inherited_counts(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = build_incremental_run(Path(temp_dir))
            manifest_path = run_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["inherited_partition_count"] = 1
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "不接受继承分区"):
                load_verified_run(run_dir)

    def test_incremental_requires_tail_append_after_published_max(self):
        state = dict(EMPTY_TARGET)
        state["published_max_trade_date"] = "20260728"
        require_incremental_append(state, "20260814")
        with self.assertRaisesRegex(RuntimeError, "只允许追加"):
            require_incremental_append(state, "20260728")
        with self.assertRaisesRegex(RuntimeError, "只允许追加"):
            require_incremental_append(state, "20250101")

    def test_publication_rejects_partition_provenance_drift(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = build_complete_run(Path(temp_dir))
            metadata_path = run_dir / "partitions/20260728.json"
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            metadata["inherited_from"]["run_id"] = "wrong"
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            metadata_path.chmod(0o600)
            with self.assertRaisesRegex(RuntimeError, "继承证明与根清单"):
                load_verified_run(run_dir)

    def test_hash_bound_plan_is_revalidated_offline(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = build_complete_run(Path(temp_dir))
            path = run_dir / "plan.json"
            path.write_text(json.dumps(make_plan(run_dir)), encoding="utf-8")
            plan, _, manifest, partitions = read_plan(
                path, verify_environment=False
            )
            self.assertEqual(plan["raw_rows"], 2)
            self.assertEqual(manifest["schema_version"], 5)
            self.assertEqual(len(partitions), 2)

    def test_initial_publication_rejects_any_target_state(self):
        require_initial_target_empty(dict(EMPTY_TARGET))
        changed = dict(EMPTY_TARGET)
        changed["partition_rows"] = 1
        with self.assertRaisesRegex(RuntimeError, "完全空"):
            require_initial_target_empty(changed)

    def test_exchange_fallback_is_not_counted_as_retry(self):
        item = {
            "request_count": 6,
            "fetch_details": {
                "U": single_fetch_details()["U"],
                "D": {
                    "mode": "exchange_fallback",
                    "request_count": 4,
                    "unpartitioned_rows": 2500,
                    "unpartitioned_request_count": 1,
                    "exchange_rows": {"SH": 1000, "SZ": 1500, "BJ": 0},
                    "exchange_request_counts": {"SH": 1, "SZ": 1, "BJ": 1},
                },
                "Z": single_fetch_details()["Z"],
            },
        }
        self.assertEqual(
            partition_publication_totals([item]),
            {"exchange_fallback_partitions": 1, "retry_count": 0},
        )

    def test_apply_requires_exact_database_and_row_count(self):
        require_apply_confirmation(
            apply=False, target_database="stock_db", expected_rows=2,
            confirm_target=None, confirm_rows=None,
        )
        with self.assertRaisesRegex(RuntimeError, "confirm-target"):
            require_apply_confirmation(
                apply=True, target_database="stock_db", expected_rows=2,
                confirm_target="other", confirm_rows=2,
            )
        with self.assertRaisesRegex(RuntimeError, "confirm-rows"):
            require_apply_confirmation(
                apply=True, target_database="stock_db", expected_rows=2,
                confirm_target="stock_db", confirm_rows=3,
            )

    def test_rollback_requires_exact_database_and_run_id(self):
        require_rollback_confirmation(
            apply=False, target_database="stock_db", run_id="a" * 36,
            confirm_target=None, confirm_run_id=None,
        )
        with self.assertRaisesRegex(RuntimeError, "confirm-run-id"):
            require_rollback_confirmation(
                apply=True, target_database="stock_db", run_id="a" * 36,
                confirm_target="stock_db", confirm_run_id="wrong",
            )

    def test_empty_backup_hashes_headers_and_plan(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            files = {}
            columns = {
                RAW_TABLE: ["trade_date", "ts_code", "limit"],
                PARTITION_TABLE: ["partition_id", "run_id"],
                RUN_TABLE: ["run_id", "status"],
            }
            for table_name, header in columns.items():
                path = root / f"{table_name}.csv.gz"
                write_empty_gzip_csv(path, header)
                files[table_name] = {
                    "file": path.name,
                    "columns": header,
                    "row_count": 0,
                    "sha256": sha256(path),
                }
            plan = {
                "target_database": "stock_db",
                "publication_run_id": "22222222-2222-2222-2222-222222222222",
                "start_date": "20191128",
                "end_date": "20260728",
            }
            manifest = {
                "schema_version": 1,
                "backup_type": "empty_limit_list_d_publication_target",
                "created_at": "2026-08-01T00:00:00+08:00",
                "database": "stock_db",
                "transaction_read_only": "on",
                "plan_sha256": "b" * 64,
                "publication_run_id": plan["publication_run_id"],
                "start_date": plan["start_date"],
                "end_date": plan["end_date"],
                "target_state": dict(EMPTY_TARGET),
                "files": files,
                "database_rows_modified": 0,
            }
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            verified, manifest_sha = verify_backup(
                manifest_path, plan=plan, plan_sha256="b" * 64
            )
            self.assertEqual(verified["database_rows_modified"], 0)
            self.assertEqual(manifest_sha, sha256(manifest_path))

    def test_publication_and_rollback_default_to_no_commit(self):
        publish = (PROJECT_ROOT / "scripts/publish_limit_list_d.py").read_text(
            encoding="utf-8"
        )
        rollback = (
            PROJECT_ROOT / "scripts/rollback_limit_list_d_publication.py"
        ).read_text(encoding="utf-8")
        self.assertIn('add_argument("--apply", action="store_true")', publish)
        self.assertIn('add_argument("--apply", action="store_true")', rollback)
        self.assertIn("transaction.rollback()", publish)
        self.assertIn("transaction.rollback()", rollback)
        self.assertIn("pg_advisory_xact_lock", publish)
        self.assertIn("pg_advisory_xact_lock", rollback)
        self.assertIn("all_limit_types", publish)
        self.assertIn("source_sql =", publish)
        self.assertIn("_quoted(SOURCE_FIELDS)", publish)

    def test_independent_sql_checks_quality_and_reconciliation(self):
        validation = (
            PROJECT_ROOT / "sql/validate_limit_list_d_publication.sql"
        ).read_text(encoding="utf-8")
        for required in (
            "BEGIN TRANSACTION READ ONLY",
            "raw_unique_business_keys",
            "raw_zero_time_sentinel",
            "raw_zero_market_placeholder",
            "raw_first_time_after_last_time",
            "partition_exchange_fallbacks",
            "partition_rows_reconcile_raw",
            "foreign_run_rows_in_range",
            "all_checks_passed",
        ):
            self.assertIn(required, validation)


if __name__ == "__main__":
    unittest.main()
