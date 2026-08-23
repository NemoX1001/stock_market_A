"""trend_main_wave_fundamental_precheck 纯函数离线测试（不连库、不发请求）。

覆盖：资源行业判定、财报新鲜度、fina 点对点右表整理、fut 宽表、点对点
merge_asof、旗标派生、flag 分表、summary 汇总。
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")

from trend_main_wave_fundamental_precheck import (  # noqa: E402
    add_flags,
    age_days,
    build_flag_table,
    build_fut_wide,
    build_summary,
    is_resource_industry,
    merge_fina_asof,
    merge_fut_asof,
    prepare_fina,
)


class IsResourceIndustryTest(unittest.TestCase):
    def test_resource(self):
        self.assertTrue(is_resource_industry("黄金"))
        self.assertTrue(is_resource_industry("煤炭开采"))

    def test_non_resource(self):
        self.assertFalse(is_resource_industry("白酒"))
        self.assertFalse(is_resource_industry(""))

    def test_none(self):
        self.assertFalse(is_resource_industry(None))


class AgeDaysTest(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(age_days("20200331", "20200110"), 81)

    def test_missing(self):
        self.assertIsNone(age_days("20200331", None))
        self.assertIsNone(age_days("20200331", float("nan")))

    def test_int_ann(self):
        self.assertEqual(age_days("20200331", 20200110), 81)


class PrepareFinaTest(unittest.TestCase):
    def test_prepare(self):
        fina = pd.DataFrame({
            "ts_code": ["A", "A", "B"],
            "ann_date": ["20200420", "20200110", None],
            "end_date": ["20200331", "20191231", "20191231"],
            "netprofit_yoy": [10.0, 5.0, 3.0],
            "tr_yoy": [8.0, 4.0, 2.0],
            "roe": [12.0, 11.0, 9.0],
        })
        out = prepare_fina(fina)
        self.assertEqual(len(out), 2)
        self.assertTrue(pd.api.types.is_numeric_dtype(out["ann_date"]))
        self.assertEqual(list(out["ts_code"]), ["A", "A"])

    def test_dedup_same_ann(self):
        fina = pd.DataFrame({
            "ts_code": ["A", "A"],
            "ann_date": ["20200420", "20200420"],
            "end_date": ["20200331", "20200331"],
            "netprofit_yoy": [10.0, 12.0],
            "tr_yoy": [8.0, 9.0],
            "roe": [11.0, 13.0],
        })
        out = prepare_fina(fina)
        self.assertEqual(len(out), 1)
        self.assertEqual(out.iloc[0]["netprofit_yoy"], 12.0)


class BuildFutWideTest(unittest.TestCase):
    def test_wide(self):
        n = 100
        base = pd.DataFrame({
            "ts_code": ["AU.SHF"] * n + ["CU.SHF"] * n,
            "trade_date": list(range(1, n + 1)) * 2,
            "close": [float(i) for i in range(1, n + 1)] * 2,
        })
        wide = build_fut_wide(base)
        self.assertEqual(len(wide), n)
        self.assertTrue({"au_ret20", "au_ret60", "au_ma60_up",
                         "cu_ret20", "cu_ret60", "cu_ma60_up"}.issubset(set(wide.columns)))
        # 前 59 日 MA60 未成，ma60_up 为 NaN
        self.assertTrue(pd.isna(wide.loc[wide["trade_date"] == 59, "au_ma60_up"].iloc[0]))
        # 第 60 日 close=60 > mean(1..60)=30.5 → 1.0
        self.assertEqual(wide.loc[wide["trade_date"] == 60, "au_ma60_up"].iloc[0], 1.0)
        # ret20 在 trade_date=21 时 = 21/1 - 1 = 20
        self.assertAlmostEqual(
            wide.loc[wide["trade_date"] == 21, "au_ret20"].iloc[0], 20.0, places=6)

    def test_empty(self):
        wide = build_fut_wide(pd.DataFrame())
        self.assertEqual(list(wide.columns), ["trade_date"])


class MergeFinaAsofTest(unittest.TestCase):
    def test_backward(self):
        anchors = pd.DataFrame({
            "ts_code": ["A", "A", "A", "B"],
            "t0_int": [20200315, 20200115, 20200420, 20200315],
        })
        fina = prepare_fina(pd.DataFrame({
            "ts_code": ["A", "A", "A"],
            "ann_date": ["20200110", "20200420", "20200820"],
            "end_date": ["20191231", "20200331", "20200630"],
            "netprofit_yoy": [5.0, 10.0, 20.0],
            "tr_yoy": [4.0, 8.0, 12.0],
            "roe": [11.0, 12.0, 13.0],
        }))
        merged = merge_fina_asof(anchors, fina)
        by_key = {(r.ts_code, r.t0_int): r for r in merged.itertuples()}
        self.assertEqual(by_key[("A", 20200315)].netprofit_yoy, 5.0)   # -> 20200110
        self.assertEqual(by_key[("A", 20200115)].netprofit_yoy, 5.0)   # -> 20200110
        self.assertEqual(by_key[("A", 20200420)].netprofit_yoy, 10.0)  # 精确匹配
        self.assertTrue(pd.isna(by_key[("B", 20200315)].netprofit_yoy))  # B 无财报


class MergeFutAsofTest(unittest.TestCase):
    def test_backward(self):
        anchors = pd.DataFrame({"t0_int": [20200115, 20200105]})
        wide = pd.DataFrame({
            "trade_date": [20200110, 20200120],
            "au_ret20": [0.1, 0.2], "au_ret60": [0.3, 0.4], "au_ma60_up": [1.0, 1.0],
            "cu_ret20": [-0.1, 0.0], "cu_ret60": [0.0, 0.1], "cu_ma60_up": [0.0, 1.0],
        })
        merged = merge_fut_asof(anchors, wide)
        by_key = {r.t0_int: r for r in merged.itertuples()}
        self.assertEqual(by_key[20200115].au_ret20, 0.1)  # 20200115 -> 20200110
        self.assertTrue(pd.isna(by_key[20200105].au_ret20))  # 20200105 之前无 bar


class AddFlagsTest(unittest.TestCase):
    def test_flags(self):
        features = pd.DataFrame({
            "industry": ["黄金", "白酒"],
            "au_ma60_up": [1.0, 0.0],
            "cu_ma60_up": [0.0, 1.0],
        })
        out = add_flags(features)
        self.assertEqual(list(out["is_resource"]), [1, 0])
        self.assertEqual(list(out["commodity_up"]), [1, 1])
        self.assertEqual(list(out["resource_commodity_up"]), [1, 0])


class BuildFlagTableTest(unittest.TestCase):
    def test_table(self):
        df = pd.DataFrame({
            "label": ["true", "false", "true", "true"],
            "is_resource": [1, 0, 1, 0],
        })
        rows = build_flag_table(df, "is_resource")
        self.assertEqual(len(rows), 2)
        by_value = {r["value"]: r for r in rows}
        self.assertEqual(by_value[1]["n"], 2)
        self.assertEqual(by_value[1]["n_true"], 2)


class BuildSummaryTest(unittest.TestCase):
    def test_smoke(self):
        features = pd.DataFrame({
            "ts_code": ["A", "B", "C", "D"],
            "t0": ["20190301", "20190401", "20190501", "20190601"],
            "label": ["true", "false", "true", "false"],
            "amount_ma20_yi": [3.0, 6.0, 1.0, 4.0],
            "industry": ["黄金", "白酒", "铅锌", "水泥"],
            "fwd_ret_60": [0.5, -0.1, 0.2, -0.3],
            "fund_netprofit_yoy": [10.0, 20.0, 30.0, 40.0],
            "is_resource": [1, 0, 1, 0],
        })
        summary = build_summary(
            features, ["P1"], ["fund_netprofit_yoy"], ["is_resource"],
            {"n": 4},
        )
        pool = summary["pools"]["P1"]
        self.assertEqual(pool["n_anchors"], 3)  # A(3亿), B(6亿), D(4亿) 均 >=2亿
        self.assertIn("fund_netprofit_yoy", pool["buckets"])
        self.assertIn("is_resource", pool["flags"])


if __name__ == "__main__":
    unittest.main()
