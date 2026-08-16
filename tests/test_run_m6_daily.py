"""run_m6_daily 每日编排离线测试（不连库）。

覆盖：next_weekday 周历回退、策略/预案 sheet 行构建、Excel 追加
（含幂等重跑与原文件不被覆盖）、速览卡（信号日/空仓日）、信号 CSV 聚合
bool 转换。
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

from run_m6_daily import (  # noqa: E402
    PLAN_SHEET,
    STRATEGY_SHEET,
    append_plan_sheets,
    build_md_card,
    build_plan_rows,
    build_strategy_rows,
    load_all_signals,
    next_weekday,
)


def base_meta(**overrides: object) -> dict:
    meta: dict = {
        "trade_date": "20260814",
        "t1_date": "20260817",
        "t1_source_label": "周历估算（节假日请以实际交易日历为准）",
        "generated_at": "2026-08-15 10:00:00",
        "market_state": "up",
        "overheat_skip": False,
        "max_board_height": 5,
        "theme_leaders": 1,
        "signal_count": 0,
        "selection": "main",
        "empty_reason": "市场状态 up（近 20 日上证累计 ≥2%），冻结空仓",
    }
    meta.update(overrides)
    return meta


def base_signal(**overrides: object) -> dict:
    row: dict = {
        "trade_date": "20260814",
        "ts_code": "600000.SH",
        "name": "测试票",
        "layer": "L1",
        "board_streak": 1,
        "theme_leader": True,
        "overheat": False,
        "market_state_up": False,
        "up_limit": 10.5,
        "is_sel_f4": False,
        "one_word_t_open": False,
    }
    row.update(overrides)
    return row


class NextWeekdayTest(unittest.TestCase):
    def test_friday_to_monday(self) -> None:
        self.assertEqual(next_weekday("20260814"), "20260817")

    def test_thursday_to_friday(self) -> None:
        self.assertEqual(next_weekday("20260813"), "20260814")

    def test_saturday_skipped(self) -> None:
        self.assertEqual(next_weekday("20260815"), "20260817")


class BuildRowsTest(unittest.TestCase):
    def test_strategy_rows(self) -> None:
        frame = pd.DataFrame([
            base_signal(),
            base_signal(ts_code="600001.SH", one_word_t_open=True,
                        name="一字票", layer="L2"),
        ])
        rows = build_strategy_rows(frame)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][1], "600000.SH")
        self.assertEqual(rows[0][6], "10.5")
        self.assertIn("竞价≤挂单价买入", rows[0][9])
        self.assertIn("一字板不追价", rows[1][9])

    def test_plan_rows_action(self) -> None:
        frame = pd.DataFrame([
            base_signal(),
            base_signal(ts_code="600001.SH", one_word_t_open=True),
        ])
        rows = build_plan_rows(frame)
        self.assertEqual(len(rows), 2)
        self.assertIn("不追价", rows[0][5])
        self.assertIn("不挂单", rows[1][5])


class AppendPlanSheetsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.source = self.dir / "复盘_20260814_专业版.xlsx"
        self.target = self.dir / "复盘_20260814_专业版_明日策略.xlsx"
        workbook = Workbook()
        ws = workbook.active
        ws.title = "总览"
        ws["A1"] = "原复盘内容"
        workbook.save(self.source)
        workbook.close()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_append_and_idempotent(self) -> None:
        signals = pd.DataFrame([base_signal()])
        meta = base_meta(signal_count=1, market_state="down", empty_reason="")
        append_plan_sheets(self.source, self.target, meta,
                           build_strategy_rows(signals),
                           build_plan_rows(signals))
        workbook = load_workbook(self.target)
        self.assertEqual(workbook.sheetnames[0], "总览")
        self.assertEqual(workbook.sheetnames[1:3],
                         [STRATEGY_SHEET, PLAN_SHEET])
        self.assertEqual(workbook["总览"]["A1"].value, "原复盘内容")
        strategy = workbook[STRATEGY_SHEET]
        strategy_text = " ".join(
            str(cell.value) for row in strategy.iter_rows()
            for cell in row if cell.value is not None
        )
        self.assertIn("20260814", str(strategy["A1"].value))
        self.assertIn("20260817", str(strategy["A1"].value))
        self.assertIn("信号数：1", strategy_text)
        self.assertIn("600000.SH", strategy_text)
        self.assertIn("20260817", str(workbook[PLAN_SHEET]["A1"].value))
        workbook.close()
        original = load_workbook(self.source)
        self.assertNotIn(STRATEGY_SHEET, original.sheetnames)
        original.close()
        append_plan_sheets(self.source, self.target, meta,
                           build_strategy_rows(signals),
                           build_plan_rows(signals))
        workbook = load_workbook(self.target)
        self.assertEqual(workbook.sheetnames.count(STRATEGY_SHEET), 1)
        self.assertEqual(workbook.sheetnames.count(PLAN_SHEET), 1)
        workbook.close()

    def test_empty_day_sheets(self) -> None:
        append_plan_sheets(self.source, self.target, base_meta(), [], [])
        workbook = load_workbook(self.target)
        strategy_text = " ".join(
            str(cell.value) for row in workbook[STRATEGY_SHEET].iter_rows()
            for cell in row if cell.value is not None
        )
        self.assertIn("无信号", strategy_text)
        self.assertIn("空仓", strategy_text)
        plan_text = " ".join(
            str(cell.value) for row in workbook[PLAN_SHEET].iter_rows()
            for cell in row if cell.value is not None
        )
        self.assertIn("今日无信号", plan_text)
        workbook.close()


class BuildMdCardTest(unittest.TestCase):
    def test_signal_day(self) -> None:
        signals = pd.DataFrame([base_signal()])
        card = build_md_card(
            base_meta(signal_count=1, market_state="down", empty_reason=""),
            signals,
        )
        self.assertIn("明日策略速览（20260817）", card)
        self.assertIn("数据截至：20260814", card)
        self.assertIn("信号数：1", card)
        self.assertIn("| 600000.SH |", card)
        self.assertIn("9:25 检查清单", card)

    def test_empty_day(self) -> None:
        card = build_md_card(base_meta(), pd.DataFrame())
        self.assertIn("> 空仓：市场状态 up", card)
        self.assertIn("无挂单操作", card)
        self.assertNotIn("| 600000.SH |", card)


class LoadAllSignalsTest(unittest.TestCase):
    def test_bool_conversion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "T_20260814.csv").write_text(
                "trade_date,ts_code,name,layer,board_streak,theme_leader,"
                "overheat,market_state_up,is_sel_f4,one_word_t_open,"
                "excluded\n"
                "20260814,600000.SH,测试,L1,1,True,False,False,False,"
                "False,False\n",
                encoding="utf-8",
            )
            frame = load_all_signals(directory)
            self.assertEqual(len(frame), 1)
            self.assertTrue(frame.iloc[0]["theme_leader"])
            self.assertFalse(frame.iloc[0]["one_word_t_open"])


if __name__ == "__main__":
    unittest.main()
