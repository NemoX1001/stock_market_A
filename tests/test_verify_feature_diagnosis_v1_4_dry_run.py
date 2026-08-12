import copy
import gzip
import json
import os
import random
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

import verify_feature_diagnosis_v1_4_dry_run as verify_module  # noqa: E402
from feature_diagnosis import diagnose_all  # noqa: E402
from limit_list_d_publication import sha256  # noqa: E402
from run_feature_diagnosis_v1_4_dry_run import write_csv_gz  # noqa: E402
from runtime import PROJECT_ROOT as RUNTIME_ROOT  # noqa: E402

REAL_CONTRACT = json.loads(
    (RUNTIME_ROOT / "schemas" / "feature_diagnosis_v1_4.json").read_text(
        encoding="utf-8"
    )
)
FEATURES = [meta["name"] for meta in REAL_CONTRACT["features"]]


def calendar_days(n: int, start: str = "20250101") -> list[str]:
    base = datetime.strptime(start, "%Y%m%d")
    return [(base + timedelta(days=i)).strftime("%Y%m%d") for i in range(n)]


def make_pool(days: int = 80, seed: int = 7) -> pd.DataFrame:
    rng = random.Random(seed)
    dates = calendar_days(days)
    rows = []
    for i, date in enumerate(dates):
        ret = rng.uniform(-0.05, 0.08)
        row = {
            "trade_date": date,
            "ts_code": f"600{i:03d}.SH",
            "excluded": "False",
            "mother_net_return": f"{ret:.6f}",
        }
        for feature in FEATURES:
            if feature == "max_is_top3_u_member":
                row[feature] = "True" if i % 2 == 0 else "False"
            elif feature in ("d1_gap_pct", "d1_auction_amount") and i % 17 == 0:
                row[feature] = ""
            else:
                row[feature] = f"{rng.uniform(0.0, 1.0):.6f}"
        rows.append(row)
    return pd.DataFrame(rows)


class VerifyFeatureDiagnosisDryRunTests(unittest.TestCase):
    def setUp(self):
        self._run = Path(tempfile.mkdtemp(
            prefix="verify_feature_diag_run_", dir=RUNTIME_ROOT / "reports"
        ))
        self._input = Path(tempfile.mkdtemp(
            prefix="verify_feature_diag_input_", dir=RUNTIME_ROOT / "reports"
        ))
        os.chmod(self._run, 0o700)
        os.chmod(self._input, 0o700)
        self._pool = make_pool(days=80)
        self._contract = copy.deepcopy(REAL_CONTRACT)

    def tearDown(self):
        shutil.rmtree(self._run, ignore_errors=True)
        shutil.rmtree(self._input, ignore_errors=True)

    def write_input_report(self) -> dict:
        pool_path = self._input / "pool_survey.csv.gz"
        with gzip.open(pool_path, "wt", encoding="utf-8", newline="") as stream:
            self._pool.to_csv(stream, index=False)
        os.chmod(pool_path, 0o600)
        pool_sha = sha256(pool_path)
        manifest_path = self._input / "manifest.json"
        manifest_path.write_text(
            json.dumps({
                "mode": "walk_forward_v1_4_report",
                "status": "complete",
                "start_date": self._pool["trade_date"].min(),
                "end_date": self._pool["trade_date"].max(),
                "git_commit": "a" * 40,
                "git_dirty": False,
                "frozen_commit": "a" * 40,
                "outputs": {
                    "pool_survey.csv.gz": {
                        "rows": len(self._pool), "sha256": pool_sha,
                    },
                },
                "database_writes": 0,
                "transaction_read_only": "on",
            }, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)
        self._contract["frozen_binding"] = {
            "candidate_builder_commit": "a" * 40,
            "input_report_commit": "a" * 40,
            "input_report_manifest_sha256": sha256(manifest_path),
            "input_pool_survey_sha256": pool_sha,
        }
        return {
            "dir": f"reports/{self._input.name}",
            "manifest_sha256": sha256(manifest_path),
            "pool_sha256": pool_sha,
        }

    def write_contract(self) -> Path:
        path = self._run / "feature_diagnosis_v1_test.json"
        path.write_text(
            json.dumps(self._contract, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.chmod(path, 0o600)
        return path

    def build_valid_run(self) -> Path:
        input_ref = self.write_input_report()
        contract = self._contract
        ic, buckets, windows = diagnose_all(self._pool, contract)
        outputs = contract["outputs"]
        written = {}
        for filename, output_name in (
            ("feature_ic.csv.gz", "feature_ic"),
            ("feature_buckets.csv.gz", "feature_buckets"),
            ("window_ic.csv.gz", "window_ic"),
        ):
            frame = {"feature_ic": ic, "feature_buckets": buckets,
                     "window_ic": windows}[output_name]
            path = self._run / filename
            rows, unique = write_csv_gz(path, frame, outputs[output_name])
            os.chmod(path, 0o600)
            written[filename] = {
                "rows": rows, "unique_business_keys": unique,
                "sha256": sha256(path),
            }

        eligible = self._pool[self._pool["excluded"] == "False"]
        mother_sample = int(pd.to_numeric(
            eligible["mother_net_return"], errors="coerce"
        ).notna().sum())
        level_counts = ic["level"].value_counts().to_dict()
        start_date = str(self._pool["trade_date"].min())
        end_date = str(self._pool["trade_date"].max())
        audit = {
            "mode": "feature_diagnosis_v1_4_report",
            "frozen_commit": "a" * 40,
            "current_commit": "b" * 40,
            "git_dirty": False,
            "script": "scripts/run_feature_diagnosis_v1_4_dry_run.py",
            "script_sha256": sha256(
                SCRIPTS_DIR / "run_feature_diagnosis_v1_4_dry_run.py"
            ),
            "core": "scripts/feature_diagnosis.py",
            "core_sha256": sha256(SCRIPTS_DIR / "feature_diagnosis.py"),
            "contract": "schemas/feature_diagnosis_v1_4.json",
            "contract_sha256": sha256(
                PROJECT_ROOT / "schemas" / "feature_diagnosis_v1_4.json"
            ),
            "input_report": input_ref["dir"],
            "input_report_manifest_sha256": input_ref["manifest_sha256"],
            "input_pool_survey_sha256": input_ref["pool_sha256"],
            "database": {
                "used": False, "actual_database": "none", "user": "none",
                "transaction_read_only": "on", "database_writes": 0,
            },
            "window": {
                "start_date": start_date, "end_date": end_date,
                "n_trading_days": int(eligible["trade_date"].nunique()),
                "length_trading_days": contract["window"]["length_trading_days"],
                "step_trading_days": contract["window"]["step_trading_days"],
            },
            "counts": {
                "pool_rows": len(self._pool),
                "eligible": int(len(eligible)),
                "mother_sample": mother_sample,
                "features": int(len(ic)),
                "level_a": int(level_counts.get("a", 0)),
                "level_b": int(level_counts.get("b", 0)),
                "level_none": int(level_counts.get("none", 0)),
                "buckets": int(len(buckets)),
                "window_ic_rows": int(len(windows)),
            },
        }
        audit_path = self._run / "audit.json"
        audit_path.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.chmod(audit_path, 0o600)

        manifest = {
            "mode": "feature_diagnosis_v1_4_report",
            "status": "complete",
            "start_date": start_date,
            "end_date": end_date,
            "generated_at": "2026-08-11T23:00:00",
            "git_commit": "b" * 40,
            "git_dirty": False,
            "frozen_commit": "a" * 40,
            "script": "scripts/run_feature_diagnosis_v1_4_dry_run.py",
            "script_sha256": sha256(
                SCRIPTS_DIR / "run_feature_diagnosis_v1_4_dry_run.py"
            ),
            "core": "scripts/feature_diagnosis.py",
            "core_sha256": sha256(SCRIPTS_DIR / "feature_diagnosis.py"),
            "contract": "schemas/feature_diagnosis_v1_4.json",
            "contract_sha256": sha256(
                PROJECT_ROOT / "schemas" / "feature_diagnosis_v1_4.json"
            ),
            "inputs": {
                "input_report": input_ref["dir"],
                "input_report_manifest_sha256": input_ref["manifest_sha256"],
                "input_pool_survey_sha256": input_ref["pool_sha256"],
            },
            "outputs": written,
            "audit_sha256": sha256(audit_path),
            "database_writes": 0,
            "transaction_read_only": "on",
        }
        self.write_manifest(manifest)
        self._contract_path = self.write_contract()
        verify_module.CONTRACT_PATH = self._contract_path
        return self._run

    def write_manifest(self, manifest: dict) -> None:
        manifest_path = self._run / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)

    def read_file(self, filename: str) -> pd.DataFrame:
        return pd.read_csv(
            gzip.open(self._run / filename, "rt", encoding="utf-8"),
            dtype=str, keep_default_na=False,
        )

    def rebuild_file(self, filename: str, frame: pd.DataFrame,
                     rehash: bool = True) -> None:
        path = self._run / filename
        columns = self._contract["outputs"][
            verify_module.FILES[filename][0]
        ]["output_columns"]
        if rehash:
            frame = frame.copy()
            hash_columns = [c for c in columns if c != "row_hash"]
            frame["row_hash"] = verify_module.rebuild_row_hash(
                frame, hash_columns,
                verify_module.BOOL_CSV_COLUMNS.get(filename, set()),
            )
        with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
            frame.to_csv(stream, index=False)
        os.chmod(path, 0o600)
        manifest = json.loads(
            (self._run / "manifest.json").read_text(encoding="utf-8")
        )
        record = manifest["outputs"][filename]
        record["sha256"] = sha256(path)
        record["rows"] = len(frame)
        keys = verify_module.FILES[filename][1]
        record["unique_business_keys"] = int(
            frame[keys].drop_duplicates().shape[0]
        )
        self.write_manifest(manifest)

    def test_valid_run_passes(self):
        result = verify_module.verify_run_dir(
            self.build_valid_run(), check_environment=False
        )
        self.assertEqual(result["features"], 24)
        self.assertEqual(result["eligible"], 80)
        self.assertEqual(result["mother_sample"], 80)
        self.assertEqual(result["trade_dates"], 80)
        self.assertEqual(result["per_file"]["feature_ic.csv.gz"], (24, 24))
        self.assertRegex(result["manifest_sha256"], r"^[0-9a-f]{64}$")

    def test_rejects_tampered_csv(self):
        run_dir = self.build_valid_run()
        with (run_dir / "feature_ic.csv.gz").open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaisesRegex(RuntimeError, "产物文件哈希不一致"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_row_hash_mismatch(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("feature_ic.csv.gz")
        frame.loc[0, "ic_spearman"] = "0.999999"
        self.rebuild_file("feature_ic.csv.gz", frame, rehash=False)
        with self.assertRaisesRegex(RuntimeError, "逐行哈希不一致"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_recompute_mismatch(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("feature_ic.csv.gz")
        frame.loc[0, "ic_spearman"] = "0.999999"
        self.rebuild_file("feature_ic.csv.gz", frame, rehash=True)
        with self.assertRaisesRegex(RuntimeError, "feature_ic.csv.gz 复算不一致"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_duplicate_keys(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("feature_ic.csv.gz")
        frame.loc[1, "feature"] = frame.loc[0, "feature"]
        self.rebuild_file("feature_ic.csv.gz", frame, rehash=True)
        with self.assertRaisesRegex(RuntimeError, "业务键唯一数"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_audit_count_mismatch(self):
        run_dir = self.build_valid_run()
        audit_path = run_dir / "audit.json"
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        audit["counts"]["features"] = 99
        audit_path.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.chmod(audit_path, 0o600)
        manifest = json.loads(
            (run_dir / "manifest.json").read_text(encoding="utf-8")
        )
        manifest["audit_sha256"] = sha256(audit_path)
        self.write_manifest(manifest)
        with self.assertRaisesRegex(RuntimeError, "audit counts.features"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_db_write_declared(self):
        run_dir = self.build_valid_run()
        manifest = json.loads(
            (run_dir / "manifest.json").read_text(encoding="utf-8")
        )
        manifest["database_writes"] = 1
        self.write_manifest(manifest)
        with self.assertRaisesRegex(RuntimeError, "manifest 声明了数据库写入"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_input_pool_tamper(self):
        run_dir = self.build_valid_run()
        pool_path = self._input / "pool_survey.csv.gz"
        with pool_path.open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaisesRegex(RuntimeError, "输入 pool_survey SHA-256"):
            verify_module.verify_run_dir(run_dir, check_environment=False)


if __name__ == "__main__":
    unittest.main()
