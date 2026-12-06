import copy
import unittest

import pandas as pd

from research_non_st_universe import (
    classify,contract,dependency_calendar,filter_context,validate_st_snapshot,
)


class NonStUniverseTests(unittest.TestCase):
    day = '20261008'
    st = '000001.SZ'
    normal = '000002.SZ'

    def snapshot(self,**changes):
        value = dict(endpoint='stock_st',trade_date=self.day,response_complete=True,
            records=[dict(ts_code=self.st,name='ST Test',trade_date=self.day,type='ST')])
        value.update(changes)
        return value

    def event(self,code=None,**changes):
        value = dict(trade_date=self.day,ts_code=code or self.st,event_type='U',
            event_conflict=False,source_gap=True,source_presence='kpl_only')
        value.update(changes)
        return value

    def identity(self,st=True,**changes):
        value = dict(status='name_evidence_consistent',name='ST Test' if st else 'Normal',
                     st_name_flag=st)
        value.update(changes)
        return value

    def run_scope(self,events,identities,snapshot=None):
        return classify(pd.DataFrame(events),{self.day:snapshot or self.snapshot()},identities)

    def test_contract_keeps_outputs_preview_and_frozen_strategy(self):
        c = contract()
        self.assertTrue(c['outputs_preview'])
        self.assertFalse(c['returns_computed'])
        self.assertIn('without extra first-board/leader',c['selection_rules'])

    def test_st_scope_applies_even_when_both_sources_exist(self):
        for presence,gap in [('kpl_only',True),('both',False),('limit_only',True)]:
            with self.subTest(presence=presence):
                r = self.run_scope([self.event(source_presence=presence,source_gap=gap)],
                                   {(self.day,self.st):self.identity()})
                self.assertEqual(r['status'],'scope_validated_research_only')
                self.assertEqual(r['audit'][0]['scope'],'excluded_st_scope')
                self.assertEqual(r['audit'][0]['source_gap'],gap)

    def test_non_st_source_gap_blocks_instead_of_being_dropped(self):
        r = self.run_scope([self.event(self.normal)],
                           {(self.day,self.normal):self.identity(False)})
        self.assertEqual(r['status'],'blocked')
        self.assertIn('non_st_source_gap',r['audit'][0]['reasons'])
        self.assertFalse(r['omitted_keys'])

    def test_unknown_and_conflicting_identity_block_whole_universe(self):
        for status in ['unknown','conflict']:
            r = self.run_scope([self.event()],{(self.day,self.st):self.identity(status=status)})
            with self.assertRaisesRegex(ValueError,'blocked'):
                filter_context(pd.DataFrame(),{}, {},r)

    def test_st_membership_and_name_disagreement_block(self):
        for identity in [self.identity(False),self.identity(name='ST Other')]:
            r = self.run_scope([self.event()],{(self.day,self.st):identity})
            self.assertEqual(r['status'],'blocked')

    def test_event_conflict_blocks_even_outside_tradable_scope(self):
        r = self.run_scope([self.event(event_conflict=True)],
                           {(self.day,self.st):self.identity()})
        self.assertEqual(r['status'],'blocked')

    def test_missing_st_snapshot_never_means_no_st(self):
        r = classify(pd.DataFrame([self.event()]),{}, {(self.day,self.st):self.identity()})
        self.assertEqual(r['status'],'blocked')
        self.assertFalse(r['omitted_keys'])

    def test_string_boolean_cannot_bypass_validation(self):
        r = self.run_scope([self.event(event_conflict='False',source_gap='False')],
                           {(self.day,self.st):self.identity()})
        self.assertEqual(r['status'],'blocked')

    def test_st_snapshot_empty_capped_wrong_day_and_duplicates_rejected(self):
        good = self.snapshot()
        for changes in [dict(records=[]),dict(records=good['records']*1000),
                        dict(records=good['records']*2),dict(trade_date='20261009'),
                        dict(response_complete=False),dict(endpoint='other')]:
            with self.subTest(changes=list(changes)):
                with self.assertRaises(ValueError):
                    validate_st_snapshot(self.day,self.snapshot(**changes))

    def test_context_filter_is_consistent_and_non_mutating(self):
        events = pd.DataFrame([self.event(),self.event(self.normal,source_gap=False,source_presence='both')])
        r = self.run_scope(events.to_dict('records'),{(self.day,self.st):self.identity(),
                           (self.day,self.normal):self.identity(False)})
        raw = {self.day:pd.DataFrame([dict(trade_date=self.day,ts_code=c,tag=t)
            for c,t in [(self.st,'U'),(self.st,'auction'),(self.normal,'U')]])}
        concepts = {self.day:pd.DataFrame([dict(trade_date=self.day,con_code=c,hot_num=123)
            for c in [self.st,self.normal]])}
        before = events.copy(deep=True)
        e,k,c = filter_context(events,raw,concepts,r)
        self.assertEqual(list(e.ts_code),[self.normal])
        self.assertEqual(list(k[self.day].ts_code),[self.normal])
        self.assertEqual(list(c[self.day].con_code),[self.normal])
        self.assertEqual(c[self.day].hot_num.iloc[0],123)
        self.assertEqual(len(raw[self.day]),3)
        pd.testing.assert_frame_equal(events,before)

    def calendar(self):
        return [dict(exchange='SSE',cal_date=d,is_open=1,pretrade_date=p)
            for d,p in [('20261007','20261006'),('20261008','20261007'),('20261009','20261008')]]

    def test_calendar_closure_includes_exact_prior_session(self):
        self.assertEqual(dependency_calendar(self.calendar(),['20261008','20261009']),
                         {'20261008':'20261007','20261009':'20261008'})

    def test_calendar_missing_day_wrong_prior_and_skipped_signal_block(self):
        for rows,days in [(self.calendar()[1:],['20261008','20261009']),
                          (self.calendar()[::2],['20261009'])]:
            with self.assertRaises(ValueError):
                dependency_calendar(rows,days)
        rows = self.calendar()
        rows[-1]['pretrade_date']='20261007'
        with self.assertRaises(ValueError):
            dependency_calendar(rows,['20261008','20261009'])
        with self.assertRaises(ValueError):
            dependency_calendar(self.calendar(),['20261007','20261009'])

    def test_duplicate_normalized_event_rejected(self):
        with self.assertRaisesRegex(ValueError,'duplicate'):
            self.run_scope([self.event(),self.event()],{(self.day,self.st):self.identity()})


if __name__=='__main__':
    unittest.main()
