import gzip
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

from limit_list_d_publication import sha256  # noqa: E402
from runtime import PROJECT_ROOT as RUNTIME_ROOT  # noqa: E402
from stk_auction_research import (  # noqa: E402
    _append_row_hash,
    auction_market_day,
    auction_stock_day,
    load_contract,
)
from verify_stk_auction_research_dry_run import FILES, verify_run_dir  # noqa: E402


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


def build_frames():
    contract = load_contract()
    auction = pd.DataFrame(AUCTION_ROWS)
    return {
        "auction_stock_day": auction_stock_day(auction, contract),
        "auction_market_day": auction_market_day(auction, contract),
    }


class VerifyStkAuctionResearchDryRunTests(unittest.TestCase):
    def setUp(self):
        self._parent = Path(tempfile.mkdtemp(
            prefix="verify_stk_auction_research_", dir=RUNTIME_ROOT / "reports"
        ))

    def tearDown(self):
        shutil.rmtree(self._parent, ignore_errors=True)

    def write_manifest(self, run_dir: Path, manifest: dict) -> Path:
        manifest_path = run_dir / "manifest.json"
        manifest["manifest_sha256"] = ""
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)
        manifest["manifest_sha256"] = sha256(manifest_path)
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)
        return manifest_path

    def build_valid_run(self, status: str = "complete", mode: str | None = None) -> Path:
        run_dir = self._parent
        os.chmod(run_dir, 0o700)
        frames = build_frames()
        records = []
        for filename, spec in FILES.items():
            frame = frames[spec["output_name"]]
            path = run_dir / filename
            with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
                frame.to_csv(stream, index=False)
            os.chmod(path, 0o600)
            keys = int(frame[spec["key_columns"]].drop_duplicates().shape[0])
            records.append({
                "file": filename, "rows": len(frame),
                "unique_business_keys": keys, "sha256": sha256(path),
            })
        summary = pd.DataFrame([
            {"file": r["file"], "rows": r["rows"],
             "unique_business_keys": r["unique_business_keys"]}
            for r in records
        ])
        summary_path = run_dir / "summary.csv"
        summary.to_csv(summary_path, index=False)
        os.chmod(summary_path, 0o600)
        audit = {
            "availability_assert": {
                "required": "availability_quality=unknown AND available_at IS NULL "
                            "AND history_quality=documented_history",
                "violations": {"raw_stk_auction": 0},
            },
            "unit_checks": [
                {"label": "stk_auction.amount_yuan_vol_shares",
                 "count": 4, "mean": 1.0, "median": 1.0, "min": 1.0, "max": 1.0},
            ],
            "symbol_coverage": {"all_symbols": 5, "a_share_like": 5},
            "gap_uncomputable": 1,
            "empty_trade_dates": 0,
            "trade_dates": 2,
        }
        audit_path = run_dir / "audit.json"
        audit_path.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(audit_path, 0o600)
        manifest = {
            "schema_version": 1,
            "mode": mode or "stk_auction_research_v1_dry_run",
            "status": status,
            "start_date": "20250116",
            "end_date": "20250117",
            "database": "stock_db",
            "transaction_read_only": "on",
            "git_commit": "a" * 40,
            "git_dirty": False,
            "contract_sha256": "c" * 64,
            "module_sha256": "b" * 64,
            "script_sha256": "d" * 64,
            "source_counts": {"raw_stk_auction": len(AUCTION_ROWS)},
            "decision_time_policy": {
                "decision_time_scope": "post_close_only",
                "eligible_pre_open": False,
                "eligible_intraday": False,
                "eligible_post_close": True,
                "pit_safe_historical_claim": False,
            },
            "files": records,
            "manifest_sha256": "",
            "started_at": "2026-08-08T01:05:24.572856+08:00",
        }
        self.write_manifest(run_dir, manifest)
        return run_dir

    def rebuild_file(self, run_dir: Path, filename: str, frame: pd.DataFrame,
                     rehash: bool = True) -> None:
        spec = FILES[filename]
        contract = load_contract()
        columns = contract["outputs"][spec["output_name"]]["output_columns"]
        if rehash:
            frame = _append_row_hash(frame, columns)
        path = run_dir / filename
        with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
            frame.to_csv(stream, index=False)
        os.chmod(path, 0o600)
        manifest_path = run_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for record in manifest["files"]:
            if record["file"] != filename:
                continue
            record["sha256"] = sha256(path)
            record["rows"] = len(frame)
            record["unique_business_keys"] = int(
                frame[spec["key_columns"]].drop_duplicates().shape[0]
            )
        self.write_manifest(run_dir, manifest)

    def read_file(self, run_dir: Path, filename: str) -> pd.DataFrame:
        return pd.read_csv(
            gzip.open(run_dir / filename, "rt", encoding="utf-8"),
            dtype=str, keep_default_na=False,
        )

    def test_valid_run_passes(self):
        result = verify_run_dir(self.build_valid_run(), check_environment=False)
        self.assertEqual(result["trade_dates"], 2)
        self.assertEqual(result["rows"], 5 + 2)
        self.assertEqual(result["unique_keys"], result["rows"])
        self.assertEqual(result["per_file"]["auction_stock_day.csv.gz"], (5, 5))
        self.assertEqual(result["per_file"]["auction_market_day.csv.gz"], (2, 2))
        self.assertRegex(result["manifest_sha256"], r"^[0-9a-f]{64}$")

    def test_rejects_tampered_csv(self):
        run_dir = self.build_valid_run()
        path = run_dir / "auction_stock_day.csv.gz"
        with path.open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaisesRegex(RuntimeError, "产物文件哈希不一致"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_row_hash_mismatch(self):
        run_dir = self.build_valid_run()
        frame = self.read_file(run_dir, "auction_stock_day.csv.gz")
        frame.loc[0, "auction_amount"] = "999"
        self.rebuild_file(run_dir, "auction_stock_day.csv.gz", frame, rehash=False)
        with self.assertRaisesRegex(RuntimeError, "逐行哈希不一致"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_duplicate_keys(self):
        run_dir = self.build_valid_run()
        frame = self.read_file(run_dir, "auction_stock_day.csv.gz")
        frame = pd.concat([frame, frame.iloc[[0]]], ignore_index=True)
        self.rebuild_file(run_dir, "auction_stock_day.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "业务键重复"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_bad_decision_field(self):
        run_dir = self.build_valid_run()
        frame = self.read_file(run_dir, "auction_stock_day.csv.gz")
        frame.loc[0, "eligible_intraday"] = "true"
        self.rebuild_file(run_dir, "auction_stock_day.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "决策时点字段不合规"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_invariant_violation(self):
        run_dir = self.build_valid_run()
        frame = self.read_file(run_dir, "auction_stock_day.csv.gz")
        frame.loc[0, "gap_pct"] = ""
        self.rebuild_file(run_dir, "auction_stock_day.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "业务不变量不合规"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_cross_file_symbol_count_mismatch(self):
        run_dir = self.build_valid_run()
        frame = self.read_file(run_dir, "auction_market_day.csv.gz")
        frame.loc[0, "symbol_count"] = "999"
        self.rebuild_file(run_dir, "auction_market_day.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "auction_symbol_count 与 market"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_bad_mode_or_status(self):
        run_dir = self.build_valid_run(status="partial")
        with self.assertRaisesRegex(RuntimeError, "manifest 身份、状态或错误标记"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_manifest_self_hash_mismatch(self):
        run_dir = self.build_valid_run()
        manifest_path = run_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["started_at"] = "2099-01-01T00:00:00+08:00"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)
        with self.assertRaisesRegex(RuntimeError, "manifest 自引用哈希不一致"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_audit_violations(self):
        run_dir = self.build_valid_run()
        audit_path = run_dir / "audit.json"
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        audit["availability_assert"]["violations"]["raw_stk_auction"] = 1
        audit_path.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(audit_path, 0o600)
        with self.assertRaisesRegex(RuntimeError, "audit 输入表质量断言存在违规"):
            verify_run_dir(run_dir, check_environment=False)


if __name__ == "__main__":
    unittest.main()
