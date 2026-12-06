import unittest

from probe_limit_event_sources import REQUIRED_COLUMNS
from research_expanded_integrity import reconcile,semantic_row,lineage
from capture_expanded_integrity import normalized_sql,staged_rows,load_lineage
from audit_expanded_identity import validate_history,RequestGate,capture_name
from unittest.mock import Mock,patch
from concurrent.futures import ThreadPoolExecutor
import pandas as pd
from audit_expanded_raw_archives import original_csv_hash,match_database_rows,verify_archive
import csv
import gzip
from tempfile import TemporaryDirectory
from pathlib import Path
from historical_identity_replay import sha,write_json


class IntegrityTests(unittest.TestCase):
    day = '20260824'

    def row(self):
        return dict(ts_code='000001.KP',name='theme',con_name='stock',con_code='000001.SZ',
                    trade_date=self.day,desc='text',hot_num=3)

    def test_numeric_storage_representation_is_not_conflict(self):
        a,b = self.row(),dict(self.row(),hot_num='3.000')
        r = reconcile('kpl_concept_cons',self.day,[a],[b])
        self.assertTrue(r['common_semantic_hash_equal'])
        self.assertEqual(r['changes'],[])

    def test_business_field_conflict_blocks(self):
        r = reconcile('kpl_concept_cons',self.day,[self.row()],[dict(self.row(),desc='new')])
        self.assertEqual(r['status'],'blocked_field_or_key_conflict')
        self.assertEqual(r['changed_fields'],{'desc':1})

    def test_removal_blocks_but_extension_is_not_completeness_claim(self):
        row = self.row()
        self.assertEqual(reconcile('kpl_concept_cons',self.day,[row],[])['status'],
                         'blocked_field_or_key_conflict')
        result = reconcile('kpl_concept_cons',self.day,[],[row])
        self.assertEqual(result['status'],'semantic_reconciliation_pass')
        self.assertTrue(result['semantic_hash_is_not_original_csv_hash'])

    def test_wrong_day_duplicate_and_missing_field_fail(self):
        for rows in [[self.row(),self.row()],[dict(self.row(),trade_date='20260825')]]:
            with self.assertRaises(ValueError):
                reconcile('kpl_concept_cons',self.day,[],rows)
        row=self.row(); del row['desc']
        with self.assertRaises(ValueError):
            semantic_row('kpl_concept_cons',row)

    def test_nonfinite_and_boolean_are_not_numeric_values(self):
        for val in [True,float('nan'),'Infinity']:
            with self.assertRaises(ValueError):
                semantic_row('kpl_concept_cons',dict(self.row(),hot_num=val))

    def test_row_order_does_not_change_hashes(self):
        rows=[self.row(),dict(self.row(),con_code='000002.SZ')]
        self.assertEqual(reconcile('kpl_concept_cons',self.day,rows,rows),
                         reconcile('kpl_concept_cons',self.day,rows[::-1],rows[::-1]))

    def test_missing_lineage_fails_closed(self):
        result=lineage('kpl_concept_cons',self.day,[self.row()],{},[])
        self.assertEqual(result['chain_status'],'blocked')
        self.assertFalse(result['original_source_hash_recomputed'])

    def test_valid_chain_does_not_certify_raw_csv_hash(self):
        row=dict(self.row(),ingest_run_id='run',source_endpoint='kpl_concept_cons',source_row_hash='a'*64)
        run=dict(source_endpoint='kpl_concept_cons',status='published',start_date=self.day,end_date=self.day)
        part=dict(run_id='run',trade_date=self.day,source_endpoint='kpl_concept_cons',status='published',
                  hit_source_limit=False,raw_row_count=1,validated_row_count=1)
        r=lineage('kpl_concept_cons',self.day,[row],{'run':run},[part])
        self.assertEqual(r['issues'],[])
        self.assertFalse(r['original_source_hash_recomputed'])
        part['validated_row_count']=2
        self.assertEqual(lineage('kpl_concept_cons',self.day,[row],{'run':run},[part])['chain_status'],'blocked')

    def test_read_only_sql_uses_recordsets_without_temp_tables(self):
        sql=normalized_sql()
        self.assertEqual(sql.count('jsonb_populate_recordset'),2)
        self.assertNotIn('CREATE',sql)

    def test_staged_provenance_never_becomes_observed_forward(self):
        row=dict.fromkeys(REQUIRED_COLUMNS['kpl_list'])
        r=staged_rows('kpl_list',[row],'artifact-hash','2026-10-23T00:00:00+00:00')[0]
        self.assertEqual(r['availability_quality'],'unknown')
        self.assertIsNone(r['available_at'])
        self.assertEqual(r['history_quality'],'availability_unknown')

    def test_numeric_comparison_never_rounds_long_decimals(self):
        a=dict(self.row(),hot_num='123456789012345678901234567890.123456789')
        b=dict(a,hot_num='123456789012345678901234567890.123456788')
        self.assertFalse(reconcile('kpl_concept_cons',self.day,[a],[b])['common_semantic_hash_equal'])

    def test_missing_batch_tables_remain_unverified_without_querying_them(self):
        conn=Mock(); conn.execute.return_value.scalar_one.return_value=False
        self.assertEqual(load_lineage(conn,['run']),([],[],False))
        self.assertEqual(conn.execute.call_count,1)

    def test_name_response_wrong_symbol_empty_duplicate_and_cap_rejected(self):
        row=dict(ts_code='000001.SZ',name='name',start_date='20200101',end_date=None,
                 ann_date='20191231',change_reason='initial')
        self.assertEqual(len(validate_history('000001.SZ',pd.DataFrame([row]))),1)
        for frame in [pd.DataFrame(columns=row),pd.DataFrame([dict(row,ts_code='000002.SZ')]),
                      pd.DataFrame([row,row]),pd.DataFrame([dict(row,change_reason=str(i)) for i in range(1000)])]:
            with self.assertRaises(ValueError):
                validate_history('000001.SZ',frame)

    def test_shared_concurrent_budget_is_never_exceeded(self):
        gate=RequestGate(7,0)
        def reserve(_):
            try:
                gate.reserve()
                return True
            except RuntimeError:
                return False
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(reserve,range(20)))
        self.assertEqual(sum(results),7)
        self.assertEqual(gate.count,7)

    def test_rate_gate_spaces_starts_and_stops_at_budget(self):
        with patch('audit_expanded_identity.time.monotonic',side_effect=[10,10.1,10.65]), \
             patch('audit_expanded_identity.time.sleep') as sleep:
            gate=RequestGate(2,.65)
            gate.reserve();gate.reserve()
            self.assertAlmostEqual(sleep.call_args.args[0],.55)
            with self.assertRaises(RuntimeError):
                gate.reserve()

    def test_retry_still_consumes_global_budget(self):
        gate=RequestGate(2,0)
        with patch('audit_expanded_identity.get_tushare_pro') as provider:
            provider.return_value.namechange.side_effect=RuntimeError('failed')
            with self.assertRaises(RuntimeError):
                capture_name('000001.SZ',gate)
        self.assertEqual(gate.count,2)

    def test_injected_provider_never_reinitializes_sdk_in_workers(self):
        row=dict(ts_code='000001.SZ',name='name',start_date='20200101',end_date=None,
                 ann_date='20191231',change_reason='initial')
        pro=Mock();pro.namechange.return_value=pd.DataFrame([row])
        gate=RequestGate(8,0)
        with patch('audit_expanded_identity.get_tushare_pro') as initialize:
            with ThreadPoolExecutor(max_workers=4) as pool:
                rows=list(pool.map(lambda _:capture_name('000001.SZ',gate,pro),range(8)))
            initialize.assert_not_called()
        self.assertEqual(len(rows),8)
        self.assertEqual(gate.count,8)

    def test_csv_hash_preserves_original_numeric_spelling(self):
        row=dict(self.row(),hot_num='3')
        self.assertNotEqual(original_csv_hash('kpl_concept_cons',row),
                            original_csv_hash('kpl_concept_cons',dict(row,hot_num='3.0')))
        with self.assertRaises(ValueError):
            original_csv_hash('kpl_concept_cons',self.row())

    def test_semantic_equality_does_not_hide_source_hash_disagreement(self):
        row=dict(self.row(),hot_num='3')
        row['source_row_hash']=original_csv_hash('kpl_concept_cons',row)
        db=dict(row,hot_num='3.000')
        self.assertTrue(match_database_rows('kpl_concept_cons',self.day,[db],[row]))
        self.assertFalse(match_database_rows('kpl_concept_cons',self.day,
                         [dict(db,source_row_hash='f'*64)],[row]))

    def test_archive_chain_detects_tampered_original_row_even_with_new_file_hash(self):
        with TemporaryDirectory() as directory:
            folder=Path(directory); (folder/'partitions').mkdir()
            file=folder/'partitions'/f'{self.day}.csv.gz'
            row=dict(self.row(),hot_num='3')
            row['source_row_hash']=original_csv_hash('kpl_concept_cons',row)
            def persist(row):
                with gzip.open(file,'wt',encoding='utf-8',newline='') as stream:
                    writer=csv.DictWriter(stream,fieldnames=list(row));writer.writeheader();writer.writerow(row)
                meta=dict(source_endpoint='kpl_concept_cons',trade_date=self.day,file=file.name,
                          file_sha256=sha(file),rows=1)
                write_json(file.with_name(self.day+'.json'),meta)
                with (folder/'summary.csv').open('w',newline='') as stream:
                    writer=csv.DictWriter(stream,fieldnames=['trade_date','file_sha256','rows'])
                    writer.writeheader();writer.writerow(dict(trade_date=self.day,file_sha256=sha(file),rows=1))
                write_json(folder/'manifest.json',dict(source_endpoint='kpl_concept_cons',status='complete',
                           summary_sha256=sha(folder/'summary.csv')))
            persist(row)
            self.assertEqual(len(verify_archive('kpl_concept_cons',self.day,file)[0]),1)
            persist(dict(row,hot_num='4'))
            with self.assertRaisesRegex(ValueError,'row hash'):
                verify_archive('kpl_concept_cons',self.day,file)


if __name__=='__main__':
    unittest.main()
