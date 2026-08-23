"""backfill_fut_daily_dry_run 纯函数离线测试（不连库、不发请求）。

覆盖：fut_daily 单块校验（字段/代码/日期/区间/去重/空块）、参数校验。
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

from backfill_fut_daily_dry_run import (  # noqa: E402
    FUT_FIELDS,
    validate_fut_frame,
    validate_parameters,
)


def sample_frame(dates=("20200102", "20200103"), ts_code="AU.SHF"):
    n = len(dates)
    base = {
        "pre_close": 348.0, "pre_settle": 348.2, "open": 348.5,
        "high": 351.0, "low": 347.0, "close": 350.0, "settle": 349.9,
        "change1": 2.0, "change2": 1.8, "vol": 10000.0, "amount": 300000.0,
        "oi": 180000.0, "oi_chg": None,
    }
    return pd.DataFrame({
        "ts_code": [ts_code] * n,
        "trade_date": list(dates),
        **{name: [None if value is None else value + i * 0.01
                   for i in range(n)]
           for name, value in base.items()},
    })


class ValidateFutFrameTest(unittest.TestCase):
    def test_valid(self):
        frame = validate_fut_frame(
            sample_frame(), ts_code="AU.SHF",
            start_date="20200101", end_date="20200131",
        )
        self.assertEqual(len(frame), 2)
        self.assertEqual(sorted(frame.columns), sorted(FUT_FIELDS))

    def test_empty(self):
        frame = validate_fut_frame(
            pd.DataFrame(), ts_code="AU.SHF",
            start_date="20200101", end_date="20200131",
        )
        self.assertTrue(frame.empty)
        self.assertEqual(list(frame.columns), FUT_FIELDS)

    def test_missing_field(self):
        frame = sample_frame().drop(columns=["settle"])
        with self.assertRaises(RuntimeError):
            validate_fut_frame(
                frame, ts_code="AU.SHF",
                start_date="20200101", end_date="20200131",
            )

    def test_wrong_code(self):
        frame = sample_frame(ts_code="CU.SHF")
        with self.assertRaises(RuntimeError):
            validate_fut_frame(
                frame, ts_code="AU.SHF",
                start_date="20200101", end_date="20200131",
            )

    def test_bad_date(self):
        frame = sample_frame(dates=("2020-01-02",))
        with self.assertRaises(RuntimeError):
            validate_fut_frame(
                frame, ts_code="AU.SHF",
                start_date="20200101", end_date="20200131",
            )

    def test_out_of_range(self):
        frame = sample_frame(dates=("20191231",))
        with self.assertRaises(RuntimeError):
            validate_fut_frame(
                frame, ts_code="AU.SHF",
                start_date="20200101", end_date="20200131",
            )

    def test_duplicate_key(self):
        frame = sample_frame(dates=("20200102", "20200102"))
        with self.assertRaises(RuntimeError):
            validate_fut_frame(
                frame, ts_code="AU.SHF",
                start_date="20200101", end_date="20200131",
            )


class ValidateParametersTest(unittest.TestCase):
    def test_valid(self):
        validate_parameters(
            requests_per_minute=60, request_budget=200, max_attempts=3,
        )

    def test_bad_rpm(self):
        with self.assertRaises(ValueError):
            validate_parameters(
                requests_per_minute=0, request_budget=200, max_attempts=3,
            )

    def test_budget_too_small(self):
        with self.assertRaises(ValueError):
            validate_parameters(
                requests_per_minute=60, request_budget=1, max_attempts=3,
            )

    def test_bad_attempts(self):
        with self.assertRaises(ValueError):
            validate_parameters(
                requests_per_minute=60, request_budget=200, max_attempts=0,
            )


if __name__ == "__main__":
    unittest.main()
