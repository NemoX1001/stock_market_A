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
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from backfill_stk_auction_dry_run import (  # noqa: E402
    SCRIPT_PATH as BACKFILL_SCRIPT,
    SOURCE_FIELDS,
    build_manifest,
    create_run_config,
    normalize_source_frame,
    persist_manifest,
    source_row_hash,
    write_partition,
)
from stk_auction_publication import (  # noqa: E402
    PARTITION_TABLE,
    RAW_TABLE,
    RUN_TABLE,
    load_verified_run,
    require_initial_target_empty,
    sha256,
    verify_backup,
    write_empty_gzip_csv,
)
from publish_stk_auction import (  # noqa: E402
    COLUMN_SQL,
    require_apply_confirmation,
)
from rollback_stk_auction_publication import (  # noqa: E402
    require_rollback_confirmation,
)


EMPTY_TARGET = {
    "raw_rows": 0,
    "raw_trade_dates": 0,
    "partition_rows": 0,
    "overlapping_run_rows": 0,
    "same_manifest_rows": 0,
    "same_run_id_rows": 0,
}


def source_frame(trade_date: str) -> pd.DataFrame:
    row = {name: "" for name in SOURCE_FIELDS}
    row.update({
        "ts_code": "600000.SH",
        "trade_date": trade_date,
        "vol": "1000",
        "price": "10.00",
        "amount": "100000",
        "pre_close": "9.90",
        "turnover_rate": "1.00",
        "volume_ratio": "0.50",
        "float_share": "10000",
    })
    frame = normalize_source_frame(pd.DataFrame([row], columns=SOURCE_FIELDS))
    frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
    return frame


def build_complete_run(root: Path) -> Path:
    script_hash = hashlib.sha256(BACKFILL_SCRIPT.read_bytes()).hexdigest()
    config = create_run_config(
        start_date="20250116",
        end_date="20250117",
        commit="a" * 40,
        script_hash=script_hash,
        database={"database": "stock_db", "database_rows_modified": 0},
    )
    (root / "run.json").write_text(
        json.dumps(config, ensure_ascii=False), encoding="utf-8"
    )
    partitions = []
    for trade_date in ("20250116", "20250117"):
        partitions.append(write_partition(
            root,
            trade_date=trade_date,
            frame=source_frame(trade_date),
            page_summaries=[{
                "page": 1, "offset": 0, "rows": 1,
                "capped": False, "complete": True,
            }],
            fetched_at="2026-08-01T00:00:00+08:00",
            request_count=1,
        ))
    manifest, summary = build_manifest(
        config=config,
        trade_dates=["20250116", "20250117"],
        partitions=partitions,
        sessions=[{"request_count": 2, "status": "complete"}],
        database={"transaction_read_only": "on", "target_rows_before": 0},
        status="complete",
    )
    persist_manifest(root, manifest, summary)
    return root


class StkAuctionPublicationTests(unittest.TestCase):
    def test_complete_run_is_revalidated_for_publication(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            _, manifest, partitions = load_verified_run(
                build_complete_run(Path(temp_dir))
            )
            self.assertEqual(manifest["rows"], 2)
            self.assertEqual(manifest["history_quality"], "documented_history")
            self.assertEqual(len(partitions), 2)

    def test_publication_revalidation_detects_partition_tampering(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = build_complete_run(Path(temp_dir))
            with (run_dir / "partitions/20250117.csv.gz").open("ab") as stream:
                stream.write(b"tampered")
            with self.assertRaisesRegex(RuntimeError, "哈希不一致"):
                load_verified_run(run_dir)

    def test_initial_publication_rejects_any_target_state(self):
        require_initial_target_empty(dict(EMPTY_TARGET))
        changed = dict(EMPTY_TARGET)
        changed["partition_rows"] = 1
        with self.assertRaisesRegex(RuntimeError, "完全空"):
            require_initial_target_empty(changed)

    def test_apply_requires_exact_database_and_row_count(self):
        require_apply_confirmation(
            apply=False,
            target_database="stock_db",
            expected_rows=2,
            confirm_target=None,
            confirm_rows=None,
        )
        with self.assertRaisesRegex(RuntimeError, "confirm-target"):
            require_apply_confirmation(
                apply=True,
                target_database="stock_db",
                expected_rows=2,
                confirm_target="other",
                confirm_rows=2,
            )
        with self.assertRaisesRegex(RuntimeError, "confirm-rows"):
            require_apply_confirmation(
                apply=True,
                target_database="stock_db",
                expected_rows=2,
                confirm_target="stock_db",
                confirm_rows=3,
            )

    def test_rollback_requires_exact_database_and_run_id(self):
        require_rollback_confirmation(
            apply=False,
            target_database="stock_db",
            run_id="a" * 36,
            confirm_target=None,
            confirm_run_id=None,
        )
        with self.assertRaisesRegex(RuntimeError, "confirm-run-id"):
            require_rollback_confirmation(
                apply=True,
                target_database="stock_db",
                run_id="a" * 36,
                confirm_target="stock_db",
                confirm_run_id="wrong",
            )

    def test_empty_backup_hashes_headers_and_plan(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            files = {}
            columns = {
                RAW_TABLE: ["trade_date", "ts_code", "vol", "price"],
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
                "publication_run_id": "11111111-1111-1111-1111-111111111111",
                "start_date": "20250116",
                "end_date": "20250117",
            }
            manifest = {
                "schema_version": 1,
                "backup_type": "empty_stk_auction_publication_target",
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
        publish = (
            PROJECT_ROOT / "scripts/publish_stk_auction.py"
        ).read_text(encoding="utf-8")
        rollback = (
            PROJECT_ROOT / "scripts/rollback_stk_auction_publication.py"
        ).read_text(encoding="utf-8")
        self.assertIn('add_argument("--apply", action="store_true")', publish)
        self.assertIn('add_argument("--apply", action="store_true")', rollback)
        self.assertIn("transaction.rollback()", publish)
        self.assertIn("transaction.rollback()", rollback)
        self.assertIn("pg_advisory_xact_lock", publish)
        self.assertIn("pg_advisory_xact_lock", rollback)

    def test_independent_sql_checks_counts_provenance_and_reconciliation(self):
        validation = (
            PROJECT_ROOT / "sql/validate_stk_auction_publication.sql"
        ).read_text(encoding="utf-8")
        for required in (
            "BEGIN TRANSACTION READ ONLY",
            "raw_unique_business_keys",
            "raw_provenance_and_hash",
            "history_quality = 'documented_history'",
            "ts_code",
            "partition_key = 'all_instruments'",
            "partition_empty_consistent",
            "partition_rows_reconcile_raw",
            "foreign_run_rows_in_range",
            "all_checks_passed",
        ):
            self.assertIn(required, validation)

    def test_publish_uses_frozen_fields_and_stage_tables(self):
        publish = (
            PROJECT_ROOT / "scripts/publish_stk_auction.py"
        ).read_text(encoding="utf-8")
        self.assertIn('"ts_code"', COLUMN_SQL)
        self.assertIn('"trade_date"', COLUMN_SQL)
        self.assertIn('"amount"', COLUMN_SQL)
        self.assertIn("stk_auction_stage", publish)
        self.assertIn("all_instruments", publish)
        self.assertIn("CASE WHEN empty THEN 'empty' ELSE 'published' END", publish)


if __name__ == "__main__":
    unittest.main()
