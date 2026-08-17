"""theme_lifecycle_diag 离线测试（不连库）。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from theme_lifecycle_diag import diagnose  # noqa: E402


def make_features() -> pd.DataFrame:
    rows = []
    for i in range(30):
        rows.append({
            "trade_date": "20260101",
            "ts_code": f"{i:06d}.SZ",
            "theme_lead_age_days": str(i),
            "theme_accel_concept_count": str(i % 4),
        })
    return pd.DataFrame(rows)


def make_trades() -> pd.DataFrame:
    rows = []
    for i in range(30):
        rows.append({
            "trade_date": "20260101",
            "ts_code": f"{i:06d}.SZ",
            "line": "main",
            "executable": "True",
            "net_return": str(0.01 + 0.002 * i),
        })
    return pd.DataFrame(rows)


class DiagnoseTest(unittest.TestCase):
    def test_correlated_feature_is_reported(self) -> None:
        rows = diagnose(make_features(), make_trades())
        self.assertGreaterEqual(len(rows), 2)
        age = next(r for r in rows if r["feature"] == "theme_lead_age_days")
        self.assertEqual(age["n"], 30)
        self.assertGreater(age["spearman_corr"], 0.9)

    def test_small_sample_notes(self) -> None:
        features = make_features().head(5)
        rows = diagnose(features, make_trades().head(5))
        self.assertTrue(rows)
        self.assertTrue(all(r["n"] < 10 for r in rows))


if __name__ == "__main__":
    unittest.main()
