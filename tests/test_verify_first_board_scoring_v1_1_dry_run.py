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

from first_board_scoring_v1_1 import (  # noqa: E402
    load_contract,
    score_components,
    total_score,
)
from limit_list_d_publication import sha256  # noqa: E402
from runtime import PROJECT_ROOT as RUNTIME_ROOT  # noqa: E402
from verify_first_board_scoring_v1_1_dry_run import (  # noqa: E402
    FILES,
    rebuild_row_hash,
    verify_run_dir,
)


def full_features() -> dict:
    return {
        "primary_source": "limit_list_d",
        "ll_open_times": 1,
        "ll_first_time": 95000.0,
        "limit_amount_ratio": 0.5,
        "max_u_market_share": 0.2,
        "max_hot_num": 100.0,
        "broad_u_concept_count": 5.0,
        "max_is_top3_u_member": True,
        "amount_yi": 30.0,
        "circ_mv_yi": 100.0,
        "vol_ratio": 3.0,
        "turnover_rate": 10.0,
        "top_list_event_count": 1,
        "promotion_rate": 0.5,
        "broken_rate": 0.1,
        "market_amount_yi": 20000.0,
        "sh_index_pct": 1.0,
        "d1_gap_pct": 1.5,
        "d1_amount_rank": 20.0,
        "d1_volume_ratio": 2.0,
        "d1_gap_positive_ratio": 0.6,
    }


def theme_missing_features() -> dict:
    features = full_features()
    for key in ("max_u_market_share", "max_hot_num",
                "broad_u_concept_count", "max_is_top3_u_member"):
        features[key] = None
    return features


def fmt_float(value):
    return None if value is None else f"{value:.10g}"


def candidate_row(ts_code, trade_date, features, contract,
                  exclude_reason="") -> dict:
    components, missing, concept_missing = score_components(features, contract)
    excluded = bool(exclude_reason)
    return {
        "trade_date": trade_date,
        "ts_code": ts_code,
        "name": "测试股份",
        "primary_source": features["primary_source"],
        "event_conflict": "False",
        "source_gap": "False",
        "ll_first_time": fmt_float(features["ll_first_time"]),
        "ll_open_times": fmt_float(features["ll_open_times"]),
        "ll_amount": "100000000.0",
        "ll_limit_amount": "",
        "ll_float_mv": "5000000000.0",
        "ll_total_mv": "6000000000.0",
        "ll_turnover_ratio": "10.0",
        "ll_fd_amount": "30000000.0",
        "limit_amount_ratio": fmt_float(features["limit_amount_ratio"]),
        "prev_first_board_count": "10",
        "broken_count": "2",
        "broken_rate": "0.166667",
        "max_board_height": "5",
        "promotion_rate": "0.5",
        "sh_index_pct": "1.0",
        "market_amount_yi": "20000.0",
        "market_amount_ratio_5d": "1.1",
        "amount_yi": "30.0",
        "vol_ratio": "3.0",
        "circ_mv_yi": "100.0",
        "turnover_rate": "10.0",
        "open_position": "0.05",
        "amplitude": "10.0",
        "prev5_pct_chg": "5.0",
        "top_list_event_count": "1",
        "concept_count": "3.0",
        "u_concept_count": "3.0",
        "broad_u_concept_count": fmt_float(features["broad_u_concept_count"]),
        "max_hot_num": fmt_float(features["max_hot_num"]),
        "mean_hot_num": "100.0",
        "max_u_member_count": "5.0",
        "mean_u_member_ratio": "0.05",
        "max_u_market_share": fmt_float(features["max_u_market_share"]),
        "max_is_top3_u_member": (
            "True" if features["max_is_top3_u_member"] is True
            else "False" if features["max_is_top3_u_member"] is False else ""
        ),
        "d1_gap_pct": "1.5",
        "d1_auction_amount": "50000000.0",
        "d1_amount_rank": "20.0",
        "d1_volume_ratio": "2.0",
        "d1_turnover_rate": "0.5",
        "d1_market_amount_total": "15000000000.5",
        "d1_gap_positive_ratio": "0.6",
        "d1_symbol_count": "5000.0",
        "d1_open_pct": "1.5",
        "d1_amplitude": "5.0",
        "d1_pct_chg": "2.0",
        "score_event": f"{components['score_event']:.6g}",
        "score_theme": f"{components['score_theme']:.6g}",
        "score_fund": f"{components['score_fund']:.6g}",
        "score_market": f"{components['score_market']:.6g}",
        "score_auction": f"{components['score_auction']:.6g}",
        "total_score": f"{total_score(components, contract, concept_missing):.6g}",
        "concept_missing_penalty_applied": (
            "True" if concept_missing else "False"
        ),
        "missing_reason": ";".join(missing),
        "excluded": "True" if excluded else "False",
        "exclude_reasons": exclude_reason,
        "rank_in_day": "",
        "is_top2": "False",
        "decision_time_scope": "pre_open",
        "auction_scope": "pre_open",
    }


def build_candidates(contract) -> pd.DataFrame:
    rows = [
        candidate_row("600001.SH", "20250116", full_features(), contract),
        candidate_row("600002.SH", "20250116", full_features(), contract),
        candidate_row("000001.SZ", "20250116", full_features(), contract,
                      exclude_reason="st_excluded"),
        candidate_row("600003.SH", "20250117", full_features(), contract),
        candidate_row("600004.SH", "20250117", full_features(), contract),
        candidate_row("000002.SZ", "20250117", theme_missing_features(),
                      contract),
        candidate_row("000003.SZ", "20250117", full_features(), contract,
                      exclude_reason="amount_below_5_yi"),
    ]
    frame = pd.DataFrame(rows)
    # ranks: eligible rows per day sorted by total_score desc
    for trade_date, day in frame.groupby("trade_date"):
        eligible = day[day["excluded"] == "False"]
        order = eligible.sort_values(
            "total_score", ascending=False, kind="stable"
        )["ts_code"].tolist()
        for rank, ts_code in enumerate(order, start=1):
            frame.loc[frame["ts_code"] == ts_code, "rank_in_day"] = str(rank)
        if len(order) >= 2:
            frame.loc[frame["ts_code"] == order[0], "is_top2"] = "True"
            frame.loc[frame["ts_code"] == order[1], "is_top2"] = "True"
    return frame.sort_values(["trade_date", "ts_code"]).reset_index(drop=True)


def build_market_summary() -> pd.DataFrame:
    return pd.DataFrame([
        {"trade_date": "20250116", "prev_first_board_count": 10,
         "broken_count": 2, "broken_rate": "0.166667", "max_board_height": 5,
         "promotion_rate": "0.4", "market_amount_yi": "15000.5",
         "market_amount_ratio_5d": "1.1", "sh_index_pct": "0.5",
         "sz_index_pct": "0.3", "candidate_count": 3,
         "decision_time_scope": "pre_open"},
        {"trade_date": "20250117", "prev_first_board_count": 12,
         "broken_count": 3, "broken_rate": "0.2", "max_board_height": 6,
         "promotion_rate": "0.5", "market_amount_yi": "16000.5",
         "market_amount_ratio_5d": "1.2", "sh_index_pct": "0.6",
         "sz_index_pct": "0.4", "candidate_count": 4,
         "decision_time_scope": "pre_open"},
    ])


class VerifyFirstBoardScoringDryRunTests(unittest.TestCase):
    def setUp(self):
        self._parent = Path(tempfile.mkdtemp(
            prefix="verify_first_board_scoring_", dir=RUNTIME_ROOT / "reports"
        ))
        self._contract = load_contract()
        os.chmod(self._parent, 0o700)

    def tearDown(self):
        shutil.rmtree(self._parent, ignore_errors=True)

    def write_inputs(self) -> dict:
        inputs = {}
        for name in ("event", "concept", "auction"):
            input_dir = self._parent / "inputs" / name
            input_dir.mkdir(parents=True, exist_ok=True)
            manifest_path = input_dir / "manifest.json"
            manifest_path.write_text(
                json.dumps({"status": "complete"}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            os.chmod(manifest_path, 0o600)
            inputs[name] = {
                "dir": f"reports/{self._parent.name}/inputs/{name}",
                "sha256": sha256(manifest_path),
            }
        return inputs

    def write_manifest(self, manifest: dict) -> Path:
        manifest_path = self._parent / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)
        return manifest_path

    def build_valid_run(self) -> Path:
        run_dir = self._parent
        candidates = build_candidates(self._contract)
        market = build_market_summary()
        outputs = {
            "candidates.csv.gz": candidates,
            "market_summary.csv.gz": market,
        }
        records = []
        for filename, frame in outputs.items():
            columns = self._contract["outputs"][FILES[filename]["output_name"]][
                "output_columns"
            ]
            frame = frame.copy()
            path = run_dir / filename
            with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
                frame.to_csv(stream, index=False)
            os.chmod(path, 0o600)
            read_back = pd.read_csv(
                gzip.open(path, "rt", encoding="utf-8"),
                dtype=str, keep_default_na=False,
            )
            read_back["row_hash"] = rebuild_row_hash(
                read_back, [column for column in columns if column != "row_hash"]
            )
            with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
                read_back.to_csv(stream, index=False)
            os.chmod(path, 0o600)
            keys = FILES[filename]["key_columns"]
            records.append({
                "file": filename, "rows": len(read_back),
                "unique_business_keys": int(
                    read_back[keys].drop_duplicates().shape[0]
                ),
                "sha256": sha256(path),
            })

        summary = pd.DataFrame([
            {"file": record["file"], "rows": record["rows"],
             "unique_business_keys": record["unique_business_keys"]}
            for record in records
        ])
        summary_path = run_dir / "summary.csv"
        summary.to_csv(summary_path, index=False)
        os.chmod(summary_path, 0o600)

        inputs = self.write_inputs()
        audit = {
            "inputs": {
                "event_dir": inputs["event"]["dir"],
                "event_manifest_sha256": inputs["event"]["sha256"],
                "concept_dir": inputs["concept"]["dir"],
                "concept_manifest_sha256": inputs["concept"]["sha256"],
                "auction_dir": inputs["auction"]["dir"],
                "auction_manifest_sha256": inputs["auction"]["sha256"],
            },
            "transaction_read_only": "on",
            "exclude_reason_counts": {
                "st_excluded": 1, "amount_below_5_yi": 1,
            },
            "total_event_first_boards": 7,
            "eligible_candidates": 5,
            "top2_rows": 4,
            "concept_missing_penalized": 1,
            "trade_dates": 2,
            "first_board_dates": 2,
        }
        audit_path = run_dir / "audit.json"
        audit_path.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(audit_path, 0o600)

        manifest = {
            "schema_version": 1,
            "mode": "first_board_scoring_v1_1_dry_run",
            "status": "complete",
            "started_at": "2026-08-09T18:52:21.072982",
            "database": "stock_db",
            "transaction_read_only": "on",
            "start_date": "20250116",
            "end_date": "20250117",
            "git_commit": "a" * 40,
            "git_dirty": False,
            "contract_sha256": "c" * 64,
            "script_sha256": "d" * 64,
            "module_sha256": "b" * 64,
            "decision_time_policy": self._contract["decision_time_policy"],
            "database_rows_modified": 0,
            "strategy_rows_modified": 0,
            "run_daily_modified": False,
            "files": records,
        }
        self.write_manifest(manifest)
        return run_dir

    def read_file(self, filename: str) -> pd.DataFrame:
        return pd.read_csv(
            gzip.open(self._parent / filename, "rt", encoding="utf-8"),
            dtype=str, keep_default_na=False,
        )

    def rebuild_file(self, filename: str, frame: pd.DataFrame,
                     rehash: bool = True) -> None:
        path = self._parent / filename
        columns = self._contract["outputs"][FILES[filename]["output_name"]][
            "output_columns"
        ]
        if rehash:
            frame = frame.copy()
            frame["row_hash"] = rebuild_row_hash(
                frame, [column for column in columns if column != "row_hash"]
            )
        with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
            frame.to_csv(stream, index=False)
        os.chmod(path, 0o600)
        manifest_path = self._parent / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for record in manifest["files"]:
            if record["file"] != filename:
                continue
            record["sha256"] = sha256(path)
            record["rows"] = len(frame)
            record["unique_business_keys"] = int(
                frame[FILES[filename]["key_columns"]].drop_duplicates().shape[0]
            )
        self.write_manifest(manifest)

    def test_valid_run_passes(self):
        result = verify_run_dir(self.build_valid_run(), check_environment=False)
        self.assertEqual(result["trade_dates"], 2)
        self.assertEqual(result["rows"], 7 + 2)
        self.assertEqual(result["unique_keys"], result["rows"])
        self.assertEqual(result["eligible"], 5)
        self.assertEqual(result["top2"], 4)
        self.assertEqual(result["concept_missing_penalized"], 1)
        self.assertEqual(result["first_board_dates"], 2)
        self.assertRegex(result["manifest_sha256"], r"^[0-9a-f]{64}$")

    def test_rejects_tampered_csv(self):
        run_dir = self.build_valid_run()
        with (run_dir / "candidates.csv.gz").open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaisesRegex(RuntimeError, "产物文件哈希不一致"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_row_hash_mismatch(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("candidates.csv.gz")
        frame.loc[0, "amount_yi"] = "999"
        self.rebuild_file("candidates.csv.gz", frame, rehash=False)
        with self.assertRaisesRegex(RuntimeError, "逐行哈希不一致"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_duplicate_keys(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("candidates.csv.gz")
        frame = pd.concat([frame, frame.iloc[[0]]], ignore_index=True)
        self.rebuild_file("candidates.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "业务键重复"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_decision_scope_violation(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("candidates.csv.gz")
        frame.loc[0, "decision_time_scope"] = "intraday"
        self.rebuild_file("candidates.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "业务不变量不合规"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_top2_violation(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("candidates.csv.gz")
        frame.loc[frame["ts_code"] == "000002.SZ", "is_top2"] = "True"
        self.rebuild_file("candidates.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "单日 top2/排名不变量不合规"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_audit_mismatch(self):
        run_dir = self.build_valid_run()
        audit_path = run_dir / "audit.json"
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        audit["eligible_candidates"] = 99
        audit_path.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(audit_path, 0o600)
        with self.assertRaisesRegex(RuntimeError, "audit 合格候选数与 CSV 不一致"):
            verify_run_dir(run_dir, check_environment=False)

    def test_rejects_db_write_declared(self):
        run_dir = self.build_valid_run()
        manifest_path = run_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["database_rows_modified"] = 1
        self.write_manifest(manifest)
        with self.assertRaisesRegex(RuntimeError, "manifest 声明了数据库写入"):
            verify_run_dir(run_dir, check_environment=False)


if __name__ == "__main__":
    unittest.main()
