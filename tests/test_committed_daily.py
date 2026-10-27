"""Offline integration tests with disposable repositories and a fake pipeline."""
from __future__ import annotations

from contextlib import redirect_stdout
import importlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))
import run_committed_daily as launcher

FAKE_PIPELINE = """
import os,sys
import json,subprocess
from pathlib import Path
root=Path.cwd()
assert not (root/'draft.py').exists()
assert os.environ['TZ']=='Asia/Shanghai'
assert os.environ['STOCK_RUN_LOCK_DIR'].endswith('/backups/.run_locks')
if '--plan' in sys.argv:
    print('offline committed plan')
    raise SystemExit(0)
parent=os.environ.get('STOCK_PARENT_RUN_ID')
if parent:
    code=int(os.environ.get('PIPELINE_TEST_EXIT','0'))
    manifest=dict(run_id=parent,parent_run_id=parent,trade_date='20261026',
                  database='stock_db',status='success' if code==0 else 'partial',
                  missing_sources=[] if code==0 else ['kpl_list'],
                  steps=[dict(name=n,status='success') for n in
                         ('update_today_all.py','deep_fix_streak.py',
                          'update_valuation.py','export_report.py')],
                  sources=[],artifacts_status='validated' if code==0 else 'stale',
                  git=dict(commit=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()))
    if 'recover_daily_sources' in __file__:
        manifest['kind']='source_recovery'
    (root/'reports/runs'/('daily_20261026_'+parent+'.json')).write_text(json.dumps(manifest))
(root/'reports'/'fake_output.txt').write_text('committed pipeline')
for line in ('m6','s26','s27'):
    for name in ('daily_log','trades'):
        p=root/line/(name+'.csv')
        p.write_text(p.read_text()+'generated\u005cn')
if os.environ.get('PIPELINE_TEST_CONCURRENT'):
    Path(os.environ['PIPELINE_TEST_CONCURRENT']).write_text('external edit')
raise SystemExit(int(os.environ.get('PIPELINE_TEST_EXIT','0')))
"""


class CommittedDailyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="production entry ")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.git("init", "-q")
        self.write(".gitignore", ".env\nvenv/\nreports/\nbackups/\n"
                   "m6/signals/\nm6/plans/\ns26/signals/\ns26/plans/\n"
                   "s27/signals/\ns27/plans/\n")
        self.write("run_daily.py", FAKE_PIPELINE)
        self.write("scripts/recover_daily_sources.py", FAKE_PIPELINE)
        self.write("scripts/run_committed_daily.py",
                   (ROOT/"scripts/run_committed_daily.py").read_text())
        self.write("scripts/late_recovery_policy.py",
                   (ROOT/"scripts/late_recovery_policy.py").read_text())
        self.write("entry_point.sh", (ROOT/"entry_point.sh").read_text())
        for name in launcher.RECORDS:
            self.write(name, "original\n")
        self.git("add", ".")
        self.git("-c", "user.name=Production Test", "-c", "user.email=test@invalid",
                 "commit", "-qm", "fixture")
        self.commit = self.git("rev-parse", "HEAD").strip()
        self.write(".env", "DUMMY_SETTING=not-a-secret\n")
        python = self.root/"venv/bin/python"
        python.parent.mkdir(parents=True)
        python.symlink_to(sys.executable)
        self.write("draft.py", "raise RuntimeError('must never run')")
        self.write("run_daily.py", "raise RuntimeError('uncommitted must never run')")
        self.args = SimpleNamespace(target_date="20261026", database="stock_db",
                                    recover=False, check=False)

    def write(self, relative, text):
        path = self.root/relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True,
                              capture_output=True, text=True).stdout.strip()

    def journal(self):
        path = max((self.root/"reports/runs").glob("committed_*.json"),
                   key=lambda p:p.stat().st_mtime_ns)
        return json.loads(path.read_text())

    def test_runs_committed_code_and_leaves_research_untouched(self):
        old_history = self.git("rev-list", "--count", "HEAD")
        self.assertEqual(launcher.run(self.root, self.commit, self.args), 0)
        self.assertIn("uncommitted", (self.root/"run_daily.py").read_text())
        self.assertTrue((self.root/"draft.py").exists())
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), old_history)
        self.assertEqual((self.root/"reports/fake_output.txt").read_text(),
                         "committed pipeline")
        self.assertEqual(self.journal()["status"], "success")
        for name in launcher.RECORDS:
            self.assertEqual((self.root/name).read_text(), "original\ngenerated\n")
        self.assertEqual(self.journal()["commit"], self.commit)

    def test_partial_exit_code_is_preserved_and_recorded(self):
        with mock.patch.dict(os.environ, {"PIPELINE_TEST_EXIT":"2"}):
            self.assertEqual(launcher.run(self.root, self.commit, self.args), 2)
        self.assertEqual(self.journal()["status"], "partial")
        self.assertEqual(self.journal()["child_exit_code"], 2)
        self.assertTrue(self.journal()["runtime_after"])

    def test_failed_child_does_not_sync_runtime_records(self):
        with mock.patch.dict(os.environ, {"PIPELINE_TEST_EXIT":"1"}):
            self.assertEqual(launcher.run(self.root, self.commit, self.args), 1)
        self.assertEqual(self.journal()["status"], "failed")
        self.assertNotIn("runtime_after", self.journal())
        for name in launcher.RECORDS:
            self.assertEqual((self.root/name).read_text(), "original\n")

    def test_concurrent_edit_aborts_all_record_sync(self):
        with mock.patch.dict(os.environ, {
            "PIPELINE_TEST_CONCURRENT":str(self.root/launcher.RECORDS[0])}):
            with self.assertRaisesRegex(RuntimeError, "并发修改"):
                launcher.run(self.root, self.commit, self.args)
        self.assertEqual((self.root/launcher.RECORDS[0]).read_text(), "external edit")
        for name in launcher.RECORDS[1:]:
            self.assertEqual((self.root/name).read_text(), "original\n")
        self.assertEqual(self.journal()["status"], "failed")

    def test_check_is_offline_and_does_not_sync_or_write_fake_report(self):
        self.args.check = True
        self.assertEqual(launcher.run(self.root, self.commit, self.args), 0)
        self.assertEqual(self.journal()["status"], "check_passed")
        self.assertFalse((self.root/"reports/fake_output.txt").exists())
        self.assertNotIn("runtime_after", self.journal())
        for name in launcher.RECORDS:
            self.assertEqual((self.root/name).read_text(), "original\n")

    def test_plan_does_not_create_snapshot_journal_or_backup(self):
        stream = io.StringIO()
        with redirect_stdout(stream):
            self.assertEqual(launcher.main([
                "--repo", str(self.root), "20261026", "--plan"]), 0)
        plan = json.loads(stream.getvalue())
        self.assertFalse(plan["changes_git_history"])
        self.assertFalse(plan["connects_data_sources"])
        self.assertFalse((self.root/"backups").exists())
        self.assertFalse((self.root/"reports").exists())

    def test_snapshot_reused_without_reset_or_reclone(self):
        snapshot = launcher.prepare_snapshot(self.root, self.commit)
        marker = snapshot/".git/reuse_marker"
        marker.write_text("keep")
        self.assertEqual(launcher.prepare_snapshot(self.root, self.commit), snapshot)
        self.assertEqual(marker.read_text(), "keep")

    def test_changed_execution_code_is_rejected_not_reset(self):
        snapshot = launcher.prepare_snapshot(self.root, self.commit)
        (snapshot/"run_daily.py").write_text("changed")
        with self.assertRaisesRegex(RuntimeError, "不自动覆盖"):
            launcher.prepare_snapshot(self.root, self.commit)
        self.assertEqual((snapshot/"run_daily.py").read_text(), "changed")

    def test_unknown_execution_file_is_rejected(self):
        snapshot = launcher.prepare_snapshot(self.root, self.commit)
        (snapshot/"unknown.py").write_text("unknown")
        with self.assertRaisesRegex(RuntimeError, "unknown.py"):
            launcher.prepare_snapshot(self.root, self.commit)

    def test_wrong_execution_commit_is_rejected(self):
        snapshot = launcher.prepare_snapshot(self.root, self.commit)
        with self.assertRaisesRegex(RuntimeError, "提交号"):
            launcher.require_snapshot_clean(snapshot, "0"*40)

    def test_excludes_are_clone_local_and_do_not_allow_code(self):
        original_exclude = (self.root/".git/info/exclude").read_bytes()
        snapshot = launcher.prepare_snapshot(self.root, self.commit)
        self.assertEqual((self.root/".git/info/exclude").read_bytes(), original_exclude)
        exclude = (snapshot/".git/info/exclude").read_text()
        self.assertIn("/reports\n", exclude)
        self.assertNotIn("/scripts", exclude)
        self.assertNotIn("/tests", exclude)
        self.assertEqual(launcher.git(snapshot, "status", "--porcelain"), "")
        self.assertEqual((snapshot/".env").readlink(), self.root/".env")

    def test_output_link_pointing_elsewhere_is_rejected(self):
        snapshot = launcher.prepare_snapshot(self.root, self.commit)
        destination = snapshot/"reports"
        destination.unlink()
        destination.symlink_to(self.root/"m6", target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "链接目标"):
            launcher.prepare_snapshot(self.root, self.commit)

    def test_cache_symlink_is_rejected(self):
        (self.root/"backups").mkdir()
        (self.root/"outside").mkdir()
        (self.root/"backups/production_exec").symlink_to(
            self.root/"outside", target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "符号链接"):
            launcher.prepare_snapshot(self.root, self.commit)

    def test_runtime_backup_is_exact(self):
        snapshot = launcher.prepare_snapshot(self.root, self.commit)
        before = launcher.snapshot_records(self.root, snapshot, self.root/"backups/test_before")
        for name in launcher.RECORDS:
            self.assertEqual(before[name], launcher.digest(self.root/name))
            self.assertEqual((self.root/"backups/test_before"/name).read_bytes(),
                             (self.root/name).read_bytes())

    def test_symlink_runtime_input_is_rejected(self):
        name = launcher.RECORDS[0]
        (self.root/name).unlink()
        (self.root/name).symlink_to(self.root/launcher.RECORDS[1])
        snapshot = launcher.prepare_snapshot(self.root, self.commit)
        with self.assertRaisesRegex(RuntimeError, "常规文件"):
            launcher.snapshot_records(self.root, snapshot, self.root/"backups/test_before")

    def test_lock_rejects_concurrent_launcher_and_releases(self):
        with launcher.launch_lock(self.root):
            with self.assertRaisesRegex(RuntimeError, "并发"):
                with launcher.launch_lock(self.root):
                    self.fail("lock was bypassed")
        with launcher.launch_lock(self.root):
            pass

    def test_lock_descriptor_can_be_retained_by_child(self):
        with launcher.launch_lock(self.root) as fd:
            child = subprocess.run([sys.executable, "-c",
                                    "import os,sys;os.fstat(int(sys.argv[1]))", str(fd)],
                                   pass_fds=(fd,), check=False)
            self.assertEqual(child.returncode, 0)

    def test_environment_removes_git_and_python_overrides_not_credentials(self):
        with mock.patch.dict(os.environ, {
            "GIT_DIR":"/wrong", "GIT_CONFIG_COUNT":"1", "PYTHONPATH":"/wrong",
            "STOCK_REPRO_ALLOWED_DIRTY_PATHS":"scripts/runtime.py",
            "STOCK_DB_URL":"test-value"}):
            env = launcher.clean_environment()
        self.assertNotIn("GIT_DIR", env)
        self.assertNotIn("GIT_CONFIG_COUNT", env)
        self.assertNotIn("PYTHONPATH", env)
        self.assertNotIn("STOCK_REPRO_ALLOWED_DIRTY_PATHS", env)
        self.assertEqual(env["STOCK_DB_URL"], "test-value")
        self.assertEqual(env["TZ"], "Asia/Shanghai")

    def test_recovery_command_never_calls_old_price_pipeline(self):
        self.args.recover = True
        command = launcher.child_command(Path("/snapshot"), self.args, "/python")
        self.assertIn("/snapshot/scripts/recover_daily_sources.py", command)
        self.assertNotIn("/snapshot/run_daily.py", command)

    def test_manual_cli_uses_committed_bootstrap_and_preserves_retry_options(self):
        import run_daily
        self.args.skip_four_sources = False
        self.args.kpl_retries = 0
        self.args.kpl_retry_delay = 0
        with mock.patch.object(run_daily, 'BASE_DIR', str(self.root)), \
             mock.patch.dict(os.environ, {'STOCK_PARENT_RUN_ID': 'stale-parent',
                                         'STOCK_RUN_LOCK_DIR': '/wrong'}):
            self.assertEqual(run_daily.dispatch_committed(self.args), 0)
        self.assertEqual(self.journal()['status'], 'success')
        self.assertEqual((self.root/'draft.py').read_text(),
                         "raise RuntimeError('must never run')")

    def test_daily_options_reach_only_daily_child(self):
        self.args.skip_four_sources = True
        self.args.kpl_retries = 0
        self.args.kpl_retry_delay = 1.5
        command = launcher.child_command(Path('/snapshot'), self.args, '/python')
        self.assertIn('--skip-four-sources', command)
        self.assertEqual(command[-4:], ['--kpl-retries', '0', '--kpl-retry-delay', '1.5'])
        with self.assertRaises(SystemExit):
            launcher.main(['--repo', str(self.root), '20261026', '--recover',
                           '--skip-four-sources'])

    def test_invalid_inputs_fail_before_snapshot(self):
        cases = (["20260230"], ["2026102"], ["--check"], ["--recover"],
                 ["20261026", "--check", "--recover"],
                 ["--commit", "HEAD"], ["--database", "stock_db;drop"])
        for case in cases:
            with self.subTest(case=case), self.assertRaises(SystemExit):
                launcher.main(["--repo", str(self.root), *case])
        self.assertFalse((self.root/"backups").exists())

    def test_entry_loads_committed_bootstrap_even_if_working_copy_is_poisoned(self):
        self.write("scripts/run_committed_daily.py", "raise RuntimeError('poison')")
        result = subprocess.run(["bash", str(self.root/"entry_point.sh"),
                                 "20261026", "--check"],
                                cwd="/tmp", env=launcher.clean_environment(), check=False)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self.journal()["status"], "check_passed")
        self.assertIn("poison", (self.root/"scripts/run_committed_daily.py").read_text())

    def test_entry_preserves_partial_exit(self):
        with mock.patch.dict(os.environ, {"PIPELINE_TEST_EXIT":"2"}):
            result = subprocess.run(["bash", str(self.root/"entry_point.sh"), "20261026"],
                                    env=launcher.clean_environment(), check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.journal()["status"], "partial")

    def test_uncommitted_entry_itself_is_rejected(self):
        path = self.root/"entry_point.sh"
        path.write_text(path.read_text()+"\n# uncommitted launcher edit\n")
        result = subprocess.run(["bash", str(path), "20261026", "--check"],
                                env=launcher.clean_environment(), check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root/"backups").exists())

    def test_inherited_git_context_cannot_redirect_bootstrap(self):
        env = launcher.clean_environment()
        env.update(GIT_DIR="/does-not-exist", GIT_WORK_TREE="/wrong",
                   GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.worktree",
                   GIT_CONFIG_VALUE_0="/wrong")
        result = subprocess.run(["bash", str(self.root/"entry_point.sh"),
                                 "20261026", "--check"], env=env, check=False)
        self.assertEqual(result.returncode, 0)

    def test_output_parent_symlink_rejected_before_any_audit_write(self):
        (self.root/"outside").mkdir()
        (self.root/"reports").symlink_to(self.root/"outside", target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "符号链接"):
            launcher.run(self.root, self.commit, self.args)
        self.assertEqual(list((self.root/"outside").iterdir()), [])

    def test_failed_clone_never_publishes_half_ready_cache(self):
        original = subprocess.run
        def fail_clone(command, *args, **kwargs):
            if "clone" in command:
                raise subprocess.CalledProcessError(1, command)
            return original(command, *args, **kwargs)
        with mock.patch.object(launcher.subprocess, "run", side_effect=fail_clone):
            with self.assertRaises(subprocess.CalledProcessError):
                launcher.prepare_snapshot(self.root, self.commit)
        self.assertFalse((self.root/"backups/production_exec"/self.commit).exists())

    def test_existing_daily_lock_can_share_original_directory(self):
        run_daily = importlib.import_module("run_daily")
        directory = self.root/"backups/.run_locks"
        with mock.patch.dict(os.environ, {"STOCK_RUN_LOCK_DIR":str(directory)}):
            with run_daily.daily_run_lock("20261026", "stock_db"):
                self.assertTrue(list(directory.glob("20261026_*.lock")))
                with self.assertRaises(RuntimeError):
                    with run_daily.daily_run_lock("20261026", "stock_db", str(directory)):
                        self.fail("shared lock was bypassed")


if __name__ == "__main__":
    unittest.main()
