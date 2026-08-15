import gzip
import json
import os
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from walk_forward_s2_1 import (  # noqa: E402
    ALL_LINES,
    CONTRACT_PATH,
    DESCRIPTIVE_LINES,
    GATE_LINES,
    SELECTION_LINES,
    apply_overheat_filter,
    apply_selection,
    hypothesis_lines_stats_s2_1,
    line_candidates,
    load_contract,
    mark_selection,
)


FROZEN_CANDIDATES = (
    PROJECT_ROOT
    / "reports"
    / "board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038"
    / "candidates.csv.gz"
)


def contract() -> dict:
    data = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise AssertionError("契约版本不是 1")
    return data


def calendar_days(n: int, start: str = "20250101") -> list[str]:
    base = datetime.strptime(start, "%Y%m%d")
    return [(base + timedelta(days=i)).strftime("%Y%m%d") for i in range(n)]


def cand(trade_date: str, ts_code: str, layer: str = "L1",
         max_board_height: float = 3.0, excluded: bool = False,
         overheat: bool = False, limit_amount_ratio: float | str = 0.5,
         ll_first_time: float | str = 95000.0,
         max_is_top3_u_member: bool = False) -> dict:
    return {
        "trade_date": trade_date, "ts_code": ts_code, "name": "测试股份",
        "layer": layer, "board_streak": "1", "primary_source": "limit_list_d",
        "event_conflict": False, "source_gap": False,
        "ll_first_time": ll_first_time, "ll_open_times": 1.0,
        "limit_amount_ratio": limit_amount_ratio, "amount_yi": 30.0,
        "vol_ratio": 3.0, "circ_mv_yi": 50.0, "turnover_rate": 10.0,
        "prev_first_board_count": 5.0, "broken_rate": 0.2,
        "max_board_height": max_board_height, "promotion_rate": 0.4,
        "sh_index_pct": 0.05, "market_amount_yi": 15000.0,
        "u_concept_count": 3.0, "broad_u_concept_count": 2.0,
        "max_u_member_count": 8.0, "max_u_market_share": 0.1,
        "max_is_top3_u_member": max_is_top3_u_member,
        "theme_diffusion_ge3": True, "height_gap": 5.0,
        "d1_gap_pct": 1.5, "d1_pct_chg": 2.0, "missing_reason": "",
        "exclude_reasons": "", "excluded": excluded,
        "filter_overheat": overheat,
    }


class WalkForwardS2_1Tests(unittest.TestCase):
    def test_contract_load(self):
        data = contract()
        self.assertEqual(data["dataset"], "walk_forward_s2_1")
        self.assertEqual(data["frozen_binding"]["candidate_builder_commit"],
                         "99cc8b86122609149fbb7a96feb742f1094bb160")
        self.assertIn("e1_mean_positive", data["gates"]["elastic"])
        anchor = data["selection_layers"]["medians_anchor"]
        self.assertAlmostEqual(anchor["limit_amount_ratio_median"], 0.055595)
        self.assertAlmostEqual(anchor["ll_first_time_median"], 111039.0)
        self.assertFalse(data["selection_layers"]["sel_f2"]["gate"])

    def test_lines_registry(self):
        self.assertEqual(GATE_LINES, ("main", "sel_f6", "sel_f4"))
        self.assertEqual(DESCRIPTIVE_LINES, ("no_overheat", "t1_open_exit"))
        self.assertEqual(SELECTION_LINES, ("sel_f6", "sel_f4"))
        self.assertEqual(ALL_LINES, GATE_LINES + DESCRIPTIVE_LINES)

    def test_median_anchor_reproducible_on_frozen_candidates(self):
        if not FROZEN_CANDIDATES.exists():
            self.skipTest("冻结候选产物缺失")
        frame = pd.read_csv(gzip.open(FROZEN_CANDIDATES, "rt", encoding="utf-8"),
                            dtype=str, keep_default_na=False)
        eligible = frame[frame["excluded"] == "False"]
        self.assertEqual(len(eligible), 6085)
        med_lr = float(pd.to_numeric(
            eligible["limit_amount_ratio"], errors="coerce").median())
        med_ft = float(pd.to_numeric(
            eligible["ll_first_time"], errors="coerce").median())
        anchor = contract()["selection_layers"]["medians_anchor"]
        self.assertAlmostEqual(med_lr, anchor["limit_amount_ratio_median"])
        self.assertAlmostEqual(med_ft, anchor["ll_first_time_median"])

    def test_theme_leader_implies_top3_frozen(self):
        if not FROZEN_CANDIDATES.exists():
            self.skipTest("冻结候选产物缺失")
        frame = pd.read_csv(gzip.open(FROZEN_CANDIDATES, "rt", encoding="utf-8"),
                            dtype=str, keep_default_na=False)
        leaders = frame[
            (frame["excluded"] == "False") & (frame["theme_leader"] == "True")
        ]
        self.assertEqual(len(leaders), 334)
        self.assertTrue((leaders["max_is_top3_u_member"] == "True").all())

    def test_apply_selection_thresholds(self):
        rows = [
            cand("20250102", "600001.SH", limit_amount_ratio=0.5,
                 ll_first_time=95000.0),
            cand("20250102", "600002.SH", limit_amount_ratio=0.01,
                 ll_first_time=120000.0),
            cand("20250102", "600003.SH", limit_amount_ratio="",
                 ll_first_time=""),
        ]
        pool = apply_selection(mark_selection(pd.DataFrame(rows)), contract())
        self.assertEqual(pool.loc[0, "sel_f6"], True)
        self.assertEqual(pool.loc[0, "sel_f4"], True)
        self.assertEqual(pool.loc[1, "sel_f6"], False)
        self.assertEqual(pool.loc[1, "sel_f4"], False)
        self.assertEqual(pool.loc[2, "sel_f6"], False)
        self.assertEqual(pool.loc[2, "sel_f4"], False)

    def test_apply_selection_threshold_edge(self):
        anchor = contract()["selection_layers"]["medians_anchor"]
        med_lr = anchor["limit_amount_ratio_median"]
        med_ft = anchor["ll_first_time_median"]
        rows = [
            cand("20250102", "600001.SH", limit_amount_ratio=med_lr,
                 ll_first_time=med_ft),
            cand("20250102", "600002.SH", limit_amount_ratio=med_lr - 1e-9,
                 ll_first_time=med_ft + 1e-9),
        ]
        pool = apply_selection(mark_selection(pd.DataFrame(rows)), contract())
        self.assertEqual(pool.loc[0, "sel_f6"], True)
        self.assertEqual(pool.loc[0, "sel_f4"], True)
        self.assertEqual(pool.loc[1, "sel_f6"], False)
        self.assertEqual(pool.loc[1, "sel_f4"], False)

    def test_line_candidates_selection(self):
        cal = calendar_days(4)
        rows = [
            cand(cal[1], "600001.SH", limit_amount_ratio=0.5,
                 ll_first_time=95000.0),
            cand(cal[2], "600002.SH", limit_amount_ratio=0.01,
                 ll_first_time=120000.0),
        ]
        pool = apply_selection(mark_selection(pd.DataFrame(rows)), contract())
        main = line_candidates(pool, "main")
        self.assertEqual(len(main), 2)
        sel6 = line_candidates(pool, "sel_f6")
        self.assertEqual(len(sel6), 1)
        self.assertEqual(sel6.loc[0, "ts_code"], "600001.SH")
        sel4 = line_candidates(pool, "sel_f4")
        self.assertEqual(len(sel4), 1)
        self.assertEqual(sel4.loc[0, "ts_code"], "600001.SH")

    def test_line_candidates_overheat_and_selection(self):
        cal = calendar_days(4)
        rows = [
            cand(cal[1], "600001.SH", overheat=True, limit_amount_ratio=0.5),
            cand(cal[2], "600002.SH", limit_amount_ratio=0.5),
        ]
        pool = apply_selection(mark_selection(pd.DataFrame(rows)), contract())
        sel6 = line_candidates(pool, "sel_f6")
        self.assertEqual(len(sel6), 1)
        self.assertEqual(sel6.loc[0, "ts_code"], "600002.SH")
        no_overheat = line_candidates(pool, "no_overheat")
        self.assertEqual(len(no_overheat), 2)

    def test_overheat_filter_day_level(self):
        cal = calendar_days(6)
        rows = [
            cand(cal[1], "600001.SH", max_board_height=8.0),
            cand(cal[1], "600002.SH", max_board_height=8.0),
            cand(cal[2], "600003.SH", max_board_height=3.0),
        ]
        pool, counts = apply_overheat_filter(mark_selection(
            pd.DataFrame(rows)), contract())
        self.assertEqual(counts["overheat_days"], 1)
        self.assertEqual(counts["filter_overheat_rows"], 2)
        self.assertEqual(pool.loc[0, "filter_overheat"], True)
        self.assertEqual(pool.loc[2, "filter_overheat"], False)

    def test_hypothesis_lines_s2_1(self):
        rows = hypothesis_lines_stats_s2_1({}, {}, contract())
        lines = {(row["layer"], row["line"]) for row in rows}
        self.assertEqual(lines, {
            (layer, line) for layer in ("L1", "L2", "L3")
            for line in ALL_LINES
        })
        notes = {row["line"]: row["note"] for row in rows
                 if row["layer"] == "L1"}
        self.assertIn("S2 主口径基线", notes["main"])
        self.assertIn("封单强", notes["sel_f6"])
        self.assertIn("首封早", notes["sel_f4"])


if __name__ == "__main__":
    unittest.main()
