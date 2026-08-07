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

from kpl_concept_research import (  # noqa: E402
    _append_row_hash,
    concept_day_metrics,
    compute_concept_day,
    compute_concept_stock_day,
    compute_stock_concept_day,
    load_contract,
    stock_event_day,
)
from limit_list_d_publication import sha256  # noqa: E402
from runtime import PROJECT_ROOT as RUNTIME_ROOT  # noqa: E402
from verify_kpl_concept_research_dry_run import FILES, verify_run_dir  # noqa: E402


CONCEPT_ROWS = [
    {"trade_date": "20241014", "ts_code": "000001.KP", "name": "算力",
     "con_code": "600001.SH", "hot_num": 100},
    {"trade_date": "20241014", "ts_code": "000001.KP", "name": "算力",
     "con_code": "600002.SH", "hot_num": 100},
    {"trade_date": "20241014", "ts_code": "000002.KP", "name": "AI",
     "con_code": "600001.SH", "hot_num": 80},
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
    {"trade_date": "20241014", "ts_code": "600001.SH", "tag": "竞价",
     "lu_time": None, "bid_amount": None, "status": None,
     "limit_order": None, "lu_limit_order": None, "theme": None},
]


def build_frames():
    contract = load_contract()
    stock_day = stock_event_day(pd.DataFrame(EVENT_ROWS))
    members = pd.DataFrame(CONCEPT_ROWS)
    metrics = concept_day_metrics(members, stock_day)
    concept_stock_day = compute_concept_stock_day(members, stock_day, contract)
    return {
        "concept_day": compute_concept_day(members, stock_day, contract),
        "concept_stock_day": concept_stock_day,
        "stock_concept_day": compute_stock_concept_day(
            concept_stock_day, metrics, contract
        ),
    }


class VerifyKplConceptResearchDryRunTests(unittest.TestCase):
    def setUp(self):
        self._parent = Path(tempfile.mkdtemp(
            prefix="verify_kpl_research_", dir=RUNTIME_ROOT / "reports"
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
                "required": "availability_quality=unknown AND available_at IS NULL",
                "violations": {"raw_kpl_concept_cons": 0, "raw_kpl_list": 0},
            },
            "theme_mapping": {"themes_token_total": 2, "themes_matched": 0,
                              "themes_unmatched": 2},
            "concepts_without_u_member": 1,
            "members_without_event": 2,
        }
        audit_path = run_dir / "audit.json"
        audit_path.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(audit_path, 0o600)
        manifest = {
            "schema_version": 1,
            "mode": mode or "kpl_concept_research_v1_dry_run",
            "status": status,
            "start_date": "20241014",
            "end_date": "20241015",
            "database": "stock_db",
            "transaction_read_only": "on",
            "git_commit": "a" * 40,
            "git_dirty": False,
            "contract_sha256": "c" * 64,
            "module_sha256": "b" * 64,
            "script_sha256": "d" * 64,
            "source_counts": {
                "raw_kpl_concept_cons": len(CONCEPT_ROWS),
                "raw_kpl_list": len(EVENT_ROWS),
            },
            "decision_time_policy": {
                "decision_time_scope": "post_close_only",
                "eligible_pre_open": False,
                "eligible_intraday": False,
                "eligible_post_close": True,
                "pit_safe_historical_claim": False,
            },
            "files": records,
            "manifest_sha256": "",
            "started_at": "2026-08-07T23:52:45.699078+08:00",
        }
        self.write_manifest(run_dir, manifest)
        return run_dir

    def rebuild_file(
        self, run_dir: Path, filename: str, frame: pd.DataFrame,
        rehash: bool = True,
    ) -> None:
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
        self.assertEqual(result["rows"], 3 + 4 + 3)
        self.assertEqual(result["unique_keys"], result["rows"])
        self.assertEqual(result["per_file"]["concept_day.csv.gz"], (3, 3))
        self.assertEqual(result["per_file"]["concept_stock_day.csv.gz"], (4, 4))
        self.assertEqual(result["per_file"]["stock_concept_day.csv.gz"], (3, 3))
        self.assertRegex(result["manifest_sha256"], r"^[0-9a-f]{64}$")

    def test_rejects_tampered_csv(self):
        run_dir = self.build_valid_run()
        path = run_dir / "concept_day.csv.gz"
        with path.open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaisesRegex(RuntimeError, "产物文件哈希不一致"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_row_hash_mismatch(self):
        run_dir = self.build_valid_run()
        frame = self.read_file(run_dir, "concept_day.csv.gz")
        frame.loc[0, "hot_num"] = "999"
        self.rebuild_file(run_dir, "concept_day.csv.gz", frame, rehash=False)
        with self.assertRaisesRegex(RuntimeError, "逐行哈希不一致"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_duplicate_keys(self):
        run_dir = self.build_valid_run()
        frame = self.read_file(run_dir, "concept_day.csv.gz")
        frame = pd.concat([frame, frame.iloc[[0]]], ignore_index=True)
        self.rebuild_file(run_dir, "concept_day.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "业务键重复"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_bad_decision_field(self):
        run_dir = self.build_valid_run()
        frame = self.read_file(run_dir, "concept_day.csv.gz")
        frame.loc[0, "eligible_intraday"] = "true"
        self.rebuild_file(run_dir, "concept_day.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "决策时点字段不合规"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_invariant_violation(self):
        run_dir = self.build_valid_run()
        frame = self.read_file(run_dir, "concept_day.csv.gz")
        mask = frame["market_u_count"].eq("0")
        frame.loc[mask, "u_market_share"] = "0.5"
        self.rebuild_file(run_dir, "concept_day.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "业务不变量不合规"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_bad_mode_or_status(self):
        run_dir = self.build_valid_run(status="partial")
        with self.assertRaisesRegex(RuntimeError, "manifest 身份、状态或错误标记"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_manifest_self_hash_mismatch(self):
        run_dir = self.build_valid_run()
        manifest_path = run_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["source_counts"]["raw_kpl_list"] = 999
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
        audit["availability_assert"]["violations"]["raw_kpl_list"] = 1
        audit_path.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(audit_path, 0o600)
        with self.assertRaisesRegex(RuntimeError, "audit 输入表质量断言存在违规"):
            verify_run_dir(run_dir, check_environment=False)


if __name__ == "__main__":
    unittest.main()
