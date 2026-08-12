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

from feature_diagnosis import (  # noqa: E402
    bucket_table,
    build_calendar,
    diagnose_all,
    diagnose_feature,
    eligible_frame,
    missing_rate,
    pearson_ic,
    spearman_ic,
    z_score,
)
from runtime import PROJECT_ROOT as RUNTIME_ROOT  # noqa: E402

CONTRACT = json.loads(
    (RUNTIME_ROOT / "schemas" / "feature_diagnosis_v1_4.json").read_text(
        encoding="utf-8"
    )
)
FEATURES = [meta["name"] for meta in CONTRACT["features"]]


def calendar_days(n: int, start: str = "20250101") -> list[str]:
    base = datetime.strptime(start, "%Y%m%d")
    return [(base + timedelta(days=i)).strftime("%Y%m%d") for i in range(n)]


def make_pool(days: int = 250, seed: int = 20260811) -> pd.DataFrame:
    """合成 pool：1 只/日，mother_net_return 均匀分布；amount_yi 与收益强相关。"""
    rng = random.Random(seed)
    dates = calendar_days(days)
    rows = []
    for i, date in enumerate(dates):
        ret = rng.uniform(-0.05, 0.08)
        strong = ret * 10.0 + rng.uniform(-0.005, 0.005)
        row = {
            "trade_date": date,
            "ts_code": f"600{i:03d}.SH",
            "excluded": "False",
            "mother_net_return": f"{ret:.6f}",
            "amount_yi": f"{strong:.6f}",
        }
        for feature in FEATURES:
            if feature == "amount_yi":
                continue
            if feature == "max_is_top3_u_member":
                row[feature] = "True" if i % 2 == 0 else "False"
            elif feature in ("d1_gap_pct", "d1_auction_amount") and i % 17 == 0:
                row[feature] = ""  # 稀疏缺失
            elif feature == "ll_first_time" and i % 23 == 0:
                row[feature] = ""  # 稀疏缺失
            else:
                row[feature] = f"{rng.uniform(0.0, 1.0):.6f}"
        rows.append(row)
    return pd.DataFrame(rows)


class IcTests(unittest.TestCase):
    def test_spearman_perfect_monotone(self):
        x = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0])
        y = pd.Series([0.1, 0.2, 0.3, 0.4, 0.5])
        self.assertAlmostEqual(spearman_ic(x, y), 1.0, places=6)
        self.assertAlmostEqual(spearman_ic(x, -y), -1.0, places=6)

    def test_spearman_rank_not_linear(self):
        x = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0])
        y = pd.Series([1.0, 10.0, 100.0, 1000.0, 10000.0])
        self.assertAlmostEqual(spearman_ic(x, y), 1.0, places=6)

    def test_constant_or_too_small_returns_none(self):
        self.assertIsNone(spearman_ic(
            pd.Series([1.0, 1.0, 1.0, 1.0]), pd.Series([1.0, 2.0, 3.0, 4.0])
        ))
        self.assertIsNone(spearman_ic(pd.Series([1.0, 2.0]), pd.Series([1.0, 2.0])))

    def test_missing_pair_dropped(self):
        x = pd.Series([1.0, 2.0, None, 4.0, 5.0])
        y = pd.Series([0.1, 0.2, 0.3, None, 0.5])
        self.assertAlmostEqual(spearman_ic(x, y), 1.0, places=6)

    def test_pearson_basic(self):
        x = pd.Series([1.0, 2.0, 3.0, 4.0])
        y = pd.Series([2.0, 4.0, 6.0, 8.0])
        self.assertAlmostEqual(pearson_ic(x, y), 1.0, places=6)

    def test_z_score(self):
        self.assertAlmostEqual(z_score(0.1, 100), 0.1 * math.sqrt(97), places=6)
        self.assertIsNone(z_score(0.1, 3))
        self.assertIsNone(z_score(None, 100))

    def test_missing_rate(self):
        series = pd.Series([1.0, None, "", 3.0])
        self.assertAlmostEqual(missing_rate(series), 0.5, places=6)
        self.assertEqual(missing_rate(pd.Series([], dtype=float)), 1.0)


class BucketTests(unittest.TestCase):
    def setUp(self):
        self.pool = make_pool(days=250)

    def test_strong_feature_ascending(self):
        buckets, direction, means = bucket_table(
            self.pool, "amount_yi", n_buckets=3, min_n_per_bucket=10
        )
        self.assertEqual(direction, "asc")
        # amount_yi 无缺失 → 只有 t1/t2/t3 三档
        self.assertEqual([b["bucket"] for b in buckets], ["t1", "t2", "t3"])
        self.assertLess(means["low"], means["mid"])
        self.assertLess(means["mid"], means["high"])
        self.assertIsNone(means["missing"])

    def test_noise_feature_flat_or_insufficient(self):
        buckets, direction, _ = bucket_table(
            self.pool, "concept_count", n_buckets=3, min_n_per_bucket=10
        )
        self.assertEqual([b["bucket"] for b in buckets], ["t1", "t2", "t3"])
        self.assertIn(direction, {"asc", "desc", "flat", "inverted_u", "u"})

    def test_bool_feature_binary(self):
        buckets, direction, means = bucket_table(
            self.pool, "max_is_top3_u_member",
            n_buckets=3, min_n_per_bucket=10, is_bool=True,
        )
        self.assertEqual(direction, "binary")
        # 合成 bool 特征无缺失 → 只有 0/1 两档
        self.assertEqual([b["bucket"] for b in buckets], ["0", "1"])
        self.assertIn("low", means)
        self.assertIn("high", means)

    def test_insufficient_when_too_few(self):
        small = self.pool.head(20).copy()
        buckets, direction, _ = bucket_table(
            small, "amount_yi", n_buckets=3, min_n_per_bucket=10
        )
        self.assertEqual(buckets, [])
        self.assertEqual(direction, "insufficient")


class DiagnoseTests(unittest.TestCase):
    def setUp(self):
        self.pool = make_pool(days=250)
        self.contract = CONTRACT

    def test_strong_feature_reaches_level_a(self):
        meta = {"name": "amount_yi", "group": "fund",
                "decision_time": "post_close"}
        row = diagnose_feature(
            self.pool, meta, self.contract["window"],
            self.contract["buckets"], self.contract["decision_rules"],
            build_calendar(self.pool),
        )
        self.assertEqual(row["level"], "a")
        self.assertTrue(row["direction_consistent"])
        self.assertGreaterEqual(row["window_valid"], 10)
        self.assertGreaterEqual(row["window_same_sign_ratio"], 0.6)
        self.assertGreaterEqual(abs(row["z"]), 2.0)

    def test_noise_feature_level_none(self):
        meta = {"name": "concept_count", "group": "concept",
                "decision_time": "post_close"}
        row = diagnose_feature(
            self.pool, meta, self.contract["window"],
            self.contract["buckets"], self.contract["decision_rules"],
            build_calendar(self.pool),
        )
        self.assertIn(row["level"], {"b", "none"})

    def test_diagnose_all_24_features(self):
        ic, buckets, windows = diagnose_all(self.pool, self.contract)
        self.assertEqual(len(ic), 24)
        self.assertEqual(ic["feature"].tolist(), FEATURES)
        self.assertEqual(ic["level"].value_counts().sum(), 24)
        # 每特征 2–4 档（无缺失 3 档 / 有缺失 4 档 / bool 2 档），业务键唯一
        per_feature = buckets.groupby("feature")["bucket"].apply(
            lambda s: len(set(s.tolist()))
        )
        self.assertTrue(per_feature.between(2, 4).all())
        self.assertEqual(len(buckets), int(per_feature.sum()))
        self.assertEqual(
            buckets.groupby(["feature", "bucket"]).size().max(), 1
        )
        self.assertGreater(len(windows), 0)
        self.assertEqual(
            windows.groupby(["feature", "window_id"]).size().max(), 1
        )
        # total_score 为现状基准，标记 baseline_only，不参与重构候选
        self.assertEqual(ic.loc[ic["feature"] == "total_score",
                                "baseline_only"].iloc[0], True)

    def test_eligible_filter(self):
        pool = self.pool.copy()
        pool.loc[0, "excluded"] = "True"
        eligible = eligible_frame(pool)
        self.assertEqual(len(eligible), len(pool) - 1)


if __name__ == "__main__":
    unittest.main()
