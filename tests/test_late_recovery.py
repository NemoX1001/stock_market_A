"""Bounded late recovery: offline policy, fake pipelines and process-group tests."""
from contextlib import redirect_stdout
from datetime import datetime, timedelta
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"scripts"))
import late_recovery_policy as policy
import run_committed_daily as launcher
import test_committed_daily as fixture_module


class LatePolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.directory = self.root/"reports/runs"
        self.directory.mkdir(parents=True)
        self.now = datetime(2026,10,26,22,40,tzinfo=policy.SHANGHAI)
        self.primary = dict(
            kind="committed_pipeline", run_id="1"*32, scheduled=True,
            commit="a"*40,
            operation="daily", database="stock_db", target_date="20261026",
            started_at=self.now.replace(hour=19,minute=0).isoformat(), status="partial",
            daily_result=dict(parent_run_id="1"*32, database="stock_db",
                              git_commit="a"*40,
                              trade_date="20261026", status="partial",
                              missing_sources=["kpl_list"],
                              steps=[dict(name=name,status="success") for name in policy.CORE_STEPS],
                              sources=[]))
        self.write("primary", self.primary)

    def write(self, name, value):
        path = self.directory/("committed_"+name+".json")
        path.write_text(json.dumps(value))
        os.utime(path, (self.now.timestamp(),self.now.timestamp()))
        return path

    def choose(self, **kwargs):
        return policy.decision(self.root, "stock_db", now=kwargs.pop("now",self.now), **kwargs)

    def attempt(self, number=1, status="partial", when=None, **changes):
        record = dict(
            kind="committed_pipeline", run_id=f"{number+1:032x}",
            commit="a"*40,
            database="stock_db", scheduled=True, operation="recover", late_recovery=True,
            target_date="20261026", started_at=(when or self.now).isoformat(),
            recovery_of="1"*32, status=status,
            daily_result=dict(kind="source_recovery",status=status,
                              missing_sources=["kpl_list"],sources=[],
                              artifacts_status="stale"))
        record.update(changes)
        if isinstance(record["daily_result"],dict):
            for key,value in dict(parent_run_id=record["run_id"],git_commit=record["commit"],
                                  database=record["database"],trade_date=record["target_date"],
                                  kind="source_recovery").items():
                record["daily_result"].setdefault(key,value)
        self.write("attempt"+str(number),record)
        return record

    def test_primary_before_late_window(self):
        self.assertEqual(self.choose(now=self.now.replace(hour=19))["action"],"daily")

    def test_recovery_only_never_starts_daily_early(self):
        result=self.choose(now=self.now.replace(hour=19), recovery_only=True)
        self.assertEqual(result["reason"],"outside_late_window")

    def test_cutoff_and_timezone_conversion(self):
        self.assertEqual(self.choose(now=self.now.replace(hour=23,minute=45))["reason"],
                         "late_window_closed")
        from datetime import timezone
        self.assertEqual(self.choose(now=self.now.astimezone(timezone.utc))["action"],"recover")

    def test_eligible_source_gap_and_bound_fields(self):
        result=self.choose()
        self.assertEqual(result["action"],"recover")
        self.assertEqual(result["target_date"],"20261026")
        self.assertEqual(result["recovery_of"],"1"*32)
        self.assertEqual(result["timeout_seconds"],600)
        self.assertEqual(result["attempt"],1)

    def test_primary_success_not_rebuilt(self):
        self.primary["status"]="success"
        self.write("primary",self.primary)
        self.assertEqual(self.choose()["reason"],"primary_already_successful")

    def test_linked_manual_daily_can_continue_automatically(self):
        self.primary['scheduled'] = False
        self.write('primary', self.primary)
        self.assertEqual(self.choose()['action'], 'recover')

    def test_linked_manual_preview_recovery_can_continue_automatically(self):
        self.primary.update(scheduled=False, operation='recover', late_recovery=False)
        result = self.primary['daily_result']
        result.update(kind='source_recovery', artifacts_status='preview_validated',
                      steps=[dict(name='recover_sources_and_rebuild_artifacts', status='partial')])
        self.write('primary', self.primary)
        self.assertEqual(self.choose()['action'], 'recover')
        result['artifacts_status'] = 'unverified'
        self.write('primary', self.primary)
        self.assertEqual(self.choose()['reason'], 'recovery_seed_not_validated_preview')
        result['artifacts_status'] = 'preview_validated'
        result['parent_run_id'] = 'wrong'
        self.write('primary', self.primary)
        self.assertEqual(self.choose()['reason'], 'primary_has_no_retryable_source_gap')

    def test_failed_or_running_primary_not_recovered(self):
        for status in ("failed","running","interrupted"):
            self.primary["status"]=status
            self.write("primary",self.primary)
            self.assertEqual(self.choose()["action"],"skip")

    def test_core_failure_never_replayed(self):
        self.primary["daily_result"]["steps"][0]["status"]="failed"
        self.write("primary",self.primary)
        result=self.choose()
        self.assertEqual(result["reason"],"core_steps_not_successful")
        self.assertEqual(result["exit_code"],2)

    def test_optional_only_failure_no_source_gap_is_not_green(self):
        self.primary["daily_result"]["missing_sources"]=[]
        self.write("primary",self.primary)
        self.assertEqual(self.choose()["exit_code"],2)

    def test_unknown_source_rejected(self):
        self.primary["daily_result"]["missing_sources"]=["unknown"]
        self.write("primary",self.primary)
        self.assertEqual(self.choose()["action"],"skip")

    def test_git_or_other_non_retryable_source_stops(self):
        self.primary["daily_result"]["sources"]=[dict(source="kpl_list",retryable=False)]
        self.write("primary",self.primary)
        self.assertEqual(self.choose()["exit_code"],2)

    def test_unlinked_manual_and_previous_day_runs_do_not_recover(self):
        self.primary["scheduled"]=False
        linked_id = self.primary['daily_result'].pop('parent_run_id')
        self.write("primary",self.primary)
        self.assertEqual(self.choose()["reason"],"primary_has_no_retryable_source_gap")
        self.primary['daily_result']['parent_run_id'] = linked_id
        self.primary["scheduled"]=True
        self.primary["started_at"]=(self.now-timedelta(days=1)).isoformat()
        self.write("primary",self.primary)
        self.assertEqual(self.choose()["reason"],"no_same_day_primary")

    def test_database_mismatch_and_future_records_ignored(self):
        self.primary["database"]="other_db"
        self.write("primary",self.primary)
        self.assertEqual(self.choose()["reason"],"no_same_day_primary")
        self.primary["database"]="stock_db"
        self.primary["started_at"]=(self.now+timedelta(hours=1)).isoformat()
        self.write("primary",self.primary)
        self.assertEqual(self.choose()["reason"],"no_same_day_primary")

    def test_latest_primary_supersedes_old_pending_one(self):
        later=dict(self.primary,run_id="2"*32,status="success",
                   started_at=self.now.replace(hour=20).isoformat())
        self.write("later",later)
        self.assertEqual(self.choose()["reason"],"primary_already_successful")

    def test_bad_or_future_date_rejected(self):
        for date in ("20261027","20260230","2026102",None):
            self.primary["daily_result"]["trade_date"]=date
            self.primary["target_date"]=date
            self.write("primary",self.primary)
            self.assertEqual(self.choose()["reason"],"invalid_primary_trade_date")

    def test_missing_correlation_rejected(self):
        self.primary["daily_result"]["parent_run_id"]="other"
        self.write("primary",self.primary)
        self.assertEqual(self.choose()["action"],"skip")

    def test_partial_attempt_waits_then_retries(self):
        self.attempt()
        self.assertEqual(self.choose(now=self.now+timedelta(minutes=19))["reason"],
                         "minimum_interval_not_elapsed")
        selected=self.choose(now=self.now+timedelta(minutes=30))
        self.assertEqual(selected["action"],"recover")
        self.assertEqual(selected["attempt"],2)

    def test_three_attempt_limit(self):
        for n in range(3):
            self.attempt(n+1,when=self.now+timedelta(minutes=20*n))
        selected=self.choose(now=self.now+timedelta(minutes=60))
        self.assertEqual(selected["reason"],"attempt_limit_reached")
        self.assertEqual(selected["exit_code"],2)

    def test_verified_recovery_stops_later_checks(self):
        self.attempt(status="success",
                     daily_result=dict(status="success",artifacts_status="validated",
                                       missing_sources=[]))
        result=self.choose(now=self.now+timedelta(minutes=30))
        self.assertEqual(result["reason"],"already_recovered")
        self.assertEqual(result["exit_code"],0)

    def test_success_without_artifact_validation_not_accepted(self):
        self.attempt(status="success")
        self.assertEqual(self.choose(now=self.now+timedelta(minutes=30))["reason"],
                         "invalid_recovery_success")

    def test_failed_timeout_or_running_recovery_not_retried(self):
        for status in ("failed","interrupted","running"):
            self.attempt(status=status)
            self.assertEqual(self.choose(now=self.now+timedelta(minutes=30))["action"],"skip")

    def test_partial_without_remaining_gap_needs_manual_attention(self):
        self.attempt(daily_result=dict(kind="source_recovery",status="partial",
                                      missing_sources=[],sources=[]))
        self.assertEqual(self.choose(now=self.now+timedelta(minutes=30))["exit_code"],2)

    def test_corrupt_recent_journal_does_not_resurrect_old_pending(self):
        path=self.write("bad",{})
        path.write_text("{bad")
        os.utime(path,(self.now.timestamp(),self.now.timestamp()))
        self.assertEqual(self.choose()["reason"],"invalid_recent_journal")

    def test_recovery_receipt_from_another_run_is_not_accepted(self):
        self.attempt(status="success",daily_result=dict(
            status="success",artifacts_status="validated",missing_sources=[],
            parent_run_id="wrong"))
        self.assertEqual(self.choose(now=self.now+timedelta(minutes=30))["reason"],
                         "invalid_recovery_success")

    def test_primary_commit_mismatch_stops_automatic_recovery(self):
        self.primary["daily_result"]["git_commit"]="b"*40
        self.write("primary",self.primary)
        self.assertEqual(self.choose()["exit_code"],2)

    def test_malformed_steps_and_sources_fail_closed(self):
        self.primary["daily_result"]["sources"]=None
        self.write("primary",self.primary)
        self.assertEqual(self.choose()["action"],"skip")
        self.primary["daily_result"]["sources"]=[]
        self.primary["daily_result"]["steps"]=[None]
        self.write("primary",self.primary)
        self.assertEqual(self.choose()["reason"],"invalid_primary_steps")

    def test_duplicate_core_step_cannot_mask_a_failure(self):
        self.primary["daily_result"]["steps"].append(
            dict(name="export_report.py",status="failed"))
        self.write("primary",self.primary)
        self.assertEqual(self.choose()["reason"],"invalid_primary_steps")


class LateLauncherTests(unittest.TestCase):
    def setUp(self):
        fixture=fixture_module.CommittedDailyTests(methodName="runTest")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture=fixture
        self.root=fixture.root
        self.args=fixture.args
        self.commit=fixture.commit

    def test_scheduled_primary_links_its_child_manifest(self):
        self.args.scheduled=True
        self.assertEqual(launcher.run(self.root,self.commit,self.args),0)
        record=self.fixture.journal()
        self.assertEqual(record["daily_result"]["parent_run_id"],record["run_id"])
        self.assertEqual(record["daily_result"]["git_commit"],self.commit)
        self.assertEqual(record["operation"],"daily")

    def late_args(self, selected=None):
        self.args.scheduled=True
        self.args.recover=True
        self.args.late_recovery=True
        self.args.late_policy=lambda *a,**k: selected or dict(
            action="recover",target_date="20261026",recovery_of="1"*32,attempt=1)

    def test_late_recovery_is_bounded_and_uses_recovery_only(self):
        self.late_args()
        self.assertEqual(launcher.run(self.root,self.commit,self.args),0)
        record=self.fixture.journal()
        self.assertTrue(record["late_recovery"])
        self.assertEqual(record["timeout_seconds"],600)
        self.assertEqual(record["daily_result"]["kind"],"source_recovery")
        command=launcher.child_command(self.root,self.args)
        self.assertIn("--retries",command)
        self.assertNotIn(str(self.root/"run_daily.py"),command)

    def test_eligibility_is_rechecked_under_lock(self):
        self.late_args(dict(action="skip",reason="already_recovered",exit_code=0))
        with mock.patch.object(launcher,"run_child") as child:
            self.assertEqual(launcher.run(self.root,self.commit,self.args),0)
        child.assert_not_called()
        self.assertFalse((self.root/"reports").exists())

    def test_late_timeout_is_not_success_or_synced(self):
        self.late_args()
        with mock.patch.object(launcher,"run_child",
                               side_effect=subprocess.TimeoutExpired(["fake"],600)):
            with self.assertRaises(subprocess.TimeoutExpired):
                launcher.run(self.root,self.commit,self.args)
        record=self.fixture.journal()
        self.assertEqual(record["status"],"failed")
        self.assertNotIn("runtime_after",record)

    def test_zero_exit_without_formal_artifact_receipt_is_not_success(self):
        self.late_args()
        with mock.patch.object(launcher,"child_result",
                               return_value=dict(status="success",missing_sources=[],
                                                 trade_date="20261026")):
            with self.assertRaisesRegex(RuntimeError,"正式产物"):
                launcher.run(self.root,self.commit,self.args)
        self.assertEqual(self.fixture.journal()["status"],"failed")

    def test_committed_policy_not_working_draft_is_loaded(self):
        self.fixture.write("scripts/late_recovery_policy.py","raise RuntimeError('draft')")
        loaded=launcher.load_late_policy(self.root,self.commit)
        result=loaded(self.root,"stock_db",
                      now=datetime(2026,10,26,19,tzinfo=policy.SHANGHAI))
        self.assertEqual(result["action"],"daily")

    def test_wrong_child_trade_date_refuses_record_sync(self):
        self.args.scheduled=True
        with mock.patch.object(launcher,"child_result",return_value=dict(trade_date="20261023")):
            with self.assertRaisesRegex(RuntimeError,"交易日"):
                launcher.run(self.root,self.commit,self.args)
        self.assertEqual(self.fixture.journal()["status"],"failed")

    def test_plan_does_not_run_child_or_create_execution_clone(self):
        output=io.StringIO()
        with redirect_stdout(output),mock.patch.object(launcher,"run") as run:
            self.assertEqual(launcher.main([
                "--repo",str(self.root),"--recover-pending","--plan"]),0)
        run.assert_not_called()
        self.assertIn("scheduled_decision",json.loads(output.getvalue()))
        self.assertFalse((self.root/"backups").exists())

    def test_timeout_kills_descendant_group(self):
        pidfile=self.root/"descendant.pid"
        code=("import subprocess,sys,time;from pathlib import Path;"
              "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']);"
              f"Path({str(pidfile)!r}).write_text(str(p.pid));time.sleep(30)")
        with launcher.launch_lock(self.root) as fd:
            with self.assertRaises(subprocess.TimeoutExpired):
                launcher.run_child([sys.executable,"-c",code],cwd=self.root,
                                   env=launcher.clean_environment(),lock_fd=fd,timeout=1)
        descendant=int(pidfile.read_text())
        stat=Path(f"/proc/{descendant}/stat")
        self.assertTrue(not stat.exists() or stat.read_text().split()[2]=="Z")


if __name__=="__main__":
    unittest.main()
