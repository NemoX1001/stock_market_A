import copy
import unittest

from historical_identity import resolve_identity
from research_identity_display_v2 import definition,display_core,resolve_display_identity


class DisplayIdentityV2Tests(unittest.TestCase):
    code = '688001.SH'
    day = '20261008'

    def history(self,code=None,name='Example',ann='20200101'):
        return [dict(ts_code=code or self.code,name=name,start_date='20200101',
                     end_date=None,ann_date=ann)]

    def test_v1_stays_blocked_v2_only_resolves_documented_marker(self):
        history,names = self.history(),['Example','Example-U']
        self.assertEqual(resolve_identity(self.code,self.day,history,event_names=names)['status'],'conflict')
        result = resolve_display_identity(self.code,self.day,history,names)
        self.assertEqual(result['status'],'name_evidence_consistent')
        self.assertEqual(result['name'],'Example')
        self.assertEqual(result['display_comparison']['event_names'],names)
        self.assertFalse(result['st_name_flag'])

    def test_no_symbol_exception_and_no_other_board_relaxation(self):
        for code in ['600001.SH','000001.SZ','300001.SZ','920001.BJ']:
            result = resolve_display_identity(code,self.day,self.history(code),['Example-U'])
            self.assertEqual(result['status'],'conflict')

    def test_before_effective_rule_date_remains_conflict(self):
        result = resolve_display_identity(self.code,'20250712',self.history(),['Example-U'])
        self.assertEqual(result['status'],'conflict')

    def test_no_stripping_st_w_uw_prefix_or_arbitrary_letters(self):
        for name in ['STExample-U','Example-W','Example-UW','NExample-U','Other-U','ExampleU','Example-U-U']:
            self.assertEqual(resolve_display_identity(self.code,self.day,self.history(),[name])['status'],'conflict')
        self.assertEqual(display_core(self.code,self.day,'*STExample-U'),'*STEXAMPLE')

    def test_unknown_ann_date_or_overlap_not_rescued_by_marker(self):
        for rows in [self.history(ann=None),self.history()*2,self.history(ann='20270101')]:
            self.assertEqual(resolve_display_identity(self.code,self.day,rows,['Example-U'])['status'],'unknown')

    def test_original_records_and_names_not_modified(self):
        rows,names = self.history(),['Example-U']
        original = copy.deepcopy(rows)
        resolve_display_identity(self.code,self.day,rows,names)
        self.assertEqual(rows,original)
        self.assertEqual(names,['Example-U'])

    def test_policy_v2_preserves_preview_and_strategy_rules(self):
        c = definition()
        self.assertEqual(c['policy_id'],'research_non_st_universe_v2')
        self.assertTrue(c['outputs_preview'])
        self.assertFalse(c['returns_computed'])
        self.assertIn('without extra first-board/leader',c['selection_rules'])


if __name__=='__main__':
    unittest.main()
