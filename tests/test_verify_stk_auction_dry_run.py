import hashlib
import json
import os
import shutil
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
    SOURCE_FIELDS,
    atomic_write_json,
    build_manifest,
    create_run_config,
    fetch_auction_day,
    persist_manifest,
    source_row_hash,
    write_deterministic_gzip_csv,
    write_partition,
)
from probe_limit_event_sources import ApiReader  # noqa: E402
from runtime import PROJECT_ROOT as RUNTIME_ROOT  # noqa: E402
from verify_stk_auction_dry_run import verify_run_dir  # noqa: E402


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

    def stk_auction(self, **kwargs):
        if self.frame is None:
            return pd.DataFrame(columns=SOURCE_FIELDS)
        return self.frame


def reader():
    return ApiReader(
        minimum_interval=0, max_attempts=1, sleep=lambda _: None,
        monotonic=lambda: 0,
    )


class VerifyStkAuctionDryRunTests(unittest.TestCase):
    def setUp(self):
        self._parent = Path(tempfile.mkdtemp(
            prefix="verify_stk_auction_", dir=RUNTIME_ROOT / "reports"
        ))

    def tearDown(self):
        shutil.rmtree(self._parent, ignore_errors=True)

    def build_valid_run(self, status: str = "complete") -> Path:
        run_dir = self._parent
        os.chmod(run_dir, 0o700)
        frame, summaries = fetch_auction_day(
            FakePro(auction_frame(3)), reader(), "20250116",
        )
        metadata = write_partition(
            run_dir,
            trade_date="20250116",
            frame=frame,
            page_summaries=summaries,
            fetched_at="2026-07-29T20:00:00+08:00",
            request_count=1,
        )
        empty_frame = pd.DataFrame(columns=SOURCE_FIELDS)
        empty_frame["source_row_hash"] = empty_frame.apply(
            source_row_hash, axis=1
        )
        empty_metadata = write_partition(
            run_dir,
            trade_date="20250117",
            frame=empty_frame,
            page_summaries=[{
                "page": 1, "offset": 0, "rows": 0,
                "capped": False, "complete": True,
            }],
            fetched_at="2026-07-29T20:00:00+08:00",
            request_count=1,
        )
        database = {
            "database": "stock_db",
            "database_access": "read_only_transaction",
            "transaction_read_only": "on",
            "target_rows_before": 0,
            "database_rows_modified": 0,
        }
        config = create_run_config(
            start_date="20250116",
            end_date="20250116",
            commit="a" * 40,
            script_hash="b" * 64,
            database=database,
        )
        atomic_write_json(run_dir / "run.json", config)
        manifest, summary = build_manifest(
            config=config,
            trade_dates=["20250116", "20250117"],
            partitions=[metadata, empty_metadata],
            sessions=[{
                "session_id": "s1",
                "request_count": 2,
                "trade_dates_completed": 2,
                "status": "complete",
            }],
            database=database,
            status=status,
        )
        persist_manifest(run_dir, manifest, summary)
        return run_dir

    def rewrite_partition(self, run_dir: Path, frame: pd.DataFrame) -> None:
        partition_dir = run_dir / "partitions"
        data_path = partition_dir / "20250116.csv.gz"
        write_deterministic_gzip_csv(data_path, frame)
        metadata_path = partition_dir / "20250116.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        file_hash = hashlib.sha256(data_path.read_bytes()).hexdigest()
        metadata["file_sha256"] = file_hash
        metadata_path.write_text(
            json.dumps(metadata, ensure_ascii=False), encoding="utf-8"
        )
        summary_path = run_dir / "summary.csv"
        summary = pd.read_csv(summary_path, dtype=str, keep_default_na=False)
        summary.loc[summary["trade_date"] == "20250116", "file_sha256"] = file_hash
        summary.to_csv(summary_path, index=False)
        os.chmod(summary_path, 0o600)
        manifest_path = run_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["summary_sha256"] = hashlib.sha256(
            summary_path.read_bytes()
        ).hexdigest()
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )

    def test_valid_run_passes(self):
        result = verify_run_dir(self.build_valid_run(), check_environment=False)
        self.assertEqual(result["trade_dates"], 2)
        self.assertEqual(result["rows"], 3)
        self.assertEqual(result["unique_keys"], 3)
        self.assertEqual(result["empty_partition_count"], 1)
        self.assertEqual(result["request_count_total"], 2)
        self.assertRegex(result["manifest_sha256"], r"^[0-9a-f]{64}$")

    def test_rejects_tampered_partition_file(self):
        run_dir = self.build_valid_run()
        data_path = run_dir / "partitions" / "20250116.csv.gz"
        with data_path.open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaisesRegex(RuntimeError, "分区文件哈希不一致"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_row_hash_mismatch(self):
        run_dir = self.build_valid_run()
        frame = pd.read_csv(
            run_dir / "partitions" / "20250116.csv.gz",
            dtype=str, keep_default_na=False,
        )
        frame.loc[0, "price"] = "999.00"
        self.rewrite_partition(run_dir, frame)
        with self.assertRaisesRegex(RuntimeError, "源行哈希不一致"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_bad_ts_code_suffix(self):
        run_dir = self.build_valid_run()
        frame = pd.read_csv(
            run_dir / "partitions" / "20250116.csv.gz",
            dtype=str, keep_default_na=False,
        )
        frame.loc[0, "ts_code"] = "600000"
        frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
        self.rewrite_partition(run_dir, frame)
        with self.assertRaisesRegex(RuntimeError, "非法证券代码"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_negative_numeric(self):
        run_dir = self.build_valid_run()
        frame = pd.read_csv(
            run_dir / "partitions" / "20250116.csv.gz",
            dtype=str, keep_default_na=False,
        )
        frame.loc[0, "amount"] = "-1"
        frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
        self.rewrite_partition(run_dir, frame)
        with self.assertRaisesRegex(RuntimeError, "amount 为负数"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_non_numeric_numeric(self):
        run_dir = self.build_valid_run()
        frame = pd.read_csv(
            run_dir / "partitions" / "20250116.csv.gz",
            dtype=str, keep_default_na=False,
        )
        frame.loc[0, "turnover_rate"] = "abc"
        frame["source_row_hash"] = frame.apply(source_row_hash, axis=1)
        self.rewrite_partition(run_dir, frame)
        with self.assertRaisesRegex(RuntimeError, "turnover_rate 非数值"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_duplicate_keys_metadata(self):
        run_dir = self.build_valid_run()
        metadata_path = run_dir / "partitions" / "20250116.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        metadata["duplicate_keys"] = 1
        metadata_path.write_text(
            json.dumps(metadata, ensure_ascii=False), encoding="utf-8"
        )
        with self.assertRaisesRegex(RuntimeError, "分区元数据报告重复键"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_bad_request_parameters(self):
        run_dir = self.build_valid_run()
        metadata_path = run_dir / "partitions" / "20250116.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        metadata["request_parameters"]["limit"] = 1
        metadata_path.write_text(
            json.dumps(metadata, ensure_ascii=False), encoding="utf-8"
        )
        with self.assertRaisesRegex(RuntimeError, "请求参数与冻结契约不一致"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_partial_manifest(self):
        run_dir = self.build_valid_run(status="partial")
        with self.assertRaisesRegex(RuntimeError, "manifest 身份、状态或错误标记"):
            verify_run_dir(run_dir, check_environment=False)


if __name__ == "__main__":
    unittest.main()
