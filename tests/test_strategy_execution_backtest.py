import os
import sys
import unittest
from unittest import mock
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from backtest_strategy_execution import (  # noqa: E402
    calculate_execution_metrics,
    load_signal_frame,
    select_daily_top_n,
    simulate_sleeved_portfolio,
    validate_parameters,
)


def execution_frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "trade_date": "20260720",
                "strategy_name": "测试策略",
                "ts_code": "000001.SZ",
                "limit_times": 1,
                "pct_chg": 10.0,
                "amount_yi": 5.0,
                "d1_trade_date": "20260721",
                "d1_open": 10.0,
                "d1_high": 10.8,
                "d1_low": 9.5,
                "d1_close": 10.5,
                "d1_up_limit": 11.0,
                "d1_adj_factor": 1.0,
                "d2_trade_date": "20260722",
                "d2_pre_close": 10.5,
                "d2_close": 5.5,
                "d2_high": 5.8,
                "d2_low": 5.0,
                "d2_adj_factor": 2.0,
            },
            {
                "trade_date": "20260720",
                "strategy_name": "测试策略",
                "ts_code": "000002.SZ",
                "limit_times": 2,
                "pct_chg": 10.0,
                "amount_yi": 3.0,
                "d1_trade_date": "20260721",
                "d1_open": 11.0,
                "d1_high": 11.0,
                "d1_low": 11.0,
                "d1_close": 11.0,
                "d1_up_limit": 11.0,
                "d1_adj_factor": 1.0,
                "d2_trade_date": "20260722",
                "d2_pre_close": 11.0,
                "d2_close": 10.5,
                "d2_high": 11.0,
                "d2_low": 10.0,
                "d2_adj_factor": 1.0,
            },
            {
                "trade_date": "20260720",
                "strategy_name": "测试策略",
                "ts_code": "000003.SZ",
                "limit_times": 0,
                "pct_chg": 6.0,
                "amount_yi": 8.0,
                "d1_trade_date": "20260721",
                "d1_open": 10.0,
                "d1_high": 10.4,
                "d1_low": 9.8,
                "d1_close": 10.1,
                "d1_up_limit": 11.0,
                "d1_adj_factor": None,
                "d2_trade_date": "20260722",
                "d2_pre_close": 10.1,
                "d2_close": 10.2,
                "d2_high": 10.5,
                "d2_low": 9.7,
                "d2_adj_factor": 50.0,
            },
        ]
    )


class ExecutionBacktestTests(unittest.TestCase):
    def test_calendar_comes_from_exchange_even_when_price_day_missing(self):
        days = ("20260720", "20260721", "20260722")
        with mock.patch("business_rules.open_days", return_value=days), \
             mock.patch("backtest_strategy_execution.pd.read_sql", return_value=pd.DataFrame()) as query:
            load_signal_frame(object(), "version", "20260720", "20260720")
        self.assertEqual(query.call_args.kwargs["params"]["calendar_dates"], list(days))
        self.assertNotIn("SELECT DISTINCT trade_date FROM daily_price", str(query.call_args.args[0]))

    def test_adjustment_factor_and_cost_are_applied(self):
        result = calculate_execution_metrics(execution_frame(), cost_bps=20)
        first = result.iloc[0]
        self.assertAlmostEqual(first["gross_return"], 0.10)
        self.assertAlmostEqual(first["net_return"], 0.098)
        self.assertAlmostEqual(first["mae"], -0.05)

    def test_one_price_limit_up_is_not_evaluable(self):
        result = calculate_execution_metrics(execution_frame(), cost_bps=20)
        locked = result.loc[result["ts_code"] == "000002.SZ"].iloc[0]
        self.assertTrue(locked["one_price_limit_up"])
        self.assertFalse(locked["evaluable"])
        self.assertTrue(pd.isna(locked["net_return"]))

    def test_incomplete_adjustment_pair_uses_continuous_raw_prices(self):
        result = calculate_execution_metrics(execution_frame(), cost_bps=20)
        fallback = result.loc[result["ts_code"] == "000003.SZ"].iloc[0]
        self.assertFalse(fallback["adjustment_pair_available"])
        self.assertFalse(fallback["unresolved_corporate_action"])
        self.assertAlmostEqual(fallback["gross_return"], 0.02)

    def test_top_n_uses_documented_deterministic_ranking(self):
        result = calculate_execution_metrics(execution_frame(), cost_bps=20)
        selected = select_daily_top_n(result, top_n=1)
        self.assertEqual(selected["ts_code"].tolist(), ["000002.SZ"])
        self.assertEqual(selected["selection_rank"].tolist(), [1])

    def test_future_low_cannot_change_selection_or_open_fillability(self):
        before = execution_frame()
        after = before.copy()
        after.loc[1, "d1_low"] = 10.9
        a = calculate_execution_metrics(before, 20)
        b = calculate_execution_metrics(after, 20)
        self.assertEqual(select_daily_top_n(a, 1).ts_code.tolist(),
                         select_daily_top_n(b, 1).ts_code.tolist())
        self.assertFalse(b.loc[1, "evaluable"])

    def test_missing_future_exit_cannot_replace_top_pick(self):
        frame = execution_frame()
        frame.loc[0, "limit_times"] = 3
        frame.loc[0, "d2_close"] = None
        selected = select_daily_top_n(calculate_execution_metrics(frame, 20), 1)
        self.assertEqual(selected.ts_code.tolist(), ["000001.SZ"])
        self.assertFalse(selected.iloc[0].evaluable)

    def test_sleeved_portfolio_alternates_capital(self):
        frame = pd.DataFrame(
            {
                "trade_date": ["20260720", "20260721", "20260722"],
                "d2_trade_date": ["20260722", "20260723", "20260724"],
                "net_return": [0.10, -0.10, 0.10],
            }
        )
        result = simulate_sleeved_portfolio(frame, sleeves=2)
        self.assertEqual(result["cohorts"], 3)
        self.assertAlmostEqual(result["total_return"], 0.055)
        self.assertLess(result["max_drawdown"], 0)

    def test_parameters_reject_unsafe_values(self):
        validate_parameters(top_n=1, sleeves=2, cost_bps=0)
        with self.assertRaises(ValueError):
            validate_parameters(top_n=0, sleeves=2, cost_bps=20)
        with self.assertRaises(ValueError):
            validate_parameters(top_n=1, sleeves=1, cost_bps=20)
        with self.assertRaises(ValueError):
            validate_parameters(top_n=1, sleeves=2, cost_bps=-1)

    def test_unknown_exit_invalidates_portfolio_instead_of_zero_return(self):
        frame = pd.DataFrame({"trade_date": ["20260720"],
                              "d2_trade_date": ["20260722"],
                              "net_return": [float("nan")],
                              "one_price_limit_up": [False]})
        self.assertTrue(pd.isna(simulate_sleeved_portfolio(frame, 2)["total_return"]))

    def test_unfilled_slot_stays_cash_not_reallocated(self):
        frame = pd.DataFrame({"trade_date": ["20260720"] * 2,
                              "d2_trade_date": ["20260722"] * 2,
                              "net_return": [0.10, float("nan")],
                              "one_price_limit_up": [False, True]})
        self.assertAlmostEqual(simulate_sleeved_portfolio(frame, 2)["total_return"], 0.025)


if __name__ == "__main__":
    unittest.main()
