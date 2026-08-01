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

from probe_limit_event_sources import (  # noqa: E402
    ApiReader,
    build_call_plan,
    checked_ratio,
    fetch_concept_pages,
    require_unit_checks,
    validate_parameters,
    validate_partition,
)


CONCEPT_COLUMNS = [
    "ts_code", "name", "con_name", "con_code", "trade_date", "desc", "hot_num",
]


def concept_frame(start: int, count: int) -> pd.DataFrame:
    return pd.DataFrame([
        {
            "ts_code": f"{index // 100:06d}.KP",
            "name": "测试题材",
            "con_name": f"测试{index}",
            "con_code": f"{index:06d}.SZ",
            "trade_date": "20260728",
            "desc": "测试",
            "hot_num": index,
        }
        for index in range(start, start + count)
    ], columns=CONCEPT_COLUMNS)


class FakeConceptPro:
    def __init__(self, pages: dict[int, pd.DataFrame]):
        self.pages = pages

    def kpl_concept_cons(self, *, trade_date, limit, offset):
        self.last_parameters = (trade_date, limit, offset)
        return self.pages.get(offset, pd.DataFrame(columns=CONCEPT_COLUMNS))


class LimitEventSourceProbeTests(unittest.TestCase):
    def reader(self) -> ApiReader:
        return ApiReader(
            minimum_interval=0, max_attempts=1, sleep=lambda _: None,
            monotonic=lambda: 0,
        )

    def test_paginated_concepts_stop_on_short_page(self):
        pro = FakeConceptPro({0: concept_frame(0, 3), 3: concept_frame(3, 2)})
        frame, summaries = fetch_concept_pages(
            pro, self.reader(), "20260728", page_size=3, max_pages=5
        )
        self.assertEqual(len(frame), 5)
        self.assertEqual([row["rows"] for row in summaries], [3, 2])
        self.assertTrue(summaries[-1]["complete"])

    def test_paginated_concepts_reject_overlap(self):
        pro = FakeConceptPro({0: concept_frame(0, 3), 3: concept_frame(2, 2)})
        with self.assertRaisesRegex(RuntimeError, "分页不可靠"):
            fetch_concept_pages(
                pro, self.reader(), "20260728", page_size=3, max_pages=5
            )

    def test_partition_rejects_wrong_date(self):
        frame = concept_frame(0, 1)
        frame.loc[0, "trade_date"] = "20260727"
        with self.assertRaisesRegex(RuntimeError, "返回了其他日期"):
            validate_partition(
                frame, endpoint="kpl_concept_cons", trade_date="20260728",
                allow_empty=False,
            )

    def test_partition_rejects_duplicate_business_key(self):
        frame = pd.concat([concept_frame(0, 1), concept_frame(0, 1)])
        with self.assertRaisesRegex(RuntimeError, "重复业务键"):
            validate_partition(
                frame, endpoint="kpl_concept_cons", trade_date="20260728",
                allow_empty=False,
            )

    def test_checked_ratio_accepts_exact_unit_conversion(self):
        result = checked_ratio(
            "test", pd.Series([1000.0] * 10), pd.Series([1000.0] * 10)
        )
        self.assertTrue(result["passed"])
        self.assertEqual(result["median"], 1.0)

    def test_failed_unit_check_stops_probe(self):
        with self.assertRaisesRegex(RuntimeError, "amount_yuan"):
            require_unit_checks([
                {"name": "amount_yuan", "passed": False},
                {"name": "observation_only", "passed": None},
            ])

    def test_api_reader_request_budget_is_a_hard_retry_limit(self):
        calls = 0

        def always_fails():
            nonlocal calls
            calls += 1
            raise ConnectionError("temporary")

        reader = ApiReader(
            minimum_interval=0,
            max_attempts=3,
            max_requests=1,
            sleep=lambda _: None,
            monotonic=lambda: 0,
        )
        with self.assertRaisesRegex(RuntimeError, "请求预算已耗尽: 1/1"):
            reader.call("budget-test", always_fails)
        self.assertEqual(calls, 1)
        self.assertEqual(reader.request_count, 1)

    def test_call_plan_uses_source_specific_start_dates(self):
        plan = build_call_plan(
            ["20180102", "20191128", "20241014", "20250116"],
            concept_pages_at_probe=5,
            sample_rows={
                "kpl_list": 10, "limit_list_d": 20,
                "kpl_concept_cons": 30, "stk_auction": 40,
            },
            requests_per_minute=120,
            daily_request_budget=10000,
        )
        self.assertEqual(plan["endpoints"]["kpl_list"]["trade_dates"], 4)
        self.assertEqual(plan["endpoints"]["limit_list_d"]["trade_dates"], 3)
        self.assertEqual(plan["endpoints"]["kpl_concept_cons"]["trade_dates"], 2)
        self.assertEqual(plan["endpoints"]["stk_auction"]["trade_dates"], 1)

    def test_parameters_reject_unsafe_values(self):
        validate_parameters(
            page_size=3000, max_pages=50, requests_per_minute=120,
            daily_request_budget=10000, max_attempts=3,
        )
        for override in ({"page_size": 3001}, {"requests_per_minute": 201}):
            values = {
                "page_size": 3000, "max_pages": 50,
                "requests_per_minute": 120, "daily_request_budget": 10000,
                "max_attempts": 3,
            }
            values.update(override)
            with self.assertRaises(ValueError):
                validate_parameters(**values)


if __name__ == "__main__":
    unittest.main()
