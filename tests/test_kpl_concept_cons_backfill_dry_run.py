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

from backfill_kpl_concept_cons_dry_run import (  # noqa: E402
    BUSINESS_KEY,
    PAGE_SIZE,
    SOURCE_FIELDS,
    build_manifest,
    create_run_config,
    fetch_concept_day,
    load_and_validate_config,
    load_partition_metadata,
    normalize_source_frame,
    source_row_hash,
    validate_parameters,
    write_deterministic_gzip_csv,
    write_partition,
)
from probe_limit_event_sources import ApiReader  # noqa: E402


def concept_frame(count: int, trade_date: str = "20241014", start_index: int = 0):
    rows = []
    for index in range(start_index, start_index + count):
        row = {field: None for field in SOURCE_FIELDS}
        row.update({
            "ts_code": f"{100 + index % 300:06d}.KP",
            "name": f"概念{index % 5}",
            "con_name": f"成分股{index}",
            "con_code": f"{600000 + index:06d}.SH",
            "trade_date": trade_date,
            "desc": f"描述{index}",
            "hot_num": index % 10,
        })
        rows.append(row)
    return pd.DataFrame(rows, columns=SOURCE_FIELDS)


class FakePro:
    def __init__(self, pages=None):
        self.pages = pages or {}
        self.calls = []

    def kpl_concept_cons(self, **kwargs):
        self.calls.append(kwargs)
        offset = kwargs.get("offset", 0)
        page = self.pages.get(offset)
        if callable(page):
            return page(offset)
        if page is None:
            return pd.DataFrame(columns=SOURCE_FIELDS)
        return page


class KplConceptConsBackfillDryRunTests(unittest.TestCase):
    def reader(self):
        return ApiReader(
            minimum_interval=0,
            max_attempts=1,
            sleep=lambda _: None,
            monotonic=lambda: 0,
        )

    def test_fetches_paginated_rows_and_builds_unique_keys(self):
        pro = FakePro({
            0: concept_frame(3),
            3: concept_frame(2, start_index=3),
        })
        frame, summaries = fetch_concept_day(
            pro, self.reader(), "20241014", page_size=3, max_pages=5,
        )
        self.assertEqual(len(pro.calls), 2)
        self.assertEqual([c["offset"] for c in pro.calls], [0, 3])
        self.assertTrue(all(c["limit"] == 3 for c in pro.calls))
        self.assertEqual(len(frame), 5)
        self.assertEqual(int(frame.duplicated(BUSINESS_KEY).sum()), 0)
        self.assertEqual(len(summaries), 2)
        self.assertTrue(summaries[-1]["complete"])
        self.assertTrue(frame["source_row_hash"].str.fullmatch(r"[0-9a-f]{64}").all())

    def test_allows_empty_trade_date(self):
        frame, summaries = fetch_concept_day(
            FakePro(), self.reader(), "20241014", page_size=3, max_pages=5,
        )
        self.assertTrue(frame.empty)
        self.assertEqual(len(summaries), 1)
        self.assertEqual(summaries[0]["rows"], 0)
        self.assertTrue(summaries[0]["complete"])

    def test_rejects_cross_page_overlap(self):
        pro = FakePro({
            0: concept_frame(3),
            3: concept_frame(2, start_index=2),
        })
        with self.assertRaisesRegex(RuntimeError, "分页不可靠"):
            fetch_concept_day(pro, self.reader(), "20241014", page_size=3, max_pages=5)

    def test_rejects_incomplete_pagination(self):
        pro = FakePro({
            offset: concept_frame(3, start_index=offset)
            for offset in (0, 3, 6)
        })
        with self.assertRaisesRegex(RuntimeError, "仍未结束"):
            fetch_concept_day(pro, self.reader(), "20241014", page_size=3, max_pages=3)

    def test_rejects_invalid_concept_code(self):
        frame = concept_frame(1)
        frame.loc[0, "ts_code"] = "000111.SH"
        with self.assertRaisesRegex(RuntimeError, "非法概念代码"):
            fetch_concept_day(
                FakePro({0: frame}), self.reader(), "20241014",
                page_size=3, max_pages=5,
            )

    def test_rejects_invalid_con_code(self):
        frame = concept_frame(1)
        frame.loc[0, "con_code"] = "600000.KP"
        with self.assertRaisesRegex(RuntimeError, "非法证券代码"):
            fetch_concept_day(
                FakePro({0: frame}), self.reader(), "20241014",
                page_size=3, max_pages=5,
            )

    def test_rejects_invalid_hot_num(self):
        frame = concept_frame(1).astype(object)
        frame.loc[0, "hot_num"] = "abc"
        with self.assertRaisesRegex(RuntimeError, "hot_num"):
            fetch_concept_day(
                FakePro({0: frame}), self.reader(), "20241014",
                page_size=3, max_pages=5,
            )

    def test_accepts_nan_and_integral_float_hot_num(self):
        frame = concept_frame(2).astype(object)
        frame.loc[0, "hot_num"] = float("nan")
        frame.loc[1, "hot_num"] = 42.0
        result, _ = fetch_concept_day(
            FakePro({0: frame}), self.reader(), "20241014",
            page_size=3, max_pages=5,
        )
        self.assertEqual(len(result), 2)

    def test_source_row_hash_is_stable_and_null_aware(self):
        row = concept_frame(1).iloc[0]
        first = source_row_hash(row)
        second = source_row_hash(row.copy())
        self.assertEqual(first, second)
        changed = row.copy()
        changed["hot_num"] = 9
        self.assertNotEqual(first, source_row_hash(changed))

    def test_normalized_source_hash_survives_csv_round_trip(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "round-trip.csv.gz"
            frame = normalize_source_frame(concept_frame(3))
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            write_deterministic_gzip_csv(path, frame)
            loaded = pd.read_csv(path, dtype=str, keep_default_na=False)
            recomputed = loaded.apply(source_row_hash, axis=1)
            self.assertTrue(recomputed.equals(loaded["source_row_hash"]))

    def test_partition_files_are_hashed_modes_and_resume_verified(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            frame = concept_frame(3)
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            metadata = write_partition(
                run_dir,
                trade_date="20241014",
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

            data_path = partition_dir / metadata["file"]
            with data_path.open("ab") as stream:
                stream.write(b"tampered")
            with self.assertRaisesRegex(RuntimeError, "哈希不一致"):
                load_partition_metadata(run_dir)

    def test_empty_partition_round_trip(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            frame = pd.DataFrame(columns=SOURCE_FIELDS)
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            metadata = write_partition(
                run_dir,
                trade_date="20241014",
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

    def test_resume_recomputes_source_hash_after_file_hash_is_repaired(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            frame = normalize_source_frame(concept_frame(3))
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            write_partition(
                run_dir,
                trade_date="20241014",
                frame=frame,
                page_summaries=[{"page": 1, "offset": 0, "rows": 3,
                                 "capped": False, "complete": True}],
                fetched_at="2026-07-29T20:00:00+08:00",
                request_count=1,
            )
            data_path = run_dir / "partitions" / "20241014.csv.gz"
            changed = pd.read_csv(data_path, dtype=str, keep_default_na=False)
            changed.loc[0, "hot_num"] = "999"
            write_deterministic_gzip_csv(data_path, changed)
            metadata_path = run_dir / "partitions" / "20241014.json"
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            metadata["file_sha256"] = hashlib.sha256(
                data_path.read_bytes()
            ).hexdigest()
            metadata_path.write_text(
                json.dumps(metadata, ensure_ascii=False), encoding="utf-8"
            )
            with self.assertRaisesRegex(RuntimeError, "源行哈希不一致"):
                load_partition_metadata(run_dir)

    def test_partition_resume_rejects_sidecar_request_hash_tampering(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            frame = concept_frame(3)
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            write_partition(
                run_dir,
                trade_date="20241014",
                frame=frame,
                page_summaries=[{"page": 1, "offset": 0, "rows": 3,
                                 "capped": False, "complete": True}],
                fetched_at="2026-07-29T20:00:00+08:00",
                request_count=1,
            )
            metadata_path = run_dir / "partitions" / "20241014.json"
            payload = json.loads(metadata_path.read_text(encoding="utf-8"))
            payload["request_parameters"]["limit"] = 1
            metadata_path.write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            with self.assertRaisesRegex(RuntimeError, "冻结契约"):
                load_partition_metadata(run_dir)

    def test_resume_rejects_code_or_parameter_drift(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            config = create_run_config(
                start_date="20241014",
                end_date="20260728",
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
                    start_date="20241014",
                    end_date="20260728",
                    commit="c" * 40,
                    script_hash="b" * 64,
                )

    def test_manifest_reports_next_date_empty_count_and_zero_writes(self):
        config = create_run_config(
            start_date="20241014",
            end_date="20241016",
            commit="a" * 40,
            script_hash="b" * 64,
            database={"database": "stock_db"},
        )
        partitions = [
            {
                "trade_date": "20241014",
                "rows": 0,
                "unique_keys": 0,
                "pages": [{"page": 1, "offset": 0, "rows": 0}],
                "empty": True,
                "request_count": 1,
                "file": "20241014.csv.gz",
                "file_sha256": "c" * 64,
            },
            {
                "trade_date": "20241015",
                "rows": 2,
                "unique_keys": 2,
                "pages": [{"page": 1, "offset": 0, "rows": 2}],
                "empty": False,
                "request_count": 1,
                "file": "20241015.csv.gz",
                "file_sha256": "d" * 64,
            },
        ]
        manifest, summary = build_manifest(
            config=config,
            trade_dates=["20241014", "20241015", "20241016"],
            partitions=partitions,
            sessions=[{"request_count": 3}],
            database={"transaction_read_only": "on"},
            status="partial",
        )
        self.assertEqual(manifest["next_trade_date"], "20241016")
        self.assertEqual(manifest["empty_partition_count"], 1)
        self.assertEqual(manifest["database_rows_modified"], 0)
        self.assertEqual(len(summary), 2)

    def test_parameters_and_cli_have_no_apply_path(self):
        validate_parameters(
            requests_per_minute=120,
            request_budget=9000,
            max_attempts=3,
            max_trade_dates=1,
        )
        with self.assertRaises(ValueError):
            validate_parameters(
                requests_per_minute=201,
                request_budget=9000,
                max_attempts=3,
                max_trade_dates=1,
            )
        self.assertEqual(PAGE_SIZE, 3000)
        script = (
            PROJECT_ROOT / "scripts/backfill_kpl_concept_cons_dry_run.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn('add_argument("--apply"', script)


if __name__ == "__main__":
    unittest.main()
