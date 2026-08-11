"""v1.4 首板评分候选层计算模块离线测试（不连库、无 IO）。"""

import json
import os
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from first_board_scoring_v1_4 import (  # noqa: E402
    CONTRACT_PATH,
    apply_filters,
    append_row_hash,
    build_candidates,
    load_contract,
    neutral_rank_and_cut,
    prepare_frame,
)

CONTRACT = load_contract(CONTRACT_PATH)
COLUMNS = CONTRACT["outputs"]["candidates.csv.gz"]["output_columns"]


def calendar_days(n: int, start: str = "20250101") -> list[str]:
    base = datetime.strptime(start, "%Y%m%d")
    return [(base + timedelta(days=i)).strftime("%Y%m%d") for i in range(n)]


def make_candidates(
    days: int = 12, per_day: int = 4, seed: int = 3,
    overheat_days: set[str] | None = None,
) -> pd.DataFrame:
    """合成 v1 候选帧（全契约列、字符串型，模拟 CSV 读回）。"""
    overheat_days = overheat_days or {"20250103", "20250107"}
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
                "" if (i * per_day + j) % 9 == 0
                else str((i + j) % 6)
            )
            row["amount_yi"] = f"{rng.uniform(0.0, 30.0):.3f}"
            row["rank_in_day"] = ""
            row["decision_time_scope"] = "post_close"
            row["auction_scope"] = "post_close_only"
            for column in CONTRACT["bool_columns"]:
                if column == "excluded":
                    continue
                if column in ("event_conflict", "source_gap", "is_top2"):
                    row[column] = "False"
                elif column == "max_is_top3_u_member":
                    row[column] = "True" if (i * per_day + j) % 3 == 0 else "False"
                else:
                    row[column] = "False"
            for column in COLUMNS:
                if column == "row_hash":
                    continue
                if row[column] == "" and column not in (
                    "exclude_reasons", "max_is_top3_u_member",
                    "event_conflict", "source_gap", "is_top2",
                ):
                    if column in (
                        "ll_first_time", "ll_open_times", "ll_amount",
                        "ll_limit_amount", "ll_float_mv", "ll_total_mv",
                        "ll_turnover_ratio", "ll_fd_amount",
                        "limit_amount_ratio", "prev_first_board_count",
                        "broken_count", "broken_rate", "promotion_rate",
                        "sh_index_pct", "market_amount_yi",
                        "market_amount_ratio_5d", "vol_ratio", "circ_mv_yi",
                        "turnover_rate", "open_position", "amplitude",
                        "prev5_pct_chg", "top_list_event_count",
                        "concept_count", "u_concept_count", "max_hot_num",
                        "mean_hot_num", "max_u_member_count",
                        "mean_u_member_ratio", "max_u_market_share",
                        "d1_gap_pct", "d1_auction_amount", "d1_amount_rank",
                        "d1_volume_ratio", "d1_turnover_rate",
                        "d1_market_amount_total", "d1_gap_positive_ratio",
                        "d1_symbol_count", "d1_open_pct", "d1_amplitude",
                        "d1_pct_chg", "score_event", "score_theme",
                        "score_fund", "score_market", "score_auction",
                        "total_score",
                    ):
                        row[column] = f"{rng.uniform(0.0, 1.0):.6f}"
                    else:
                        row[column] = f"v{column}"
            rows.append(row)
    return pd.DataFrame(rows)


class FirstBoardScoringV14ModuleTests(unittest.TestCase):
    def setUp(self):
        self.contract = CONTRACT
        self.frame = make_candidates()

    def test_contract_loads_and_binding(self):
        binding = self.contract["frozen_binding"]
        self.assertEqual(self.contract["schema_version"], 1)
        self.assertEqual(binding["input_report_commit"], "449f6263e3547f7a0809868f013cc39131591863")
        self.assertRegex(binding["input_candidates_sha256"], r"^[0-9a-f]{64}$")

    def test_prepare_frame_bool_conversion(self):
        prepared = prepare_frame(self.frame, self.contract)
        for column in self.contract["bool_columns"]:
            self.assertTrue(pd.api.types.is_bool_dtype(prepared[column]))

    def test_apply_filters_overheat_day_scope(self):
        prepared = prepare_frame(self.frame, self.contract)
        out, counts = apply_filters(prepared, self.contract)
        rule = {r["id"]: r for r in self.contract["filters"]}["overheat"]
        hot_days = set(
            out.loc[pd.to_numeric(out["max_board_height"]) >= int(rule["threshold"]),
                    "trade_date"]
        )
        # 过热日全部合格行被过滤
        for date in hot_days:
            day = out[out["trade_date"] == date]
            eligible = day[~day["excluded"]]
            self.assertTrue((eligible["filter_overheat"]).all())
            self.assertTrue((eligible["exclude_reasons"].str.contains(
                rule["reason"])).all())
        # 已排除行不重复标记
        already = out[out["exclude_reasons"].str.contains("st_excluded")]
        self.assertFalse((already["filter_overheat"]).any())

    def test_apply_filters_dispersion_missing_kept(self):
        prepared = prepare_frame(self.frame, self.contract)
        out, counts = apply_filters(prepared, self.contract)
        rule = {r["id"]: r for r in self.contract["filters"]}["dispersion"]
        buc = pd.to_numeric(self.frame["broad_u_concept_count"], errors="coerce")
        eligible = prepared["excluded"] == False  # noqa: E712
        expect = eligible & buc.notna() & (
            buc >= int(rule["threshold"])
        )
        self.assertEqual(
            int(out["filter_dispersion"].sum()), int(expect.sum())
        )
        # 缺失不填充、不进过滤
        missing = eligible & buc.isna()
        self.assertFalse(out.loc[missing, "filter_dispersion"].any())

    def test_apply_filters_counts(self):
        prepared = prepare_frame(self.frame, self.contract)
        out, counts = apply_filters(prepared, self.contract)
        self.assertEqual(counts["pool_rows"], len(self.frame))
        self.assertEqual(counts["eligible_v1"], int((~prepared["excluded"]).sum()))
        self.assertEqual(
            counts["filtered_rows"],
            counts["filter_overheat_rows"] + counts["filter_dispersion_rows"]
            - int(
                (out["filter_overheat"] & out["filter_dispersion"]).sum()
            ),
        )
        self.assertEqual(
            counts["eligible_final"],
            int((~out["excluded"]).sum()),
        )

    def test_neutral_rank_and_cut_per_day(self):
        prepared = prepare_frame(self.frame, self.contract)
        out, _ = apply_filters(prepared, self.contract)
        ranked = neutral_rank_and_cut(out, self.contract)
        eligible = ranked[~ranked["excluded"]]
        for date, group in eligible.groupby("trade_date"):
            seq = sorted(group["rank_in_day"].astype(int).tolist())
            self.assertEqual(seq, list(range(1, len(group) + 1)))
            self.assertEqual(
                int(group["is_top2"].sum()),
                min(len(group), int(self.contract["selection"]["max_candidates_per_day"])),
            )
        self.assertFalse(ranked.loc[ranked["excluded"], "is_top2"].any())

    def test_neutral_rank_and_cut_tiebreak(self):
        prepared = prepare_frame(self.frame, self.contract)
        out, _ = apply_filters(prepared, self.contract)
        ranked = neutral_rank_and_cut(out, self.contract)
        eligible = ranked[~ranked["excluded"]].copy()
        eligible["_amount"] = pd.to_numeric(eligible["amount_yi"], errors="coerce")
        for date, group in eligible.groupby("trade_date"):
            ordered = group.sort_values(
                ["_amount", "ts_code"],
                ascending=[False, True], kind="mergesort",
            )
            self.assertEqual(
                group.set_index("rank_in_day").loc["1", "ts_code"],
                ordered.iloc[0]["ts_code"],
            )

    def test_neutral_rank_and_cut_all_excluded(self):
        frame = self.frame.copy()
        frame["excluded"] = "True"
        prepared = prepare_frame(frame, self.contract)
        out, _ = apply_filters(prepared, self.contract)
        ranked = neutral_rank_and_cut(out, self.contract)
        self.assertEqual((ranked["rank_in_day"] != "").sum(), 0)
        self.assertFalse(ranked["is_top2"].any())

    def test_append_row_hash(self):
        prepared = prepare_frame(self.frame, self.contract)
        out, _ = apply_filters(prepared, self.contract)
        hashed = append_row_hash(out, self.contract)
        self.assertEqual(len(hashed["row_hash"].iloc[0]), 64)
        # 同帧幂等
        again = append_row_hash(out, self.contract)
        self.assertTrue((hashed["row_hash"] == again["row_hash"]).all())
        # 修改标记行会改变哈希
        mutated = out.copy()
        mutated.loc[0, "filter_overheat"] = True
        self.assertNotEqual(
            append_row_hash(out, self.contract).loc[0, "row_hash"],
            append_row_hash(mutated, self.contract).loc[0, "row_hash"],
        )

    def test_append_row_hash_empty_bool_matches_false(self):
        # max_is_top3_u_member 缺失行（空/NaN）按 False（0）哈希，与真实 v1 候选一致
        prepared = prepare_frame(self.frame, self.contract)
        out, _ = apply_filters(prepared, self.contract)
        empty = out.copy()
        empty["max_is_top3_u_member"] = empty["max_is_top3_u_member"].astype(object)
        empty.loc[0, "max_is_top3_u_member"] = None
        false = out.copy()
        false.loc[0, "max_is_top3_u_member"] = False
        true = out.copy()
        true.loc[0, "max_is_top3_u_member"] = True
        self.assertEqual(
            append_row_hash(empty, self.contract).loc[0, "row_hash"],
            append_row_hash(false, self.contract).loc[0, "row_hash"],
        )
        self.assertNotEqual(
            append_row_hash(empty, self.contract).loc[0, "row_hash"],
            append_row_hash(true, self.contract).loc[0, "row_hash"],
        )

    def test_build_candidates_output_contract(self):
        out, counts = build_candidates(self.frame, self.contract)
        self.assertEqual(out.columns.tolist(), COLUMNS)
        self.assertEqual(len(out), len(self.frame))
        self.assertEqual(counts["pool_rows"], len(self.frame))
        self.assertGreater(counts["eligible_final"], 0)
        self.assertGreater(int(out["is_top2"].sum()), 0)
        # 过滤行 reasons 含契约原因
        filtered = out[out["filter_overheat"] | out["filter_dispersion"]]
        self.assertTrue((filtered["excluded"]).all())
        for reason in (
            "filter_overheat_max_board_height_ge_7",
            "filter_dispersion_broad_u_concept_count_ge_3",
        ):
            self.assertIn(reason, "|".join(filtered["exclude_reasons"].tolist()))

    def test_build_candidates_no_eligible(self):
        frame = self.frame.copy()
        frame["excluded"] = "True"
        out, counts = build_candidates(frame, self.contract)
        self.assertEqual(counts["eligible_v1"], 0)
        self.assertEqual(counts["eligible_final"], 0)
        self.assertEqual(int(out["is_top2"].sum()), 0)
        self.assertTrue((out["rank_in_day"] == "").all())

    def test_reasons_join_format(self):
        prepared = prepare_frame(self.frame, self.contract)
        out, _ = apply_filters(prepared, self.contract)
        newly = out[out["filter_overheat"] & out["filter_dispersion"]]
        if len(newly):
            sample = newly["exclude_reasons"].iloc[0]
            parts = sample.split(";")
            self.assertEqual(
                parts,
                [
                    "filter_overheat_max_board_height_ge_7",
                    "filter_dispersion_broad_u_concept_count_ge_3",
                ],
            )


if __name__ == "__main__":
    unittest.main()
