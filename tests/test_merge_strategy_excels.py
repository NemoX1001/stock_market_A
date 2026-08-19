"""merge_strategy_excels 三线 Excel 合并离线测试（不连库）。

覆盖：sheet 顺序（总览 → M6 两 sheet → A线 两 sheet → BC1 两 sheet → 其余）、
三线 sheet 的策略线标注、幂等重跑、原 M6/A线/BC1 单线文件不被改动、缺文件报错。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")

from openpyxl import Workbook, load_workbook  # noqa: E402

from merge_strategy_excels import (  # noqa: E402
    A1_PLAN_SHEET,
    A1_STRATEGY_SHEET,
    BC1_PLAN_SHEET,
    BC1_STRATEGY_SHEET,
    M6_PLAN_SHEET,
    M6_STRATEGY_SHEET,
    merge_tri_excel,
)


def build_source_workbook(
    path: Path,
    strategy_sheet: str,
    plan_sheet: str,
) -> None:
    workbook = Workbook()
    ws = workbook.active
    ws.title = "总览"
    ws["A1"] = "原复盘内容"
    strategy = workbook.create_sheet(strategy_sheet)
    strategy["A1"] = f"明日策略（{strategy_sheet}）"
    strategy["A4"] = "【核心结论】"
    plan = workbook.create_sheet(plan_sheet)
    plan["A1"] = f"9:25 竞价预案（{plan_sheet}）"
    workbook.create_sheet("连板梯队")
    workbook.save(path)
    workbook.close()


class MergeTriExcelTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.m6 = self.dir / "复盘_20260814_专业版_明日策略.xlsx"
        self.a1 = self.dir / "复盘_20260814_专业版_明日策略_A线.xlsx"
        self.bc1 = self.dir / "复盘_20260814_专业版_明日策略_BC1.xlsx"
        self.target = self.dir / "复盘_20260814_专业版_明日策略_三线.xlsx"
        build_source_workbook(self.m6, M6_STRATEGY_SHEET, M6_PLAN_SHEET)
        build_source_workbook(self.a1, A1_STRATEGY_SHEET, A1_PLAN_SHEET)
        build_source_workbook(self.bc1, BC1_STRATEGY_SHEET, BC1_PLAN_SHEET)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_sheet_order_and_annotations(self) -> None:
        merge_tri_excel(self.m6, self.a1, self.bc1, self.target)
        workbook = load_workbook(self.target)
        self.assertEqual(
            workbook.sheetnames,
            ["总览", M6_STRATEGY_SHEET, M6_PLAN_SHEET,
             A1_STRATEGY_SHEET, A1_PLAN_SHEET,
             BC1_STRATEGY_SHEET, BC1_PLAN_SHEET, "连板梯队"],
        )
        self.assertEqual(
            workbook["总览"]["A1"].value, "原复盘内容"
        )
        self.assertIn(
            "M6 v2（冻结慢线",
            str(workbook[M6_STRATEGY_SHEET]["A3"].value),
        )
        self.assertIn(
            "M6 v2（冻结慢线）——本预案仅对 M6 信号负责",
            str(workbook[M6_PLAN_SHEET]["A3"].value),
        )
        self.assertIn(
            "S2-6 A线（速翻倍研究线",
            str(workbook[A1_STRATEGY_SHEET]["A3"].value),
        )
        self.assertIn(
            "S2-6 A线（速翻倍研究线）——无 M6 v2 空仓规则",
            str(workbook[A1_PLAN_SHEET]["A3"].value),
        )
        self.assertIn(
            "S2-7 BC1（题材扩散·大单洗盘线",
            str(workbook[BC1_STRATEGY_SHEET]["A3"].value),
        )
        self.assertIn(
            "S2-7 BC1（题材扩散·大单洗盘线）——无 M6 v2 空仓规则",
            str(workbook[BC1_PLAN_SHEET]["A3"].value),
        )
        self.assertEqual(
            workbook[A1_STRATEGY_SHEET]["A1"].value,
            "明日策略（🎯明日策略·A线速翻倍）",
        )
        workbook.close()

    def test_idempotent_rerun(self) -> None:
        merge_tri_excel(self.m6, self.a1, self.bc1, self.target)
        merge_tri_excel(self.m6, self.a1, self.bc1, self.target)
        workbook = load_workbook(self.target)
        for name in [M6_STRATEGY_SHEET, M6_PLAN_SHEET,
                     A1_STRATEGY_SHEET, A1_PLAN_SHEET,
                     BC1_STRATEGY_SHEET, BC1_PLAN_SHEET]:
            self.assertEqual(workbook.sheetnames.count(name), 1)
        workbook.close()

    def test_sources_untouched(self) -> None:
        merge_tri_excel(self.m6, self.a1, self.bc1, self.target)
        m6_workbook = load_workbook(self.m6)
        self.assertIn(M6_STRATEGY_SHEET, m6_workbook.sheetnames)
        self.assertNotIn(A1_STRATEGY_SHEET, m6_workbook.sheetnames)
        self.assertNotIn(BC1_STRATEGY_SHEET, m6_workbook.sheetnames)
        m6_workbook.close()
        a1_workbook = load_workbook(self.a1)
        self.assertIn(A1_STRATEGY_SHEET, a1_workbook.sheetnames)
        self.assertNotIn(M6_STRATEGY_SHEET, a1_workbook.sheetnames)
        self.assertNotIn(BC1_STRATEGY_SHEET, a1_workbook.sheetnames)
        a1_workbook.close()
        bc1_workbook = load_workbook(self.bc1)
        self.assertIn(BC1_STRATEGY_SHEET, bc1_workbook.sheetnames)
        self.assertNotIn(M6_STRATEGY_SHEET, bc1_workbook.sheetnames)
        self.assertNotIn(A1_STRATEGY_SHEET, bc1_workbook.sheetnames)
        bc1_workbook.close()

    def test_missing_a1_file(self) -> None:
        missing = self.dir / "missing.xlsx"
        with self.assertRaisesRegex(RuntimeError, "未找到 A线 策略 Excel"):
            merge_tri_excel(self.m6, missing, self.bc1, self.target)

    def test_missing_bc1_file(self) -> None:
        missing = self.dir / "missing.xlsx"
        with self.assertRaisesRegex(RuntimeError, "未找到 BC1 策略 Excel"):
            merge_tri_excel(self.m6, self.a1, missing, self.target)


if __name__ == "__main__":
    unittest.main()
