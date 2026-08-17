"""run_s2_7_daily 每日编排纯函数离线测试（不连库）。

覆盖：策略/预案行构建、Excel 追加（幂等、原文件不覆盖）、速览卡（有信号/无信号）。
"""
from __future__ import annotations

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

from openpyxl import Workbook, load_workbook  # noqa: E402

from run_s2_7_daily import (  # noqa: E402
    PLAN_SHEET,
    STRATEGY_SHEET,
    append_bc1_sheets,
    build_md_card,
    build_plan_rows,
    build_strategy_rows,
)


def signal_frame() -> pd.DataFrame:
    return pd.DataFrame([
        {"ts_code": "601609.SH", "name": "金田股份", "layer": "L1",
         "board_streak": 1, "up_limit": 10.95, "one_word_t_open": False,
         "theme_lead_share_delta": 0.03125, "lg_imb": -0.05},
        {"ts_code": "600001.SH", "name": "一字", "layer": "L1",
         "board_streak": 1, "up_limit": 10.0, "one_word_t_open": True,
         "theme_lead_share_delta": 0.02, "lg_imb": 0.0},
    ])


def meta(signal_count: int | None = None) -> dict:
    return {
        "trade_date": "20260814", "t1_date": "20260817",
        "t1_source_label": "库内下一交易日",
        "generated_at": "2026-08-14 18:00:00",
        "signal_count": 1 if signal_count is None else signal_count,
        "a1": 1, "bc1": 1,
        "sentiment": "中", "market_state": "up", "max_board_height": 5,
        "seal_med": "0.0662555", "b_share_threshold": "0.0161",
    }


class BuildRowsTest(unittest.TestCase):
    def test_strategy_rows(self) -> None:
        rows = build_strategy_rows(signal_frame())
        self.assertEqual(len(rows), 2)
        by_code = {row[1]: row for row in rows}
        self.assertIn("竞价≤挂单价买入", by_code["601609.SH"][9])
        self.assertIn("一字板不追价", by_code["600001.SH"][9])

    def test_plan_rows(self) -> None:
        rows = build_plan_rows(signal_frame())
        self.assertEqual(len(rows), 2)
        by_code = {row[0]: row for row in rows}
        self.assertIn("按挂单价买入", by_code["601609.SH"][7])
        self.assertIn("不挂单", by_code["600001.SH"][7])


class AppendBc1SheetsTest(unittest.TestCase):
    def test_append_and_source_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source = directory / "复盘_20260814_专业版.xlsx"
            target = directory / "复盘_20260814_专业版_明日策略_BC1.xlsx"
            wb = Workbook()
            ws = wb.active
            ws.title = "总览"
            ws["A1"] = "原复盘"
            wb.create_sheet("连板梯队")
            wb.save(source)
            wb.close()

            append_bc1_sheets(
                source, target, meta(),
                build_strategy_rows(signal_frame()),
                build_plan_rows(signal_frame()),
            )
            out = load_workbook(target)
            self.assertEqual(
                out.sheetnames,
                ["总览", STRATEGY_SHEET, PLAN_SHEET, "连板梯队"],
            )
            self.assertIn("BC1", out[STRATEGY_SHEET]["A1"].value)
            self.assertIn("BC1", out[PLAN_SHEET]["A1"].value)
            out.close()
            source_wb = load_workbook(source)
            self.assertNotIn(STRATEGY_SHEET, source_wb.sheetnames)
            source_wb.close()


class BuildMdCardTest(unittest.TestCase):
    def test_signal_card(self) -> None:
        card = build_md_card(meta(1), signal_frame())
        self.assertIn("S2-7 BC1", card)
        self.assertIn("601609.SH", card)
        self.assertIn("9:25 检查清单", card)

    def test_no_signal_card(self) -> None:
        card = build_md_card(meta(0), signal_frame().iloc[0:0])
        self.assertIn("无信号", card)


if __name__ == "__main__":
    unittest.main()
