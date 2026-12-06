import unittest
from copy import deepcopy
from probe_limit_event_sources import REQUIRED_COLUMNS,KPL_TAGS
from backfill_kpl_list_dry_run import normalize_source_frame,source_row_hash
from audit_expanded_raw_archives import original_csv_hash
from research_source_lineage_bridge import exact_rows,formal_metadata,research_import
import pandas as pd

DAY='20261008';RUN='test-run';STAMP='2026-10-21T07:04:20.136696+00:00'
class SourceRowsTests(unittest.TestCase):
    def data(self):
        source={f:'' for f in REQUIRED_COLUMNS['kpl_list']}
        source.update(trade_date=DAY,ts_code='000001.SZ',tag=KPL_TAGS[0],amount='1.0')
        source['source_row_hash']=original_csv_hash('kpl_list',source)
        stored=dict(source,amount='1',source_endpoint='kpl_list',ingest_run_id=RUN)
        return [source],{'frozen':[stored]}
    def test_numeric_semantics_equal_but_original_text_hash_retained(self):
        source,obs=self.data()
        self.assertEqual(exact_rows('kpl_list',DAY,RUN,source,obs)['rows'],1)
    def test_changed_business_fact_rejected(self):
        source,obs=self.data();obs['frozen'][0]['amount']='2'
        with self.assertRaises(ValueError):exact_rows('kpl_list',DAY,RUN,source,obs)
    def test_hash_or_batch_changes_rejected(self):
        for field,val in [('source_row_hash','0'*64),('ingest_run_id','other'),('source_endpoint','limit_list_d')]:
            source,obs=self.data();obs['frozen'][0][field]=val
            with self.subTest(field=field),self.assertRaises(ValueError):exact_rows('kpl_list',DAY,RUN,source,obs)
    def test_db_numeric_reformat_not_accepted_as_original_text(self):
        source,obs=self.data();source[0]['amount']=1
        with self.assertRaises(ValueError):exact_rows('kpl_list',DAY,RUN,source,obs)
    def test_duplicate_or_missing_keys_rejected(self):
        source,obs=self.data()
        for bad in [source+source,[]]:
            with self.assertRaises(ValueError):exact_rows('kpl_list',DAY,RUN,bad,obs)
    def test_missing_observation_rejected(self):
        source,_=self.data()
        with self.assertRaises(ValueError):exact_rows('kpl_list',DAY,RUN,source,{})

class ResearchImportTests(unittest.TestCase):
    def data(self):
        payloads=[];rows=[]
        for tag in KPL_TAGS:
            row={f:'' for f in REQUIRED_COLUMNS['kpl_list']}
            row.update(trade_date=DAY,ts_code='000001.SZ',tag=tag,amount=1.)
            rows.append(row);payloads.append({'data':[row]})
        frame=normalize_source_frame(pd.DataFrame(rows));frame['source_row_hash']=frame.apply(source_row_hash,axis=1)
        obs={'frozen':[dict(r,source_endpoint='kpl_list',ingest_run_id=RUN,fetched_at=STAMP,
            available_at=None,availability_quality='unknown',history_quality='availability_unknown') for r in frame.to_dict('records')]}
        progress={'database':'stock_research_20261021_1008_1009','imports':[dict(date=DAY,rows=len(rows))]}
        return payloads,obs,progress
    def test_reconstruction_passes_without_pretending_formal_publication(self):
        p,o,r=self.data();v=research_import(DAY,RUN,p,o,r,STAMP)
        self.assertTrue(v['raw_response_reconstruction_verified']);self.assertFalse(v['formal_publication_verified'])
        self.assertFalse(v['historical_availability_verified'])
    def test_wrong_tag_day_or_count_rejected(self):
        for field,value in [('trade_date','20261009'),('tag','unknown')]:
            p,o,r=self.data();p[0]['data'][0][field]=value
            with self.subTest(field=field),self.assertRaises(ValueError):research_import(DAY,RUN,p,o,r,STAMP)
        p,o,r=self.data();r['imports'][0]['rows']=99
        with self.assertRaises(ValueError):research_import(DAY,RUN,p,o,r,STAMP)
    def test_missing_tag_file_rejected(self):
        p,o,r=self.data()
        with self.assertRaises(ValueError):research_import(DAY,RUN,p[:-1],o,r,STAMP)
    def test_availability_cannot_be_promoted(self):
        for field,value in [('available_at',STAMP),('availability_quality','verified'),('fetched_at','2026-10-22T00:00:00+00:00')]:
            p,o,r=self.data();o['frozen'][0][field]=value
            with self.subTest(field=field),self.assertRaises(ValueError):research_import(DAY,RUN,p,o,r,STAMP)

class FormalMetadataTests(unittest.TestCase):
    def data(self):
        h={k:format(i+1,'064x') for i,k in enumerate(['archive','manifest','summary','plan'])}
        run=dict(run_id=RUN,source_endpoint='limit_list_d',status='published',start_date=DAY,end_date=DAY,
            git_dirty=False,written_row_count=1,published_partition_count=1,failed_partition_count=0,
            code_commit='commit',manifest_sha256=h['manifest'],script_sha256='publisher',
            source_parameters=dict(plan_sha256=h['plan'],dry_run_manifest_sha256=h['manifest'],dry_run_summary_sha256=h['summary']))
        part=dict(run_id=RUN,trade_date=DAY,source_endpoint='limit_list_d',status='published',hit_source_limit=False,
            raw_row_count=1,validated_row_count=1,partition_sha256=h['archive'],request_parameters_sha256='request')
        plan=dict(publication_run_id=RUN,target_database='stock_db',status='validated',raw_rows=1,start_date=DAY,end_date=DAY,
            git_dirty=False,publication_git_commit='commit',dry_run_manifest_sha256=h['manifest'],
            dry_run_summary_sha256=h['summary'],script_sha256={'scripts/publish_limit_list_d.py':'publisher'})
        receipt=dict(publication_run_id=RUN,status='published',target_database='stock_db',raw_rows=1,
            transaction_committed=True,plan_sha256=h['plan'],dry_run_manifest_sha256=h['manifest'])
        meta=dict(source_endpoint='limit_list_d',trade_date=DAY,rows=1,file_sha256=h['archive'],request_parameters_sha256='request')
        return run,part,plan,receipt,meta,h
    def test_full_formal_chain_passes(self):
        self.assertTrue(formal_metadata(DAY,RUN,1,*self.data())['formal_publication_verified'])
    def test_bad_cap_count_hash_registry_or_receipt_rejected(self):
        for index,field,value in [(0,'status','pending'),(1,'hit_source_limit',True),(1,'validated_row_count',2),
            (1,'partition_sha256','0'*64),(2,'target_database','other'),(3,'transaction_committed',False)]:
            args=list(self.data());args[index][field]=value
            with self.subTest(field=field),self.assertRaises(ValueError):formal_metadata(DAY,RUN,1,*args)
    def test_missing_digest_not_allowed_to_match_missing_fields(self):
        args=list(self.data());args[-1]['manifest']=None
        with self.assertRaises(ValueError):formal_metadata(DAY,RUN,1,*args)

if __name__=='__main__':unittest.main()
