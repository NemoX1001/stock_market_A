import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from research_strategy_sources import (checked_rows, identity_index, preview_flags,
                                      CONCEPT_COLUMNS, RAW_EVENT_COLUMNS, FrozenStrategySources)
from capture_factor_snapshot import sha, seal, read


class StrategySourcesTests(unittest.TestCase):
    def concept(self, code='BK002', heat=2):
        return dict(trade_date='20261022', ts_code=code, name='题材', con_code='600000.SH', hot_num=heat)

    def test_projection_preserves_original_order_and_heat(self):
        rows=[self.concept('BK002', 2), self.concept('BK001', 9)]
        result=checked_rows(rows, CONCEPT_COLUMNS, '20261022', keys=('trade_date','ts_code','con_code'))
        self.assertEqual(result.ts_code.tolist(), ['BK002','BK001'])
        self.assertEqual(result.hot_num.tolist(), [2,9])
        self.assertEqual(rows[0]['hot_num'],2)

    def test_unknown_source_is_not_empty_and_wrong_day_is_rejected(self):
        with self.assertRaises(ValueError): checked_rows(None, CONCEPT_COLUMNS, '20261022')
        with self.assertRaises(ValueError): checked_rows([self.concept()], CONCEPT_COLUMNS, '20261021')
        with self.assertRaises(ValueError): checked_rows([{}], CONCEPT_COLUMNS, '20261022')

    def test_known_empty_keeps_consumer_columns(self):
        result=checked_rows([], RAW_EVENT_COLUMNS, '20261022')
        self.assertTrue(result.empty)
        self.assertEqual(result.columns.tolist(), RAW_EVENT_COLUMNS)

    def test_duplicate_memberships_rejected(self):
        with self.assertRaises(ValueError):
            checked_rows([self.concept(),self.concept()],CONCEPT_COLUMNS,'20261022',
                         keys=('trade_date','ts_code','con_code'))

    def test_identity_closure_not_filled_with_latest_name(self):
        events=[dict(trade_date='20261022',ts_code='600000.SH')]
        with self.assertRaises(ValueError): identity_index([],events)
        ids=[dict(event_key=['20261022','600000.SH'],date='20261022',symbol='600000.SH',
                  name=None,status='conflict',st_name_flag=None,reasons=['unknown'])]
        result=identity_index(ids,events)
        self.assertIsNone(result['20261022','600000.SH']['name'])
        self.assertEqual(result['20261022','600000.SH']['status'],'conflict')
        result['20261022','600000.SH']['reasons'].append('changed')
        self.assertEqual(ids[0]['reasons'],['unknown'])

    def test_duplicate_identity_and_wrong_key_rejected(self):
        events=[dict(trade_date='20261022',ts_code='600000.SH')]
        record=dict(event_key=['20261022','600000.SH'],date='20261022',symbol='600000.SH')
        with self.assertRaises(ValueError): identity_index([record,record],events)
        with self.assertRaises(ValueError): identity_index([dict(record,date='20261021')],events)

    def test_cli_preview_distinguishes_candidate_source_from_database(self):
        result=preview_flags(0,20,30,20)
        self.assertTrue(result['native_cli_preview_required_on_frozen_database'])
        self.assertFalse(result['effective_preview_required'])
        self.assertFalse(result['substitute_path_executed'])

    def test_both_sources_empty_cannot_be_preview_fallback(self):
        result=preview_flags(0,0,20,30)
        self.assertTrue(result['native_cli_both_event_sources_empty'])
        self.assertFalse(result['native_cli_preview_required_on_frozen_database'])
        with self.assertRaises(ValueError): preview_flags(False,1,1,1)

    def test_factor_file_change_after_initial_verification_is_rejected(self):
        with TemporaryDirectory() as temporary:
            root=Path(temporary); folder=root/'reports'/'factor'; folder.mkdir(parents=True)
            path=folder/'data.json'; path.write_text('[]'); seal(folder)
            obj=FrozenStrategySources.__new__(FrozenStrategySources)
            obj.root=root; obj.factor_root=folder; obj.factor_manifest=read(folder/'checksums.json')
            obj.factor_manifest_sha256=sha(folder/'checksums.json'); obj.source_refs={}
            obj._record(path)
            path.write_text('[1]')
            with self.assertRaises(ValueError): obj._record(path)

    def test_undeclared_factor_file_is_not_admitted(self):
        with TemporaryDirectory() as temporary:
            root=Path(temporary); folder=root/'reports'/'factor'; folder.mkdir(parents=True)
            (folder/'data.json').write_text('[]'); seal(folder)
            obj=FrozenStrategySources.__new__(FrozenStrategySources)
            obj.root=root; obj.factor_root=folder; obj.factor_manifest=read(folder/'checksums.json')
            obj.factor_manifest_sha256=sha(folder/'checksums.json'); obj.source_refs={}
            unknown=folder/'unknown.json'; unknown.write_text('[]')
            with self.assertRaises(ValueError): obj._record(unknown)


if __name__=='__main__': unittest.main()
