"""backfill_fina_history_dry_run 纯函数离线测试（不连库、不发请求）。

覆盖：报告期生成、缺失期判定、代码分批、上市日过滤、单批校验、
ann_date 去重、库表列对齐、参数校验。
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

from backfill_fina_history_dry_run import (  # noqa: E402
    REQUIRED_FIELDS,
    chunk_codes,
    dedup_keep_latest,
    eligible_codes,
    missing_periods,
    quarter_periods,
    reindex_to_table,
    validate_fina_frame,
    validate_parameters,
)


def sample_fina_frame(period="20181231", codes=("601899.SH", "600362.SH"),
                      ann_dates=("20190323", "20190329")):
    n = len(codes)
    return pd.DataFrame({
        "ts_code": list(codes),
        "end_date": [period] * n,
        "ann_date": list(ann_dates),
        "eps": [0.5 + i * 0.1 for i in range(n)],
        "roe": [12.0 + i for i in range(n)],
        "gross_margin": [25.0 + i for i in range(n)],
        "profit_dedt": [100.0 + i for i in range(n)],
        "netprofit_yoy": [30.0 + i for i in range(n)],
        "tr_yoy": [20.0 + i for i in range(n)],
        "debt_to_assets": [50.0 + i for i in range(n)],
    })


class QuarterPeriodsTest(unittest.TestCase):
    def test_single_full_year(self):
        self.assertEqual(
            quarter_periods(2017, "20171231"),
            ["20170331", "20170630", "20170930", "20171231"],
        )

    def test_end_mid_year(self):
        self.assertEqual(quarter_periods(2017, "20170630"),
                         ["20170331", "20170630"])

    def test_multi_year(self):
        self.assertEqual(
            quarter_periods(2017, "20180630"),
            ["20170331", "20170630", "20170930", "20171231",
             "20180331", "20180630"],
        )

    def test_end_before_start(self):
        with self.assertRaises(ValueError):
            quarter_periods(2019, "20181231")

    def test_invalid_end_date(self):
        with self.assertRaises(ValueError):
            quarter_periods(2017, "2017-12-31")


class MissingPeriodsTest(unittest.TestCase):
    def test_threshold(self):
        periods = ["20170331", "20170630", "20170930"]
        existing = {"20170630": 5000, "20170930": 50}
        self.assertEqual(
            missing_periods(periods, existing, threshold=100),
            ["20170331", "20170930"],
        )


class ChunkCodesTest(unittest.TestCase):
    def test_exact(self):
        self.assertEqual(chunk_codes(["a", "b", "c", "d"], 2),
                         [["a", "b"], ["c", "d"]])

    def test_remainder(self):
        self.assertEqual(chunk_codes(["a", "b", "c"], 2),
                         [["a", "b"], ["c"]])

    def test_empty(self):
        self.assertEqual(chunk_codes([], 2), [])


class EligibleCodesTest(unittest.TestCase):
    def test_filter(self):
        frame = pd.DataFrame({
            "ts_code": ["A", "B", "C"],
            "list_date": ["20180101", "20200101", None],
        })
        self.assertEqual(eligible_codes(frame, "20181231"), ["A", "C"])

    def test_empty(self):
        self.assertEqual(eligible_codes(pd.DataFrame(), "20181231"), [])


class ValidateFinaFrameTest(unittest.TestCase):
    def test_valid(self):
        frame = validate_fina_frame(sample_fina_frame(), period="20181231")
        self.assertEqual(len(frame), 2)
        self.assertTrue(REQUIRED_FIELDS.issubset(set(frame.columns)))

    def test_empty(self):
        frame = validate_fina_frame(pd.DataFrame(), period="20181231")
        self.assertTrue(frame.empty)

    def test_missing_required(self):
        frame = sample_fina_frame().drop(columns=["roe"])
        with self.assertRaises(RuntimeError):
            validate_fina_frame(frame, period="20181231")

    def test_bad_period(self):
        frame = sample_fina_frame(period="20180630")
        with self.assertRaises(RuntimeError):
            validate_fina_frame(frame, period="20181231")


class DedupKeepLatestTest(unittest.TestCase):
    def test_keep_latest_ann(self):
        frame = pd.DataFrame({
            "ts_code": ["A", "A"],
            "end_date": ["20181231", "20181231"],
            "ann_date": ["20190301", "20190501"],
            "roe": [10.0, 12.0],
        })
        result = dedup_keep_latest(frame)
        self.assertEqual(len(result), 1)
        self.assertEqual(result.iloc[0]["ann_date"], "20190501")
        self.assertEqual(result.iloc[0]["roe"], 12.0)

    def test_nan_ann_not_kept(self):
        frame = pd.DataFrame({
            "ts_code": ["A", "A"],
            "end_date": ["20181231", "20181231"],
            "ann_date": ["20190501", None],
            "roe": [12.0, 11.0],
        })
        result = dedup_keep_latest(frame)
        self.assertEqual(len(result), 1)
        self.assertEqual(result.iloc[0]["ann_date"], "20190501")
        self.assertEqual(result.iloc[0]["roe"], 12.0)


class ReindexToTableTest(unittest.TestCase):
    def test_fill_missing_none(self):
        frame = pd.DataFrame({"ts_code": ["A"], "roe": [10.0]})
        result = reindex_to_table(frame, ["ts_code", "roe", "gross_margin"])
        self.assertEqual(list(result.columns), ["ts_code", "roe", "gross_margin"])
        self.assertIsNone(result.iloc[0]["gross_margin"])

    def test_nan_to_none(self):
        frame = pd.DataFrame({"ts_code": ["A"], "roe": [float("nan")]})
        result = reindex_to_table(frame, ["ts_code", "roe"])
        self.assertIsNone(result.iloc[0]["roe"])


class ValidateParametersTest(unittest.TestCase):
    def test_valid(self):
        validate_parameters(start_year=2017, batch_size=100,
                            requests_per_minute=60, request_budget=1200,
                            max_attempts=3)

    def test_bad_start_year(self):
        with self.assertRaises(ValueError):
            validate_parameters(start_year=1800, batch_size=100,
                                requests_per_minute=60, request_budget=1200,
                                max_attempts=3)

    def test_bad_batch_size(self):
        with self.assertRaises(ValueError):
            validate_parameters(start_year=2017, batch_size=0,
                                requests_per_minute=60, request_budget=1200,
                                max_attempts=3)

    def test_bad_rpm(self):
        with self.assertRaises(ValueError):
            validate_parameters(start_year=2017, batch_size=100,
                                requests_per_minute=0, request_budget=1200,
                                max_attempts=3)

    def test_bad_budget(self):
        with self.assertRaises(ValueError):
            validate_parameters(start_year=2017, batch_size=100,
                                requests_per_minute=60, request_budget=1,
                                max_attempts=3)


if __name__ == "__main__":
    unittest.main()
