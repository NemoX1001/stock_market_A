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
    EXCHANGE_FALLBACKS,
    MAX_ROWS_PER_TYPE,
    SOURCE_FIELDS,
    build_manifest,
    create_run_config,
    fetch_limit_trade_date,
    history_quality_for_date,
    inherit_seed_partitions,
    load_and_validate_config,
    load_partition_metadata,
    normalize_source_frame,
    parse_source_time,
    source_row_hash,
    source_quality_counts_v4,
    validate_source_values,
    validate_parameters,
    validate_seed_run,
    write_deterministic_gzip_csv,
    write_partition,
)
from probe_limit_event_sources import ApiReader, LIMIT_TYPES  # noqa: E402


def limit_frame(
    limit_type: str,
    trade_date: str = "20260728",
    count: int = 1,
    exchange: str = "SZ",
) -> pd.DataFrame:
    rows = []
    for index in range(count):
        row = {field: None for field in SOURCE_FIELDS}
        row.update(
            {
                "trade_date": trade_date,
                "ts_code": f"{index + 1:06d}.{exchange}",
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
        exchange_key = (kwargs["limit_type"], kwargs.get("exchange"))
        if exchange_key in self.frames:
            return self.frames[exchange_key]
        if kwargs.get("exchange") is not None:
            return pd.DataFrame(columns=SOURCE_FIELDS)
        return self.frames.get(
            kwargs["limit_type"],
            pd.DataFrame(columns=SOURCE_FIELDS),
        )


def single_fetch_details(
    type_rows: dict[str, int],
) -> dict[str, dict[str, object]]:
    return {
        limit_type: {
            "mode": "single",
            "request_count": 1,
            "unpartitioned_rows": int(type_rows[limit_type]),
            "unpartitioned_request_count": 1,
            "exchange_rows": {},
            "exchange_request_counts": {},
        }
        for limit_type in LIMIT_TYPES
    }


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
        frame, type_rows, fetch_details = fetch_limit_trade_date(
            pro, self.reader(), "20260728"
        )
        self.assertEqual(len(pro.calls), len(LIMIT_TYPES))
        self.assertEqual(len(frame), len(LIMIT_TYPES))
        self.assertEqual(
            type_rows, {limit_type: 1 for limit_type in LIMIT_TYPES}
        )
        self.assertEqual(int(frame.duplicated(BUSINESS_KEY).sum()), 0)
        self.assertEqual(
            {item: detail["mode"] for item, detail in fetch_details.items()},
            {item: "single" for item in LIMIT_TYPES},
        )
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

    def test_cap_discards_unpartitioned_rows_and_uses_exchange_fallback(self):
        frames = {
            "D": limit_frame("D", count=MAX_ROWS_PER_TYPE),
            ("D", "SH"): limit_frame("D", count=1200, exchange="SH"),
            ("D", "SZ"): limit_frame("D", count=1300, exchange="SZ"),
            ("D", "BJ"): pd.DataFrame(columns=SOURCE_FIELDS),
        }
        pro = FakePro(frames)
        reader = ApiReader(
            minimum_interval=0,
            max_attempts=1,
            max_requests=6,
            sleep=lambda _: None,
            monotonic=lambda: 0,
        )
        frame, type_rows, fetch_details = fetch_limit_trade_date(
            pro, reader, "20260728"
        )
        self.assertEqual(reader.request_count, 6)
        self.assertEqual(len(pro.calls), 6)
        self.assertEqual(type_rows, {"U": 0, "D": 2500, "Z": 0})
        self.assertEqual(len(frame), 2500)
        self.assertEqual(
            fetch_details["D"],
            {
                "mode": "exchange_fallback",
                "request_count": 4,
                "unpartitioned_rows": MAX_ROWS_PER_TYPE,
                "unpartitioned_request_count": 1,
                "exchange_rows": {"SH": 1200, "SZ": 1300, "BJ": 0},
                "exchange_request_counts": {"SH": 1, "SZ": 1, "BJ": 1},
            },
        )
        self.assertEqual(
            [call.get("exchange") for call in pro.calls[2:5]],
            list(EXCHANGE_FALLBACKS),
        )
        self.assertEqual(int(frame.duplicated(BUSINESS_KEY).sum()), 0)
        with tempfile.TemporaryDirectory() as temp_dir:
            metadata = write_partition(
                Path(temp_dir),
                trade_date="20260728",
                frame=frame,
                type_rows=type_rows,
                fetch_details=fetch_details,
                fetched_at="2026-08-01T16:00:00+08:00",
                request_count=reader.request_count,
            )
            self.assertEqual(
                load_partition_metadata(Path(temp_dir)), [metadata]
            )

    def test_exchange_fallback_keeps_cap_and_suffix_gates(self):
        capped = {
            "D": limit_frame("D", count=MAX_ROWS_PER_TYPE),
            ("D", "SH"): limit_frame(
                "D", count=MAX_ROWS_PER_TYPE, exchange="SH"
            ),
        }
        with self.assertRaisesRegex(RuntimeError, "SH 命中 2500 行上限"):
            fetch_limit_trade_date(
                FakePro(capped), self.reader(), "20260728"
            )

        wrong_suffix = {
            "D": limit_frame("D", count=MAX_ROWS_PER_TYPE),
            ("D", "SH"): limit_frame("D", exchange="SZ"),
        }
        with self.assertRaisesRegex(RuntimeError, "SH 返回其他交易所代码"):
            fetch_limit_trade_date(
                FakePro(wrong_suffix), self.reader(), "20260728"
            )

        incomplete = {
            "D": limit_frame("D", count=MAX_ROWS_PER_TYPE),
            ("D", "SH"): limit_frame("D", count=1, exchange="SH"),
        }
        with self.assertRaisesRegex(RuntimeError, "少于未分片"):
            fetch_limit_trade_date(
                FakePro(incomplete), self.reader(), "20260728"
            )

    def test_allows_empty_type_but_rejects_all_empty(self):
        frame, type_rows, _ = fetch_limit_trade_date(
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
        self.assertIsNone(parse_source_time("0"))
        with self.assertRaises(ValueError):
            parse_source_time("9:30")

        colon_times = limit_frame("U")
        colon_times.loc[0, "first_time"] = "09:30:00"
        colon_times.loc[0, "last_time"] = "14:55:00"
        frame, _, _ = fetch_limit_trade_date(
            FakePro({"U": colon_times}), self.reader(), "20260728"
        )
        self.assertEqual(frame.loc[0, "first_time"], "09:30:00")

        compact_numeric_time = limit_frame("U")
        compact_numeric_time.loc[0, "first_time"] = 93436
        frame, _, _ = fetch_limit_trade_date(
            FakePro({"U": compact_numeric_time}),
            self.reader(),
            "20260728",
        )
        self.assertEqual(frame.loc[0, "first_time"], "93436")

        mixed_missing_time = limit_frame("U", count=2)
        mixed_missing_time.loc[1, "first_time"] = None
        mixed_missing_time.loc[1, "last_time"] = None
        frame, _, _ = fetch_limit_trade_date(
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
            {
                "first_time_after_last_time_rows": 1,
                "zero_time_sentinel_rows": 0,
                "zero_market_placeholder_rows": 0,
            },
        )
        frame, _, _ = fetch_limit_trade_date(
            FakePro({"U": reversed_time}),
            self.reader(),
            "20200421",
        )
        self.assertEqual(frame.loc[0, "first_time"], "153103")
        self.assertEqual(frame.loc[0, "last_time"], "131709")

        placeholder = limit_frame("D", trade_date="20260427")
        placeholder.loc[0, "close"] = 0
        placeholder.loc[0, "pct_chg"] = -100
        for field in (
            "amount",
            "limit_amount",
            "float_mv",
            "total_mv",
            "turnover_ratio",
            "fd_amount",
        ):
            placeholder.loc[0, field] = 0
        placeholder.loc[0, "first_time"] = None
        placeholder.loc[0, "last_time"] = "0"
        self.assertEqual(
            validate_source_values(placeholder, "20260427"),
            {
                "first_time_after_last_time_rows": 0,
                "zero_time_sentinel_rows": 1,
                "zero_market_placeholder_rows": 1,
            },
        )
        frame, _, _ = fetch_limit_trade_date(
            FakePro({"D": placeholder}), self.reader(), "20260427"
        )
        self.assertEqual(frame.loc[0, "last_time"], "0")

        blank_auxiliary_placeholder = placeholder.copy()
        blank_auxiliary_placeholder.loc[0, "limit"] = "U"
        blank_auxiliary_placeholder.loc[0, "limit_amount"] = None
        self.assertEqual(
            validate_source_values(
                blank_auxiliary_placeholder, "20260428"
            )["zero_market_placeholder_rows"],
            1,
        )
        self.assertEqual(
            source_quality_counts_v4(
                blank_auxiliary_placeholder, "20260428"
            )["zero_market_placeholder_rows"],
            0,
        )

        nonzero_auxiliary = blank_auxiliary_placeholder.copy()
        nonzero_auxiliary.loc[0, "fd_amount"] = 1
        self.assertEqual(
            validate_source_values(nonzero_auxiliary, "20260428")[
                "zero_market_placeholder_rows"
            ],
            0,
        )

        invalid_auxiliary = blank_auxiliary_placeholder.astype(object).copy()
        invalid_auxiliary.loc[0, "limit_amount"] = "not-a-number"
        with self.assertRaisesRegex(RuntimeError, "存在非数值内容"):
            validate_source_values(invalid_auxiliary, "20260428")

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
                fetch_details=single_fetch_details(
                    {"U": 1, "D": 0, "Z": 0}
                ),
                fetched_at="2026-07-31T10:00:00+08:00",
                request_count=3,
            )
            self.assertEqual(
                load_partition_metadata(run_dir), [metadata]
            )
            partition_dir = run_dir / "partitions"
            self.assertEqual(partition_dir.stat().st_mode & 0o777, 0o700)
            partition_dir.chmod(0o755)
            with self.assertRaisesRegex(RuntimeError, "目录权限必须为 0700"):
                load_partition_metadata(run_dir)
            partition_dir.chmod(0o700)
            self.assertEqual(
                metadata["history_quality"], "documented_history"
            )
            self.assertEqual(metadata["availability_quality"], "unknown")
            self.assertEqual(
                metadata["source_quality_counts"],
                {
                    "first_time_after_last_time_rows": 0,
                    "zero_time_sentinel_rows": 0,
                    "zero_market_placeholder_rows": 0,
                },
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

            changed_metadata = json.loads(json.dumps(metadata))
            changed_metadata["fetch_details"]["U"][
                "unpartitioned_rows"
            ] = 2
            metadata_path.write_text(
                json.dumps(changed_metadata, ensure_ascii=False),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "抓取详情不一致"):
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
                fetch_details=single_fetch_details(
                    {"U": 1, "D": 0, "Z": 0}
                ),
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
            legacy_config = dict(config)
            legacy_config["schema_version"] = 2
            (run_dir / "run.json").write_text(
                json.dumps(legacy_config, ensure_ascii=False),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "续跑配置"):
                load_and_validate_config(
                    run_dir,
                    start_date="20191128",
                    end_date="20260728",
                    commit="a" * 40,
                    script_hash="b" * 64,
                    dependencies=dependencies,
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

    def test_schema_v4_seed_is_reverified_and_inherited_as_v5(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            seed_dir = root / "seed"
            target_dir = root / "target"
            seed_dir.mkdir(mode=0o700)
            target_dir.mkdir(mode=0o700)

            frame = normalize_source_frame(limit_frame("U"))
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            metadata = write_partition(
                seed_dir,
                trade_date="20260728",
                frame=frame,
                type_rows={"U": 1, "D": 0, "Z": 0},
                fetch_details=single_fetch_details(
                    {"U": 1, "D": 0, "Z": 0}
                ),
                fetched_at="2026-08-01T10:00:00+08:00",
                request_count=3,
            )
            metadata_path = seed_dir / "partitions" / "20260728.json"
            legacy_metadata = json.loads(
                metadata_path.read_text(encoding="utf-8")
            )
            config = create_run_config(
                start_date="20260728",
                end_date="20260728",
                commit="a" * 40,
                script_hash="b" * 64,
                dependencies={},
                database={"database_rows_modified": 0},
            )
            config["schema_version"] = 4
            config["source_quality_rules"] = {
                "first_time_after_last_time": "preserve_source_and_count",
                "zero_time_sentinel": (
                    "preserve_source_count_and_exclude_from_time_comparison"
                ),
                "zero_market_placeholder": (
                    "preserve_source_count_and_exclude_from_research"
                ),
            }
            run_path = seed_dir / "run.json"
            run_path.write_text(
                json.dumps(config, ensure_ascii=False), encoding="utf-8"
            )
            run_path.chmod(0o600)
            manifest, summary = build_manifest(
                config=config,
                trade_dates=["20260728"],
                partitions=[metadata],
                sessions=[{"request_count": 4}],
                database={"database_rows_modified": 0},
                status="complete",
            )
            summary_path = seed_dir / "summary.csv"
            summary.to_csv(summary_path, index=False)
            summary_path.chmod(0o600)
            manifest["summary_sha256"] = hashlib.sha256(
                summary_path.read_bytes()
            ).hexdigest()
            manifest_path = seed_dir / "manifest.json"
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
            )
            manifest_path.chmod(0o600)

            partial_manifest = dict(manifest)
            partial_manifest["status"] = "partial"
            manifest_path.write_text(
                json.dumps(partial_manifest, ensure_ascii=False),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "状态为 complete"):
                validate_seed_run(
                    seed_dir,
                    start_date="20260728",
                    end_date="20260728",
                    trade_dates=["20260728"],
                )
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
            )

            seed_config, seed_manifest, seed_partitions = validate_seed_run(
                seed_dir,
                start_date="20260728",
                end_date="20260728",
                trade_dates=["20260728"],
            )
            provenance = inherit_seed_partitions(
                seed_dir,
                target_dir,
                seed_config=seed_config,
                seed_manifest=seed_manifest,
                seed_partitions=seed_partitions,
            )
            inherited = load_partition_metadata(target_dir)
            self.assertEqual(len(inherited), 1)
            self.assertEqual(provenance["inherited_partitions"], 1)
            self.assertEqual(provenance["inherited_rows"], 1)
            self.assertEqual(
                inherited[0]["source_quality_counts"],
                {
                    "first_time_after_last_time_rows": 0,
                    "zero_time_sentinel_rows": 0,
                    "zero_market_placeholder_rows": 0,
                },
            )
            self.assertEqual(
                inherited[0]["file_sha256"], metadata["file_sha256"]
            )
            self.assertEqual(
                inherited[0]["inherited_from"]["schema_version"], 4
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
                "zero_time_sentinel_rows": 1,
                "zero_market_placeholder_rows": 1,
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
            {
                "first_time_after_last_time_rows": 2,
                "zero_time_sentinel_rows": 1,
                "zero_market_placeholder_rows": 1,
            },
        )
        self.assertEqual(
            int(summary.loc[0, "first_time_after_last_time_rows"]),
            2,
        )
        self.assertEqual(int(summary.loc[0, "zero_time_sentinel_rows"]), 1)
        self.assertEqual(
            int(summary.loc[0, "zero_market_placeholder_rows"]), 1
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
        self.assertIn("schema v4 完整运行继承全部分区", script)
        self.assertIn("SELECT count(*) FROM raw_limit_list_d", script)
        self.assertNotIn("INSERT INTO", script.upper())


if __name__ == "__main__":
    unittest.main()
