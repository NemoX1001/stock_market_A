"""run_s2_6_daily 每日编排离线测试（不连库）。

覆盖：A 线信号 CSV 装载（fmt 规范化单元格）、a1 可成交掩码、并行记账计数、
策略/预案 sheet 行构建、Excel 追加（含幂等重跑、原文件不被覆盖、策略差异
对照标注存在）、速览卡（信号日/无信号日）。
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

from run_s2_6_daily import (  # noqa: E402
    PLAN_SHEET,
    STRATEGY_SHEET,
    a1_signal_mask,
    append_a_line_sheets,
    build_md_card,
    build_plan_rows,
    build_strategy_rows,
    load_a_line_signal_csv,
    parallel_counts,
)

CSV_HEADERS = (
    "trade_date,ts_code,name,layer,board_streak,theme_leader,up_limit,"
    "one_word_t_open,excluded,market_state,sentiment,seal_med,"
    "max_board_height,is_a1,is_a2,is_a3,is_a4,is_b1\n"
)


def base_csv_line(
    ts_code: str = "600000.SH",
    is_a1: str = "1",
    one_word: str = "0",
    excluded: str = "0",
    up_limit: str = "10.5",
    **overrides: str,
) -> str:
    values = {
        "trade_date": "20260814",
        "ts_code": ts_code,
        "name": "测试票",
        "layer": "L1",
        "board_streak": "1",
        "theme_leader": "0",
        "up_limit": up_limit,
        "one_word_t_open": one_word,
        "excluded": excluded,
        "market_state": "up",
        "sentiment": "中",
        "seal_med": "0.0662555",
        "max_board_height": "5",
        "is_a1": is_a1,
        "is_a2": "0",
        "is_a3": "0",
        "is_a4": "1",
        "is_b1": "0",
    }
    values.update(overrides)
    return ",".join(values[column] for column in values)


def base_meta(**overrides: object) -> dict:
    meta: dict = {
        "trade_date": "20260814",
        "t1_date": "20260817",
        "t1_source_label": "周历估算（节假日请以实际交易日历为准）",
        "generated_at": "2026-08-16 10:00:00",
        "signal_count": 1,
        "parallel": {"a1": 1, "a2": 0, "a3": 0, "a4": 1, "b1": 0},
        "sentiment": "中",
        "market_state": "up",
        "max_board_height": 5,
        "seal_med": "0.0662555",
    }
    meta.update(overrides)
    return meta


def sample_frame() -> pd.DataFrame:
    csv_text = CSV_HEADERS + base_csv_line() + "\n" + base_csv_line(
        ts_code="600001.SH", name="一字票", layer="L2",
        one_word="1", is_a2="1",
    ) + "\n" + base_csv_line(
        ts_code="600002.SH", name="非A1", is_a1="0",
    )
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "T_20260814.csv"
        path.write_text(csv_text, encoding="utf-8")
        return load_a_line_signal_csv(path)


class LoadCsvTest(unittest.TestCase):
    def test_bool_and_numeric_parsing(self) -> None:
        frame = sample_frame()
        self.assertEqual(len(frame), 3)
        self.assertTrue(frame.iloc[0]["is_a1"])
        self.assertTrue(frame.iloc[0]["is_a4"])
        self.assertFalse(frame.iloc[0]["is_a3"])
        self.assertTrue(frame.iloc[1]["one_word_t_open"])
        self.assertFalse(frame.iloc[2]["is_a1"])
        self.assertEqual(frame.iloc[0]["up_limit"], 10.5)

    def test_missing_column(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "T_20260814.csv"
            path.write_text("trade_date,ts_code\n20260814,600000.SH\n",
                            encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "缺少列"):
                load_a_line_signal_csv(path)


class ALineMaskTest(unittest.TestCase):
    def test_a1_signal_mask(self) -> None:
        frame = sample_frame()
        mask = a1_signal_mask(frame)
        self.assertEqual(int(mask.sum()), 1)
        self.assertTrue(mask.iloc[0])
        self.assertFalse(mask.iloc[1])  # 一字板不可成交
        self.assertFalse(mask.iloc[2])  # 非 a1

    def test_parallel_counts(self) -> None:
        counts = parallel_counts(sample_frame())
        self.assertEqual(counts["a1"], 2)   # 全量含一字板
        self.assertEqual(counts["a2"], 1)
        self.assertEqual(counts["a4"], 3)
        self.assertEqual(counts["b1"], 0)


class BuildRowsTest(unittest.TestCase):
    def test_strategy_rows(self) -> None:
        frame = sample_frame()
        signals = frame[a1_signal_mask(frame)].copy()
        rows = build_strategy_rows(signals)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], "600000.SH")
        self.assertEqual(rows[0][5], "10.5")
        self.assertIn("竞价≤挂单价买入", rows[0][7])

    def test_plan_rows_action(self) -> None:
        frame = sample_frame()
        signals = frame[a1_signal_mask(frame)].copy()
        rows = build_plan_rows(signals)
        self.assertEqual(len(rows), 1)
        self.assertIn("不追价", rows[0][5])
        self.assertIn("s26/trades.csv", rows[0][6])


class AppendSheetsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.source = self.dir / "复盘_20260814_专业版.xlsx"
        self.target = self.dir / "复盘_20260814_专业版_明日策略_A线.xlsx"
        workbook = Workbook()
        ws = workbook.active
        ws.title = "总览"
        ws["A1"] = "原复盘内容"
        workbook.save(self.source)
        workbook.close()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_append_and_idempotent(self) -> None:
        frame = sample_frame()
        signals = frame[a1_signal_mask(frame)].copy()
        meta = base_meta()
        append_a_line_sheets(self.source, self.target, meta,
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
        self.assertIn("20260817", str(strategy["A1"].value))
        self.assertIn("策略差异对照", strategy_text)
        self.assertIn("M6 v2", strategy_text)
        self.assertIn("全环境交易", strategy_text)
        self.assertIn("600000.SH", strategy_text)
        self.assertIn("a2=0", strategy_text)
        self.assertIn("V1(2%) 条件退出", strategy_text)
        plan = workbook[PLAN_SHEET]
        plan_text = " ".join(
            str(cell.value) for row in plan.iter_rows()
            for cell in row if cell.value is not None
        )
        self.assertIn("20260817", str(plan["A1"].value))
        self.assertIn("A线无空仓规则", plan_text)
        self.assertIn("cond_hold=1", plan_text)
        self.assertIn("持有至 T+2 开盘卖", plan_text)
        workbook.close()
        original = load_workbook(self.source)
        self.assertNotIn(STRATEGY_SHEET, original.sheetnames)
        original.close()
        append_a_line_sheets(self.source, self.target, meta,
                             build_strategy_rows(signals),
                             build_plan_rows(signals))
        workbook = load_workbook(self.target)
        self.assertEqual(workbook.sheetnames.count(STRATEGY_SHEET), 1)
        self.assertEqual(workbook.sheetnames.count(PLAN_SHEET), 1)
        workbook.close()

    def test_empty_day_sheets(self) -> None:
        append_a_line_sheets(self.source, self.target,
                             base_meta(signal_count=0,
                                       parallel={"a1": 1, "a2": 0, "a3": 0,
                                                 "a4": 1, "b1": 0}),
                             [], [])
        workbook = load_workbook(self.target)
        strategy_text = " ".join(
            str(cell.value) for row in workbook[STRATEGY_SHEET].iter_rows()
            for cell in row if cell.value is not None
        )
        self.assertIn("无信号", strategy_text)
        self.assertIn("并行记账", strategy_text)
        plan_text = " ".join(
            str(cell.value) for row in workbook[PLAN_SHEET].iter_rows()
            for cell in row if cell.value is not None
        )
        self.assertIn("今日 a1 无信号", plan_text)
        workbook.close()


class BuildMdCardTest(unittest.TestCase):
    def test_signal_day(self) -> None:
        frame = sample_frame()
        signals = frame[a1_signal_mask(frame)].copy()
        card = build_md_card(base_meta(), signals)
        self.assertIn("明日策略速览·A线速翻倍（20260817）", card)
        self.assertIn("数据截至：20260814", card)
        self.assertIn("策略差异（M6 v2 冻结线 vs S2-6 A线研究线）", card)
        self.assertIn("| 600000.SH |", card)
        self.assertIn("9:25 检查清单", card)
        self.assertIn("cond_hold=1", card)

    def test_empty_day(self) -> None:
        card = build_md_card(base_meta(signal_count=0), pd.DataFrame())
        self.assertIn("a1 无信号", card)
        self.assertIn("无挂单操作", card)
        self.assertNotIn("| 600000.SH |", card)


if __name__ == "__main__":
    unittest.main()
