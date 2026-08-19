"""backfill_index_daily_dry_run 纯函数离线测试（不连库、不发请求）。

覆盖：按年分块、index_daily 单块校验（字段/代码/日期/去重）、
补数三分类重叠分析、库内已有行与源端取值一致性比对。
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")

from backfill_index_daily_dry_run import (  # noqa: E402
    INDEX_FIELDS,
    analyze_overlap,
    chunk_years,
    validate_index_frame,
    value_mismatches,
)


def sample_frame(dates=("19901219", "19901220")):
    n = len(dates)
    base = {
        "open": 99.98, "high": 101.0, "low": 98.0, "close": 100.5,
        "pre_close": 100.0, "change": 0.5, "pct_chg": 0.5,
        "vol": 12345.0, "amount": 98765.0,
    }
    return pd.DataFrame({
        "ts_code": ["000001.SH"] * n,
        "trade_date": list(dates),
        **{name: [value + i * 0.01 for i in range(n)]
           for name, value in base.items()},
    })


class ChunkYearsTest(unittest.TestCase):
    def test_single_year(self):
        self.assertEqual(chunk_years("20240101", "20241231"),
                         [("20240101", "20241231")])

    def test_multi_year_boundaries(self):
        self.assertEqual(chunk_years("20231201", "20240115"), [
            ("20231201", "20231231"),
            ("20240101", "20240115"),
        ])

    def test_invalid_date(self):
        with self.assertRaises(ValueError):
            chunk_years("2024-01-01", "20241231")


class ValidateIndexFrameTest(unittest.TestCase):
    def test_ok(self):
        frame = validate_index_frame(
            sample_frame(), ts_code="000001.SH",
            start_date="19900101", end_date="19901231")
        self.assertEqual(list(frame.columns), INDEX_FIELDS)
        self.assertEqual(len(frame), 2)

    def test_missing_column(self):
        with self.assertRaises(RuntimeError):
            validate_index_frame(
                sample_frame().drop(columns=["close"]),
                ts_code="000001.SH",
                start_date="19900101", end_date="19901231")

    def test_wrong_ts_code(self):
        with self.assertRaises(RuntimeError):
            validate_index_frame(
                sample_frame().assign(ts_code="399001.SZ"),
                ts_code="000001.SH",
                start_date="19900101", end_date="19901231")

    def test_bad_date_format(self):
        with self.assertRaises(RuntimeError):
            validate_index_frame(
                sample_frame(dates=("1990-12-19", "19901220")),
                ts_code="000001.SH",
                start_date="19900101", end_date="19901231")

    def test_out_of_range(self):
        with self.assertRaises(RuntimeError):
            validate_index_frame(
                sample_frame(dates=("19900101",)),
                ts_code="000001.SH",
                start_date="19900201", end_date="19901231")

    def test_duplicate_keys(self):
        with self.assertRaises(RuntimeError):
            validate_index_frame(
                sample_frame(dates=("19901219", "19901219")),
                ts_code="000001.SH",
                start_date="19900101", end_date="19901231")

    def test_empty_ok(self):
        frame = validate_index_frame(
            pd.DataFrame(), ts_code="000001.SH",
            start_date="19900101", end_date="19901231")
        self.assertTrue(frame.empty)


class AnalyzeOverlapTest(unittest.TestCase):
    def test_new_and_exists(self):
        self.assertEqual(analyze_overlap(
            {"20200102", "20200103"}, {"20200103"}),
            {"fetched_days": 2, "db_days_in_range": 1,
             "new_days": 1, "exists_days": 1, "db_missing_from_fetch": 0})

    def test_db_missing_from_fetch(self):
        self.assertEqual(analyze_overlap(
            {"20200102"}, {"20200102", "20200103"}),
            {"fetched_days": 1, "db_days_in_range": 2,
             "new_days": 0, "exists_days": 1, "db_missing_from_fetch": 1})


class ValueMismatchesTest(unittest.TestCase):
    def setUp(self):
        self.fetched = sample_frame().copy()
        self.db = self.fetched.copy()

    def test_no_mismatch(self):
        self.assertEqual(value_mismatches(self.fetched, self.db), [])

    def test_close_diff(self):
        db = self.db.copy()
        db.loc[0, "close"] = 999.0
        mismatches = value_mismatches(self.fetched, db)
        self.assertEqual(len(mismatches), 1)
        self.assertEqual(mismatches[0]["fields"], ["close"])
        self.assertEqual(mismatches[0]["trade_date"], "19901219")

    def test_nan_vs_value(self):
        db = self.db.copy()
        db.loc[0, "pct_chg"] = float("nan")
        mismatches = value_mismatches(self.fetched, db)
        self.assertEqual(len(mismatches), 1)
        self.assertEqual(mismatches[0]["fields"], ["pct_chg"])

    def test_both_nan_ok(self):
        fetched = self.fetched.copy()
        db = self.db.copy()
        fetched.loc[0, "close"] = float("nan")
        db.loc[0, "close"] = float("nan")
        self.assertEqual(value_mismatches(fetched, db), [])

    def test_empty_side(self):
        self.assertEqual(value_mismatches(pd.DataFrame(), self.db), [])


if __name__ == "__main__":
    unittest.main()
