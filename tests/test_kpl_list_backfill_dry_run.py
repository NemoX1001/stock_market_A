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
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from backfill_kpl_list_dry_run import (  # noqa: E402
    BUSINESS_KEY,
    SOURCE_FIELDS,
    build_manifest,
    create_run_config,
    fetch_kpl_trade_date,
    load_and_validate_config,
    load_partition_metadata,
    normalize_source_frame,
    source_row_hash,
    write_deterministic_gzip_csv,
    validate_parameters,
    write_partition,
)
from probe_limit_event_sources import ApiReader, KPL_TAGS  # noqa: E402


def kpl_frame(tag: str, trade_date: str = "20260728", count: int = 1):
    rows = []
    for index in range(count):
        row = {field: None for field in SOURCE_FIELDS}
        row.update({
            "ts_code": f"{index + 1:06d}.SZ",
            "name": f"测试{index}",
            "trade_date": trade_date,
            "tag": tag,
            "amount": 1000.0 + index,
            "free_float": 100000.0,
        })
        rows.append(row)
    return pd.DataFrame(rows, columns=SOURCE_FIELDS)


class FakePro:
    def __init__(self, frames=None):
        self.frames = frames or {}
        self.calls = []

    def kpl_list(self, **kwargs):
        self.calls.append(kwargs)
        return self.frames.get(
            kwargs["tag"], pd.DataFrame(columns=SOURCE_FIELDS)
        )


class KplListBackfillDryRunTests(unittest.TestCase):
    def reader(self):
        return ApiReader(
            minimum_interval=0,
            max_attempts=1,
            sleep=lambda _: None,
            monotonic=lambda: 0,
        )

    def test_fetches_every_tag_and_builds_unique_rows(self):
        frames = {tag: kpl_frame(tag) for tag in KPL_TAGS}
        pro = FakePro(frames)
        frame, tag_rows = fetch_kpl_trade_date(pro, self.reader(), "20260728")
        self.assertEqual(len(pro.calls), len(KPL_TAGS))
        self.assertEqual(len(frame), len(KPL_TAGS))
        self.assertEqual(tag_rows, {tag: 1 for tag in KPL_TAGS})
        self.assertEqual(int(frame.duplicated(BUSINESS_KEY).sum()), 0)
        self.assertTrue(frame["source_row_hash"].str.fullmatch(r"[0-9a-f]{64}").all())
        self.assertTrue(all(call["limit"] == 8000 for call in pro.calls))

    def test_rejects_all_tag_empty_trade_date(self):
        with self.assertRaisesRegex(RuntimeError, "五个标签全部为空"):
            fetch_kpl_trade_date(FakePro(), self.reader(), "20260728")

    def test_rejects_rows_returned_under_another_tag(self):
        frames = {"涨停": kpl_frame("炸板")}
        with self.assertRaisesRegex(RuntimeError, "返回其他标签"):
            fetch_kpl_trade_date(FakePro(frames), self.reader(), "20260728")

    def test_source_row_hash_is_stable_and_null_aware(self):
        row = kpl_frame("涨停").iloc[0]
        first = source_row_hash(row)
        second = source_row_hash(row.copy())
        self.assertEqual(first, second)
        changed = row.copy()
        changed["amount"] = 1001.0
        self.assertNotEqual(first, source_row_hash(changed))

    def test_normalized_source_hash_survives_csv_round_trip(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "round-trip.csv.gz"
            frame = normalize_source_frame(kpl_frame("涨停"))
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            write_deterministic_gzip_csv(path, frame)
            loaded = pd.read_csv(path, dtype=str, keep_default_na=False)
            recomputed = loaded.apply(source_row_hash, axis=1)
            self.assertTrue(recomputed.equals(loaded["source_row_hash"]))

    def test_partition_files_are_hashed_and_resume_verified(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            frame = kpl_frame("涨停")
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            metadata = write_partition(
                run_dir,
                trade_date="20260728",
                frame=frame,
                tag_rows={tag: int(tag == "涨停") for tag in KPL_TAGS},
                fetched_at="2026-07-29T20:00:00+08:00",
                request_count=5,
            )
            loaded = load_partition_metadata(run_dir)
            self.assertEqual(loaded, [metadata])
            self.assertRegex(metadata["request_parameters_sha256"], r"^[0-9a-f]{64}$")

            data_path = run_dir / "partitions" / metadata["file"]
            with data_path.open("ab") as stream:
                stream.write(b"tampered")
            with self.assertRaisesRegex(RuntimeError, "哈希不一致"):
                load_partition_metadata(run_dir)

    def test_resume_recomputes_source_hash_after_file_hash_is_replaced(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            frame = normalize_source_frame(kpl_frame("涨停"))
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            write_partition(
                run_dir,
                trade_date="20260728",
                frame=frame,
                tag_rows={tag: int(tag == "涨停") for tag in KPL_TAGS},
                fetched_at="2026-07-29T20:00:00+08:00",
                request_count=5,
            )
            data_path = run_dir / "partitions" / "20260728.csv.gz"
            changed = pd.read_csv(data_path, dtype=str, keep_default_na=False)
            changed.loc[0, "amount"] = "999999"
            write_deterministic_gzip_csv(data_path, changed)
            metadata_path = run_dir / "partitions" / "20260728.json"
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
            frame = kpl_frame("涨停")
            frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
            write_partition(
                run_dir,
                trade_date="20260728",
                frame=frame,
                tag_rows={tag: int(tag == "涨停") for tag in KPL_TAGS},
                fetched_at="2026-07-29T20:00:00+08:00",
                request_count=5,
            )
            metadata_path = run_dir / "partitions" / "20260728.json"
            payload = __import__("json").loads(
                metadata_path.read_text(encoding="utf-8")
            )
            payload["request_parameters"]["limit"] = 1
            metadata_path.write_text(
                __import__("json").dumps(payload, ensure_ascii=False),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "冻结契约"):
                load_partition_metadata(run_dir)

    def test_resume_rejects_code_or_parameter_drift(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            config = create_run_config(
                start_date="20180102",
                end_date="20260728",
                commit="a" * 40,
                script_hash="b" * 64,
                database={"database": "stock_db"},
            )
            (run_dir / "run.json").write_text(
                __import__("json").dumps(config, ensure_ascii=False),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "续跑配置"):
                load_and_validate_config(
                    run_dir,
                    start_date="20180102",
                    end_date="20260728",
                    commit="c" * 40,
                    script_hash="b" * 64,
                )

    def test_manifest_reports_next_date_and_zero_database_writes(self):
        config = create_run_config(
            start_date="20260727",
            end_date="20260728",
            commit="a" * 40,
            script_hash="b" * 64,
            database={"database": "stock_db"},
        )
        partition = {
            "trade_date": "20260727",
            "rows": 1,
            "unique_keys": 1,
            "request_count": 5,
            "tag_rows": {tag: int(tag == "涨停") for tag in KPL_TAGS},
            "file": "20260727.csv.gz",
            "file_sha256": "c" * 64,
        }
        manifest, summary = build_manifest(
            config=config,
            trade_dates=["20260727", "20260728"],
            partitions=[partition],
            sessions=[{"request_count": 6}],
            database={"transaction_read_only": "on"},
            status="partial",
        )
        self.assertEqual(manifest["next_trade_date"], "20260728")
        self.assertEqual(manifest["database_rows_modified"], 0)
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
                requests_per_minute=201,
                request_budget=9000,
                max_attempts=3,
                max_trade_dates=1,
            )
        script = (
            PROJECT_ROOT / "scripts/backfill_kpl_list_dry_run.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn('add_argument("--apply"', script)


if __name__ == "__main__":
    unittest.main()
