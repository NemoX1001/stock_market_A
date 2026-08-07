import hashlib
import json
import os
import stat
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

from backfill_stk_auction_dry_run import (  # noqa: E402
    BUSINESS_KEY,
    SOURCE_FIELDS,
    build_manifest,
    create_run_config,
    fetch_auction_day,
    load_and_validate_config,
    load_partition_metadata,
    normalize_source_frame,
    source_row_hash,
    validate_numeric_fields,
    validate_parameters,
    write_deterministic_gzip_csv,
    write_partition,
)
from probe_limit_event_sources import ApiReader  # noqa: E402


def auction_frame(count: int, trade_date: str = "20250116", start_index: int = 0):
    rows = []
    for index in range(start_index, start_index + count):
        row = {field: None for field in SOURCE_FIELDS}
        row.update({
            "ts_code": f"{600000 + index % 100000:06d}.SH",
            "trade_date": trade_date,
            "vol": str(1000 + index),
            "price": f"{(10.0 + index * 0.01):.2f}",
            "amount": str(100000 + index * 1000),
            "pre_close": f"{(9.9 + index * 0.01):.2f}",
            "turnover_rate": f"{(1.0 + index * 0.1):.2f}",
            "volume_ratio": f"{(0.5 + index * 0.05):.2f}",
            "float_share": str(10000 + index),
        })
        rows.append(row)
    return pd.DataFrame(rows, columns=SOURCE_FIELDS)


class FakePro:
    def __init__(self, frame=None):
        self.frame = frame
        self.calls = []

    def stk_auction(self, **kwargs):
        self.calls.append(kwargs)
        if self.frame is None:
            return pd.DataFrame(columns=SOURCE_FIELDS)
        return self.frame


class StkAuctionBackfillDryRunTests(unittest.TestCase):
    def reader(self):
        return ApiReader(
            minimum_interval=0,
            max_attempts=1,
            sleep=lambda _: None,
            monotonic=lambda: 0,
        )

    def test_fetches_single_call_and_builds_unique_keys(self):
        pro = FakePro(auction_frame(5))
        frame, summaries = fetch_auction_day(pro, self.reader(), "20250116")
        self.assertEqual(len(pro.calls), 1)
        self.assertEqual(pro.calls[0], {"trade_date": "20250116"})
        self.assertEqual(len(frame), 5)
        self.assertEqual(int(frame.duplicated(BUSINESS_KEY).sum()), 0)
        self.assertEqual(len(summaries), 1)
        self.assertTrue(summaries[0]["complete"])
        self.assertTrue(frame["source_row_hash"].str.fullmatch(r"[0-9a-f]{64}").all())

    def test_allows_empty_trade_date(self):
        pro = FakePro()
        frame, summaries = fetch_auction_day(pro, self.reader(), "20250116")
        self.assertTrue(frame.empty)
        self.assertEqual(len(summaries), 1)
        self.assertEqual(summaries[0]["rows"], 0)
        self.assertTrue(summaries[0]["complete"])

    def test_rejects_invalid_ts_code(self):
        frame = auction_frame(1)
        frame.loc[0, "ts_code"] = "600000"
        with self.assertRaisesRegex(RuntimeError, "非法证券代码"):
            fetch_auction_day(FakePro(frame), self.reader(), "20250116")

    def test_accepts_etf_and_bond_suffixes(self):
        frame = auction_frame(3)
        frame.loc[0, "ts_code"] = "510300.SH"
        frame.loc[1, "ts_code"] = "159915.SZ"
        frame.loc[2, "ts_code"] = "113050.SH"
        result, _ = fetch_auction_day(FakePro(frame), self.reader(), "20250116")
        self.assertEqual(len(result), 3)

    def test_rejects_duplicate_business_keys(self):
        frame = auction_frame(2)
        frame.loc[1, "ts_code"] = frame.loc[0, "ts_code"]
        with self.assertRaisesRegex(RuntimeError, "重复业务键"):
            fetch_auction_day(FakePro(frame), self.reader(), "20250116")

    def test_rejects_other_dates(self):
        frame = auction_frame(1, trade_date="20250117")
        with self.assertRaisesRegex(RuntimeError, "其他日期"):
            fetch_auction_day(FakePro(frame), self.reader(), "20250116")

    def test_rejects_negative_amount(self):
        frame = auction_frame(1)
        frame.loc[0, "amount"] = "-1"
        with self.assertRaisesRegex(RuntimeError, "amount 为负数"):
            fetch_auction_day(FakePro(frame), self.reader(), "20250116")

    def test_rejects_non_numeric_price(self):
        frame = auction_frame(1)
        frame.loc[0, "price"] = "abc"
        with self.assertRaisesRegex(RuntimeError, "price 非数值"):
            fetch_auction_day(FakePro(frame), self.reader(), "20250116")

    def test_accepts_blank_and_nan_numeric(self):
        frame = auction_frame(2).astype(object)
        frame.loc[0, "pre_close"] = ""
        frame.loc[1, "volume_ratio"] = float("nan")
        result, _ = fetch_auction_day(FakePro(frame), self.reader(), "20250116")
        self.assertEqual(len(result), 2)

    def test_validate_numeric_fields_rejects_bool(self):
        frame = auction_frame(1).astype(object)
        frame.loc[0, "vol"] = True
        with self.assertRaisesRegex(RuntimeError, "vol 非数值"):
            validate_numeric_fields(frame)

    def test_source_row_hash_is_stable_and_null_aware(self):
        row = auction_frame(1).iloc[0]
        first = source_row_hash(row)
        second = source_row_hash(row.copy())
        self.assertEqual(first, second)
        changed = row.copy()
        changed["price"] = 11.0
        self.assertNotEqual(first, source_row_hash(changed))

    def test_normalized_source_hash_survives_csv_round_trip(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "round-trip.csv.gz"
            frame = normalize_source_frame(auction_frame(3))
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            write_deterministic_gzip_csv(path, frame)
            loaded = pd.read_csv(path, dtype=str, keep_default_na=False)
            recomputed = loaded.apply(source_row_hash, axis=1)
            self.assertTrue(recomputed.equals(loaded["source_row_hash"]))

    def test_partition_files_are_hashed_modes_and_resume_verified(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            frame = auction_frame(3)
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            metadata = write_partition(
                run_dir,
                trade_date="20250116",
                frame=frame,
                page_summaries=[{"page": 1, "offset": 0, "rows": 3,
                                 "capped": False, "complete": True}],
                fetched_at="2026-07-29T20:00:00+08:00",
                request_count=1,
            )
            partition_dir = run_dir / "partitions"
            self.assertEqual(stat.S_IMODE(partition_dir.stat().st_mode), 0o700)
            self.assertEqual(
                stat.S_IMODE((partition_dir / metadata["file"]).stat().st_mode),
                0o600,
            )
            loaded = load_partition_metadata(run_dir)
            self.assertEqual(loaded, [metadata])
            self.assertRegex(metadata["request_parameters_sha256"], r"^[0-9a-f]{64}$")

    def test_empty_partition_round_trip(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            frame = pd.DataFrame(columns=SOURCE_FIELDS)
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            metadata = write_partition(
                run_dir,
                trade_date="20250116",
                frame=frame,
                page_summaries=[{"page": 1, "offset": 0, "rows": 0,
                                 "capped": False, "complete": True}],
                fetched_at="2026-07-29T20:00:00+08:00",
                request_count=1,
            )
            self.assertEqual(metadata["rows"], 0)
            self.assertTrue(metadata["empty"])
            loaded = load_partition_metadata(run_dir)
            self.assertEqual(loaded, [metadata])

    def test_partition_resume_rejects_sidecar_request_hash_tampering(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            frame = auction_frame(3)
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            write_partition(
                run_dir,
                trade_date="20250116",
                frame=frame,
                page_summaries=[{"page": 1, "offset": 0, "rows": 3,
                                 "capped": False, "complete": True}],
                fetched_at="2026-07-29T20:00:00+08:00",
                request_count=1,
            )
            metadata_path = run_dir / "partitions" / "20250116.json"
            payload = json.loads(metadata_path.read_text(encoding="utf-8"))
            payload["request_parameters"]["fields"] = ["ts_code"]
            metadata_path.write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            with self.assertRaisesRegex(RuntimeError, "冻结契约"):
                load_partition_metadata(run_dir)

    def test_resume_rejects_code_or_parameter_drift(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            config = create_run_config(
                start_date="20250116",
                end_date="20260130",
                commit="a" * 40,
                script_hash="b" * 64,
                database={"database": "stock_db"},
            )
            (run_dir / "run.json").write_text(
                json.dumps(config, ensure_ascii=False), encoding="utf-8"
            )
            with self.assertRaisesRegex(RuntimeError, "续跑配置"):
                load_and_validate_config(
                    run_dir,
                    start_date="20250116",
                    end_date="20260130",
                    commit="c" * 40,
                    script_hash="b" * 64,
                )

    def test_manifest_reports_next_date_empty_count_and_zero_writes(self):
        config = create_run_config(
            start_date="20250116",
            end_date="20250120",
            commit="a" * 40,
            script_hash="b" * 64,
            database={"database": "stock_db"},
        )
        partitions = [
            {
                "trade_date": "20250116",
                "rows": 0,
                "unique_keys": 0,
                "pages": [{"page": 1, "offset": 0, "rows": 0}],
                "empty": True,
                "request_count": 1,
                "file": "20250116.csv.gz",
                "file_sha256": "c" * 64,
            },
            {
                "trade_date": "20250117",
                "rows": 2,
                "unique_keys": 2,
                "pages": [{"page": 1, "offset": 0, "rows": 2}],
                "empty": False,
                "request_count": 1,
                "file": "20250117.csv.gz",
                "file_sha256": "d" * 64,
            },
        ]
        manifest, summary = build_manifest(
            config=config,
            trade_dates=["20250116", "20250117", "20250120"],
            partitions=partitions,
            sessions=[],
            database={"database": "stock_db"},
            status="partial",
        )
        self.assertEqual(manifest["rows"], 2)
        self.assertEqual(manifest["unique_keys"], 2)
        self.assertEqual(manifest["empty_partition_count"], 1)
        self.assertEqual(manifest["trade_dates_completed"], 2)
        self.assertEqual(manifest["trade_dates_remaining"], 1)
        self.assertEqual(manifest["next_trade_date"], "20250120")
        self.assertEqual(manifest["database_rows_modified"], 0)
        self.assertEqual(len(summary), 2)

    def test_validate_parameters_bounds(self):
        with self.assertRaises(ValueError):
            validate_parameters(
                requests_per_minute=0,
                request_budget=100,
                max_attempts=3,
                max_trade_dates=None,
            )
        with self.assertRaises(ValueError):
            validate_parameters(
                requests_per_minute=120,
                request_budget=1,
                max_attempts=3,
                max_trade_dates=None,
            )
        with self.assertRaises(ValueError):
            validate_parameters(
                requests_per_minute=120,
                request_budget=100,
                max_attempts=0,
                max_trade_dates=1,
            )


if __name__ == "__main__":
    unittest.main()
