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

from kpl_concept_research import (  # noqa: E402
    CONTRACT_PATH,
    _fmt,
    compute_concept_day,
    compute_concept_stock_day,
    compute_stock_concept_day,
    concept_day_metrics,
    event_types_for_tags,
    load_contract,
    parse_board_streak,
    row_hash,
    stock_event_day,
)


CONCEPT_ROWS = [
    {"trade_date": "20241014", "ts_code": "000001.KP", "name": "算力",
     "con_code": "600001.SH", "hot_num": 100},
    {"trade_date": "20241014", "ts_code": "000001.KP", "name": "算力",
     "con_code": "600002.SH", "hot_num": 100},
    {"trade_date": "20241014", "ts_code": "000001.KP", "name": "算力",
     "con_code": "600003.SH", "hot_num": 100},
    {"trade_date": "20241014", "ts_code": "000002.KP", "name": "AI",
     "con_code": "600001.SH", "hot_num": 80},
    {"trade_date": "20241014", "ts_code": "000002.KP", "name": "AI",
     "con_code": "600004.SH", "hot_num": 80},
    {"trade_date": "20241014", "ts_code": "000002.KP", "name": "AI",
     "con_code": "600005.SH", "hot_num": 0},
    {"trade_date": "20241015", "ts_code": "000001.KP", "name": "算力",
     "con_code": "600001.SH", "hot_num": 90},
]

EVENT_ROWS = [
    {"trade_date": "20241014", "ts_code": "600001.SH", "tag": "涨停",
     "lu_time": "09:31:00", "bid_amount": 500000000, "status": "2连板",
     "limit_order": 100, "lu_limit_order": 50, "theme": "算力,AI"},
    {"trade_date": "20241014", "ts_code": "600002.SH", "tag": "自然涨停",
     "lu_time": "10:00:00", "bid_amount": 300000000, "status": "首板",
     "limit_order": 60, "lu_limit_order": 30, "theme": "算力"},
    {"trade_date": "20241014", "ts_code": "600003.SH", "tag": "炸板",
     "lu_time": "14:00:00", "bid_amount": None, "status": None,
     "limit_order": None, "lu_limit_order": None, "theme": "算力"},
    {"trade_date": "20241014", "ts_code": "600004.SH", "tag": "跌停",
     "lu_time": None, "bid_amount": None, "status": None,
     "limit_order": None, "lu_limit_order": None, "theme": "AI"},
    {"trade_date": "20241014", "ts_code": "600005.SH", "tag": "竞价",
     "lu_time": None, "bid_amount": None, "status": None,
     "limit_order": None, "lu_limit_order": None, "theme": None},
]


def load_contract_checked() -> dict:
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    if contract.get("schema_version") != 1:
        raise AssertionError("契约版本不是 1")
    return contract


class ContractTests(unittest.TestCase):
    def test_contract_loads_and_validates(self):
        contract = load_contract()
        self.assertEqual(contract["schema_version"], 1)
        outputs = contract["outputs"]
        self.assertEqual(set(outputs), {"concept_day", "concept_stock_day", "stock_concept_day"})
        for spec in outputs.values():
            columns = spec["output_columns"]
            self.assertEqual(columns[-1], "row_hash")
            self.assertEqual(len(columns), len(set(columns)))
            self.assertTrue(set(spec.get("boolean_columns", [])) < set(columns[:-1]))

    def test_contract_kpl_tag_mapping(self):
        contract = load_contract_checked()
        mapping = contract["kpl_tag_mapping"]
        self.assertEqual(mapping["涨停"], "U")
        self.assertEqual(mapping["自然涨停"], "U")
        self.assertEqual(mapping["跌停"], "D")
        self.assertEqual(mapping["炸板"], "Z")


class TagAndStreakTests(unittest.TestCase):
    def test_event_types_for_tags(self):
        self.assertEqual(event_types_for_tags(["涨停"]), {"U"})
        self.assertEqual(event_types_for_tags(["自然涨停", "涨停"]), {"U"})
        self.assertEqual(event_types_for_tags(["炸板", "跌停"]), {"Z", "D"})
        self.assertEqual(event_types_for_tags(["竞价"]), set())
        self.assertEqual(event_types_for_tags([]), set())

    def test_parse_board_streak(self):
        self.assertEqual(parse_board_streak("首板"), (1, False))
        self.assertEqual(parse_board_streak("2连板"), (2, False))
        self.assertEqual(parse_board_streak("10连板"), (10, False))
        self.assertEqual(parse_board_streak(None), (None, False))
        self.assertEqual(parse_board_streak(""), (None, False))
        self.assertEqual(parse_board_streak("  "), (None, False))
        self.assertEqual(parse_board_streak("异常状态"), (None, True))


class StockEventDayTests(unittest.TestCase):
    def test_aggregates_multi_tag_rows(self):
        rows = [
            {"trade_date": "20241014", "ts_code": "600001.SH", "tag": "涨停",
             "lu_time": "09:31:00", "bid_amount": 1, "status": "2连板",
             "limit_order": 2, "lu_limit_order": 3},
            {"trade_date": "20241014", "ts_code": "600001.SH", "tag": "竞价",
             "lu_time": None, "bid_amount": None, "status": None,
             "limit_order": None, "lu_limit_order": None},
        ]
        frame = stock_event_day(pd.DataFrame(rows))
        self.assertEqual(len(frame), 1)
        row = frame.iloc[0].to_dict()
        self.assertTrue(row["has_u"])
        self.assertEqual(row["board_streak"], 2)
        self.assertEqual(row["bid_amount"], 1)

    def test_u_row_priority_natural_first(self):
        rows = [
            {"trade_date": "20241014", "ts_code": "600001.SH", "tag": "涨停",
             "lu_time": "09:31:00", "bid_amount": 100, "status": "2连板",
             "limit_order": 2, "lu_limit_order": 3},
            {"trade_date": "20241014", "ts_code": "600001.SH", "tag": "自然涨停",
             "lu_time": "10:00:00", "bid_amount": 200, "status": "首板",
             "limit_order": 4, "lu_limit_order": 5},
        ]
        frame = stock_event_day(pd.DataFrame(rows))
        row = frame.iloc[0].to_dict()
        self.assertEqual(row["lu_time"], "10:00:00")
        self.assertEqual(row["bid_amount"], 200)
        self.assertEqual(row["board_streak"], 1)

    def test_unparseable_status_flags(self):
        rows = [
            {"trade_date": "20241014", "ts_code": "600001.SH", "tag": "涨停",
             "lu_time": None, "bid_amount": None, "status": "异常",
             "limit_order": None, "lu_limit_order": None},
        ]
        frame = stock_event_day(pd.DataFrame(rows))
        self.assertTrue(frame.iloc[0]["board_streak_unparsed"])
        self.assertTrue(pd.isna(frame.iloc[0]["board_streak"]))

    def test_auction_only_not_an_event(self):
        rows = [
            {"trade_date": "20241014", "ts_code": "600005.SH", "tag": "竞价",
             "lu_time": None, "bid_amount": None, "status": None,
             "limit_order": None, "lu_limit_order": None},
        ]
        frame = stock_event_day(pd.DataFrame(rows))
        self.assertEqual(len(frame), 1)
        row = frame.iloc[0].to_dict()
        self.assertFalse(row["has_u"])
        self.assertFalse(row["has_d"])
        self.assertFalse(row["has_z"])


class ConceptDayTests(unittest.TestCase):
    def setUp(self):
        self.contract = load_contract()
        self.stock_day = stock_event_day(pd.DataFrame(EVENT_ROWS))
        self.metrics = concept_day_metrics(pd.DataFrame(CONCEPT_ROWS), self.stock_day)
        self.frame = compute_concept_day(pd.DataFrame(CONCEPT_ROWS), self.stock_day, self.contract)

    def test_metrics_counts_and_ratios(self):
        row = self.metrics.set_index(["trade_date", "concept_code"]).loc[
            ("20241014", "000001.KP")
        ]
        self.assertEqual(row["member_count"], 3)
        self.assertEqual(row["u_member_count"], 2)
        self.assertEqual(row["d_member_count"], 0)
        self.assertEqual(row["z_member_count"], 1)
        self.assertEqual(row["u_member_ratio"], round(2 / 3, 6))
        self.assertEqual(row["market_u_count"], 2)
        self.assertEqual(row["u_market_share"], 1.0)

    def test_zero_member_heat_does_not_override_concept_max(self):
        row = self.metrics.set_index(["trade_date", "concept_code"]).loc[
            ("20241014", "000002.KP")
        ]
        self.assertEqual(row["hot_rank"], 2)
        self.assertEqual(self.metrics.loc[
            self.metrics["trade_date"] == "20241014", "hot_rank"
        ].tolist(), [1, 2])

    def test_kpl_events_missing_flag(self):
        missing = self.metrics.set_index(["trade_date", "concept_code"]).loc[
            ("20241015", "000001.KP"), "kpl_events_missing"
        ]
        self.assertTrue(missing)
        present = self.metrics.set_index(["trade_date", "concept_code"]).loc[
            ("20241014", "000001.KP"), "kpl_events_missing"
        ]
        self.assertFalse(present)

    def test_u_market_share_missing_when_day_has_no_market_u(self):
        # 单日无市场涨停事件时，u_market_share 全为缺失值；
        # 旧实现整列 None -> object dtype，.round() 会抛 TypeError。
        day_members = pd.DataFrame([
            {"trade_date": "20241015", "ts_code": "000001.KP", "name": "算力",
             "con_code": "600001.SH", "hot_num": 90},
        ])
        metrics = concept_day_metrics(day_members, self.stock_day)
        row = metrics.iloc[0]
        self.assertEqual(row["market_u_count"], 0)
        self.assertTrue(pd.isna(row["u_market_share"]))
        self.assertTrue(row["kpl_events_missing"])
        frame = compute_concept_day(day_members, self.stock_day, self.contract)
        self.assertEqual(frame.iloc[0]["u_market_share"], "")
        self.assertEqual(len(frame["row_hash"].iloc[0]), 64)

    def test_decision_fields_post_close_only(self):
        row = self.frame.iloc[0].to_dict()
        self.assertEqual(row["decision_time_scope"], "post_close_only")
        self.assertEqual(row["eligible_pre_open"], "false")
        self.assertEqual(row["eligible_intraday"], "false")
        self.assertEqual(row["eligible_post_close"], "true")
        self.assertEqual(row["pit_safe_historical_claim"], "false")

    def test_row_hash_last_column(self):
        self.assertEqual(self.frame.columns[-1], "row_hash")
        self.assertTrue(self.frame["row_hash"].str.fullmatch(r"[0-9a-f]{64}").all())


class ConceptStockDayTests(unittest.TestCase):
    def setUp(self):
        self.contract = load_contract()
        self.stock_day = stock_event_day(pd.DataFrame(EVENT_ROWS))
        self.frame = compute_concept_stock_day(pd.DataFrame(CONCEPT_ROWS), self.stock_day, self.contract)

    def test_membership_rows(self):
        self.assertEqual(len(self.frame), 7)
        row = self.frame.set_index(
            ["trade_date", "stock_code", "concept_code"]
        ).loc[("20241014", "600001.SH", "000001.KP")]
        self.assertTrue(row["has_u"])
        self.assertEqual(row["board_streak"], "2")
        self.assertEqual(row["lu_time"], "09:31:00")

    def test_tiering_rank_order(self):
        concept = self.frame[
            (self.frame["trade_date"] == "20241014")
            & (self.frame["concept_code"] == "000001.KP")
            & self.frame["has_u"].eq("true")
        ].sort_values("concept_u_rank")
        self.assertEqual(concept["stock_code"].tolist(), ["600001.SH", "600002.SH"])
        self.assertEqual(concept["concept_u_rank"].tolist(), ["1", "2"])
        self.assertTrue(concept["is_top3_u_member"].eq("true").all())

    def test_non_u_member_rank_zero(self):
        row = self.frame.set_index(
            ["trade_date", "stock_code", "concept_code"]
        ).loc[("20241014", "600003.SH", "000001.KP")]
        self.assertEqual(row["concept_u_rank"], "0")
        self.assertEqual(row["is_top3_u_member"], "false")

    def test_d_and_z_not_u(self):
        row = self.frame.set_index(
            ["trade_date", "stock_code", "concept_code"]
        ).loc[("20241014", "600004.SH", "000002.KP")]
        self.assertEqual(row["has_u"], "false")
        self.assertEqual(row["has_d"], "true")


class StockConceptDayTests(unittest.TestCase):
    def setUp(self):
        self.contract = load_contract()
        self.stock_day = stock_event_day(pd.DataFrame(EVENT_ROWS))
        self.metrics = concept_day_metrics(pd.DataFrame(CONCEPT_ROWS), self.stock_day)
        self.csd = compute_concept_stock_day(pd.DataFrame(CONCEPT_ROWS), self.stock_day, self.contract)
        self.frame = compute_stock_concept_day(self.csd, self.metrics, self.contract)

    def test_breadth_metrics(self):
        row = self.frame.set_index(["trade_date", "stock_code"]).loc[
            ("20241014", "600001.SH")
        ]
        self.assertEqual(row["concept_count"], "2")
        self.assertEqual(row["u_concept_count"], "2")
        self.assertEqual(row["broad_u_concept_count"], "0")
        self.assertEqual(row["max_hot_num"], "100")
        self.assertEqual(row["max_u_member_count"], "2")

    def test_member_without_concept_metrics(self):
        row = self.frame.set_index(["trade_date", "stock_code"]).loc[
            ("20241015", "600001.SH")
        ]
        self.assertEqual(row["u_concept_count"], "0")
        self.assertEqual(row["broad_u_concept_count"], "0")
        self.assertEqual(row["max_u_member_count"], "0")


class HashConsistencyTests(unittest.TestCase):
    def test_csv_round_trip_hash_consistency(self):
        contract = load_contract()
        stock_day = stock_event_day(pd.DataFrame(EVENT_ROWS))
        metrics = concept_day_metrics(pd.DataFrame(CONCEPT_ROWS), stock_day)
        frames = {
            "concept_day": compute_concept_day(pd.DataFrame(CONCEPT_ROWS), stock_day, contract),
            "concept_stock_day": compute_concept_stock_day(pd.DataFrame(CONCEPT_ROWS), stock_day, contract),
            "stock_concept_day": compute_stock_concept_day(
                compute_concept_stock_day(pd.DataFrame(CONCEPT_ROWS), stock_day, contract),
                metrics, contract,
            ),
        }
        for name, frame in frames.items():
            with self.subTest(name=name):
                csv_text = frame.to_csv(index=False)
                reread = pd.read_csv(io.StringIO(csv_text), dtype=str, keep_default_na=False)
                self.assertEqual(len(reread), len(frame))
                for _, row in reread.iterrows():
                    payload = {f: row[f] for f in frame.columns if f != "row_hash"}
                    self.assertEqual(
                        row_hash(payload, list(frame.columns)), row["row_hash"]
                    )

    def test_vectorized_hash_equals_json_based_hash(self):
        from kpl_concept_research import canonical_text
        tricky = [
            "算力概念", '含"引号"', "反斜杠\\x", "换行\n行", "tab\t值",
            "回车\r", "控\u0001制", "\b退格", "\f换页", "中文\u4e2d文",
        ]
        frame = pd.DataFrame({
            "trade_date": ["20241014"] * len(tricky),
            "concept_code": [f"{i:06d}.KP" for i in range(len(tricky))],
            "concept_name": tricky,
            "flag": ["true"] * len(tricky),
        })
        columns = list(frame.columns) + ["row_hash"]
        expected = frame.apply(
            lambda row: row_hash(row.to_dict(), columns), axis=1
        )
        actual = canonical_text(frame, columns).map(
            lambda text: __import__("hashlib").sha256(text.encode("utf-8")).hexdigest()
        )
        self.assertEqual(actual.tolist(), expected.tolist())

    def test_fmt_normalization(self):
        self.assertEqual(_fmt(None), "")
        self.assertEqual(_fmt(True), "true")
        self.assertEqual(_fmt(False), "false")
        self.assertEqual(_fmt(2.0), "2")
        self.assertEqual(_fmt(0.5), "0.5")
        self.assertEqual(_fmt(float("nan")), "")
        self.assertEqual(_fmt(7), "7")
        self.assertEqual(_fmt("09:31:00"), "09:31:00")


if __name__ == "__main__":
    unittest.main()
