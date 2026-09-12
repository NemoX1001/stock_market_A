import os
import sys
import gzip
import hashlib
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine, text


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from deep_fix_streak import is_limit_up  # noqa: E402
from export_report import deduplicate_codes, prepare_strategy_rows  # noqa: E402
from restore_database_drill import validate_target_database  # noqa: E402
from repair_source_gaps import validate_partition  # noqa: E402
from publish_versioned_strategy_picks import (  # noqa: E402
    ensure_version_range_is_empty,
    read_and_verify_manifest,
    verify_backup,
)
from runtime import (  # noqa: E402
    deduplicate_exact_rows,
    latest_open_trade_date,
    replace_trade_date_rows,
    validate_trade_date,
)


class FakePro:
    def trade_cal(self, **kwargs):
        return pd.DataFrame({"cal_date": ["20260724", "20260727"]})


class RuntimeTests(unittest.TestCase):
    def test_validate_trade_date(self):
        self.assertEqual(validate_trade_date("20260728"), "20260728")
        with self.assertRaises(ValueError):
            validate_trade_date("2026-07-28")

    def test_latest_open_trade_date_before_close(self):
        result = latest_open_trade_date(FakePro(), datetime(2026, 7, 28, 15, 0))
        self.assertEqual(result, "20260727")

    def test_replace_trade_date_rows_is_idempotent(self):
        engine = create_engine("sqlite://")
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE prices (trade_date TEXT, ts_code TEXT, close REAL)"))
            conn.execute(text("INSERT INTO prices VALUES ('20260728', 'OLD', 1)"))
        frame = pd.DataFrame(
            [{"trade_date": "20260728", "ts_code": "NEW", "close": 2.0}]
        )
        replace_trade_date_rows(engine, "prices", "20260728", frame)
        replace_trade_date_rows(engine, "prices", "20260728", frame)
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT ts_code, close FROM prices")).all()
        self.assertEqual(rows, [("NEW", 2.0)])

    def test_restore_database_name_is_isolated(self):
        self.assertEqual(
            validate_target_database(
                "stock_db_restore_test_20260728_210000", "stock_db"
            ),
            "stock_db_restore_test_20260728_210000",
        )
        with self.assertRaises(ValueError):
            validate_target_database("stock_db", "stock_db")
        with self.assertRaises(ValueError):
            validate_target_database("unrelated_test", "stock_db")

    def test_fundamental_merge_codes_are_deduplicated(self):
        self.assertEqual(
            deduplicate_codes(["000001.SZ", "000002.SZ", "000001.SZ"]),
            ["000001.SZ", "000002.SZ"],
        )

    def test_only_exact_top_list_rows_are_deduplicated(self):
        frame = pd.DataFrame(
            [
                {"ts_code": "000001.SZ", "reason": "涨幅偏离", "net_buy": 100},
                {"ts_code": "000001.SZ", "reason": "涨幅偏离", "net_buy": 100},
                {"ts_code": "000001.SZ", "reason": "涨幅偏离", "net_buy": 200},
            ]
        )

        result = deduplicate_exact_rows(frame)

        self.assertEqual(len(result), 2)
        self.assertEqual(result["net_buy"].tolist(), [100, 200])

    def test_source_gap_partition_validation(self):
        frame = pd.DataFrame(
            [
                {"ts_code": "000001.SZ", "trade_date": "20260703", "close": 1.0},
                {"ts_code": "000002.SZ", "trade_date": "20260703", "close": 2.0},
            ]
        )
        result = validate_partition(
            frame,
            table_name="daily_basic",
            trade_date="20260703",
            required_columns=["ts_code", "trade_date", "close"],
            minimum_rows=2,
        )
        self.assertEqual(len(result), 2)

        with self.assertRaises(RuntimeError):
            validate_partition(
                pd.concat([frame, frame.iloc[[0]]], ignore_index=True),
                table_name="daily_basic",
                trade_date="20260703",
                required_columns=["ts_code", "trade_date", "close"],
                minimum_rows=2,
            )

    def test_strategy_rows_use_the_database_contract(self):
        frame = pd.DataFrame(
            [
                {"战法": "测试", "代码": "000001.SZ", "名称": "平安银行", "现价": 10.0},
                {"战法": "测试", "代码": "000001.SZ", "名称": "平安银行", "现价": 10.0},
            ]
        )
        result = prepare_strategy_rows("20260728", frame)
        self.assertEqual(
            result.columns.tolist(),
            ["trade_date", "strategy_name", "ts_code", "stock_name", "buy_price"],
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result.iloc[0]["trade_date"], "20260728")

    def test_versioned_publication_manifests_are_verified(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            dry_csv = root / "dry.csv"
            dry_csv.write_text(
                "trade_date,old_count,new_count,added_count,removed_count\n"
                "20260724,2,3,1,0\n",
                encoding="utf-8",
            )
            dry_json = root / "dry.json"
            dry_json.write_text(
                json.dumps(
                    {
                        "result_csv": dry_csv.name,
                        "result_sha256": hashlib.sha256(dry_csv.read_bytes()).hexdigest(),
                        "trade_dates": 1,
                        "start_date": "20260724",
                        "end_date": "20260724",
                        "old_count": 2,
                        "new_count": 3,
                        "added_count": 1,
                        "removed_count": 0,
                        "strategy_sha256": "a" * 64,
                        "git_commit": "b" * 40,
                        "git_dirty": False,
                    }
                ),
                encoding="utf-8",
            )
            metadata, frame, _ = read_and_verify_manifest(dry_json)
            self.assertEqual(metadata["trade_dates"], 1)
            self.assertEqual(len(frame), 1)

            backup = root / "strategy.csv.gz"
            with gzip.open(backup, "wt", encoding="utf-8", newline="") as stream:
                stream.write("trade_date,strategy_name,ts_code,stock_name,buy_price\n")
                stream.write("20260724,测试,000001.SZ,平安银行,10\n")
                stream.write("20260724,测试,000002.SZ,万科A,20\n")
            backup_json = root / "backup.json"
            backup_json.write_text(
                json.dumps(
                    {
                        "database": "stock_db",
                        "start_date": "20260724",
                        "end_date": "20260724",
                        "row_count": 2,
                        "trade_date_count": 1,
                        "file": backup.name,
                        "sha256": hashlib.sha256(backup.read_bytes()).hexdigest(),
                    }
                ),
                encoding="utf-8",
            )
            manifest = verify_backup(backup_json, "20260724", "20260724", 2, 1)
            self.assertEqual(manifest["database"], "stock_db")

    def test_versioned_publication_refuses_existing_rows(self):
        ensure_version_range_is_empty(0)
        with self.assertRaises(RuntimeError):
            ensure_version_range_is_empty(1)


class LimitUpTests(unittest.TestCase):
    def row(self, **overrides):
        values = {
            "ts_code": "600000.SH",
            "name": "普通股票",
            "close": 11.0,
            "up_limit": 11.0,
            "pct_chg": 10.0,
        }
        values.update(overrides)
        return pd.Series(values)

    def test_official_limit_price_has_priority(self):
        self.assertTrue(is_limit_up(self.row(pct_chg=9.2)))

    def test_official_limit_price_rejects_pct_fallback(self):
        self.assertFalse(
            is_limit_up(self.row(close=10.2, up_limit=11.0, pct_chg=10.0))
        )

    def test_main_board_st_missing_limit_is_not_confirmed(self):
        self.assertFalse(
            is_limit_up(self.row(name="ST测试", close=10.5, up_limit=None, pct_chg=4.9))
        )

    def test_chinext_missing_limit_is_not_confirmed(self):
        self.assertFalse(
            is_limit_up(
                self.row(ts_code="300001.SZ", close=12.0, up_limit=None, pct_chg=19.8)
            )
        )


if __name__ == "__main__":
    unittest.main()
