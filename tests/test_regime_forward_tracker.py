"""regime_forward_tracker 离线测试（0 连库）。"""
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

from regime_forward_tracker import (  # noqa: E402
    _is_one,
    _macro_counts,
    load_index_tags,
    progress_for_line,
    read_local_csv,
    regime_of,
    realized_stats,
)


class ReadLocalCsvTest(unittest.TestCase):
    def test_missing_returns_empty(self) -> None:
        frame = read_local_csv(Path("/tmp/definitely_not_exists.csv"))
        self.assertTrue(frame.empty)


class RegimeOfTest(unittest.TestCase):
    def test_known_state(self) -> None:
        logs = pd.DataFrame([
            {"trade_date": "20260814", "market_state": "up"},
            {"trade_date": "20260815", "market_state": "down"},
        ])
        self.assertEqual(regime_of(logs, "20260814"), "up")

    def test_unknown_date(self) -> None:
        logs = pd.DataFrame([
            {"trade_date": "20260814", "market_state": "up"},
        ])
        self.assertEqual(regime_of(logs, "20260815"), "unknown")


class RealizedStatsTest(unittest.TestCase):
    def test_all_losses_drawdown_negative(self) -> None:
        stats = realized_stats([-0.01, -0.02, -0.03])
        self.assertAlmostEqual(stats["n"], 3)
        self.assertAlmostEqual(stats["max_drawdown"], -0.06, places=6)

    def test_profit_and_loss(self) -> None:
        stats = realized_stats([0.02, -0.01, 0.03])
        self.assertAlmostEqual(stats["mean"], 0.0133333, places=6)
        self.assertAlmostEqual(stats["profit_factor"], 5.0)


class LoadIndexTagsTest(unittest.TestCase):
    def test_loads_and_computes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tags.csv"
            path.write_text(
                "trade_date,close,ma60,ma250,ma250_filtered\n"
                "20260814,3000,up,up,up\n"
                "20260815,2900,range,down,up\n",
                encoding="utf-8",
            )
            tags = load_index_tags(path)
            self.assertIsNotNone(tags)
            self.assertEqual(tags["ma60"]["20260815"], "range")
            self.assertEqual(tags["ma250_filtered"]["20260815"], "up")

    def test_missing_returns_none(self) -> None:
        self.assertIsNone(load_index_tags(Path("/tmp/no_such_tags.csv")))


class MacroCountsTest(unittest.TestCase):
    def test_counts_by_tag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "daily_log.csv").write_text(
                "trade_date,market_state\n"
                "20260814,up\n"
                "20260815,down\n",
                encoding="utf-8",
            )
            (root / "trades.csv").write_text(
                "signal_date,filled,net_return\n"
                "20260814,1,0.02\n"
                "20260815,1,-0.01\n",
                encoding="utf-8",
            )
            tags = {
                "ma250_filtered": {
                    "20260814": "up",
                    "20260815": "down",
                }
            }
            spec = {
                "label": "test",
                "root": root,
                "trade_date_col": "signal_date",
            }
            counts = _macro_counts(spec, "ma250_filtered", tags)
            self.assertEqual(counts["days"]["up"], 1)
            self.assertEqual(counts["days"]["down"], 1)
            self.assertEqual(counts["filled"]["up"], 1)
            self.assertEqual(counts["filled"]["down"], 1)
            self.assertEqual(counts["stats"]["up"]["n"], 1)


class IsOneTest(unittest.TestCase):
    def test_variants(self) -> None:
        for value in (1, "1", "1.0", True, "True"):
            self.assertTrue(_is_one(value))
        for value in (0, "", "0", False, "false"):
            self.assertFalse(_is_one(value))


class ProgressForLineTest(unittest.TestCase):
    def test_counts_and_regimes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "daily_log.csv").write_text(
                "trade_date,market_state\n"
                "20260814,up\n"
                "20260815,down\n"
                "20260818,up\n",
                encoding="utf-8",
            )
            (root / "trades.csv").write_text(
                "signal_date,filled,net_return\n"
                "20260814,1,0.02\n"
                "20260814,0,0.01\n"
                "20260815,1,-0.01\n",
                encoding="utf-8",
            )
            spec = {
                "label": "test",
                "root": root,
                "trade_date_col": "signal_date",
            }
            result = progress_for_line(spec)
            self.assertEqual(result["logged_days"], 3)
            self.assertEqual(result["regime_days"]["up"], 2)
            self.assertEqual(result["regime_days"]["down"], 1)
            self.assertEqual(result["regime_filled"]["up"], 1)
            self.assertEqual(result["regime_filled"]["down"], 1)
            self.assertEqual(result["regime_stats"]["up"]["n"], 1)


if __name__ == "__main__":
    unittest.main()
