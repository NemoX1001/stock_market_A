"""crossval_kpl_substitute --theme-sub 候选级对拍纯函数离线测试（不连库）。

覆盖：theme_concept_frame 从 raw_kpl_list 帧重建概念层（仅 tag=涨停、
theme 多值拆分、hot_num=0），以及重建后的概念层指标语义
（u_member_count / u_market_share，与策略 concept_day_metrics 同源）。
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from crossval_kpl_substitute import (  # noqa: E402
    THEME_CONCEPT_COLUMNS,
    theme_concept_frame,
)
from kpl_concept_research import concept_day_metrics, stock_event_day  # noqa: E402


def sample_event_frame() -> pd.DataFrame:
    return pd.DataFrame({
        "trade_date": ["20241014"] * 6,
        "ts_code": ["000001.SZ", "000002.SZ", "000003.SZ",
                    "000004.SZ", "000005.SZ", "000006.SZ"],
        "tag": ["涨停", "涨停", "涨停", "涨停", "炸板", "涨停"],
        "lu_time": ["093000"] * 6,
        "bid_amount": [1.0] * 6,
        "status": ["首板", "2连板", "首板", "首板", "炸板", "首板"],
        "limit_order": [0] * 6,
        "lu_limit_order": [0] * 6,
        "theme": ["算力；芯片", "算力", "芯片", None, "算力", "算力；算力"],
    })


class ThemeConceptFrameTest(unittest.TestCase):
    def test_members_split_and_exclusions(self):
        frame = theme_concept_frame(sample_event_frame())
        # 成员：A(算力,芯片) B(算力) C(芯片) F(算力) 共 5 行；
        # D(theme=None) 与 E(炸板) 不入成员；F 重复题材去重后只计 1 行。
        self.assertEqual(len(frame), 5)
        pairs = set(zip(frame["ts_code"], frame["con_code"]))
        self.assertEqual(pairs, {
            ("算力", "000001.SZ"), ("芯片", "000001.SZ"),
            ("算力", "000002.SZ"), ("芯片", "000003.SZ"),
            ("算力", "000006.SZ"),
        })
        self.assertEqual(set(frame["hot_num"]), {0})
        self.assertEqual(set(frame["con_code"]), {
            "000001.SZ", "000002.SZ", "000003.SZ", "000006.SZ"})

    def test_columns(self):
        frame = theme_concept_frame(sample_event_frame())
        self.assertEqual(list(frame.columns), list(THEME_CONCEPT_COLUMNS))

    def test_no_up_rows_empty(self):
        frame = theme_concept_frame(pd.DataFrame({
            "trade_date": ["20241014"], "ts_code": ["000001.SZ"],
            "tag": ["跌停"], "theme": ["算力"],
        }))
        self.assertTrue(frame.empty)
        self.assertEqual(list(frame.columns), list(THEME_CONCEPT_COLUMNS))

    def test_empty_input(self):
        frame = theme_concept_frame(pd.DataFrame())
        self.assertTrue(frame.empty)


class ThemeConceptMetricsTest(unittest.TestCase):
    def test_u_member_count_and_share(self):
        events = sample_event_frame()
        theme_frame = theme_concept_frame(events)
        stock_day = stock_event_day(events)
        metrics = concept_day_metrics(theme_frame, stock_day)
        got = metrics.set_index("concept_code")["u_member_count"].to_dict()
        # 涨停 4 只（000001/000002/000003/000004，000006 也算涨停）
        # 市场涨停数 = 5（000001-000004 + 000006）
        self.assertEqual(got, {"算力": 3, "芯片": 2})
        share = metrics.set_index("concept_code")["u_market_share"].to_dict()
        self.assertEqual(share["算力"], round(3 / 5, 6))
        self.assertEqual(share["芯片"], round(2 / 5, 6))


if __name__ == "__main__":
    unittest.main()
