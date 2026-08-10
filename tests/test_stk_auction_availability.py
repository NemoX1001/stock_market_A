import gzip
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from stk_auction_availability import (  # noqa: E402
    AVAILABLE_AT_TZ,
    BACKUP_COLUMNS,
    BACKUP_TYPE,
    RAW_TABLE,
    PLAN_TYPE,
    SCHEMA_VERSION,
    atomic_write_json,
    count_gzip_csv,
    expected_available_at,
    publication_script_hashes,
    read_verified_plan,
    render_backup_csv,
    require_post_backfill_state,
    require_pre_backfill_state,
    sha256,
    validate_database_name,
    verify_backup,
)
from publish_stk_auction_availability import (  # noqa: E402
    require_apply_confirmation,
)
from rollback_stk_auction_availability import (  # noqa: E402
    require_rollback_confirmation,
)


def valid_plan(rows: int = 2908410) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "plan_type": PLAN_TYPE,
        "generated_at": "2026-08-10T00:00:00+00:00",
        "target_database": "stock_db",
        "publication_run_id": "11111111-2222-3333-4444-555555555555",
        "publication_git_commit": "a" * 40,
        "git_dirty": False,
        "script_sha256": {},
        "operation": "availability_quality_backfill",
        "from_quality": "unknown",
        "to_quality": "documented",
        "available_at_time": "09:29:00",
        "available_at_timezone": "Asia/Shanghai",
        "start_date": "20250116",
        "end_date": "20260806",
        "trade_dates": 376,
        "raw_rows": rows,
        "expected_database_writes": {
            "raw_stk_auction": rows,
            "limit_event_ingest_runs": 1,
            "total_rows": rows + 1,
        },
        "target_before": {
            "total": rows,
            "trade_dates": 376,
            "start_date": "20250116",
            "end_date": "20260806",
            "unknown_null": rows,
            "documented": 0,
            "documented_wrong_available_at": 0,
        },
    }


def write_backup(tmp: Path, plan: dict) -> Path:
    csv_path = tmp / "raw_stk_auction.csv.gz"
    rows = int(plan["raw_rows"])
    data = [
        (f"2025{101 + i:02d}01", f"600000.SH", "a" * 36 + "1", "unknown", "",
         "documented_history", "b" * 64)
        for i in range(rows)
    ]
    render_backup_csv(csv_path, data)
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "backup_type": BACKUP_TYPE,
        "created_at": "2026-08-10T00:00:00+00:00",
        "database": plan["target_database"],
        "transaction_read_only": "on",
        "plan_sha256": "c" * 64,
        "start_date": plan["start_date"],
        "end_date": plan["end_date"],
        "rows": rows,
        "target_state": plan["target_before"],
        "database_rows_modified": 0,
        "files": {
            RAW_TABLE: {
                "file": csv_path.name,
                "sha256": sha256(csv_path),
                "columns": BACKUP_COLUMNS,
                "row_count": rows,
            }
        },
    }
    manifest_path = tmp / "manifest.json"
    atomic_write_json(manifest_path, manifest)
    return manifest_path


class ExpectedAvailableAtTests(unittest.TestCase):
    def test_known_value(self):
        value = expected_available_at("20260806")
        self.assertEqual(value.strftime("%Y%m%d %H:%M:%S %z"), "20260806 09:29:00 +0800")

    def test_timezone(self):
        value = expected_available_at("20250116")
        self.assertEqual(value.utcoffset().total_seconds(), 8 * 3600)
        self.assertEqual(str(value.tzinfo), AVAILABLE_AT_TZ)

    def test_invalid_date(self):
        with self.assertRaises(ValueError):
            expected_available_at("2026-8-6")
        with self.assertRaises(ValueError):
            expected_available_at("abc")


class ReadPlanTests(unittest.TestCase):
    def test_valid_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            atomic_write_json(path, valid_plan())
            plan, digest = read_verified_plan(path)
            self.assertEqual(plan["plan_type"], PLAN_TYPE)
            self.assertEqual(len(digest), 64)

    def test_missing_field(self):
        plan = valid_plan()
        del plan["raw_rows"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            atomic_write_json(path, plan)
            with self.assertRaises(RuntimeError):
                read_verified_plan(path)

    def test_wrong_type(self):
        plan = valid_plan()
        plan["plan_type"] = "other"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            atomic_write_json(path, plan)
            with self.assertRaises(RuntimeError):
                read_verified_plan(path)

    def test_wrong_version(self):
        plan = valid_plan()
        plan["schema_version"] = 99
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            atomic_write_json(path, plan)
            with self.assertRaises(RuntimeError):
                read_verified_plan(path)

    def test_dirty_flag(self):
        plan = valid_plan()
        plan["git_dirty"] = True
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            atomic_write_json(path, plan)
            with self.assertRaises(RuntimeError):
                read_verified_plan(path)

    def test_wrong_operation(self):
        plan = valid_plan()
        plan["operation"] = "delete_all"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            atomic_write_json(path, plan)
            with self.assertRaises(RuntimeError):
                read_verified_plan(path)


class VerifyBackupTests(unittest.TestCase):
    def test_valid_backup(self):
        plan = valid_plan(rows=5)
        with tempfile.TemporaryDirectory() as tmp:
            manifest = write_backup(Path(tmp), plan)
            backup, digest = verify_backup(
                manifest, plan=plan, plan_sha256="c" * 64
            )
            self.assertEqual(backup["backup_type"], BACKUP_TYPE)
            self.assertEqual(len(digest), 64)

    def test_wrong_type(self):
        plan = valid_plan(rows=5)
        with tempfile.TemporaryDirectory() as tmp:
            manifest = write_backup(Path(tmp), plan)
            backup = json.loads(manifest.read_text(encoding="utf-8"))
            backup["backup_type"] = "other"
            atomic_write_json(manifest, backup)
            with self.assertRaises(RuntimeError):
                verify_backup(manifest, plan=plan, plan_sha256="c" * 64)

    def test_plan_sha_mismatch(self):
        plan = valid_plan(rows=5)
        with tempfile.TemporaryDirectory() as tmp:
            manifest = write_backup(Path(tmp), plan)
            with self.assertRaises(RuntimeError):
                verify_backup(manifest, plan=plan, plan_sha256="d" * 64)

    def test_tampered_csv(self):
        plan = valid_plan(rows=5)
        with tempfile.TemporaryDirectory() as tmp:
            manifest = write_backup(Path(tmp), plan)
            csv_path = Path(tmp) / "raw_stk_auction.csv.gz"
            with gzip.open(csv_path, "rb") as stream:
                content = stream.read()
            with gzip.open(csv_path, "wb") as stream:
                stream.write(content + b"x")
            with self.assertRaises(RuntimeError):
                verify_backup(manifest, plan=plan, plan_sha256="c" * 64)

    def test_row_count_mismatch(self):
        plan = valid_plan(rows=5)
        with tempfile.TemporaryDirectory() as tmp:
            manifest = write_backup(Path(tmp), plan)
            backup = json.loads(manifest.read_text(encoding="utf-8"))
            backup["files"][RAW_TABLE]["row_count"] = 4
            atomic_write_json(manifest, backup)
            with self.assertRaises(RuntimeError):
                verify_backup(manifest, plan=plan, plan_sha256="c" * 64)


class StateGuardTests(unittest.TestCase):
    def test_pre_state_ok(self):
        state = {
            "total": 10, "unknown_null": 10, "documented": 0,
            "documented_wrong_available_at": 0,
        }
        require_pre_backfill_state(state, "t")  # no raise

    def test_pre_state_partial(self):
        state = {
            "total": 10, "unknown_null": 9, "documented": 1,
            "documented_wrong_available_at": 0,
        }
        with self.assertRaises(RuntimeError):
            require_pre_backfill_state(state, "t")

    def test_post_state_ok(self):
        state = {
            "total": 10, "unknown_null": 0, "documented": 10,
            "documented_wrong_available_at": 0,
        }
        require_post_backfill_state(state, 10, "t")  # no raise

    def test_post_state_wrong_rows(self):
        state = {
            "total": 10, "unknown_null": 0, "documented": 10,
            "documented_wrong_available_at": 0,
        }
        with self.assertRaises(RuntimeError):
            require_post_backfill_state(state, 11, "t")

    def test_post_state_wrong_available_at(self):
        state = {
            "total": 10, "unknown_null": 0, "documented": 10,
            "documented_wrong_available_at": 2,
        }
        with self.assertRaises(RuntimeError):
            require_post_backfill_state(state, 10, "t")


class ConfirmationTests(unittest.TestCase):
    def test_apply_ok(self):
        require_apply_confirmation(
            apply=True, target_database="stock_db", expected_rows=2908410,
            confirm_target="stock_db", confirm_rows=2908410,
        )  # no raise

    def test_apply_target_mismatch(self):
        with self.assertRaises(RuntimeError):
            require_apply_confirmation(
                apply=True, target_database="stock_db", expected_rows=2908410,
                confirm_target="other", confirm_rows=2908410,
            )

    def test_apply_rows_mismatch(self):
        with self.assertRaises(RuntimeError):
            require_apply_confirmation(
                apply=True, target_database="stock_db", expected_rows=2908410,
                confirm_target="stock_db", confirm_rows=1,
            )

    def test_apply_skipped_when_not_apply(self):
        require_apply_confirmation(
            apply=False, target_database="stock_db", expected_rows=2908410,
            confirm_target=None, confirm_rows=None,
        )  # no raise

    def test_rollback_ok(self):
        require_rollback_confirmation(
            apply=True, target_database="stock_db", run_id="r",
            confirm_target="stock_db", confirm_run_id="r",
        )  # no raise

    def test_rollback_mismatch(self):
        with self.assertRaises(RuntimeError):
            require_rollback_confirmation(
                apply=True, target_database="stock_db", run_id="r",
                confirm_target="stock_db", confirm_run_id="x",
            )


class MiscTests(unittest.TestCase):
    def test_sha256(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "f"
            path.write_bytes(b"abc")
            self.assertEqual(sha256(path), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")

    def test_atomic_write_json_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.json"
            atomic_write_json(path, {"a": 1})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"a": 1})

    def test_count_gzip_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.csv.gz"
            render_backup_csv(path, [("1", "2"), ("3", "4")])
            header, rows = count_gzip_csv(path)
            self.assertEqual(header, BACKUP_COLUMNS)
            self.assertEqual(rows, 2)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_publication_scripts_present(self):
        hashes = publication_script_hashes()
        self.assertIn("scripts/publish_stk_auction_availability.py", hashes)
        self.assertIn("sql/validate_stk_auction_availability.sql", hashes)
        for digest in hashes.values():
            self.assertRegex(digest, r"^[0-9a-f]{64}$")

    def test_database_name_validation(self):
        self.assertEqual(validate_database_name("stock_db_test_20260810"), "stock_db_test_20260810")
        with self.assertRaises(ValueError):
            validate_database_name("stock db")


if __name__ == "__main__":
    unittest.main()
