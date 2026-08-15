"""M6 trades 预填验收器离线测试（不连库）。

覆盖验收器纯函数 parse_bool 的取值语义。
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

from verify_m6_trades_fill import parse_bool  # noqa: E402


class ParseBoolTest(unittest.TestCase):
    def test_true_values(self) -> None:
        for value in ("1", "True", "true", " TRUE "):
            self.assertTrue(parse_bool(value))

    def test_false_values(self) -> None:
        for value in ("0", "False", "false", "", "None"):
            self.assertFalse(parse_bool(value))


if __name__ == "__main__":
    unittest.main()
