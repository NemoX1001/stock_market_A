import os
import sys
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from backup_before_limit_event_migration import (  # noqa: E402
    TARGET_TABLES,
    ensure_targets_absent,
)
from probe_limit_event_sources import REQUIRED_COLUMNS  # noqa: E402


class LimitEventSchemaAssetTests(unittest.TestCase):
    def test_pre_migration_backup_rejects_existing_target_tables(self):
        ensure_targets_absent(["daily_price", "stock_basic"])
        with self.assertRaisesRegex(RuntimeError, "raw_kpl_list"):
            ensure_targets_absent(["daily_price", "raw_kpl_list"])

    def test_migration_and_validation_cover_every_target_table(self):
        migration = (
            PROJECT_ROOT / "sql/migrations/008_create_limit_event_raw_schema.sql"
        ).read_text(encoding="utf-8")
        validation = (
            PROJECT_ROOT / "sql/validate_limit_event_schema.sql"
        ).read_text(encoding="utf-8")
        for table_name in TARGET_TABLES:
            self.assertIn(f"CREATE TABLE {table_name}", migration)
            self.assertIn(table_name, validation)

    def test_raw_schema_preserves_every_probed_source_field(self):
        migration = (
            PROJECT_ROOT / "sql/migrations/008_create_limit_event_raw_schema.sql"
        ).read_text(encoding="utf-8")
        table_by_endpoint = {
            "limit_list_d": "raw_limit_list_d",
            "kpl_list": "raw_kpl_list",
            "kpl_concept_cons": "raw_kpl_concept_cons",
            "stk_auction": "raw_stk_auction",
        }
        for endpoint, table_name in table_by_endpoint.items():
            block = migration.split(f"CREATE TABLE {table_name} (", 1)[1]
            block = block.split("\n);", 1)[0]
            for column_name in REQUIRED_COLUMNS[endpoint]:
                alternatives = (f"    {column_name} ", f'    "{column_name}" ')
                self.assertTrue(
                    any(value in block for value in alternatives),
                    f"{table_name}.{column_name}",
                )

    def test_migration_is_dry_run_capable_and_additive(self):
        migration = (
            PROJECT_ROOT / "sql/migrations/008_create_limit_event_raw_schema.sql"
        ).read_text(encoding="utf-8")
        self.assertIn("\\if :{?dry_run}", migration)
        self.assertIn("ROLLBACK;", migration)
        for forbidden in (
            "ALTER TABLE daily_price",
            "ALTER TABLE limit_details",
            "DROP TABLE daily_price",
            "DROP TABLE limit_details",
        ):
            self.assertNotIn(forbidden, migration)

    def test_backup_records_clean_git_and_zero_database_writes(self):
        script = (
            PROJECT_ROOT / "scripts/backup_before_limit_event_migration.py"
        ).read_text(encoding="utf-8")
        self.assertIn("if dirty:", script)
        self.assertIn('"database_rows_modified": 0', script)
        self.assertIn('"contains_table_data": False', script)

    def test_raw_rows_cannot_reference_a_run_for_another_endpoint(self):
        migration = (
            PROJECT_ROOT / "sql/migrations/008_create_limit_event_raw_schema.sql"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "UNIQUE (run_id, source_endpoint)", migration
        )
        self.assertEqual(
            migration.count("FOREIGN KEY (ingest_run_id, source_endpoint)"), 4
        )
        self.assertIn(
            "FOREIGN KEY (run_id, source_endpoint)", migration
        )

    def test_empty_schema_rollback_requires_confirmation_and_empty_tables(self):
        rollback = (
            PROJECT_ROOT
            / "sql/rollback/008_drop_empty_limit_event_raw_schema.sql"
        ).read_text(encoding="utf-8")
        self.assertIn("DROP_EMPTY_LIMIT_EVENT_SCHEMA", rollback)
        self.assertIn("nonempty_tables", rollback)
        self.assertIn("\\if :{?dry_run}", rollback)


if __name__ == "__main__":
    unittest.main()
