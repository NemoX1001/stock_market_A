"""regime_history_audit 离线纯函数测试（0 连库）。"""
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

from regime_history_audit import (  # noqa: E402
    episode_table,
    ma250_filtered_regime,
    ma250_regime,
    ma250_slope_regime,
    ma60_ma250_regime,
    phase_overlap,
    summary_of_definition,
)


def make_dates(n: int = 400) -> list[str]:
    return [f"2020{10000 + i + 1:05d}" for i in range(n)]


class Ma250RegimeTest(unittest.TestCase):
    def test_uptrend_is_up(self) -> None:
        dates = make_dates()
        close = {day: 3000.0 + i for i, day in enumerate(dates)}
        state = ma250_regime(close, dates)
        self.assertEqual(state[dates[-1]], "up")

    def test_early_days_unknown(self) -> None:
        dates = make_dates()
        close = {day: 3000.0 for day in dates}
        state = ma250_regime(close, dates)
        self.assertEqual(state[dates[0]], "unknown")


class Ma250FilteredRegimeTest(unittest.TestCase):
    def test_filters_one_day_noise(self) -> None:
        dates = make_dates(300)
        # 长期上升，最后 1 日跌到均线下方：过滤后不应立即翻 down。
        close = {day: 3000.0 + i for i, day in enumerate(dates)}
        close[dates[-1]] = 1000.0
        state = ma250_filtered_regime(close, dates, min_run=10)
        self.assertEqual(state[dates[-1]], "up")
        self.assertEqual(state[dates[-2]], "up")


class Ma250SlopeRegimeTest(unittest.TestCase):
    def test_uptrend_is_up(self) -> None:
        dates = make_dates()
        close = {day: 3000.0 + 2.0 * i for i, day in enumerate(dates)}
        state = ma250_slope_regime(close, dates)
        self.assertEqual(state[dates[-1]], "up")


class Ma60Ma250RegimeTest(unittest.TestCase):
    def test_strong_uptrend_is_up(self) -> None:
        dates = make_dates()
        close = {day: 3000.0 + 3.0 * i for i, day in enumerate(dates)}
        state = ma60_ma250_regime(close, dates)
        self.assertEqual(state[dates[-1]], "up")


class EpisodeTableTest(unittest.TestCase):
    def test_splits_on_change(self) -> None:
        dates = ["20200101", "20200102", "20200103", "20200104"]
        state = {
            "20200101": "up",
            "20200102": "up",
            "20200103": "down",
            "20200104": "range",
        }
        episodes = episode_table(state, dates)
        self.assertEqual([ep["state"] for ep in episodes], ["up", "down", "range"])
        self.assertEqual([ep["days"] for ep in episodes], [2, 1, 1])


class SummaryOfDefinitionTest(unittest.TestCase):
    def test_counts_and_transitions(self) -> None:
        dates = ["20200101", "20200102", "20200103"]
        state = {
            "20200101": "up",
            "20200102": "down",
            "20200103": "down",
        }
        summary = summary_of_definition(state, dates)
        self.assertEqual(summary["counts"]["up"], 1)
        self.assertEqual(summary["counts"]["down"], 2)
        self.assertEqual(summary["transitions"], 1)
        self.assertEqual(summary["episodes"]["down"]["max_days"], 2)


class PhaseOverlapTest(unittest.TestCase):
    def test_dominant_state(self) -> None:
        dates = ["20200101", "20200102", "20200103", "20200201"]
        state = {
            "20200101": "up",
            "20200102": "up",
            "20200103": "down",
            "20200201": "up",
        }
        overlap = phase_overlap(
            state, ("test", "20200101", "20200131"), dates
        )
        self.assertEqual(overlap["days"], 3)
        self.assertEqual(overlap["up"], 2)
        self.assertEqual(overlap["down"], 1)
        self.assertEqual(overlap["dominant"], "up")


if __name__ == "__main__":
    unittest.main()
