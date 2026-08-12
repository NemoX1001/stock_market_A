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

from board_ladder_v2 import load_contract  # noqa: E402
from runtime import PROJECT_ROOT as RUNTIME_ROOT  # noqa: E402
from verify_board_ladder_v2_dry_run import (  # noqa: E402
    check_candidate_invariants,
    check_per_day_top2,
    event_dates_in_window,
    rebuild_row_hash,
    verify_market_metrics_cross_check,
    verify_streak_cross_check,
)


def write_events(contract: dict, path: Path, rows: list[dict]) -> dict:
    """写合成 normalized.csv.gz 并返回绑定改写后的契约副本。"""
    frame = pd.DataFrame(rows)
    with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
        frame.to_csv(stream, index=False)
    patched = json.loads(json.dumps(contract))
    patched["frozen_binding"] = dict(contract["frozen_binding"])
    patched["frozen_binding"]["event_dir"] = str(
        path.parent.relative_to(RUNTIME_ROOT)
    )
    return patched


def candidate_frame() -> pd.DataFrame:
    rows = [
        {"trade_date": "20250116", "ts_code": "600001.SH", "name": "甲",
         "layer": "L1", "board_streak": 1, "amount_yi": 30.0,
         "ll_first_time": 95000.0,
         "decision_time_scope": "post_close", "auction_scope":
         "post_close_only", "excluded": False, "exclude_reasons": "",
         "rank_in_day": "1", "is_top2": True},
        {"trade_date": "20250116", "ts_code": "600002.SH", "name": "乙",
         "layer": "L1", "board_streak": 1, "amount_yi": 20.0,
         "ll_first_time": 95000.0,
         "decision_time_scope": "post_close", "auction_scope":
         "post_close_only", "excluded": False, "exclude_reasons": "",
         "rank_in_day": "2", "is_top2": True},
        {"trade_date": "20250117", "ts_code": "000001.SZ", "name": "丙",
         "layer": "L3", "board_streak": 4, "amount_yi": 15.0,
         "ll_first_time": 95000.0,
         "decision_time_scope": "post_close", "auction_scope":
         "post_close_only", "excluded": False, "exclude_reasons": "",
         "rank_in_day": "1", "is_top2": True},
        {"trade_date": "20250117", "ts_code": "601001.SH", "name": "丁",
         "layer": "L1", "board_streak": 1, "amount_yi": 12.0,
         "ll_first_time": 95000.0,
         "decision_time_scope": "post_close", "auction_scope":
         "post_close_only", "excluded": True,
         "exclude_reasons": "st_excluded", "rank_in_day": "", "is_top2": False},
    ]
    return pd.DataFrame(rows)


class VerifyBoardLadderV2Tests(unittest.TestCase):
    def setUp(self):
        self._parent = Path(tempfile.mkdtemp(
            prefix="verify_board_ladder_v2_", dir=RUNTIME_ROOT / "reports"
        ))
        os.chmod(self._parent, 0o700)

    def tearDown(self):
        shutil.rmtree(self._parent, ignore_errors=True)

    def test_rebuild_row_hash_normalization(self):
        frame = pd.DataFrame([
            {"layer": "L1", "amount_yi": "10.0", "excluded": "True",
             "name": ""},
            {"layer": "L2", "amount_yi": "", "excluded": "False",
             "name": "甲"},
        ])
        hashes = rebuild_row_hash(
            frame, ["layer", "amount_yi", "excluded", "name"])
        self.assertEqual(len(set(hashes)), 2)
        expected = pd.Series([
            "L1|10|1|",
            "L2||0|甲",
        ]).map(lambda v: __import__("hashlib")
               .sha256(v.encode("utf-8")).hexdigest())
        self.assertTrue((hashes.reset_index(drop=True)
                         == expected.reset_index(drop=True)).all())

    def test_candidate_invariants_ok(self):
        frame = candidate_frame().astype({"excluded": str})
        frame["excluded"] = frame["excluded"].replace(
            {"True": "True", "False": "False"})
        self.assertEqual(
            check_candidate_invariants(frame, load_contract()), 0)

    def test_candidate_invariants_bad(self):
        frame = candidate_frame()
        frame.loc[0, "layer"] = "L9"           # 非法层
        frame.loc[1, "board_streak"] = 5       # 与 L1 冲突
        frame.loc[2, "excluded"] = False
        frame.loc[2, "exclude_reasons"] = "st_excluded"  # 合格行带原因
        frame.loc[3, "excluded"] = True
        frame.loc[3, "exclude_reasons"] = ""   # 排除行无原因
        frame["excluded"] = frame["excluded"].astype(str)
        bad = check_candidate_invariants(frame, load_contract())
        self.assertGreaterEqual(bad, 4)

    def test_per_day_top2_ok(self):
        frame = candidate_frame()
        frame["excluded"] = frame["excluded"].astype(str)
        frame["is_top2"] = frame["is_top2"].astype(str)
        self.assertEqual(check_per_day_top2(frame, load_contract()), 0)

    def test_per_day_top2_group_bigger_than_two(self):
        rows = [
            {"trade_date": "20250116", "ts_code": "600001.SH",
             "layer": "L1", "excluded": False, "rank_in_day": "1",
             "is_top2": True},
            {"trade_date": "20250116", "ts_code": "600002.SH",
             "layer": "L1", "excluded": False, "rank_in_day": "2",
             "is_top2": True},
            {"trade_date": "20250116", "ts_code": "600003.SH",
             "layer": "L1", "excluded": False, "rank_in_day": "3",
             "is_top2": False},
            {"trade_date": "20250116", "ts_code": "600004.SH",
             "layer": "L1", "excluded": False, "rank_in_day": "4",
             "is_top2": False},
        ]
        frame = pd.DataFrame(rows)
        frame["excluded"] = frame["excluded"].astype(str)
        frame["is_top2"] = frame["is_top2"].astype(str)
        self.assertEqual(check_per_day_top2(frame, load_contract()), 0)

    def test_per_day_top2_wrong_top2_count(self):
        rows = [
            {"trade_date": "20250116", "ts_code": "600001.SH",
             "layer": "L1", "excluded": False, "rank_in_day": "1",
             "is_top2": True},
            {"trade_date": "20250116", "ts_code": "600002.SH",
             "layer": "L1", "excluded": False, "rank_in_day": "2",
             "is_top2": True},
            {"trade_date": "20250116", "ts_code": "600003.SH",
             "layer": "L1", "excluded": False, "rank_in_day": "3",
             "is_top2": True},
        ]
        frame = pd.DataFrame(rows)
        frame["excluded"] = frame["excluded"].astype(str)
        frame["is_top2"] = frame["is_top2"].astype(str)
        self.assertGreater(check_per_day_top2(frame, load_contract()), 0)

    def test_per_day_top2_bad(self):
        frame = candidate_frame()
        frame.loc[0, "rank_in_day"] = "3"      # 排名不连续
        frame.loc[1, "excluded"] = True
        frame.loc[1, "exclude_reasons"] = "st_excluded"
        frame.loc[1, "rank_in_day"] = "1"      # 排除行有排名
        frame["excluded"] = frame["excluded"].astype(str)
        frame["is_top2"] = frame["is_top2"].astype(str)
        bad = check_per_day_top2(frame, load_contract())
        self.assertGreaterEqual(bad, 2)

    def test_streak_cross_check_match(self):
        contract = write_events(
            load_contract(), self._parent / "normalized.csv.gz", [
                {"trade_date": "20250116", "ts_code": "600001.SH",
                 "event_type": "U", "kpl_statuses_json": '["首板"]',
                 "ll_up_stat": "首板"},
                {"trade_date": "20250116", "ts_code": "600002.SH",
                 "event_type": "U", "kpl_statuses_json": '["首板"]',
                 "ll_up_stat": "首板"},
                {"trade_date": "20250117", "ts_code": "000001.SZ",
                 "event_type": "U", "kpl_statuses_json": '["4连板"]',
                 "ll_up_stat": "4连板"},
                {"trade_date": "20250117", "ts_code": "601001.SH",
                 "event_type": "U", "kpl_statuses_json": '["首板"]',
                 "ll_up_stat": "首板"},
            ])
        candidates = candidate_frame()
        self.assertEqual(
            verify_streak_cross_check(self._parent, candidates, contract), 0)

    def test_streak_cross_check_mismatch(self):
        contract = write_events(
            load_contract(), self._parent / "normalized.csv.gz", [
                {"trade_date": "20250116", "ts_code": "600001.SH",
                 "event_type": "U", "kpl_statuses_json": '["3连板"]',
                 "ll_up_stat": "3连板"},  # 与候选 L1/1 不一致
                {"trade_date": "20250116", "ts_code": "600002.SH",
                 "event_type": "U", "kpl_statuses_json": '["首板"]',
                 "ll_up_stat": "首板"},
                {"trade_date": "20250117", "ts_code": "000001.SZ",
                 "event_type": "U", "kpl_statuses_json": '["4连板"]',
                 "ll_up_stat": "4连板"},
                {"trade_date": "20250117", "ts_code": "601001.SH",
                 "event_type": "U", "kpl_statuses_json": '["首板"]',
                 "ll_up_stat": "首板"},
            ])
        candidates = candidate_frame()
        self.assertGreater(
            verify_streak_cross_check(self._parent, candidates, contract), 0)

    def test_event_dates_in_window(self):
        contract = write_events(
            load_contract(), self._parent / "normalized.csv.gz", [
                {"trade_date": "20250115", "ts_code": "600001.SH",
                 "event_type": "U", "ll_limit_times": 1},
                {"trade_date": "20250116", "ts_code": "600002.SH",
                 "event_type": "U", "ll_limit_times": 1},
            ])
        self.assertEqual(
            event_dates_in_window(contract, "20250115", "20250116"),
            ["20250115", "20250116"])
        self.assertEqual(
            event_dates_in_window(contract, "20250116", "20250131"),
            ["20250116"])

    def test_market_metrics_cross_check_match(self):
        contract = write_events(
            load_contract(), self._parent / "normalized.csv.gz", [
                {"trade_date": "20250115", "ts_code": "600001.SH",
                 "event_type": "U", "ll_limit_times": 1},
                {"trade_date": "20250115", "ts_code": "600002.SH",
                 "event_type": "U", "ll_limit_times": 1},
                {"trade_date": "20250115", "ts_code": "600003.SH",
                 "event_type": "Z", "ll_limit_times": 1},
                {"trade_date": "20250116", "ts_code": "600004.SH",
                 "event_type": "U", "ll_limit_times": 2},
            ])
        summary = pd.DataFrame([
            {"trade_date": "20250115", "prev_first_board_count": 0},
            {"trade_date": "20250116", "prev_first_board_count": 2},
        ])
        mismatches = verify_market_metrics_cross_check(
            summary, contract, "20250115", "20250116")
        self.assertEqual(mismatches, 0)

    def test_market_metrics_cross_check_mismatch(self):
        contract = write_events(
            load_contract(), self._parent / "normalized.csv.gz", [
                {"trade_date": "20250115", "ts_code": "600001.SH",
                 "event_type": "U", "ll_limit_times": 1},
            ])
        summary = pd.DataFrame([
            {"trade_date": "20250115", "prev_first_board_count": 0},
            {"trade_date": "20250116", "prev_first_board_count": 5},
        ])
        mismatches = verify_market_metrics_cross_check(
            summary, contract, "20250115", "20250116")
        self.assertGreater(mismatches, 0)


if __name__ == "__main__":
    unittest.main()
