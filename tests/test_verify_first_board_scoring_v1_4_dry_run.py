"""v1.4 首板评分候选层独立验收器离线测试（不连库、无 IO）。"""

import copy
import gzip
import json
import os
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

import verify_first_board_scoring_v1_4_dry_run as verify_module  # noqa: E402
from first_board_scoring_v1_4 import (  # noqa: E402
    CONTRACT_PATH,
    build_candidates,
)
from limit_list_d_publication import sha256  # noqa: E402
from runtime import PROJECT_ROOT as RUNTIME_ROOT  # noqa: E402

REAL_CONTRACT = json.loads(
    (RUNTIME_ROOT / "schemas" / "first_board_scoring_v1_4.json").read_text(
        encoding="utf-8"
    )
)
COLUMNS = REAL_CONTRACT["outputs"]["candidates.csv.gz"]["output_columns"]


def calendar_days(n: int, start: str = "20250101") -> list[str]:
    base = datetime.strptime(start, "%Y%m%d")
    return [(base + timedelta(days=i)).strftime("%Y%m%d") for i in range(n)]


def make_input(days: int = 12, per_day: int = 4, seed: int = 5) -> pd.DataFrame:
    rng = __import__("random").Random(seed)
    dates = calendar_days(days)
    rows = []
    for i, date in enumerate(dates):
        for j in range(per_day):
            row = {column: "" for column in COLUMNS if column != "row_hash"}
            row["trade_date"] = date
            row["ts_code"] = f"600{100 + i * per_day + j:03d}.SH"
            row["name"] = f"股票{i}{j}"
            row["primary_source"] = "limit_list_d"
            row["excluded"] = "True" if (i * per_day + j) % 5 == 0 else "False"
            row["exclude_reasons"] = "st_excluded" if row["excluded"] == "True" else ""
            row["max_board_height"] = str(3 + (i % 7))
            row["broad_u_concept_count"] = (
                "" if (i * per_day + j) % 9 == 0 else str((i + j) % 6)
            )
            row["amount_yi"] = f"{rng.uniform(0.0, 30.0):.3f}"
            row["rank_in_day"] = ""
            row["decision_time_scope"] = "post_close"
            row["auction_scope"] = "post_close_only"
            for column in REAL_CONTRACT["bool_columns"]:
                if column == "excluded":
                    continue
                if column in ("event_conflict", "source_gap", "is_top2"):
                    row[column] = "False"
                elif column == "max_is_top3_u_member":
                    # 部分行缺失（真实 v1 候选存在 5122 行空值），空值按 False 哈希
                    row[column] = (
                        "" if (i * per_day + j) % 7 == 0
                        else "True" if (i * per_day + j) % 3 == 0 else "False"
                    )
                else:
                    row[column] = "False"
            for column in COLUMNS:
                if column == "row_hash":
                    continue
                if row[column] == "" and column not in (
                    "exclude_reasons", "max_is_top3_u_member",
                    "event_conflict", "source_gap", "is_top2",
                    "filter_overheat", "filter_dispersion",
                ):
                    row[column] = f"{rng.uniform(0.0, 1.0):.6f}"
            rows.append(row)
    return pd.DataFrame(rows)


class VerifyFirstBoardScoringV14Tests(unittest.TestCase):
    def setUp(self):
        self._run = Path(tempfile.mkdtemp(
            prefix="verify_fbs_v14_run_", dir=RUNTIME_ROOT / "reports"
        ))
        self._input = Path(tempfile.mkdtemp(
            prefix="verify_fbs_v14_input_", dir=RUNTIME_ROOT / "reports"
        ))
        os.chmod(self._run, 0o700)
        os.chmod(self._input, 0o700)
        self._input_frame = make_input()
        self._contract = copy.deepcopy(REAL_CONTRACT)

    def tearDown(self):
        shutil.rmtree(self._run, ignore_errors=True)
        shutil.rmtree(self._input, ignore_errors=True)

    def write_input_report(self) -> dict:
        pool_path = self._input / "candidates.csv.gz"
        with gzip.open(pool_path, "wt", encoding="utf-8", newline="") as stream:
            self._input_frame.to_csv(stream, index=False)
        os.chmod(pool_path, 0o600)
        candidates_sha = sha256(pool_path)
        manifest_path = self._input / "manifest.json"
        manifest_path.write_text(
            json.dumps({
                "schema_version": 1,
                "mode": "first_board_scoring_v1_dry_run",
                "status": "complete",
                "start_date": self._input_frame["trade_date"].min(),
                "end_date": self._input_frame["trade_date"].max(),
                "git_commit": "a" * 40,
                "git_dirty": False,
                "database_writes": 0,
                "transaction_read_only": "on",
            }, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)
        self._contract["frozen_binding"] = {
            "input_report_commit": "a" * 40,
            "input_report_manifest_sha256": sha256(manifest_path),
            "input_candidates_sha256": candidates_sha,
        }
        return {
            "dir": f"reports/{self._input.name}",
            "manifest_sha256": sha256(manifest_path),
            "candidates_sha256": candidates_sha,
        }

    def write_contract(self) -> Path:
        path = self._run / "first_board_scoring_v1_4_test.json"
        path.write_text(
            json.dumps(self._contract, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.chmod(path, 0o600)
        return path

    def build_valid_run(self) -> Path:
        input_ref = self.write_input_report()
        contract = self._contract
        candidates, counts = build_candidates(self._input_frame, contract)
        columns = contract["outputs"]["candidates.csv.gz"]["output_columns"]
        path = self._run / "candidates.csv.gz"
        with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
            candidates[columns].to_csv(stream, index=False)
        os.chmod(path, 0o600)
        written = {
            "candidates.csv.gz": {
                "rows": int(len(candidates)),
                "unique_business_keys": int(
                    candidates[["trade_date", "ts_code"]]
                    .drop_duplicates().shape[0]
                ),
                "sha256": sha256(path),
            },
        }
        eligible_final = candidates[~candidates["excluded"]]
        audit = {
            "mode": "first_board_scoring_v1_4_report",
            "frozen_commit": "a" * 40,
            "current_commit": "b" * 40,
            "git_dirty": False,
            "script": "scripts/build_first_board_scoring_v1_4_dry_run.py",
            "script_sha256": sha256(
                SCRIPTS_DIR / "build_first_board_scoring_v1_4_dry_run.py"
            ),
            "core": "scripts/first_board_scoring_v1_4.py",
            "core_sha256": sha256(SCRIPTS_DIR / "first_board_scoring_v1_4.py"),
            "contract": "schemas/first_board_scoring_v1_4.json",
            "contract_sha256": sha256(
                PROJECT_ROOT / "schemas" / "first_board_scoring_v1_4.json"
            ),
            "input_report": input_ref["dir"],
            "input_report_manifest_sha256": input_ref["manifest_sha256"],
            "input_candidates_sha256": input_ref["candidates_sha256"],
            "database": {
                "used": False, "actual_database": "none", "user": "none",
                "transaction_read_only": "on", "database_writes": 0,
            },
            "window": {
                "start_date": str(self._input_frame["trade_date"].min()),
                "end_date": str(self._input_frame["trade_date"].max()),
            },
            "counts": {
                "pool_rows": counts["pool_rows"],
                "eligible_v1": counts["eligible_v1"],
                "filter_overheat_rows": counts["filter_overheat_rows"],
                "filter_dispersion_rows": counts["filter_dispersion_rows"],
                "filtered_rows": counts["filtered_rows"],
                "eligible_final": counts["eligible_final"],
                "top2_rows": int(candidates["is_top2"].sum()),
                "trade_dates": int(eligible_final["trade_date"].nunique()),
                "empty_trade_dates": int(
                    len(set(candidates["trade_date"].unique()))
                    - len(set(eligible_final["trade_date"].unique()))
                ),
            },
        }
        audit_path = self._run / "audit.json"
        audit_path.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.chmod(audit_path, 0o600)

        manifest = {
            "schema_version": 1,
            "mode": "first_board_scoring_v1_4_report",
            "status": "complete",
            "start_date": audit["window"]["start_date"],
            "end_date": audit["window"]["end_date"],
            "git_commit": "b" * 40,
            "git_dirty": False,
            "frozen_commit": "a" * 40,
            "contract": audit["contract"],
            "contract_sha256": audit["contract_sha256"],
            "script": audit["script"],
            "script_sha256": audit["script_sha256"],
            "module_sha256": audit["core_sha256"],
            "inputs": {
                "input_report": input_ref["dir"],
                "input_report_manifest_sha256": input_ref["manifest_sha256"],
                "input_candidates_sha256": input_ref["candidates_sha256"],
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

    def read_file(self) -> pd.DataFrame:
        return pd.read_csv(
            gzip.open(self._run / "candidates.csv.gz", "rt", encoding="utf-8"),
            dtype=str, keep_default_na=False,
        )

    def rebuild_file(self, frame: pd.DataFrame, rehash: bool = True) -> None:
        path = self._run / "candidates.csv.gz"
        columns = self._contract["outputs"]["candidates.csv.gz"]["output_columns"]
        if rehash:
            frame = frame.copy()
            bool_columns = set(self._contract["bool_columns"])
            hash_columns = [c for c in columns if c != "row_hash"]
            frame["row_hash"] = verify_module.rebuild_row_hash(
                frame, hash_columns, bool_columns
            )
        with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
            frame.to_csv(stream, index=False)
        os.chmod(path, 0o600)
        manifest = json.loads(
            (self._run / "manifest.json").read_text(encoding="utf-8")
        )
        record = manifest["outputs"]["candidates.csv.gz"]
        record["sha256"] = sha256(path)
        record["rows"] = len(frame)
        record["unique_business_keys"] = int(
            frame[["trade_date", "ts_code"]].drop_duplicates().shape[0]
        )
        self.write_manifest(manifest)

    def test_valid_run_passes(self):
        result = verify_module.verify_run_dir(
            self.build_valid_run(), check_environment=False
        )
        self.assertEqual(result["per_file"]["candidates.csv.gz"][0],
                         len(self._input_frame))
        self.assertGreater(result["counts"]["eligible_final"], 0)
        self.assertRegex(result["manifest_sha256"], r"^[0-9a-f]{64}$")

    def test_rejects_tampered_csv(self):
        run_dir = self.build_valid_run()
        with (run_dir / "candidates.csv.gz").open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaisesRegex(RuntimeError, "产物文件哈希不一致"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_row_hash_mismatch(self):
        run_dir = self.build_valid_run()
        frame = self.read_file()
        frame.loc[0, "filter_overheat"] = "True"
        self.rebuild_file(frame, rehash=False)
        with self.assertRaisesRegex(RuntimeError, "逐行哈希不一致"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_recompute_mismatch(self):
        run_dir = self.build_valid_run()
        frame = self.read_file()
        frame.loc[0, "filter_overheat"] = "True"
        self.rebuild_file(frame, rehash=True)
        with self.assertRaisesRegex(RuntimeError, "复算不一致"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_duplicate_keys(self):
        run_dir = self.build_valid_run()
        frame = self.read_file()
        frame.loc[1, "ts_code"] = frame.loc[0, "ts_code"]
        self.rebuild_file(frame, rehash=True)
        with self.assertRaisesRegex(RuntimeError, "业务键唯一数"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_audit_count_mismatch(self):
        run_dir = self.build_valid_run()
        audit_path = run_dir / "audit.json"
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        audit["counts"]["eligible_final"] = 99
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
        with self.assertRaisesRegex(RuntimeError, "audit counts.eligible_final"):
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

    def test_rejects_input_candidates_tamper(self):
        run_dir = self.build_valid_run()
        with (self._input / "candidates.csv.gz").open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaisesRegex(RuntimeError, "输入 candidates SHA-256"):
            verify_module.verify_run_dir(run_dir, check_environment=False)


if __name__ == "__main__":
    unittest.main()
