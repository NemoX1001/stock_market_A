"""run_daily 交易日解析（方案 B：无日期自动推断最近已收盘交易日）离线测试。

不连库、不联网：resolve_target_date 的 pro_factory 注入假 pro，
latest_open_trade_date 用 unittest.mock 打桩。
"""
from __future__ import annotations

import os
import sys
import unittest
import tempfile
import json
import time
from types import SimpleNamespace
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")

import run_daily  # noqa: E402


class ManualEntryTests(unittest.TestCase):
    def test_manual_cli_routes_before_api_or_database(self):
        with mock.patch.object(sys, 'argv', ['run_daily.py', '20261027']), \
             mock.patch.object(run_daily, 'committed_child', return_value=False), \
             mock.patch.object(run_daily, 'dispatch_committed', return_value=2) as dispatch, \
             mock.patch.object(run_daily, 'resolve_target_date') as resolve:
            self.assertEqual(run_daily.main(), 2)
        self.assertEqual(dispatch.call_args.args[0].target_date, '20261027')
        resolve.assert_not_called()

    def test_inherited_parent_alone_cannot_bypass_isolation(self):
        with mock.patch.dict(os.environ, {'STOCK_PARENT_RUN_ID': 'a' * 32,
                                         'STOCK_RUN_LOCK_DIR': ''}):
            self.assertFalse(run_daily.committed_child())

    def test_only_recorded_snapshot_child_executes_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp).resolve()
            parent, commit = 'a' * 32, 'b' * 40
            snapshot = source / 'backups' / 'production_exec' / commit
            record = dict(run_id=parent, commit=commit, status='running',
                          source_root=str(source), execution_root=str(snapshot))
            directory = source / 'reports/runs'
            directory.mkdir(parents=True)
            path = directory / f'committed_{parent}.json'
            path.write_text(json.dumps(record))
            with mock.patch.dict(os.environ, {'STOCK_PARENT_RUN_ID': parent,
                    'STOCK_RUN_LOCK_DIR': str(source / 'backups/.run_locks')}), \
                 mock.patch.object(run_daily, 'BASE_DIR', str(snapshot)):
                self.assertTrue(run_daily.committed_child())
                record['status'] = 'success'
                path.write_text(json.dumps(record))
                self.assertFalse(run_daily.committed_child())
                path.write_text('broken')
                self.assertFalse(run_daily.committed_child())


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
        self.assertIn("run_strategy_daily_flow.py", scripts)
        self.assertIn("validate_daily_artifacts.py", scripts)
        self.assertLess(
            scripts.index("run_strategy_daily_flow.py"),
            scripts.index("validate_daily_artifacts.py"),
        )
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
        timeout = run_daily.subprocess.TimeoutExpired(["python", "fetch"], run_daily.LIMIT_DETAILS_TIMEOUT)
        with mock.patch("run_daily.subprocess.run", side_effect=[timeout, None]) as run:
            self.assertEqual(run_daily.run_script(
                "fetch_limit_details.py", "涨停详情", True, ["20260916"]
            ), "degraded")
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[0].kwargs["timeout"], run_daily.LIMIT_DETAILS_TIMEOUT)
        self.assertEqual(run.call_args_list[1].args[0][-1], "--local-only")
        self.assertEqual(run.call_args_list[1].kwargs["timeout"], run_daily.LIMIT_DETAILS_LOCAL_TIMEOUT)

    def test_local_fallback_failure_is_optional(self) -> None:
        timeout = run_daily.subprocess.TimeoutExpired(["python", "fetch"], run_daily.LIMIT_DETAILS_TIMEOUT)
        with mock.patch("run_daily.subprocess.run", side_effect=[timeout, timeout]):
            self.assertFalse(run_daily.run_script(
                "fetch_limit_details.py", "涨停详情", True, ["20260916"]
            ))



class DailyGuardTests(unittest.TestCase):
    def test_same_day_lock_rejects_second_process_and_releases(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with run_daily.daily_run_lock("20260916", "stock_db", directory):
                with self.assertRaisesRegex(RuntimeError, "拒绝并发执行"):
                    with run_daily.daily_run_lock("20260916", "stock_db", directory):
                        pass
                with run_daily.daily_run_lock("20260916", "other_db", directory):
                    pass
            with run_daily.daily_run_lock("20260916", "stock_db", directory):
                pass

    def test_missing_sources_names(self) -> None:
        with mock.patch("daily_four_sources.source_published",
                        side_effect=[True, False, True, False]):
            self.assertEqual(
                run_daily.missing_four_sources(mock.Mock(), "20260916"),
                ["kpl_list", "stk_auction"],
            )

    def _execute(self, missing, result=True, source_ok=True, skip=True):
        engine = mock.MagicMock()
        engine.url.database = "stock_db"
        args = SimpleNamespace(database="stock_db", skip_four_sources=skip,
                               auto_commit_running_records=False)
        with mock.patch("runtime.get_engine", return_value=engine), \
             mock.patch("runtime.latest_stored_trade_date", return_value="20260916"), \
             mock.patch("business_rules.require_previous_partition"), \
             mock.patch.object(run_daily, "get_smart_tasks",
                               return_value=[("optional.py", "可选步骤", True, [])]), \
             mock.patch.object(run_daily, "missing_four_sources",
                               side_effect=missing), \
             mock.patch.object(run_daily, "run_four_sources_step",
                               return_value=source_ok), \
             mock.patch.object(run_daily, "run_script", return_value=result) as run:
            code = run_daily.execute_daily_pipeline(args, "20260916", time.time())
        return code, run

    def test_kpl_gap_keeps_preview_path_but_reports_partial(self) -> None:
        code, run = self._execute([["kpl_list"]])
        self.assertEqual(code, 2)
        run.assert_called_once()

    def test_clean_run_returns_zero(self) -> None:
        code, run = self._execute([[]])
        self.assertEqual(code, 0)
        run.assert_called_once()

    def test_failed_publication_still_runs_core_and_reports_partial(self) -> None:
        code, run = self._execute([[], ["kpl_list"]], source_ok=False, skip=False)
        self.assertEqual(code, 2)
        run.assert_called_once()

    def test_optional_failure_reports_partial(self) -> None:
        code, run = self._execute([[]], result=False)
        self.assertEqual(code, 2)
        run.assert_called_once()

    def test_degraded_optional_step_reports_partial(self) -> None:
        code, run = self._execute([[]], result="degraded")
        self.assertEqual(code, 2)
        run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
