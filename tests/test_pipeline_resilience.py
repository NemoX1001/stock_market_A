from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
os.environ.setdefault(
    "STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test",
)

import daily_four_sources
import git_repro
import pipeline_run
import recover_daily_sources
import run_daily


class GitReproTests(unittest.TestCase):
    def _run_result(self, stdout):
        return SimpleNamespace(stdout=stdout)

    def test_only_explicit_runtime_file_is_ignored(self):
        results = [
            self._run_result("abc123\n"),
            self._run_result(" M m6/daily_log.csv\n"),
        ]
        with mock.patch.dict(
            os.environ,
            {git_repro.ALLOWED_DIRTY_ENV: "m6/daily_log.csv"},
        ), mock.patch.object(
            git_repro.subprocess, "run", side_effect=results,
        ):
            self.assertEqual(
                git_repro.git_state(ROOT), ("abc123", False),
            )

    def test_code_change_still_marks_tree_dirty(self):
        results = [
            self._run_result("abc123\n"),
            self._run_result(
                " M m6/daily_log.csv\n M scripts/export_report.py\n"
            ),
        ]
        with mock.patch.dict(
            os.environ,
            {git_repro.ALLOWED_DIRTY_ENV: "m6/daily_log.csv"},
        ), mock.patch.object(
            git_repro.subprocess, "run", side_effect=results,
        ):
            self.assertEqual(
                git_repro.git_state(ROOT), ("abc123", True),
            )


class RunJournalTests(unittest.TestCase):
    def test_manifest_is_atomic_and_finalized(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            pipeline_run, "working_tree_fingerprint",
            return_value={"commit": "abc", "dirty_paths": [],
                          "diff_sha256": "0" * 64},
        ):
            journal = pipeline_run.RunJournal(
                Path(tmp), "20260923", "stock_db",
            )
            journal.record_source({
                "source": "kpl_list", "status": "failed",
                "detail": "empty",
            })
            timer = journal.time_step("report")
            started = json.loads(journal.path.read_text(encoding="utf-8"))
            self.assertEqual(started["active_step"]["name"], "report")
            self.assertEqual(started["pid"], os.getpid())
            timer.finish("success")
            journal.finalize("partial", ["kpl_list"])
            payload = json.loads(journal.path.read_text(encoding="utf-8"))
            self.assertEqual(payload["status"], "partial")
            self.assertEqual(payload["missing_sources"], ["kpl_list"])
            self.assertEqual(payload["steps"][0]["name"], "report")
            self.assertFalse(journal.path.with_suffix(".tmp").exists())
            self.assertIsNone(payload["active_step"])

    def test_recovery_failure_leaves_evidence_not_running(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            recover_daily_sources, "PROJECT_ROOT", Path(tmp),
        ), mock.patch.object(pipeline_run, "working_tree_fingerprint", return_value={}), \
             mock.patch.object(recover_daily_sources, "engine_for_database", return_value=object()), \
             mock.patch.object(recover_daily_sources, "missing_daily_sources", return_value=[]), \
             mock.patch.object(recover_daily_sources, "rebuild_artifacts", side_effect=RuntimeError("report failed")):
            with self.assertRaises(RuntimeError):
                recover_daily_sources.recover("20260923", "stock_db", 0, 0)
            payload = json.loads(next((Path(tmp)/"reports"/"runs").glob("*.json")).read_text())
            self.assertEqual(payload["kind"], "source_recovery")
            self.assertEqual(payload["status"], "failed")
            self.assertEqual(payload["artifacts_status"], "unverified")
            self.assertIsNotNone(payload["finished_at"])

    def test_successful_recovery_has_separate_record(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            recover_daily_sources, "PROJECT_ROOT", Path(tmp),
        ), mock.patch.object(pipeline_run, "working_tree_fingerprint", return_value={}), \
             mock.patch.object(recover_daily_sources, "engine_for_database", return_value=object()), \
             mock.patch.object(recover_daily_sources, "missing_daily_sources", return_value=[]), \
             mock.patch.object(recover_daily_sources, "rebuild_artifacts"):
            runs = Path(tmp)/"reports"/"runs"
            runs.mkdir(parents=True)
            old = runs/"daily_20260923_old.json"
            old.write_text('{"status":"failed"}')
            self.assertEqual(recover_daily_sources.recover("20260923", "stock_db", 0, 0), 0)
            paths = [p for p in runs.glob("*.json") if p != old]
            payload = json.loads(paths[0].read_text())
            self.assertEqual(payload["related_runs"], [old.name])
            self.assertEqual(payload["artifacts_status"], "validated")
            self.assertEqual(json.loads(old.read_text())["status"], "failed")


class SourceRetryTests(unittest.TestCase):
    def test_kpl_failure_retries_and_recovers(self):
        attempts = {"kpl_list": 0}

        def fake_chain(spec, *args):
            source = spec["source"]
            if source == "kpl_list":
                attempts[source] += 1
                if attempts[source] == 1:
                    return {"source": source, "status": "failed",
                            "detail": "empty"}
            return {"source": source, "status": "ok", "detail": "ok"}

        sleep = mock.Mock()
        with mock.patch.object(
            daily_four_sources, "run_source_chain",
            side_effect=fake_chain,
        ):
            result = daily_four_sources.run_four_sources(
                "20260923", engine=object(), kpl_retries=2,
                retry_delay_seconds=5, sleep=sleep,
            )
        kpl = next(x for x in result if x["source"] == "kpl_list")
        self.assertEqual(kpl["status"], "ok")
        self.assertEqual(attempts["kpl_list"], 2)
        sleep.assert_called_once_with(5)

    def test_recovery_does_not_rebuild_while_hard_source_missing(self):
        engine = object()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            recover_daily_sources, "PROJECT_ROOT", Path(tmp),
        ), mock.patch.object(
            pipeline_run, "working_tree_fingerprint", return_value={},
        ), mock.patch.object(
            recover_daily_sources, "engine_for_database",
            return_value=engine,
        ), mock.patch.object(
            recover_daily_sources, "missing_daily_sources",
            side_effect=[["limit_list_d"], ["limit_list_d"]],
        ), mock.patch.object(
            recover_daily_sources, "run_four_sources",
            return_value=[],
        ), mock.patch.object(
            recover_daily_sources, "rebuild_artifacts",
        ) as rebuild:
            code = recover_daily_sources.recover(
                "20260923", "stock_db", 0, 0,
            )
        self.assertEqual(code, 2)
        rebuild.assert_not_called()

    def test_only_late_kpl_rebuilds_preview_and_remains_partial(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(recover_daily_sources, 'PROJECT_ROOT', Path(tmp)), \
             mock.patch.object(pipeline_run, 'working_tree_fingerprint', return_value={}), \
             mock.patch.object(recover_daily_sources, 'engine_for_database', return_value=object()), \
             mock.patch.object(recover_daily_sources, 'missing_daily_sources',
                               side_effect=[['kpl_list'], ['kpl_list']]), \
             mock.patch.object(recover_daily_sources, 'run_four_sources',
                               return_value=[dict(source='kpl_list', status='failed', detail='empty')]), \
             mock.patch.object(recover_daily_sources, 'rebuild_artifacts') as rebuild:
            code = recover_daily_sources.recover('20261027', 'stock_db', 0, 0)
            payload = json.loads(next((Path(tmp)/'reports/runs').glob('*.json')).read_text())
        rebuild.assert_called_once_with('20261027')
        self.assertEqual(code, 2)
        self.assertEqual(payload['status'], 'partial')
        self.assertEqual(payload['missing_sources'], ['kpl_list'])
        self.assertEqual(payload['artifacts_status'], 'preview_validated')

    def test_non_retryable_kpl_error_cannot_generate_preview(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(recover_daily_sources, 'PROJECT_ROOT', Path(tmp)), \
             mock.patch.object(pipeline_run, 'working_tree_fingerprint', return_value={}), \
             mock.patch.object(recover_daily_sources, 'engine_for_database', return_value=object()), \
             mock.patch.object(recover_daily_sources, 'missing_daily_sources',
                               side_effect=[['kpl_list'], ['kpl_list']]), \
             mock.patch.object(recover_daily_sources, 'run_four_sources', return_value=[
                 dict(source='kpl_list', status='failed', detail='code guard', retryable=False)]), \
             mock.patch.object(recover_daily_sources, 'rebuild_artifacts') as rebuild:
            self.assertEqual(recover_daily_sources.recover('20261027', 'stock_db', 0, 0), 2)
        rebuild.assert_not_called()


if __name__ == "__main__":
    unittest.main()
