import json
import math
import os
import random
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

import theme_joint_diagnosis as t  # noqa: E402
from runtime import PROJECT_ROOT as RUNTIME_ROOT  # noqa: E402

CONTRACT = json.loads(
    (RUNTIME_ROOT / "schemas" / "theme_joint_diagnosis_v1.json").read_text(
        encoding="utf-8"
    )
)


def calendar_days(n: int, start: str = "20250101") -> list[str]:
    base = datetime.strptime(start, "%Y%m%d")
    return [(base + timedelta(days=i)).strftime("%Y%m%d") for i in range(n)]


def synthetic_inputs(days: int = 120, seed: int = 20260814):
    """合成 v2 候选与 v1.4 pool：题材 bool 与收益相关，便于验证判定链路。"""
    rng = random.Random(seed)
    dates = calendar_days(days)
    v2_rows: list[dict] = []
    pool_rows: list[dict] = []
    for i, date in enumerate(dates):
        for j in range(3):
            code = f"600{i:03d}{j}.SH"
            top3 = (i + j) % 2 == 0
            leader = (i % 3 == 0) and j == 0
            diffusion = (i % 4 == 0)
            height_gap = rng.choice([0, 1, 2, 3, 4, 5])
            u_count = "" if i % 7 == 0 else str(rng.randint(1, 6))
            base_ret = 0.02 if top3 else -0.01
            gap = f"{rng.uniform(0, 8):.4f}"
            chg = f"{rng.uniform(-4, 8):.4f}"
            v2_rows.append({
                "trade_date": date, "ts_code": code, "name": f"股{j}",
                "board_streak": str(j + 1), "layer": f"L{j + 1}",
                "excluded": "False", "is_top2": "True" if j == 0 else "False",
                "theme_leader": str(leader), "theme_diffusion_ge3": str(diffusion),
                "max_is_top3_u_member": str(top3),
                "height_gap": f"{height_gap}.0",
                "u_concept_count": u_count, "max_u_member_count": u_count,
                "max_u_market_share": "0.0" if u_count == "" else "0.05",
                "d1_open_pct": "3.0", "d1_pct_chg": chg, "d1_gap_pct": gap,
            })
            if j == 0:
                pool_rows.append({
                    "trade_date": date, "ts_code": code, "name": f"股{j}",
                    "excluded": "False", "is_top2": "True",
                    "mother_net_return": f"{base_ret + rng.uniform(-0.01, 0.01):.6f}",
                })
    return pd.DataFrame(v2_rows), pd.DataFrame(pool_rows)


class TestMath(unittest.TestCase):
    def test_betainc_anchors(self):
        self.assertAlmostEqual(t.betainc(1.0, 1.0, 0.3), 0.3, places=9)
        self.assertAlmostEqual(t.betainc(0.5, 0.5, 0.5), 0.5, places=9)
        self.assertAlmostEqual(t.betainc(2.0, 3.0, 1.0), 1.0, places=9)
        self.assertAlmostEqual(t.betainc(2.0, 3.0, 0.0), 0.0, places=9)

    def test_welch_ttest_identical(self):
        a = pd.Series([0.01, 0.02, 0.03, 0.04, 0.05])
        t_stat, df, p = t.welch_ttest(a, a)
        self.assertAlmostEqual(t_stat, 0.0, places=9)
        self.assertAlmostEqual(p, 1.0, places=9)

    def test_welch_ttest_separated(self):
        a = pd.Series([0.01] * 10)
        b = pd.Series([0.05] * 10)
        t_stat, df, p = t.welch_ttest(a, b)
        self.assertLess(p, 1e-4)
        self.assertLess(t_stat, 0)

    def test_bh_fdr(self):
        p_values = [0.001, 0.02, 0.03, 0.9]
        q = t.bh_fdr(p_values)
        self.assertEqual(len(q), 4)
        self.assertEqual(q[0], 0.001)  # 最小 p：q=p
        self.assertEqual(q[3], 1.0)    # 最大 p：q=min(prev, p*m)=1.0
        self.assertTrue(all(value >= p - 1e-12 for value, p in zip(q, p_values)))
        self.assertIsNone(t.bh_fdr([None, 0.5])[0])
        self.assertEqual(t.bh_fdr([0.05, None, 0.01])[2], 0.01)

    def test_hash_series_canonical(self):
        frame = pd.DataFrame({
            "flag": pd.Series([True, False, pd.NA], dtype="object"),
            "value": pd.Series([1.5, None, 2.0], dtype="object"),
        })
        hashes = t.hash_series(frame, ["flag", "value"])
        self.assertEqual(len(hashes), 3)
        self.assertNotIn("<NA>", "|".join(str(h) for h in hashes))
        # bool True -> "1"，float -> %.10g，缺失 -> ""
        self.assertEqual(
            t.hash_series(pd.DataFrame({"f": [True]}), ["f"]).iloc[0],
            t.hash_series(pd.DataFrame({"f": ["1"]}), ["f"]).iloc[0],
        )


class TestContract(unittest.TestCase):
    def test_contract_structure(self):
        self.assertEqual(CONTRACT["schema_version"], 1)
        self.assertEqual(CONTRACT["mode"], "theme_joint_diagnosis_v1_report")
        self.assertEqual([f["name"] for f in CONTRACT["features"]][:4],
                         ["theme_leader", "theme_diffusion_ge3",
                          "max_is_top3_u_member", "height_gap"])
        self.assertEqual([h["id"] for h in CONTRACT["hypotheses"]],
                         ["H1", "H2", "H3", "H4"])
        self.assertEqual(CONTRACT["fdr"]["method"], "benjamini_hochberg")
        for key in ("v2_candidates_sha256", "v14_pool_survey_sha256"):
            self.assertRegex(CONTRACT["frozen_binding"][key],
                             r"^[0-9a-f]{64}$")
        tests_spec = CONTRACT["outputs"]["hypothesis_tests.csv.gz"]
        self.assertEqual(tests_spec["business_keys"],
                         ["layer", "hypothesis", "semantics"])


class TestSample(unittest.TestCase):
    def test_layer_samples_semantics(self):
        v2, pool = synthetic_inputs()
        primary = t.build_layer_samples(pool, v2, CONTRACT, "theme_missing_split")
        raw = t.build_layer_samples(pool, v2, CONTRACT, "v2_raw")
        for layer in ("L1", "L2", "L3"):
            self.assertGreater(len(primary[layer]), 0)
            self.assertEqual(len(primary[layer]), len(raw[layer]))
        # 无题材数据行（max_u_member_count=""）：主口径缺失、raw 口径 False
        p1 = primary["L2"]
        raw1 = raw["L2"]
        miss_rows = p1["max_u_member_count"].isna()
        self.assertGreater(int(miss_rows.sum()), 0)
        self.assertTrue((raw1.loc[miss_rows, "theme_leader"].eq(False)).all())
        self.assertTrue(p1.loc[miss_rows, "theme_leader"].isna().all())

    def test_theme_missing_mask(self):
        frame = pd.DataFrame({"max_u_member_count": ["", "3.0", None]})
        mask = t.theme_missing_mask(frame)
        self.assertEqual(mask.tolist(), [True, False, True])


class TestDiagnosis(unittest.TestCase):
    def test_ic_sign_consistent(self):
        means = {"low": -0.02, "mid": None, "high": 0.03}
        self.assertTrue(t.ic_sign_consistent(
            0.05, "binary", means, True, "H3"))
        self.assertFalse(t.ic_sign_consistent(
            -0.05, "binary", means, True, "H3"))
        means_desc = {"low": 0.03, "mid": 0.01, "high": -0.01}
        self.assertTrue(t.ic_sign_consistent(
            -0.05, "desc", means_desc, False, "H4"))
        self.assertFalse(t.ic_sign_consistent(
            0.05, "desc", means_desc, False, "H4"))

    def test_build_all_end_to_end(self):
        v2, pool = synthetic_inputs()
        samples, sample_frame, diag, buckets, windows, tests, inter = (
            t.build_all(pool, v2, CONTRACT)
        )
        self.assertEqual(len(sample_frame), len(samples["L1"]) + len(samples["L2"])
                         + len(samples["L3"]))
        self.assertEqual(len(diag), len(CONTRACT["features"]) * 3)
        self.assertEqual(len(tests), 24)  # 12 主 + 12 敏感性
        self.assertEqual(
            tests["semantics"].value_counts().to_dict(),
            {"theme_missing_split": 12, "v2_raw": 12},
        )
        self.assertEqual(len(inter), 3 * 2 * 3)
        primary = tests[tests["semantics"] == "theme_missing_split"]
        for _, row in primary.iterrows():
            if row["gate_positive_signal"]:
                self.assertIsNotNone(row["fdr_q"])
                self.assertLess(row["p_value"], 0.05)
        # FDR q 单调性：q >= p 且按层/假设稳定
        self.assertTrue(all(
            row["fdr_q"] is None or row["fdr_q"] >= row["p_value"] - 1e-9
            for _, row in primary.iterrows()
        ))
        # 合成数据 top3 与收益正相关：L1 H3 主口径应出现方向证据
        l1_h3 = primary[(primary["layer"] == "L1")
                        & (primary["hypothesis"] == "H3")].iloc[0]
        self.assertGreater(l1_h3["diff"], 0)
        self.assertLess(l1_h3["p_value"], 0.05)


if __name__ == "__main__":
    unittest.main()
