import hashlib
import json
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
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from backfill_limit_list_d_dry_run import (  # noqa: E402
    BUSINESS_KEY,
    MAX_ROWS_PER_TYPE,
    SOURCE_FIELDS,
    build_manifest,
    create_run_config,
    fetch_limit_trade_date,
    history_quality_for_date,
    load_and_validate_config,
    load_partition_metadata,
    normalize_source_frame,
    parse_source_time,
    source_row_hash,
    validate_source_values,
    validate_parameters,
    write_deterministic_gzip_csv,
    write_partition,
)
from probe_limit_event_sources import ApiReader, LIMIT_TYPES  # noqa: E402


def limit_frame(
    limit_type: str,
    trade_date: str = "20260728",
    count: int = 1,
) -> pd.DataFrame:
    rows = []
    for index in range(count):
        row = {field: None for field in SOURCE_FIELDS}
        row.update(
            {
                "trade_date": trade_date,
                "ts_code": f"{index + 1:06d}.SZ",
                "industry": "测试行业",
                "name": f"测试{index}",
                "close": 10.0 + index,
                "pct_chg": 10.0,
                "amount": 100000000.0 + index,
                "limit_amount": 1000000.0,
                "float_mv": 2000000000.0,
                "total_mv": 3000000000.0,
                "turnover_ratio": 5.0,
                "fd_amount": 500000.0,
                "first_time": "093000",
                "last_time": "145500",
                "open_times": 1,
                "up_stat": "1/1",
                "limit_times": 1,
                "limit": limit_type,
            }
        )
        rows.append(row)
    return pd.DataFrame(rows, columns=SOURCE_FIELDS)


class FakePro:
    def __init__(self, frames=None):
        self.frames = frames or {}
        self.calls = []

    def limit_list_d(self, **kwargs):
        self.calls.append(kwargs)
        return self.frames.get(
            kwargs["limit_type"],
            pd.DataFrame(columns=SOURCE_FIELDS),
        )


class LimitListDBackfillDryRunTests(unittest.TestCase):
    def reader(self):
        return ApiReader(
            minimum_interval=0,
            max_attempts=1,
            sleep=lambda _: None,
            monotonic=lambda: 0,
        )

    def test_fetches_every_type_and_builds_unique_rows(self):
        frames = {
            limit_type: limit_frame(limit_type)
            for limit_type in LIMIT_TYPES
        }
        pro = FakePro(frames)
        frame, type_rows = fetch_limit_trade_date(
            pro, self.reader(), "20260728"
        )
        self.assertEqual(len(pro.calls), len(LIMIT_TYPES))
        self.assertEqual(len(frame), len(LIMIT_TYPES))
        self.assertEqual(
            type_rows, {limit_type: 1 for limit_type in LIMIT_TYPES}
        )
        self.assertEqual(int(frame.duplicated(BUSINESS_KEY).sum()), 0)
        self.assertTrue(
            frame["source_row_hash"].str.fullmatch(r"[0-9a-f]{64}").all()
        )
        self.assertTrue(
            all(
                call["limit"] == MAX_ROWS_PER_TYPE
                for call in pro.calls
            )
        )
        self.assertTrue(
            all(call["fields"] == ",".join(SOURCE_FIELDS) for call in pro.calls)
        )

    def test_allows_empty_type_but_rejects_all_empty(self):
        frame, type_rows = fetch_limit_trade_date(
            FakePro({"U": limit_frame("U")}),
            self.reader(),
            "20260728",
        )
        self.assertEqual(len(frame), 1)
        self.assertEqual(type_rows, {"U": 1, "D": 0, "Z": 0})
        with self.assertRaisesRegex(RuntimeError, "U/D/Z 全部为空"):
            fetch_limit_trade_date(
                FakePro(), self.reader(), "20260728"
            )

    def test_rejects_wrong_type_and_negative_value(self):
        with self.assertRaisesRegex(RuntimeError, "返回其他类型"):
            fetch_limit_trade_date(
                FakePro({"U": limit_frame("D")}),
                self.reader(),
                "20260728",
            )

        negative = limit_frame("U")
        negative.loc[0, "amount"] = -1
        with self.assertRaisesRegex(RuntimeError, "amount 存在负数"):
            fetch_limit_trade_date(
                FakePro({"U": negative}), self.reader(), "20260728"
            )

    def test_time_parser_accepts_supported_source_representations(self):
        self.assertEqual(parse_source_time("093000"), 9 * 3600 + 30 * 60)
        self.assertEqual(parse_source_time("93436"), 9 * 3600 + 34 * 60 + 36)
        self.assertEqual(parse_source_time("09:30:00"), 9 * 3600 + 30 * 60)
        self.assertIsNone(parse_source_time(None))
        with self.assertRaises(ValueError):
            parse_source_time("9:30")

        colon_times = limit_frame("U")
        colon_times.loc[0, "first_time"] = "09:30:00"
        colon_times.loc[0, "last_time"] = "14:55:00"
        frame, _ = fetch_limit_trade_date(
            FakePro({"U": colon_times}), self.reader(), "20260728"
        )
        self.assertEqual(frame.loc[0, "first_time"], "09:30:00")

        compact_numeric_time = limit_frame("U")
        compact_numeric_time.loc[0, "first_time"] = 93436
        frame, _ = fetch_limit_trade_date(
            FakePro({"U": compact_numeric_time}),
            self.reader(),
            "20260728",
        )
        self.assertEqual(frame.loc[0, "first_time"], "93436")

        mixed_missing_time = limit_frame("U", count=2)
        mixed_missing_time.loc[1, "first_time"] = None
        mixed_missing_time.loc[1, "last_time"] = None
        frame, _ = fetch_limit_trade_date(
            FakePro({"U": mixed_missing_time}),
            self.reader(),
            "20260728",
        )
        self.assertEqual(len(frame), 2)
        self.assertEqual(frame.loc[1, "first_time"], "")
        self.assertEqual(frame.loc[1, "last_time"], "")

        reversed_time = limit_frame("U", trade_date="20200421")
        reversed_time.loc[0, "first_time"] = "153103"
        reversed_time.loc[0, "last_time"] = "131709"
        self.assertEqual(
            validate_source_values(reversed_time, "20200421"),
            {"first_time_after_last_time_rows": 1},
        )
        frame, _ = fetch_limit_trade_date(
            FakePro({"U": reversed_time}),
            self.reader(),
            "20200421",
        )
        self.assertEqual(frame.loc[0, "first_time"], "153103")
        self.assertEqual(frame.loc[0, "last_time"], "131709")

    def test_history_quality_distinguishes_pre_documented_partition(self):
        self.assertEqual(
            history_quality_for_date("20191128"),
            "pre_documented_history",
        )
        self.assertEqual(
            history_quality_for_date("20200101"),
            "documented_history",
        )

    def test_normalized_source_hash_survives_csv_round_trip(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "round-trip.csv.gz"
            frame = normalize_source_frame(limit_frame("U"))
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            write_deterministic_gzip_csv(path, frame)
            loaded = pd.read_csv(
                path, dtype=str, keep_default_na=False
            )
            recomputed = loaded.apply(source_row_hash, axis=1)
            self.assertTrue(
                recomputed.equals(loaded["source_row_hash"])
            )

    def test_partition_files_are_hashed_and_resume_verified(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            frame = normalize_source_frame(limit_frame("U"))
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            metadata = write_partition(
                run_dir,
                trade_date="20260728",
                frame=frame,
                type_rows={"U": 1, "D": 0, "Z": 0},
                fetched_at="2026-07-31T10:00:00+08:00",
                request_count=3,
            )
            self.assertEqual(
                load_partition_metadata(run_dir), [metadata]
            )
            self.assertEqual(
                metadata["history_quality"], "documented_history"
            )
            self.assertEqual(metadata["availability_quality"], "unknown")
            self.assertEqual(
                metadata["source_quality_counts"],
                {"first_time_after_last_time_rows": 0},
            )

            metadata_path = run_dir / "partitions" / "20260728.json"
            changed_metadata = dict(metadata)
            changed_metadata["source_quality_counts"] = {
                "first_time_after_last_time_rows": 1,
            }
            metadata_path.write_text(
                json.dumps(changed_metadata, ensure_ascii=False),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "源质量计数不一致"):
                load_partition_metadata(run_dir)
            metadata_path.write_text(
                json.dumps(metadata, ensure_ascii=False),
                encoding="utf-8",
            )

            data_path = run_dir / "partitions" / metadata["file"]
            with data_path.open("ab") as stream:
                stream.write(b"tampered")
            with self.assertRaisesRegex(RuntimeError, "哈希不一致"):
                load_partition_metadata(run_dir)

    def test_resume_recomputes_hash_after_file_hash_is_replaced(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            frame = normalize_source_frame(limit_frame("U"))
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            write_partition(
                run_dir,
                trade_date="20260728",
                frame=frame,
                type_rows={"U": 1, "D": 0, "Z": 0},
                fetched_at="2026-07-31T10:00:00+08:00",
                request_count=3,
            )
            data_path = run_dir / "partitions" / "20260728.csv.gz"
            changed = pd.read_csv(
                data_path, dtype=str, keep_default_na=False
            )
            changed.loc[0, "amount"] = "999999"
            write_deterministic_gzip_csv(data_path, changed)
            metadata_path = (
                run_dir / "partitions" / "20260728.json"
            )
            metadata = json.loads(
                metadata_path.read_text(encoding="utf-8")
            )
            metadata["file_sha256"] = hashlib.sha256(
                data_path.read_bytes()
            ).hexdigest()
            metadata_path.write_text(
                json.dumps(metadata, ensure_ascii=False),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                RuntimeError, "源行哈希不一致"
            ):
                load_partition_metadata(run_dir)

    def test_resume_rejects_request_and_dependency_drift(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            dependencies = {
                "scripts/probe_limit_event_sources.py": "c" * 64,
                "scripts/runtime.py": "d" * 64,
            }
            config = create_run_config(
                start_date="20191128",
                end_date="20260728",
                commit="a" * 40,
                script_hash="b" * 64,
                dependencies=dependencies,
                database={"database": "stock_db"},
            )
            (run_dir / "run.json").write_text(
                json.dumps(config, ensure_ascii=False),
                encoding="utf-8",
            )
            changed_dependencies = dict(dependencies)
            changed_dependencies["scripts/runtime.py"] = "e" * 64
            with self.assertRaisesRegex(RuntimeError, "续跑配置"):
                load_and_validate_config(
                    run_dir,
                    start_date="20191128",
                    end_date="20260728",
                    commit="a" * 40,
                    script_hash="b" * 64,
                    dependencies=changed_dependencies,
                )

    def test_manifest_reports_next_date_and_zero_database_writes(self):
        config = create_run_config(
            start_date="20191128",
            end_date="20200102",
            commit="a" * 40,
            script_hash="b" * 64,
            dependencies={},
            database={"database": "stock_db"},
        )
        partition = {
            "trade_date": "20191128",
            "rows": 1,
            "unique_keys": 1,
            "request_count": 3,
            "type_rows": {"U": 1, "D": 0, "Z": 0},
            "history_quality": "pre_documented_history",
            "source_quality_counts": {
                "first_time_after_last_time_rows": 2,
            },
            "file": "20191128.csv.gz",
            "file_sha256": "c" * 64,
        }
        manifest, summary = build_manifest(
            config=config,
            trade_dates=["20191128", "20200102"],
            partitions=[partition],
            sessions=[{"request_count": 4}],
            database={"transaction_read_only": "on"},
            status="partial",
        )
        self.assertEqual(manifest["next_trade_date"], "20200102")
        self.assertEqual(manifest["estimated_remaining_requests"], 3)
        self.assertEqual(manifest["database_rows_modified"], 0)
        self.assertEqual(
            manifest["source_quality_counts"],
            {"first_time_after_last_time_rows": 2},
        )
        self.assertEqual(
            int(summary.loc[0, "first_time_after_last_time_rows"]),
            2,
        )
        self.assertEqual(len(summary), 1)

    def test_parameters_and_cli_have_no_apply_path(self):
        validate_parameters(
            requests_per_minute=120,
            request_budget=9000,
            max_attempts=3,
            max_trade_dates=1,
        )
        with self.assertRaises(ValueError):
            validate_parameters(
                requests_per_minute=120,
                request_budget=3,
                max_attempts=3,
                max_trade_dates=1,
            )
        script = (
            PROJECT_ROOT / "scripts/backfill_limit_list_d_dry_run.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn('add_argument("--apply"', script)
        self.assertIn("SELECT count(*) FROM raw_limit_list_d", script)
        self.assertNotIn("INSERT INTO", script.upper())


if __name__ == "__main__":
    unittest.main()
