"""Regression and PG_TEMP integration for partial catalog publication."""
import copy,json,tempfile,unittest,uuid,os
from pathlib import Path
from unittest.mock import patch
from sqlalchemy import text
from kpl_concept_cons_publication import engine_for_database,atomic_write_json
import kpl_concept_partition_workflow as flow
from manage_kpl_concept_partition import confirmation
from argparse import Namespace
ROOT=flow.PROJECT_ROOT;REVIEW=ROOT/'reports/catalog_scope_closeout_20261101';DAY='20260824'
def insert_rows(conn,table,records):
    if not records:return
    columns=list(records[0])
    values=[('CAST(:'+c+' AS jsonb)' if c in ['source_parameters','quality_summary'] else ':'+c) for c in columns]
    data=[{k:json.dumps(v) if k in ['source_parameters','quality_summary'] else v for k,v in r.items()} for r in records]
    conn.execute(text('INSERT INTO pg_temp."'+table+'" ('+','.join('"'+c+'"' for c in columns)+') VALUES ('+','.join(values)+')'),data)

class PartialPublicationUnitTests(unittest.TestCase):
    def test_superset_refuses_empty_shrink_changed_or_duplicate(self):
        r=dict(trade_date=DAY,ts_code='000001.KP',con_code='000001.SZ',name='x',con_name='x',desc='',hot_num=1)
        new=[r,dict(r,con_code='000002.SZ')]
        self.assertEqual(flow.check_superset(DAY,[r],new),1)
        for old,candidate in [([],new),(new,[r]),([r],[r]),([r],[dict(r,hot_num=2),new[1]]),([r],[r,r])]:
            with self.subTest(old=len(old),candidate=len(candidate)),self.assertRaises(ValueError):flow.check_superset(DAY,old,candidate)
    def test_snapshot_fingerprint_covers_provenance_not_only_count(self):
        a={'raw':[{'hot_num':1,'fetched_at':'a'}]}
        with self.assertRaises(ValueError):flow.assert_snapshot(a,{'raw':[{'hot_num':1,'fetched_at':'b'}]})
    def test_apply_confirmation_is_exact(self):
        plan=dict(target_database='stock_db',start_date=DAY,raw_rows=2464,publication_run_id='id')
        args=Namespace(apply=True,confirm_target='stock_db',confirm_date=DAY,confirm_rows=2464,confirm_run_id='id')
        confirmation('publish',plan,args);confirmation('rollback',plan,args)
        for field,value in [('confirm_target','other'),('confirm_date','20260825'),('confirm_rows',2046)]:
            bad=copy.copy(args);setattr(bad,field,value)
            with self.assertRaises(ValueError):confirmation('publish',plan,bad)
        bad=copy.copy(args);bad.confirm_run_id='other'
        with self.assertRaises(ValueError):confirmation('rollback',plan,bad)

@unittest.skipUnless(os.environ.get("RUN_PG_TEMP_INTEGRATION")=="1", "explicit PG_TEMP integration opt-in")
class PartialPublicationPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine=engine_for_database('stock_db');cls.conn=cls.engine.connect()
        flow.context(cls.conn)
        cls.public_before=flow.snapshot(cls.conn,DAY,'public');cls.conn.rollback()
        with cls.conn.begin():
            flow.context(cls.conn)
            for table in [flow.RUN,flow.PART,flow.RAW]:
                cls.conn.execute(text('CREATE TEMP TABLE "'+table+'" (LIKE public."'+table+'" INCLUDING ALL) ON COMMIT PRESERVE ROWS'))
            cls.conn.execute(text("SET LOCAL search_path=pg_temp,public"))
            cls.conn.execute(text('ALTER TABLE pg_temp.limit_event_partitions ADD FOREIGN KEY (run_id,source_endpoint) REFERENCES pg_temp.limit_event_ingest_runs(run_id,source_endpoint)'))
            cls.conn.execute(text('ALTER TABLE pg_temp.raw_kpl_concept_cons ADD FOREIGN KEY (ingest_run_id,source_endpoint) REFERENCES pg_temp.limit_event_ingest_runs(run_id,source_endpoint)'))
        cls.results=[]
    @classmethod
    def tearDownClass(cls):
        try:
            cls.conn.rollback();flow.context(cls.conn)
            current=flow.snapshot(cls.conn,DAY,'public')
            if flow.fingerprint(current)!=flow.fingerprint(cls.public_before):
                raise AssertionError('PUBLIC TABLES CHANGED DURING TEMP TESTS')
            cls.conn.rollback()
            report_value=os.environ.get('PARTIAL_WORKFLOW_TEST_REPORT_DIR')
            report=Path(report_value).resolve() if report_value else None
            if report and not report.is_relative_to(ROOT/'reports'):
                raise ValueError('integration report must be inside workspace reports')
            if report:report.mkdir(parents=True,exist_ok=True)
            if report:atomic_write_json(report/'temp_integration_proof.json',dict(
                tests=cls.results,public_before_sha256=flow.fingerprint(cls.public_before),
                public_after_sha256=flow.fingerprint(current),public_target_rows=len(current['raw']),
                actual_candidate_rows=2464,real_constraints_cloned=True,foreign_keys_added=True,
                shared_old_run_and_other_day_sentinel_tested=True,
                persistent_production_writes=0,temporary_table_writes_performed=True))
        finally:
            cls.conn.close();cls.engine.dispose()
    def setUp(self):
        self.conn=self.__class__.conn
        self.conn.rollback()
        with self.conn.begin():
            flow.context(self.conn);self.conn.execute(text('SET LOCAL search_path=pg_temp,public'))
            identities=flow.snapshot(self.conn,DAY)['relations']
            if not all(r['namespace'].startswith('pg_temp_') for r in identities.values()):
                raise AssertionError('TEMP ISOLATION FAILED')
            self.conn.execute(text('TRUNCATE TABLE pg_temp.raw_kpl_concept_cons,pg_temp.limit_event_partitions,pg_temp.limit_event_ingest_runs'))
            seed=copy.deepcopy(self.public_before)
            # Simulate a shared historical run and an unrelated next-day raw row.
            old_id=seed['raw'][0]['ingest_run_id']
            for run in seed['runs']:
                if run['run_id']==old_id:
                    run['end_date']='20260825';run['written_row_count']+=1;run['received_row_count']+=1;run['published_partition_count']+=1
            extra=copy.deepcopy(seed['raw'][0]);extra['trade_date']='20260825'
            sentinel=copy.deepcopy(seed['partitions'][0]);sentinel.update(partition_id=str(uuid.uuid4()),trade_date='20260825',raw_row_count=1,validated_row_count=1)
            insert_rows(self.conn,flow.RUN,seed['runs']);insert_rows(self.conn,flow.PART,seed['partitions']+[sentinel])
            insert_rows(self.conn,flow.RAW,seed['raw']+[extra])
        self.temp=tempfile.TemporaryDirectory(prefix='concept_partial_');self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        with self.conn.begin():
            flow.context(self.conn);self.conn.execute(text('SET LOCAL search_path=pg_temp,public'))
            self.before=flow.snapshot(self.conn,DAY)
            self.outside=flow.snapshot(self.conn,'20260825')
            with patch.object(flow,'git_state',return_value=('a'*40,True)):
                self.plan=flow.prepare(self.conn,database='stock_db',day=DAY,review_root=REVIEW,output=self.root/'plan')
            self.plan_path=self.root/'plan/plan.json'
            flow.backup(self.conn,self.plan_path,self.root/'backup')
            self.backup_path=self.root/'backup/manifest.json'
    def tearDown(self):
        self.conn.rollback();self.__class__.results.append(self.id().rsplit('.',1)[-1])
    def start(self):
        flow.context(self.conn);self.conn.execute(text('SET LOCAL search_path=pg_temp,public'))
    def published(self,fault=None):
        self.start();return flow.publish(self.conn,self.plan_path,self.backup_path,fault=fault)
    def current(self):
        self.start();return flow.snapshot(self.conn,DAY)
    def test_full_publish_verify_rollback_restores_418_and_preserves_other_day(self):
        self.assertEqual(len(self.before['raw']),418)
        receipt=self.published();self.conn.commit()
        self.start();state=flow.verify_published(self.conn,self.plan,receipt)
        self.assertEqual(len(state['raw']),2464)
        outside=flow.snapshot(self.conn,'20260825')
        # Shared old run rows remain byte-identical; no next-day raw or partition changed.
        self.assertEqual(outside,self.outside)
        restored=flow.rollback(self.conn,self.plan_path,self.backup_path,receipt);self.conn.commit()
        self.assertEqual(restored['restored_snapshot_sha256'],flow.fingerprint(self.before))
        self.assertEqual(self.current(),self.before)
    def test_error_after_delete_is_atomic_even_if_outer_transaction_commits(self):
        def fail(stage):
            if stage=='after_delete':raise RuntimeError('injected')
        with self.assertRaises(RuntimeError):self.published(fail)
        self.conn.commit();self.assertEqual(self.current(),self.before)
    def test_error_after_insert_rolls_back_raw_and_control_rows(self):
        def fail(stage):
            if stage=='after_insert':raise RuntimeError('injected')
        with self.assertRaises(RuntimeError):self.published(fail)
        self.conn.commit();self.assertEqual(self.current(),self.before)
    def test_rollback_error_preserves_published_state(self):
        receipt=self.published();self.conn.commit();after=self.current()
        def fail(stage):raise RuntimeError('injected')
        with self.assertRaises(RuntimeError):flow.rollback(self.conn,self.plan_path,self.backup_path,receipt,fault=fail)
        self.conn.commit();self.assertEqual(self.current(),after)
    def test_same_count_metadata_drift_blocks_publish(self):
        self.start();self.conn.execute(text("UPDATE pg_temp.raw_kpl_concept_cons SET updated_at=updated_at+interval '1 second' WHERE ctid=(SELECT ctid FROM pg_temp.raw_kpl_concept_cons WHERE trade_date=:d LIMIT 1)"),dict(d=DAY))
        self.conn.commit();changed=self.current()
        with self.assertRaisesRegex(ValueError,'snapshot changed'):self.published()
        self.conn.commit();self.assertEqual(self.current(),changed)
    def test_same_count_business_drift_blocks_publish(self):
        self.start();self.conn.execute(text("UPDATE pg_temp.raw_kpl_concept_cons SET hot_num=hot_num+1 WHERE ctid=(SELECT ctid FROM pg_temp.raw_kpl_concept_cons WHERE trade_date=:d LIMIT 1)"),dict(d=DAY))
        self.conn.commit();changed=self.current()
        with self.assertRaises(ValueError):self.published()
        self.assertEqual(self.current(),changed)
    def test_backup_tamper_blocks_before_writes(self):
        path=self.backup_path.parent/'snapshot.json';path.write_text(path.read_text()+' ')
        with self.assertRaisesRegex(ValueError,'backup file changed'):self.published()
        self.assertEqual(self.current(),self.before)
    def test_candidate_file_tamper_blocks_before_writes(self):
        path=Path(self.plan['run_dir'])/'partitions'/(DAY+'.csv.gz')
        with path.open('ab') as f:f.write(b'bad')
        with self.assertRaises(ValueError):self.published()
        self.assertEqual(self.current(),self.before)
    def test_post_publication_drift_blocks_rollback(self):
        receipt=self.published();self.conn.commit();self.start()
        self.conn.execute(text("UPDATE pg_temp.raw_kpl_concept_cons SET updated_at=updated_at+interval '1 second' WHERE ctid=(SELECT ctid FROM pg_temp.raw_kpl_concept_cons WHERE trade_date=:d LIMIT 1)"),dict(d=DAY))
        self.conn.commit();changed=self.current()
        with self.assertRaises(ValueError):flow.rollback(self.conn,self.plan_path,self.backup_path,receipt)
        self.assertEqual(self.current(),changed)
    def test_foreign_date_in_new_run_blocks_rollback(self):
        receipt=self.published();self.conn.commit();self.start()
        extra=copy.deepcopy(self.before['raw'][0]);extra.update(trade_date='20260826',ingest_run_id=self.plan['publication_run_id'])
        insert_rows(self.conn,flow.RAW,[extra]);self.conn.commit();self.start()
        with self.assertRaisesRegex(ValueError,'outside'):flow.rollback(self.conn,self.plan_path,self.backup_path,receipt)
        self.assertEqual(len(self.current()['raw']),2464)
    def test_pending_receipt_verifies_after_commit_for_recovery(self):
        receipt=self.published();self.assertFalse(receipt['transaction_committed']);self.conn.commit()
        self.start();self.assertEqual(len(flow.verify_published(self.conn,self.plan,receipt)['raw']),2464)
    def test_dirty_plan_cannot_use_production_write_entry(self):
        with self.assertRaisesRegex(ValueError,'clean committed'):flow.read_plan(self.plan_path,for_write=True)
        self.assertEqual(self.current(),self.before)
    def test_republish_and_repeat_rollback_are_rejected(self):
        receipt=self.published();self.conn.commit()
        with self.assertRaises(ValueError):self.published()
        self.start();flow.rollback(self.conn,self.plan_path,self.backup_path,receipt);self.conn.commit()
        with self.assertRaises(ValueError):flow.rollback(self.conn,self.plan_path,self.backup_path,receipt)
        self.assertEqual(self.current(),self.before)
    def test_bad_inserted_source_hash_is_rejected_atomically(self):
        def corrupt(stage):
            if stage=='after_insert':
                self.conn.execute(text("UPDATE pg_temp.raw_kpl_concept_cons SET source_row_hash=:h WHERE ctid=(SELECT ctid FROM pg_temp.raw_kpl_concept_cons WHERE trade_date=:d LIMIT 1)"),dict(h='0'*64,d=DAY))
        with self.assertRaisesRegex(ValueError,'source row hash'):self.published(corrupt)
        self.conn.commit();self.assertEqual(self.current(),self.before)
    def test_wrong_database_prepare_rejected(self):
        self.start()
        with self.assertRaisesRegex(ValueError,'database'):flow.prepare(self.conn,database='other',day=DAY,review_root=REVIEW,output=self.root/'bad')

if __name__=='__main__':unittest.main()
