from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd
from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
os.environ.setdefault(
    "STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test",
)
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

import regime_forward_tracker
import update_fina
import validate_daily_artifacts


class ArtifactValidationTests(unittest.TestCase):
    def _write_book(self, path: Path, sheets: set[str]) -> None:
        workbook = Workbook()
        first = next(iter(sheets))
        workbook.active.title = first
        for title in sorted(sheets - {first}):
            workbook.create_sheet(title)
        workbook.save(path)
        workbook.close()

    def test_valid_base_and_three_line_workbooks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            reports = Path(tmp)
            date = "20260923"
            self._write_book(
                reports / f"复盘_{date}_专业版.xlsx",
                validate_daily_artifacts.BASE_REQUIRED_SHEETS,
            )
            self._write_book(
                reports / f"复盘_{date}_专业版_明日策略_三线.xlsx",
                validate_daily_artifacts.TRI_REQUIRED_SHEETS,
            )
            self.assertEqual(
                validate_daily_artifacts.validate_daily_artifacts(
                    date, reports,
                ),
                [],
            )

    def test_missing_sheet_and_formula_error_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            reports = Path(tmp)
            date = "20260923"
            path = reports / f"复盘_{date}_专业版.xlsx"
            self._write_book(path, {"总览"})
            workbook = validate_daily_artifacts.load_workbook(path)
            workbook["总览"]["A1"] = "#REF!"
            workbook.save(path)
            workbook.close()
            errors = validate_daily_artifacts.validate_daily_artifacts(
                date, reports, require_three_line=False,
            )
            self.assertTrue(any("缺少 sheet" in item for item in errors))
            self.assertTrue(any("#REF!" in item for item in errors))


class FinancialIncrementTests(unittest.TestCase):
    def test_permission_failure_never_publishes_or_scans_stocks(self):
        with mock.patch.object(update_fina.pro, "fina_indicator_vip", side_effect=RuntimeError("permission")), \
             mock.patch.object(update_fina, "_publish_period") as publish, \
             mock.patch.object(update_fina, "get_all_stocks") as scan:
            with self.assertRaises(RuntimeError):
                update_fina.update_financial_indicator(announcement_date="20260924")
        publish.assert_not_called()
        scan.assert_not_called()

    def test_wrong_announcement_date_never_publishes(self):
        with mock.patch.object(update_fina.pro, "fina_indicator_vip", return_value=pd.DataFrame({"ann_date": ["20260923"]})), \
             mock.patch.object(update_fina, "_publish_period") as publish:
            with self.assertRaises(RuntimeError):
                update_fina.update_financial_indicator(announcement_date="20260924")
        publish.assert_not_called()

    def test_repeated_full_page_never_publishes(self):
        frame = pd.DataFrame({"ann_date": ["20260924"] * 100})
        with mock.patch.object(update_fina.pro, "fina_indicator_vip", return_value=frame), \
             mock.patch.object(update_fina.time, "sleep"), \
             mock.patch.object(update_fina, "_publish_period") as publish:
            with self.assertRaises(RuntimeError):
                update_fina.update_financial_indicator(announcement_date="20260924")
        publish.assert_not_called()

    def test_default_mode_queries_only_announcement_date(self):
        with mock.patch.object(
            update_fina.pro, "fina_indicator_vip",
            return_value=pd.DataFrame(),
        ) as fetch, mock.patch.object(
            update_fina, "get_all_stocks",
            side_effect=AssertionError("incremental mode must not scan all stocks"),
        ):
            update_fina.update_financial_indicator(
                announcement_date="20260924",
            )
        fetch.assert_called_once_with(ann_date="20260924", limit=100, offset=0)

    def test_incremental_mode_publishes_every_disclosed_period(self):
        frame = pd.DataFrame({
            "ts_code": ["000001.SZ", "000002.SZ"],
            "ann_date": ["20260924", "20260924"],
            "end_date": ["20260630", "20260331"],
        })
        with mock.patch.object(
            update_fina.pro, "fina_indicator_vip", return_value=frame,
        ), mock.patch.object(
            update_fina, "_publish_period",
        ) as publish:
            update_fina.update_financial_indicator(
                announcement_date="20260924",
            )
        self.assertEqual(
            [call.args[0] for call in publish.call_args_list],
            ["20260331", "20260630"],
        )
        self.assertEqual(
            [len(call.args[1]) for call in publish.call_args_list],
            [1, 1],
        )


class StrategyReadinessTests(unittest.TestCase):
    def test_insufficient_sample_blocks_parameter_change(self):
        result = regime_forward_tracker.readiness_for_bucket(
            39,
            {
                "n": 29,
                "mean": 0.02,
                "profit_factor": 2.0,
                "max_drawdown": -0.05,
            },
        )
        self.assertFalse(result["eligible_for_parameter_change"])
        self.assertEqual(result["status"], "insufficient_sample")

    def test_sufficient_profitable_sample_is_eligible(self):
        result = regime_forward_tracker.readiness_for_bucket(
            40,
            {
                "n": 30,
                "mean": 0.01,
                "profit_factor": 1.2,
                "max_drawdown": -0.10,
            },
        )
        self.assertTrue(result["eligible_for_parameter_change"])
        self.assertEqual(result["status"], "eligible")


if __name__ == "__main__":
    unittest.main()
