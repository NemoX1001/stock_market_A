import io
import json
import os
import sys
import unittest
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from stk_auction_research import (  # noqa: E402
    CONTRACT_PATH,
    GAP_SIGN_NEGATIVE,
    GAP_SIGN_POSITIVE,
    GAP_SIGN_UNKNOWN,
    GAP_SIGN_ZERO,
    auction_market_day,
    auction_stock_day,
    canonical_text,
    gap_pct_series,
    gap_sign_series,
    load_contract,
    row_hash,
)


AUCTION_ROWS = [
    {"trade_date": "20250116", "ts_code": "600001.SH", "vol": 100000,
     "price": 10.0, "amount": 1000000.0, "pre_close": 9.5,
     "turnover_rate": 0.5, "volume_ratio": 1.2, "float_share": 200000},
    {"trade_date": "20250116", "ts_code": "600002.SH", "vol": 50000,
     "price": 9.9, "amount": 495000.0, "pre_close": 10.0,
     "turnover_rate": 0.2, "volume_ratio": 0.8, "float_share": 250000},
    {"trade_date": "20250116", "ts_code": "000001.SZ", "vol": 200000,
     "price": 5.0, "amount": 1000000.0, "pre_close": 4.9,
     "turnover_rate": 1.0, "volume_ratio": 2.0, "float_share": 200000},
    {"trade_date": "20250116", "ts_code": "000002.SZ", "vol": None,
     "price": 0, "amount": None, "pre_close": 5.0,
     "turnover_rate": None, "volume_ratio": None, "float_share": None},
    {"trade_date": "20250117", "ts_code": "600001.SH", "vol": 120000,
     "price": 10.5, "amount": 1260000.0, "pre_close": 10.0,
     "turnover_rate": 0.6, "volume_ratio": 1.5, "float_share": 200000},
]


def load_contract_checked() -> dict:
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    if contract.get("schema_version") != 1:
        raise AssertionError("契约版本不是 1")
    return contract


def read_csv_frame(frame: pd.DataFrame) -> pd.DataFrame:
    csv_text = frame.to_csv(index=False)
    return pd.read_csv(io.StringIO(csv_text), dtype=str, keep_default_na=False)


class ContractTests(unittest.TestCase):
    def test_contract_loads_and_validates(self):
        contract = load_contract()
        self.assertEqual(contract["schema_version"], 1)
        outputs = contract["outputs"]
        self.assertEqual(set(outputs), {"auction_stock_day", "auction_market_day"})
        for spec in outputs.values():
            columns = spec["output_columns"]
            self.assertEqual(columns[-1], "row_hash")
            self.assertEqual(len(columns), len(set(columns)))
            self.assertTrue(set(spec.get("boolean_columns", [])) < set(columns[:-1]))

    def test_contract_sources_and_decision_policy(self):
        contract = load_contract_checked()
        self.assertEqual(contract["sources"], ["raw_stk_auction"])
        self.assertEqual(contract["decision_time_policy"]["historical_default"],
                         "pre_open")
        self.assertTrue(contract["decision_time_policy"]["eligible_pre_open"])
        self.assertTrue(contract["decision_time_policy"]["pit_safe_historical_claim"])
        self.assertFalse(
            contract["decision_time_policy"]["observed_forward_required_for_pit_claim"]
        )


class GapTests(unittest.TestCase):
    def test_gap_pct_formula(self):
        price = pd.Series([10.0, 9.9, 5.0, 0.0, None], dtype="float64")
        pre_close = pd.Series([9.5, 10.0, 4.9, 5.0, 5.0], dtype="float64")
        gap = gap_pct_series(price, pre_close)
        self.assertAlmostEqual(gap.iloc[0], 5.2631578947, places=6)
        self.assertAlmostEqual(gap.iloc[1], -1.0, places=6)
        self.assertAlmostEqual(gap.iloc[2], 2.0408163265, places=6)
        self.assertTrue(pd.isna(gap.iloc[3]))
        self.assertTrue(pd.isna(gap.iloc[4]))

    def test_gap_sign_classification(self):
        gap = pd.Series([5.26, -1.0, 0.0, None], dtype="Float64")
        signs = gap_sign_series(gap).tolist()
        self.assertEqual(signs, [
            GAP_SIGN_POSITIVE, GAP_SIGN_NEGATIVE, GAP_SIGN_ZERO, GAP_SIGN_UNKNOWN,
        ])


class AuctionStockDayTests(unittest.TestCase):
    def setUp(self):
        self.contract = load_contract()
        self.frame = auction_stock_day(pd.DataFrame(AUCTION_ROWS), self.contract)
        self.csv = read_csv_frame(self.frame)

    def test_gap_and_rank_values(self):
        by_key = self.frame.set_index(["trade_date", "ts_code"])
        self.assertEqual(by_key.loc[("20250116", "600001.SH"), "gap_pct"],
                         "5.263158")
        self.assertEqual(by_key.loc[("20250116", "600001.SH"), "amount_rank"], "1")
        self.assertEqual(by_key.loc[("20250116", "000001.SZ"), "amount_rank"], "1")
        self.assertEqual(by_key.loc[("20250116", "600002.SH"), "amount_rank"], "3")
        self.assertEqual(by_key.loc[("20250116", "000002.SZ"), "gap_pct"], "")
        self.assertEqual(by_key.loc[("20250116", "000002.SZ"), "amount_rank"], "4")

    def test_missing_data_canonical_empty(self):
        row = self.csv.set_index(["trade_date", "ts_code"]).loc[
            ("20250116", "000002.SZ")
        ]
        self.assertEqual(row["gap_pct"], "")
        self.assertEqual(row["gap_sign"], GAP_SIGN_UNKNOWN)
        self.assertEqual(row["auction_vol"], "")
        self.assertEqual(row["auction_amount"], "")

    def test_symbol_count_and_signs(self):
        row = self.csv.set_index(["trade_date", "ts_code"]).loc[
            ("20250116", "600001.SH")
        ]
        self.assertEqual(row["auction_symbol_count"], "4")
        self.assertEqual(row["gap_sign"], GAP_SIGN_POSITIVE)
        negative = self.csv.set_index(["trade_date", "ts_code"]).loc[
            ("20250116", "600002.SH")
        ]
        self.assertEqual(negative["gap_sign"], GAP_SIGN_NEGATIVE)

    def test_business_key_unique(self):
        keys = self.frame[["trade_date", "ts_code"]].drop_duplicates()
        self.assertEqual(len(keys), len(self.frame))

    def test_decision_fields_pre_open(self):
        row = self.csv.iloc[0].to_dict()
        self.assertEqual(row["decision_time_scope"], "pre_open")
        self.assertEqual(row["eligible_pre_open"], "true")
        self.assertEqual(row["eligible_intraday"], "false")
        self.assertEqual(row["eligible_post_close"], "true")
        self.assertEqual(row["pit_safe_historical_claim"], "true")

    def test_row_hash_last_column_and_format(self):
        self.assertEqual(self.frame.columns[-1], "row_hash")
        self.assertTrue(self.frame["row_hash"].str.fullmatch(r"[0-9a-f]{64}").all())


class AuctionMarketDayTests(unittest.TestCase):
    def setUp(self):
        self.contract = load_contract()
        self.frame = auction_market_day(pd.DataFrame(AUCTION_ROWS), self.contract)
        self.csv = read_csv_frame(self.frame)

    def test_market_aggregates(self):
        row = self.csv.set_index("trade_date").loc["20250116"].to_dict()
        self.assertEqual(row["symbol_count"], "4")
        self.assertEqual(row["amount_total"], "2495000")
        self.assertEqual(row["gap_positive_count"], "2")
        self.assertEqual(row["gap_negative_count"], "1")
        self.assertEqual(row["gap_zero_count"], "0")
        self.assertEqual(row["gap_positive_ratio"], "0.666667")
        self.assertEqual(row["max_gap_pct"], "5.263158")
        self.assertEqual(row["mean_amount"], "831666.67")

    def test_mean_gap_pct(self):
        row = self.frame.set_index("trade_date").loc["20250116"]
        self.assertEqual(row["mean_gap_pct"], "2.101325")

    def test_market_day_key_and_dates(self):
        self.assertEqual(self.frame["trade_date"].tolist(),
                         ["20250116", "20250117"])
        self.assertEqual(len(self.frame), len(self.frame["trade_date"].drop_duplicates()))

    def test_decision_fields(self):
        row = self.csv.iloc[0].to_dict()
        self.assertEqual(row["decision_time_scope"], "pre_open")
        self.assertEqual(row["eligible_pre_open"], "true")

    def test_empty_input(self):
        empty = auction_market_day(pd.DataFrame(), self.contract)
        self.assertEqual(len(empty), 0)


class HashConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.contract = load_contract()
        self.frames = {
            "auction_stock_day": auction_stock_day(
                pd.DataFrame(AUCTION_ROWS), self.contract
            ),
            "auction_market_day": auction_market_day(
                pd.DataFrame(AUCTION_ROWS), self.contract
            ),
        }

    def test_csv_round_trip_hash_consistency(self):
        for name, frame in self.frames.items():
            with self.subTest(name=name):
                reread = read_csv_frame(frame)
                self.assertEqual(len(reread), len(frame))
                for _, row in reread.iterrows():
                    payload = {f: row[f] for f in frame.columns if f != "row_hash"}
                    self.assertEqual(
                        row_hash(payload, list(frame.columns)), row["row_hash"]
                    )

    def test_vectorized_hash_equals_json_based_hash(self):
        frame = self.frames["auction_stock_day"]
        reread = read_csv_frame(frame)
        recomputed = canonical_text(reread, list(frame.columns)).map(
            lambda text: __import__("hashlib").sha256(
                text.encode("utf-8")
            ).hexdigest()
        )
        self.assertTrue((recomputed == reread["row_hash"]).all())


if __name__ == "__main__":
    unittest.main()
