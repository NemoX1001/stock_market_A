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
            timer.finish("success")
            journal.finalize("partial", ["kpl_list"])
            payload = json.loads(journal.path.read_text(encoding="utf-8"))
            self.assertEqual(payload["status"], "partial")
            self.assertEqual(payload["missing_sources"], ["kpl_list"])
            self.assertEqual(payload["steps"][0]["name"], "report")
            self.assertFalse(journal.path.with_suffix(".tmp").exists())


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

    def test_recovery_does_not_rebuild_while_source_missing(self):
        engine = object()
        with mock.patch.object(
            recover_daily_sources, "engine_for_database",
            return_value=engine,
        ), mock.patch.object(
            recover_daily_sources, "missing_daily_sources",
            side_effect=[["kpl_list"], ["kpl_list"]],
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


if __name__ == "__main__":
    unittest.main()
