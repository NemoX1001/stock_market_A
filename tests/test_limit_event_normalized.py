import json
import gzip
import os
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault(
    "STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test"
)

from limit_event_normalized import (  # noqa: E402
    CONTRACT_PATH,
    SOURCE_SQL_PATH,
    load_contract,
    load_read_only_sql,
    normalize_frame,
    normalize_record,
    verify_normalized_row_hash,
)
from verify_limit_event_normalized_dry_run import verify_normalized_csv  # noqa: E402


def source_row(**overrides):
    row = {
        "trade_date": "20260728",
        "ts_code": "000001.SZ",
        "ll_limit": "U",
        "ll_industry": "银行",
        "ll_name": "平安银行",
        "ll_close": "11",
        "ll_pct_chg": "10",
        "ll_amount": "1000000",
        "ll_limit_amount": "100000",
        "ll_float_mv": "2000000000",
        "ll_total_mv": "3000000000",
        "ll_turnover_ratio": "5",
        "ll_fd_amount": "50000",
        "ll_first_time": "093000",
        "ll_last_time": "145500",
        "ll_open_times": "1",
        "ll_up_stat": "1/1",
        "ll_limit_times": "1",
        "ll_ingest_run_id": "11111111-1111-1111-1111-111111111111",
        "ll_source_row_hash": "a" * 64,
        "ll_fetched_at": "2026-08-02T00:00:00+08:00",
        "ll_availability_quality": "unknown",
        "ll_history_quality": "documented_history",
        "kpl_tags": ["涨停", "自然涨停", "竞价"],
        "kpl_has_auction": True,
        "kpl_names": ["平安银行"],
        "kpl_themes": ["金融"],
        "kpl_lu_descs": ["银行异动"],
        "kpl_statuses": ["首板"],
        "kpl_lu_times": ["093000"],
        "kpl_ld_times": None,
        "kpl_open_times": ["100000"],
        "kpl_last_times": ["145500"],
        "kpl_pct_chg_values": ["10"],
        "kpl_amount_values": ["1000001"],
        "kpl_turnover_rate_values": ["5"],
        "kpl_ingest_run_ids": ["22222222-2222-2222-2222-222222222222"],
        "kpl_source_row_hashes": ["b" * 64],
        "kpl_fetched_at_min": "2026-08-01T00:00:00+08:00",
        "kpl_fetched_at_max": "2026-08-01T00:00:00+08:00",
        "kpl_availability_qualities": ["unknown"],
        "kpl_history_qualities": ["availability_unknown"],
        "kpl_all_observed_forward": False,
    }
    row.update(overrides)
    return row


class LimitEventNormalizedTests(unittest.TestCase):
    def test_contract_and_source_sql_are_read_only_and_machine_bound(self):
        contract = load_contract()
        sql = load_read_only_sql()
        self.assertEqual(contract["grain"], ["trade_date", "ts_code"])
        self.assertEqual(contract["authoritative_start_date"], "20191128")
        self.assertIn("FULL OUTER JOIN", sql)
        self.assertIn("require_read_only(conn)", (
            PROJECT_ROOT / "scripts" / "build_limit_event_normalized_dry_run.py"
        ).read_text(encoding="utf-8"))
        self.assertTrue(CONTRACT_PATH.is_file())
        self.assertTrue(SOURCE_SQL_PATH.is_file())

    def test_compatible_kpl_tags_are_one_event_and_auction_is_supplemental(self):
        row = normalize_record(source_row())
        self.assertEqual(row["event_type"], "U")
        self.assertEqual(row["primary_source"], "limit_list_d")
        self.assertFalse(row["kpl_internal_event_conflict"])
        self.assertFalse(row["event_conflict"])
        self.assertTrue(row["kpl_has_auction"])
        self.assertTrue(row["research_eligible_post_close"])

    def test_authoritative_limit_type_wins_but_disagreement_is_preserved(self):
        row = normalize_record(source_row(kpl_tags=["炸板"]))
        self.assertEqual(row["event_type"], "U")
        self.assertEqual(row["primary_source"], "limit_list_d")
        self.assertTrue(row["event_type_disagreement"])
        self.assertTrue(row["event_conflict"])
        self.assertIn("event_type_disagreement", row["conflict_reasons_json"])
        self.assertTrue(row["research_eligible_post_close"])

    def test_kpl_fallback_is_only_eligible_before_authoritative_history(self):
        old = normalize_record(source_row(
            trade_date="20180102", ll_limit=None, ll_name=None,
            ll_availability_quality=None, ll_history_quality=None,
            kpl_tags=["涨停", "自然涨停"],
        ))
        current = normalize_record(source_row(
            trade_date="20260728", ll_limit=None, ll_name=None,
            ll_availability_quality=None, ll_history_quality=None,
            kpl_tags=["涨停", "自然涨停"],
        ))
        self.assertEqual(old["primary_source"], "kpl_list_fallback")
        self.assertTrue(old["research_eligible_post_close"])
        self.assertEqual(current["primary_source"], "kpl_list_unconfirmed")
        self.assertFalse(current["research_eligible_post_close"])
        self.assertIn(
            "missing_authoritative_limit_list_d",
            current["research_exclusion_reasons_json"],
        )

    def test_kpl_internal_conflict_without_primary_is_unresolved(self):
        row = normalize_record(source_row(
            trade_date="20180102", ll_limit=None, ll_name=None,
            ll_availability_quality=None, ll_history_quality=None,
            kpl_tags=["炸板", "跌停"],
        ))
        self.assertEqual(row["event_type"], "UNRESOLVED")
        self.assertEqual(row["primary_source"], "unresolved")
        self.assertTrue(row["kpl_internal_event_conflict"])
        self.assertFalse(row["research_eligible_post_close"])

    def test_zero_market_placeholder_and_time_anomalies_are_explicit(self):
        placeholder = normalize_record(source_row(
            ll_close="0", ll_pct_chg="-100", ll_amount="0",
            ll_limit_amount=None, ll_float_mv="0", ll_total_mv="0",
            ll_turnover_ratio="0", ll_fd_amount="0",
            ll_first_time="0", ll_last_time="0",
            kpl_tags=None, kpl_names=None, kpl_pct_chg_values=None,
            kpl_amount_values=None,
        ))
        reversed_time = normalize_record(source_row(
            ll_first_time="145500", ll_last_time="093000"
        ))
        self.assertTrue(placeholder["ll_zero_market_placeholder"])
        self.assertTrue(placeholder["ll_zero_time_sentinel"])
        self.assertFalse(placeholder["research_eligible_post_close"])
        self.assertTrue(reversed_time["ll_first_time_after_last_time"])

    def test_material_numeric_differences_are_warnings_not_overwrites(self):
        row = normalize_record(source_row(
            ll_limit="Z", kpl_tags=["炸板"],
            ll_pct_chg="14.42", kpl_pct_chg_values=["15.31"],
            ll_amount="942564624", kpl_amount_values=["1203888076"],
        ))
        self.assertTrue(row["pct_chg_material_difference"])
        self.assertTrue(row["amount_material_difference"])
        self.assertTrue(row["attribute_conflict"])
        self.assertEqual(row["ll_pct_chg"], "14.42")
        self.assertEqual(json.loads(row["kpl_pct_chg_values_json"]), ["15.31"])

    def test_future_information_gate_is_closed_for_historical_sources(self):
        row = normalize_record(source_row())
        self.assertEqual(row["decision_time_scope"], "post_close_only")
        self.assertFalse(row["eligible_pre_open"])
        self.assertFalse(row["eligible_intraday"])
        self.assertTrue(row["eligible_post_close"])
        self.assertFalse(row["pit_safe_historical_claim"])

    def test_hash_is_stable_when_aggregated_arrays_arrive_in_another_order(self):
        first = normalize_record(source_row(kpl_tags=["竞价", "自然涨停", "涨停"]))
        second = normalize_record(source_row(kpl_tags=["涨停", "竞价", "自然涨停"]))
        self.assertEqual(first["normalized_row_hash"], second["normalized_row_hash"])

    def test_hash_survives_csv_text_round_trip_and_detects_tampering(self):
        contract = load_contract()
        original = normalize_frame(pd.DataFrame([source_row()]), contract)
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "normalized.csv.gz"
            original.to_csv(path, index=False, compression="gzip")
            round_tripped = pd.read_csv(
                path, dtype=str, keep_default_na=False, compression="gzip"
            ).iloc[0].to_dict()
        self.assertTrue(verify_normalized_row_hash(round_tripped, contract))
        round_tripped["primary_name"] = "被篡改"
        self.assertFalse(verify_normalized_row_hash(round_tripped, contract))

    def test_independent_csv_verifier_recomputes_persisted_rows(self):
        contract = load_contract()
        frame = normalize_frame(pd.DataFrame([
            source_row(ts_code="000001.SZ"),
            source_row(
                ts_code="000002.SZ", ll_limit=None, ll_name=None,
                ll_availability_quality=None, ll_history_quality=None,
                kpl_tags=["涨停"],
            ),
        ]), contract)
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "normalized.csv.gz"
            with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
                frame.to_csv(stream, index=False)
            counts, daily, conflict_hashes = verify_normalized_csv(
                path, contract, chunk_size=100
            )
        self.assertEqual(counts["normalized_rows"], 2)
        self.assertEqual(daily["20260728"]["normalized_rows"], 2)
        self.assertEqual(conflict_hashes, [frame.iloc[1]["normalized_row_hash"]])

    def test_frame_matches_contract_and_business_key(self):
        contract = load_contract()
        frame = normalize_frame(pd.DataFrame([
            source_row(ts_code="000001.SZ"),
            source_row(ts_code="000002.SZ", ll_limit="Z", kpl_tags=["炸板"]),
        ]), contract)
        self.assertEqual(list(frame.columns), contract["output_columns"])
        self.assertEqual(len(frame.drop_duplicates(["trade_date", "ts_code"])), 2)

    def test_pandas_timestamp_from_database_is_iso_serialized(self):
        row = normalize_record(source_row(
            ll_fetched_at=pd.Timestamp("2026-08-02T00:00:00+08:00"),
            kpl_fetched_at_min=pd.Timestamp("2026-08-01T00:00:00+08:00"),
            kpl_fetched_at_max=pd.Timestamp("2026-08-01T00:00:00+08:00"),
        ))
        self.assertEqual(row["ll_fetched_at"], "2026-08-02T00:00:00+08:00")

    def test_cli_has_no_apply_or_strategy_write_path(self):
        script = (
            PROJECT_ROOT / "scripts" / "build_limit_event_normalized_dry_run.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn("--apply", script)
        self.assertNotIn("strategy_picks", script)
        self.assertIn("transaction.rollback()", script)
        self.assertIn('"database_rows_modified": 0', script)
        self.assertIn('"strategy_rows_modified": 0', script)
        self.assertIn('"run_daily_modified": False', script)
        verifier = (
            PROJECT_ROOT / "scripts" / "verify_limit_event_normalized_dry_run.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn("--apply", verifier)
        self.assertIn("verify_normalized_row_hash", verifier)
        self.assertIn("check_environment", verifier)


if __name__ == "__main__":
    unittest.main()
