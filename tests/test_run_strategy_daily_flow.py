"""run_strategy_daily_flow 三线一键流程离线测试（不连库）。

覆盖：build_flow_plan 步骤组合（默认 / --with-run-daily / --skip-verify）与
参数透传（verify_s2_6 / verify_s2_7 的信号 CSV 路径、三线/合并步骤顺序）。
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")

from run_strategy_daily_flow import build_flow_plan  # noqa: E402


class BuildFlowPlanTest(unittest.TestCase):
    def test_default_full(self) -> None:
        plan = build_flow_plan(database="stock_db", trade_date="20260814",
                               with_run_daily=False, skip_verify=False)
        descriptions = [step[0] for step in plan]
        self.assertEqual(len(plan), 9)
        self.assertIn("M6 明日策略 + 9:25 预案", descriptions[0])
        self.assertIn("M6 独立验收", descriptions[1])
        self.assertIn("A线 每日信号", descriptions[2])
        self.assertIn("A线 独立验收", descriptions[3])
        self.assertIn("A线 明日策略 + 9:25 预案", descriptions[4])
        self.assertIn("BC1 每日信号", descriptions[5])
        self.assertIn("BC1 独立验收", descriptions[6])
        self.assertIn("BC1 明日策略 + 9:25 预案", descriptions[7])
        self.assertIn("合并三线明日策略 Excel", descriptions[8])

    def test_with_run_daily_first(self) -> None:
        plan = build_flow_plan(database="stock_db", trade_date="20260814",
                               with_run_daily=True, skip_verify=False)
        self.assertEqual(len(plan), 10)
        description, script, args = plan[0]
        self.assertIn("run_daily", description)
        self.assertEqual(script, "run_daily.py")
        self.assertEqual(args, ["20260814"])

    def test_skip_verify(self) -> None:
        plan = build_flow_plan(database="stock_db", trade_date="20260814",
                               with_run_daily=False, skip_verify=True)
        self.assertEqual(len(plan), 6)
        descriptions = [step[0] for step in plan]
        self.assertNotIn("独立验收", " ".join(descriptions))

    def test_verify_a1_csv_path(self) -> None:
        plan = build_flow_plan(database="stock_db", trade_date="20260814",
                               with_run_daily=False, skip_verify=False)
        _, script, args = plan[3]
        self.assertEqual(script, "scripts/verify_s2_6_daily_signal.py")
        self.assertTrue(args[0].endswith("s26/signals/T_20260814.csv"))
        self.assertEqual(args[1:], ["--database", "stock_db",
                                    "--selection", "a1"])

    def test_verify_bc1_csv_path(self) -> None:
        plan = build_flow_plan(database="stock_db", trade_date="20260814",
                               with_run_daily=False, skip_verify=False)
        _, script, args = plan[6]
        self.assertEqual(script, "scripts/verify_s2_7_daily_signal.py")
        self.assertTrue(args[0].endswith("s27/signals/T_20260814.csv"))
        self.assertEqual(args[1:], ["--database", "stock_db"])


if __name__ == "__main__":
    unittest.main()
