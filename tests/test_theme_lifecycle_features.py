"""theme_lifecycle_features 离线测试（不连库）。"""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from theme_lifecycle_features import (  # noqa: E402
    FEATURE_COLUMNS,
    _build_calendar_index,
    candidate_features,
    concept_metrics,
    previous_trade_date,
)


def make_index() -> tuple[dict[str, pd.DataFrame], list[str]]:
    calendar = ["20260101", "20260102", "20260103"]
    _build_calendar_index(calendar)
    frame = pd.DataFrame([
        {"trade_date": "20260101", "concept_code": "A", "hot_num": 10,
         "hot_rank": 5, "u_market_share": 0.10, "u_member_ratio": 0.20},
        {"trade_date": "20260102", "concept_code": "A", "hot_num": 20,
         "hot_rank": 2, "u_market_share": 0.15, "u_member_ratio": 0.25},
        {"trade_date": "20260103", "concept_code": "A", "hot_num": 30,
         "hot_rank": 1, "u_market_share": 0.18, "u_member_ratio": 0.30},
        {"trade_date": "20260103", "concept_code": "B", "hot_num": 25,
         "hot_rank": 3, "u_market_share": 0.05, "u_member_ratio": 0.10},
    ])
    index = {}
    for code, sub in frame.groupby("concept_code"):
        index[code] = sub.sort_values("trade_date").set_index("trade_date")
    return index, calendar


class CalendarTest(unittest.TestCase):
    def test_previous_date(self) -> None:
        _build_calendar_index(["20260101", "20260102", "20260103"])
        self.assertEqual(previous_trade_date(["20260101", "20260102", "20260103"], "20260102"), "20260101")
        self.assertIsNone(previous_trade_date(["20260101", "20260102", "20260103"], "20260101"))


class ConceptMetricsTest(unittest.TestCase):
    def test_metrics_and_momentum(self) -> None:
        index, calendar = make_index()
        metric = concept_metrics("A", "20260103", index, calendar)
        self.assertEqual(metric["age"], 3)
        self.assertEqual(metric["hot_rank_delta"], -1)
        self.assertEqual(metric["hot_num_mom"], 0.5)
        self.assertAlmostEqual(metric["share_delta"], 0.03)
        self.assertAlmostEqual(metric["ratio_delta"], 0.05)

    def test_missing_concept_returns_none(self) -> None:
        index, calendar = make_index()
        self.assertIsNone(concept_metrics("Z", "20260103", index, calendar))


class CandidateFeaturesTest(unittest.TestCase):
    def test_lead_and_aggregates(self) -> None:
        index, calendar = make_index()
        features = candidate_features(("20260103", "X"), ["A", "B"], index, calendar)
        self.assertEqual(features["theme_lead_age_days"], 3)
        self.assertEqual(features["theme_lead_hot_num_mom"], 0.5)
        self.assertEqual(features["theme_min_age_days"], 1)
        self.assertEqual(features["theme_accel_concept_count"], 0)

    def test_no_concepts_returns_none(self) -> None:
        index, calendar = make_index()
        features = candidate_features(("20260103", "X"), [], index, calendar)
        self.assertTrue(all(features[col] is None for col in FEATURE_COLUMNS))


if __name__ == "__main__":
    unittest.main()
