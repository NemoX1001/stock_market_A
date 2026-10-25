"""Offline policy tests: real temporary Git repositories, no DB/API calls."""
from __future__ import annotations

import copy
import hashlib
import importlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")

import git_repro
import daily_four_sources

SOURCES = ("limit_list_d", "kpl_list", "kpl_concept_cons", "stk_auction")


class PublicationGitPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.git("init", "-q")
        self.write("scripts/production.py", "original\n")
        self.write("m6/daily_log.csv", "date\n")
        self.git("add", ".")
        self.git("-c", "user.name=Policy Test", "-c", "user.email=test@invalid",
                 "commit", "-qm", "fixture")
        self.commit = self.git("rev-parse", "HEAD").strip()

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True,
                              capture_output=True, text=True).stdout

    def write(self, path, content="output\n"):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        target.chmod(0o644)
        return target

    def status(self):
        return git_repro.publication_worktree_status(self.root)

    def test_clean_repo(self):
        self.assertEqual(git_repro.publication_git_state(self.root), (self.commit, False))
        self.assertFalse(self.status()["worktree_dirty"])

    def test_runtime_records_allowed_without_environment_override(self):
        for path in git_repro.RUNNING_RECORD_FILES:
            self.write(path)
        with mock.patch.dict(os.environ, {git_repro.ALLOWED_DIRTY_ENV: ""}):
            state = self.status()
        self.assertTrue(state["worktree_dirty"])
        self.assertEqual(state["blocking_paths"], [])
        self.assertEqual(set(state["allowed_paths_sha256"]), git_repro.RUNNING_RECORD_FILES)

    def test_report_unicode_spaces_and_newline_paths_are_not_quoted(self):
        for path in ("reports/复盘 20261023.xlsx", "reports/line\nbreak.json"):
            self.write(path)
        self.assertEqual(self.status()["blocking_paths"], [])
        self.assertIn("reports/复盘 20261023.xlsx", self.status()["dirty_paths"])

    def test_explicit_research_documents_allowed(self):
        for path in git_repro.RESEARCH_DOCUMENTS:
            self.write(path)
        self.assertEqual(self.status()["blocking_paths"], [])

    def test_unknown_documents_configs_and_research_code_blocked(self):
        paths = ("docs/UNKNOWN.md", "docs/research_config.json",
                 "schemas/research_new.json", "scripts/research_new.py",
                 "tests/test_new.py", ".gitignore", "requirements.txt")
        for path in paths:
            self.write(path)
        self.assertEqual(set(self.status()["blocking_paths"]), set(paths))

    def test_modified_production_code_blocks(self):
        self.write("scripts/production.py", "changed\n")
        self.assertTrue(git_repro.publication_git_state(self.root)[1])
        self.assertIn("scripts/production.py", git_repro.publication_block_message(self.root))

    def test_environment_cannot_whitelist_production_code(self):
        self.write("scripts/production.py", "changed\n")
        with mock.patch.dict(os.environ, {git_repro.ALLOWED_DIRTY_ENV: "scripts/production.py"}):
            self.assertTrue(git_repro.publication_git_state(self.root)[1])

    def test_executable_and_code_outputs_blocked(self):
        self.write("reports/plugin.py")
        self.write("logs/runner.sh")
        self.write("reports/executable.txt").chmod(0o755)
        self.assertEqual(set(self.status()["blocking_paths"]),
                         {"reports/plugin.py", "logs/runner.sh", "reports/executable.txt"})

    def test_symlink_output_blocked(self):
        target = self.root / "reports/alias.json"
        target.parent.mkdir()
        target.symlink_to(self.root / "scripts/production.py")
        self.assertIn("reports/alias.json", self.status()["blocking_paths"])

    def test_symlink_parent_blocked(self):
        actual = self.root / "storage"
        actual.mkdir()
        (actual / "output.json").write_text("{}")
        (self.root / "reports").symlink_to(actual, target_is_directory=True)
        with mock.patch.object(git_repro, "_status_entries",
                               return_value=[("??", "reports/output.json")]):
            self.assertIn("reports/output.json", self.status()["blocking_paths"])

    def test_deleted_runtime_record_needs_review(self):
        (self.root / "m6/daily_log.csv").unlink()
        self.assertIn("m6/daily_log.csv", self.status()["blocking_paths"])

    def test_rename_code_into_report_keeps_both_ends_blocked(self):
        (self.root / "reports").mkdir()
        self.git("mv", "scripts/production.py", "reports/renamed.txt")
        self.assertEqual(set(self.status()["blocking_paths"]),
                         {"scripts/production.py", "reports/renamed.txt"})

    def test_type_change_blocked(self):
        path = self.root / "m6/daily_log.csv"
        path.unlink()
        path.symlink_to(self.root / "scripts/production.py")
        self.assertIn("m6/daily_log.csv", self.status()["blocking_paths"])

    def test_staged_and_unstaged_runtime_changes_allowed(self):
        self.write("m6/daily_log.csv", "staged\n")
        self.git("add", "m6/daily_log.csv")
        self.write("m6/daily_log.csv", "unstaged\n")
        self.assertEqual(self.status()["blocking_paths"], [])

    def test_frozen_research_git_state_remains_strict(self):
        self.write("m6/daily_log.csv", "changed\n")
        with mock.patch.dict(os.environ, {git_repro.ALLOWED_DIRTY_ENV: ""}):
            self.assertTrue(git_repro.git_state(self.root)[1])

    def test_audit_records_real_dirt_and_hash_and_explicit_scope(self):
        path = self.write("m6/daily_log.csv", "changed\n")
        metadata = git_repro.publication_git_metadata(self.root, self.commit)
        self.assertTrue(metadata["git_dirty"])
        self.assertEqual(metadata["git_dirty_scope"], git_repro.PUBLICATION_POLICY)
        state = metadata["git_worktree"]
        self.assertTrue(state["worktree_dirty"])
        self.assertEqual(state["allowed_paths_sha256"]["m6/daily_log.csv"],
                         hashlib.sha256(path.read_bytes()).hexdigest())
        config = {"git_commit": self.commit, "git_dirty": False, **metadata}
        git_repro.validate_publication_git_metadata(config, copy.deepcopy(config))

    def test_commit_change_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "提交"):
            git_repro.publication_git_metadata(self.root, "other")

    def test_metadata_refuses_blocked_changes(self):
        self.write("scripts/production.py", "changed\n")
        with self.assertRaisesRegex(RuntimeError, "scripts/production.py"):
            git_repro.publication_git_metadata(self.root, self.commit)

    def test_metadata_consistency_and_no_false_clean_claim(self):
        self.write("m6/daily_log.csv", "changed\n")
        config = {"git_commit": self.commit,
                  **git_repro.publication_git_metadata(self.root, self.commit)}
        manifest = copy.deepcopy(config)
        manifest["git_worktree"]["worktree_dirty"] = False
        with self.assertRaisesRegex(RuntimeError, "不一致"):
            git_repro.validate_publication_git_metadata(config, manifest)
        with self.assertRaisesRegex(RuntimeError, "无效"):
            git_repro.validate_publication_git_metadata(manifest, manifest)

    def test_all_four_manifests_and_publication_loaders_accept_classified_dirt(self):
        self.write("m6/daily_log.csv", "changed\n")
        metadata = git_repro.publication_git_metadata(self.root, self.commit)
        for source in SOURCES:
            fixture = importlib.import_module("test_" + source + "_publication")
            downloader = importlib.import_module("backfill_" + source + "_dry_run")
            publication = importlib.import_module(source + "_publication")
            with self.subTest(source=source), tempfile.TemporaryDirectory() as tmp:
                run_dir = Path(tmp)
                with mock.patch.object(downloader, "create_run_config",
                                       wraps=downloader.create_run_config):
                    # Fixture functions hold the original builder reference;
                    # enrich its config at build_manifest(), as main() does.
                    original = downloader.build_manifest
                    def enriched_builder(*args, **kwargs):
                        config = kwargs["config"]
                        evidence = copy.deepcopy(metadata)
                        evidence["git_worktree"]["commit"] = config["git_commit"]
                        config.update(evidence)
                        (run_dir / "run.json").write_text(json.dumps(config), encoding="utf-8")
                        return original(*args, **kwargs)
                    with mock.patch.object(fixture, "build_manifest", side_effect=enriched_builder):
                        fixture.build_complete_run(run_dir)
                _, manifest, _ = publication.load_verified_run(run_dir)
                self.assertTrue(manifest["git_dirty"])
                self.assertTrue(manifest["git_worktree"]["worktree_dirty"])
                manifest["git_dirty"] = False
                (run_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                with self.assertRaisesRegex(RuntimeError, "无效"):
                    publication.load_verified_run(run_dir)

    def test_metadata_missing_or_invalid_hash_rejected(self):
        self.write("m6/daily_log.csv", "changed\n")
        config = {"git_commit": self.commit,
                  **git_repro.publication_git_metadata(self.root, self.commit)}
        with self.assertRaisesRegex(RuntimeError, "缺失"):
            git_repro.validate_publication_git_metadata(config, {})
        config["git_worktree"]["allowed_paths_sha256"]["m6/daily_log.csv"] = "z" * 64
        with self.assertRaisesRegex(RuntimeError, "无效"):
            git_repro.validate_publication_git_metadata(config, copy.deepcopy(config))

    def test_legacy_clean_run_remains_compatible(self):
        git_repro.validate_publication_git_metadata({"git_dirty": False},
                                                   {"git_dirty": False})

    def test_all_four_publication_wrappers_share_policy(self):
        self.write("m6/daily_log.csv", "changed\n")
        for source in SOURCES:
            module = importlib.import_module(source + "_publication")
            with self.subTest(source=source), mock.patch.object(module, "PROJECT_ROOT", self.root):
                self.assertEqual(module.require_clean_git(self.commit), self.commit)
                with self.assertRaisesRegex(RuntimeError, "提交"):
                    module.require_clean_git("other")
        self.write("scripts/production.py", "changed\n")
        for source in SOURCES:
            module = importlib.import_module(source + "_publication")
            with self.subTest(source=source), mock.patch.object(module, "PROJECT_ROOT", self.root):
                with self.assertRaisesRegex(RuntimeError, "scripts/production.py"):
                    module.require_clean_git()

    def test_all_four_downloaders_block_before_db_or_api(self):
        self.write("scripts/production.py", "changed\n")
        for source in SOURCES:
            module = importlib.import_module("backfill_" + source + "_dry_run")
            with self.subTest(source=source), mock.patch.object(module, "PROJECT_ROOT", self.root), \
                 mock.patch.object(sys, "argv", ["download", "20261023", "20261023"]), \
                 mock.patch.object(module, "database_state") as database, \
                 mock.patch.object(module, "get_tushare_pro") as api:
                with self.assertRaisesRegex(RuntimeError, "scripts/production.py"):
                    module.main()
                database.assert_not_called()
                api.assert_not_called()

    def test_all_four_planners_block_before_db(self):
        self.write("scripts/production.py", "changed\n")
        for source in SOURCES:
            module = importlib.import_module("prepare_" + source + "_publication")
            publication = importlib.import_module(source + "_publication")
            with self.subTest(source=source), mock.patch.object(module, "PROJECT_ROOT", self.root), \
                 mock.patch.object(publication, "PROJECT_ROOT", self.root), \
                 mock.patch.object(sys, "argv", ["prepare", "/nonexistent", "--target-database", "stock_db"]), \
                 mock.patch.object(module, "engine_for_database") as engine:
                with self.assertRaisesRegex(RuntimeError, "scripts/production.py"):
                    module.main()
                engine.assert_not_called()

    def test_chain_blocker_is_not_retried_or_misreported_as_late_data(self):
        self.write("scripts/production.py", "changed\n")
        sleep = mock.Mock()
        with mock.patch.object(daily_four_sources, "source_published", return_value=False), \
             mock.patch.object(daily_four_sources, "git_commit_short", return_value=self.commit[:12]):
            result = daily_four_sources.run_four_sources(
                "20261023", project_root=self.root, engine=object(), kpl_retries=2,
                retry_delay_seconds=30, sleep=sleep)
        sleep.assert_not_called()
        self.assertEqual(len(result), 4)
        for item in result:
            self.assertFalse(item["retryable"])
            self.assertIn("scripts/production.py", item["detail"])
            self.assertNotIn("22:30", item["detail"])
            self.assertTrue(item["git_worktree"]["worktree_dirty"])

    def test_unsafe_paths_never_classified_as_outputs(self):
        for path in ("../reports/a.json", "/reports/a.json", "reports/../a.json",
                     "reports//a.json", "reports/./a.json", "reports\\a.json"):
            self.assertFalse(git_repro.non_code_output(path), path)


if __name__ == "__main__":
    unittest.main()
