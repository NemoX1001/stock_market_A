"""bc_combo_precheck 离线测试（不连库）。"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")

from bc_combo_precheck import line_masks  # noqa: E402


def frame() -> pd.DataFrame:
    return pd.DataFrame([
        {"is_a1": True, "lg_imb": -0.2, "theme_min_age_days": 10.0,
         "theme_lead_hot_num_mom": 0.2, "theme_lead_share_delta": 0.1},
        {"is_a1": True, "lg_imb": 0.2, "theme_min_age_days": 2.0,
         "theme_lead_hot_num_mom": -0.1, "theme_lead_share_delta": -0.2},
        {"is_a1": False, "lg_imb": -0.2, "theme_min_age_days": 10.0,
         "theme_lead_hot_num_mom": 0.2, "theme_lead_share_delta": 0.1},
    ])


class LineMasksTest(unittest.TestCase):
    def test_a1_count(self) -> None:
        df = frame()
        masks = line_masks(df, {
            "theme_min_age_days": 5.0,
            "theme_lead_hot_num_mom": 0.0,
            "theme_lead_share_delta": 0.0,
        })
        self.assertEqual(masks["A1"].sum(), 2)
        self.assertEqual(masks["A1+C_LG_NEG"].sum(), 1)
        self.assertEqual(masks["A1+B_MIN_AGE"].sum(), 1)
        self.assertEqual(masks["A1+B_HOT_MOM+C_LG"].sum(), 1)


if __name__ == "__main__":
    unittest.main()
