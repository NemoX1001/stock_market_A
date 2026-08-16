"""run_m6_daily_flow 一键流程编排离线测试（不连库）。

覆盖：build_flow_plan 步骤组合（默认 / --with-run-daily / --skip-verify /
组合），参数透传与脚本路径正确性。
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
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from run_m6_daily_flow import build_flow_plan  # noqa: E402


class BuildFlowPlanTest(unittest.TestCase):
    def test_default_two_steps(self) -> None:
        plan = build_flow_plan(
            database="stock_db", trade_date="20260814",
            with_run_daily=False, skip_verify=False,
        )
        self.assertEqual(len(plan), 2)
        self.assertEqual(plan[0][1], "scripts/run_m6_daily.py")
        self.assertEqual(plan[0][2],
                         ["--database", "stock_db", "--date", "20260814"])
        self.assertEqual(plan[1][1], "scripts/verify_run_m6_daily.py")
        self.assertEqual(plan[1][2],
                         ["--date", "20260814", "--database", "stock_db"])

    def test_with_run_daily_first(self) -> None:
        plan = build_flow_plan(
            database="stock_db", trade_date="20260814",
            with_run_daily=True, skip_verify=False,
        )
        self.assertEqual(len(plan), 3)
        self.assertEqual(plan[0][1], "run_daily.py")
        self.assertEqual(plan[0][2], ["20260814"])

    def test_skip_verify(self) -> None:
        plan = build_flow_plan(
            database="stock_db", trade_date="20260814",
            with_run_daily=False, skip_verify=True,
        )
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0][1], "scripts/run_m6_daily.py")

    def test_with_run_daily_and_skip_verify(self) -> None:
        plan = build_flow_plan(
            database="stock_db", trade_date="20260814",
            with_run_daily=True, skip_verify=True,
        )
        self.assertEqual(len(plan), 2)
        self.assertEqual(plan[0][1], "run_daily.py")
        self.assertEqual(plan[1][1], "scripts/run_m6_daily.py")


if __name__ == "__main__":
    unittest.main()
