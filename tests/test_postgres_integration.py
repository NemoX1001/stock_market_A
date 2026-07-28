"""Opt-in read-only PostgreSQL integration checks for a completed trade date."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

from sqlalchemy import text


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

RUN_INTEGRATION = os.getenv("RUN_POSTGRES_INTEGRATION") == "1"
TRADE_DATE = os.getenv("STOCK_TEST_TRADE_DATE", "")


@unittest.skipUnless(
    RUN_INTEGRATION and TRADE_DATE,
    "设置 RUN_POSTGRES_INTEGRATION=1 和 STOCK_TEST_TRADE_DATE 后运行",
)
class PostgreSQLIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from runtime import get_engine, validate_trade_date

        cls.trade_date = validate_trade_date(TRADE_DATE)
        cls.engine = get_engine()
        cls.connection = cls.engine.connect()
        cls.transaction = cls.connection.begin()
        cls.connection.execute(text("SET TRANSACTION READ ONLY"))

    @classmethod
    def tearDownClass(cls):
        cls.transaction.rollback()
        cls.connection.close()
        cls.engine.dispose()

    def scalar(self, sql: str) -> int:
        value = self.connection.execute(
            text(sql), {"trade_date": self.trade_date}
        ).scalar_one()
        return int(value)

    def test_core_daily_partitions_are_present_and_aligned(self):
        price_rows = self.scalar(
            "SELECT count(*) FROM daily_price WHERE trade_date = :trade_date"
        )
        basic_rows = self.scalar(
            "SELECT count(*) FROM daily_basic WHERE trade_date = :trade_date"
        )
        self.assertGreater(price_rows, 0)
        self.assertEqual(price_rows, basic_rows)

    def test_core_business_keys_are_unique(self):
        for table_name in ("daily_price", "daily_basic"):
            duplicate_groups = self.scalar(
                f"""
                SELECT count(*)
                FROM (
                    SELECT 1
                    FROM {table_name}
                    WHERE trade_date = :trade_date
                    GROUP BY ts_code, trade_date
                    HAVING count(*) > 1
                ) AS duplicates
                """
            )
            self.assertEqual(duplicate_groups, 0, table_name)

    def test_strategy_partition_is_unique_and_complete(self):
        strategy_rows = self.scalar(
            "SELECT count(*) FROM strategy_picks WHERE trade_date = :trade_date"
        )
        duplicate_groups = self.scalar(
            """
            SELECT count(*)
            FROM (
                SELECT 1
                FROM strategy_picks
                WHERE trade_date = :trade_date
                GROUP BY strategy_name, ts_code
                HAVING count(*) > 1
            ) AS duplicates
            """
        )
        missing_prices = self.scalar(
            """
            SELECT count(*)
            FROM strategy_picks
            WHERE trade_date = :trade_date
              AND (buy_price IS NULL OR buy_price <= 0)
            """
        )
        self.assertGreater(strategy_rows, 0)
        self.assertEqual(duplicate_groups, 0)
        self.assertEqual(missing_prices, 0)

    def test_report_source_aggregations_are_consistent(self):
        raw_top_list_rows = self.scalar(
            "SELECT count(*) FROM top_list WHERE trade_date = :trade_date"
        )
        exact_top_list_duplicate_rows = self.scalar(
            """
            SELECT COALESCE(sum(row_count - 1), 0)
            FROM (
                SELECT count(*) AS row_count
                FROM top_list
                WHERE trade_date = :trade_date
                GROUP BY trade_date, ts_code, name, p_change, amount, net_buy, reason
                HAVING count(*) > 1
            ) AS duplicates
            """
        )
        report_top_list_rows = self.scalar(
            "SELECT count(DISTINCT ts_code) FROM top_list WHERE trade_date = :trade_date"
        )
        limit_rows = self.scalar(
            """
            SELECT count(*) FROM daily_price
            WHERE trade_date = :trade_date AND limit_times >= 1
            """
        )
        sealed_rows = self.scalar(
            """
            SELECT count(*) FROM daily_price
            WHERE trade_date = :trade_date
              AND close >= up_limit - 0.01
            """
        )
        broken_rows = self.scalar(
            """
            SELECT count(*) FROM daily_price
            WHERE trade_date = :trade_date
              AND high >= up_limit - 0.01
              AND close < up_limit - 0.01
            """
        )
        self.assertGreaterEqual(raw_top_list_rows, report_top_list_rows)
        self.assertEqual(exact_top_list_duplicate_rows, 0)
        self.assertEqual(limit_rows, sealed_rows)
        self.assertGreaterEqual(broken_rows, 0)


if __name__ == "__main__":
    unittest.main()
