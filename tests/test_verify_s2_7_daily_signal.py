"""verify_s2_7_daily_signal 纯函数离线测试（不连库）。

覆盖：csv_token 归一、BC1 信号语义（is_a1/is_bc1/is_signal）。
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

from verify_s2_7_daily_signal import (  # noqa: E402
    B_SHARE_THRESHOLD,
    check_semantics,
    csv_token,
)


class CsvTokenTest(unittest.TestCase):
    def test_bool_tokens(self) -> None:
        self.assertEqual(csv_token("1"), "1")
        self.assertEqual(csv_token("0"), "0")
        self.assertEqual(csv_token("True"), "1")
        self.assertEqual(csv_token("False"), "0")

    def test_numeric_and_empty(self) -> None:
        self.assertEqual(csv_token(""), "")
        self.assertEqual(csv_token("0.0161"), "0.0161")


class Bc1SemanticsTest(unittest.TestCase):
    def test_semantics(self) -> None:
        frame = pd.DataFrame([
            {"excluded": False, "limit_amount_ratio": 0.2, "seal_med": 0.1,
             "is_sel_f4": True, "theme_diffusion_ge3": True, "is_a1": True,
             "theme_lead_share_delta": B_SHARE_THRESHOLD + 0.01, "lg_imb": -0.1,
             "is_bc1": True, "one_word_t_open": False, "is_signal": True},
            {"excluded": False, "limit_amount_ratio": 0.2, "seal_med": 0.1,
             "is_sel_f4": True, "theme_diffusion_ge3": True, "is_a1": True,
             "theme_lead_share_delta": B_SHARE_THRESHOLD - 0.01, "lg_imb": -0.1,
             "is_bc1": False, "one_word_t_open": False, "is_signal": False},
            {"excluded": False, "limit_amount_ratio": 0.2, "seal_med": 0.1,
             "is_sel_f4": True, "theme_diffusion_ge3": True, "is_a1": True,
             "theme_lead_share_delta": B_SHARE_THRESHOLD + 0.01, "lg_imb": 0.1,
             "is_bc1": False, "one_word_t_open": False, "is_signal": False},
            {"excluded": False, "limit_amount_ratio": 0.2, "seal_med": 0.1,
             "is_sel_f4": True, "theme_diffusion_ge3": True, "is_a1": True,
             "theme_lead_share_delta": B_SHARE_THRESHOLD + 0.01, "lg_imb": -0.1,
             "is_bc1": True, "one_word_t_open": True, "is_signal": False},
        ])
        check_semantics(frame)


if __name__ == "__main__":
    unittest.main()
