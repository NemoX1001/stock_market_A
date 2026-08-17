"""portfolio_allocation 离线测试（不连库）。"""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from portfolio_allocation import (  # noqa: E402
    drawdown_fraction,
    kelly_fraction,
    portfolio_stats,
    simulate_portfolio,
    trading_days,
    vol_fraction,
)


def trade(ts, entry, exit_, ret):
    return {
        "trade_date": entry,
        "entry_date": entry,
        "exit_date": exit_,
        "ts_code": ts,
        "name": ts,
        "line": "main",
        "net_return": ret,
    }


class KellyFractionTest(unittest.TestCase):
    def test_insufficient_sample_uses_floor(self) -> None:
        self.assertAlmostEqual(kelly_fraction([0.01, 0.02]), 0.05)

    def test_positive_edge_is_capped(self) -> None:
        realized = [0.03] * 8 + [-0.01] * 2
        value = kelly_fraction(realized)
        self.assertGreater(value, 0.0)
        self.assertLessEqual(value, 0.25)

    def test_no_losses_uses_floor(self) -> None:
        self.assertEqual(kelly_fraction([0.01] * 6), 0.05)


class VolFractionTest(unittest.TestCase):
    def test_zero_vol_uses_cap(self) -> None:
        self.assertEqual(vol_fraction([0.01] * 10), 0.25)

    def test_high_vol_shrinks_weight(self) -> None:
        realized = [0.0, 0.02, -0.02, 0.01, -0.01, 0.03]
        value = vol_fraction(realized, target_vol=0.03, lookback=6)
        self.assertLessEqual(value, 0.25)
        self.assertGreaterEqual(value, 0.05)


class DrawdownFractionTest(unittest.TestCase):
    def test_flat_uses_base(self) -> None:
        self.assertEqual(drawdown_fraction(0.0), 0.50)

    def test_deep_drawdown_uses_floor(self) -> None:
        self.assertEqual(drawdown_fraction(-0.30), 0.05)

    def test_mid_drawdown_scales(self) -> None:
        value = drawdown_fraction(-0.15)
        self.assertAlmostEqual(value, 0.25)


class SimulatePortfolioTest(unittest.TestCase):
    def test_fixed_single_slot_positive_return(self) -> None:
        trades = [trade("A", "20260101", "20260102", 0.10)]
        equity, records = simulate_portfolio(trades, "fixed_fraction", slots=1)
        self.assertEqual(portfolio_stats(equity, records)["final_equity"], 1.10)
        self.assertEqual(portfolio_stats(equity, records)["n_filled"], 1)

    def test_two_slots_skips_third(self) -> None:
        trades = [
            trade("A", "20260101", "20260102", 0.01),
            trade("B", "20260101", "20260102", 0.01),
            trade("C", "20260101", "20260102", 0.01),
        ]
        equity, records = simulate_portfolio(trades, "fixed_fraction", slots=2)
        stats = portfolio_stats(equity, records)
        self.assertEqual(stats["n_filled"], 2)
        self.assertEqual(stats["n_skipped"], 1)

    def test_trading_days_union(self) -> None:
        trades = [
            trade("A", "20260101", "20260102", 0.0),
            trade("B", "20260102", "20260103", 0.0),
        ]
        self.assertEqual(trading_days(trades), ["20260101", "20260102", "20260103"])


if __name__ == "__main__":
    unittest.main()
