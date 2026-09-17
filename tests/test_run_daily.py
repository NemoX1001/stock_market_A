"""run_daily 交易日解析（方案 B：无日期自动推断最近已收盘交易日）离线测试。

不连库、不联网：resolve_target_date 的 pro_factory 注入假 pro，
latest_open_trade_date 用 unittest.mock 打桩。
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")

import run_daily  # noqa: E402


class ResolveTargetDateTests(unittest.TestCase):
    def test_explicit_date_passthrough(self) -> None:
        self.assertEqual(run_daily.resolve_target_date("20260818"), "20260818")

    def test_explicit_invalid_date_raises(self) -> None:
        with self.assertRaises(ValueError):
            run_daily.resolve_target_date("2026-08-18")

    def test_no_date_uses_pro_factory_and_returns_inferred(self) -> None:
        class FakePro:
            pass

        created: list[FakePro] = []

        def factory() -> FakePro:
            pro = FakePro()
            created.append(pro)
            return pro

        with mock.patch(
            "runtime.latest_open_trade_date", return_value="20260818"
        ) as latest:
            result = run_daily.resolve_target_date(None, pro_factory=factory)
        self.assertEqual(result, "20260818")
        self.assertEqual(len(created), 1)
        latest.assert_called_once_with(created[0])

    def test_no_date_inference_failure_propagates(self) -> None:
        class FakePro:
            pass

        with mock.patch(
            "runtime.latest_open_trade_date",
            side_effect=RuntimeError("日历不可用"),
        ):
            with self.assertRaises(RuntimeError):
                run_daily.resolve_target_date(None, pro_factory=lambda: FakePro())


class SafetyGuardTests(unittest.TestCase):
    def test_database_target_must_match_url(self) -> None:
        engine = mock.Mock()
        engine.url.database = "stock_db"
        run_daily.require_matching_database(engine, "stock_db")
        with self.assertRaisesRegex(RuntimeError, "数据库目标不一致"):
            run_daily.require_matching_database(engine, "other_db")


class SmartTasksTests(unittest.TestCase):
    def test_close_tasks_include_fills_and_regime_tracker(self) -> None:
        tasks = run_daily.get_smart_tasks("20260819", "stock_db")
        scripts = [item[0] for item in tasks]
        self.assertIn("fill_s2_6_trades.py", scripts)
        self.assertIn("fill_m6_trades.py", scripts)
        self.assertIn("fill_s2_7_trades.py", scripts)
        self.assertIn("regime_forward_tracker.py", scripts)
        self.assertLess(
            scripts.index("fill_s2_6_trades.py"),
            scripts.index("regime_forward_tracker.py"),
        )
        self.assertLess(
            scripts.index("fill_m6_trades.py"),
            scripts.index("regime_forward_tracker.py"),
        )



class LimitDetailsFallbackTests(unittest.TestCase):
    def test_timeout_retries_local_only(self) -> None:
        timeout = run_daily.subprocess.TimeoutExpired(["python", "fetch"], 180)
        with mock.patch("run_daily.subprocess.run", side_effect=[timeout, None]) as run:
            self.assertTrue(run_daily.run_script(
                "fetch_limit_details.py", "涨停详情", True, ["20260916"]
            ))
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[0].kwargs["timeout"], 180)
        self.assertEqual(run.call_args_list[1].args[0][-1], "--local-only")
        self.assertEqual(run.call_args_list[1].kwargs["timeout"], 60)

    def test_local_fallback_failure_is_optional(self) -> None:
        timeout = run_daily.subprocess.TimeoutExpired(["python", "fetch"], 180)
        with mock.patch("run_daily.subprocess.run", side_effect=[timeout, timeout]):
            self.assertFalse(run_daily.run_script(
                "fetch_limit_details.py", "涨停详情", True, ["20260916"]
            ))


if __name__ == "__main__":
    unittest.main()
