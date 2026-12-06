"""Production concept rules: invalid inputs, native ordering and selection gates."""
import unittest
from unittest.mock import patch
import pandas as pd
from concept_member_rules import prepare_concepts
from kpl_concept_research import concept_day_metrics, stock_event_day
from s2_7_daily_signal import concept_share_delta_map
from verify_m6_daily_signal import check_signal_semantics
from m6_daily_signal import SEL_F4_FIRST_TIME_MEDIAN

class ProductionConceptTests(unittest.TestCase):
    def members(self,day='20261008'):
        return pd.DataFrame([
            dict(trade_date=day,ts_code='C2',name='two',con_code='A',hot_num=10),
            dict(trade_date=day,ts_code='C1',name='one',con_code='A',hot_num=10),
            dict(trade_date=day,ts_code='C1',name='one',con_code='B',hot_num=90)])
    def raw(self,day='20261008'):
        return pd.DataFrame([dict(trade_date=day,ts_code=c,tag='涨停',lu_time='10:00:00',
            bid_amount=1,status='首板',limit_order=1,lu_limit_order=1) for c in ('A','B')])
    def test_native_metrics_use_max_and_preserve_counts(self):
        expected=concept_day_metrics(self.members(),stock_event_day(self.raw()))
        indexed=expected.set_index('concept_code')
        self.assertEqual(indexed.hot_num.to_dict(),{'C1':90,'C2':10})
        self.assertEqual(indexed.u_member_count.to_dict(),{'C1':2,'C2':1})
        self.assertEqual(indexed.u_market_share.to_dict(),{'C1':1.,'C2':.5})
        for seed in range(5):
            actual=concept_day_metrics(self.members().sample(frac=1,random_state=seed),
                                      stock_event_day(self.raw().iloc[::-1]))
            pd.testing.assert_frame_equal(actual,expected)
    def test_bc1_tie_uses_code_and_never_aggregate_heat(self):
        c=self.members();previous=self.members('20260930')
        # C1 share stays 1; C2 falls from 1 to .5.
        r=self.raw();p=self.raw('20260930');p.loc[1,'tag']='跌停'
        out=concept_share_delta_map(c,r,previous,p)
        self.assertEqual(out[('20261008','A')],0)
        for seed in range(5):
            self.assertEqual(concept_share_delta_map(c.sample(frac=1,random_state=seed),r.iloc[::-1],
                previous.iloc[::-1],p.iloc[::-1]),out)
        c.loc[c.ts_code.eq('C2'),'hot_num']=20
        self.assertEqual(concept_share_delta_map(c,r,previous,p)[('20261008','A')],-.5)
    def test_missing_selected_previous_does_not_fallback(self):
        c=self.members();p=self.members('20260930');p=p[p.ts_code.eq('C2')]
        self.assertIsNone(concept_share_delta_map(c,self.raw(),p,self.raw('20260930'))[('20261008','A')])
    def test_empty_previous_or_no_market_u_preserves_unknown(self):
        c=self.members();r=self.raw()
        self.assertIsNone(concept_share_delta_map(c,r,c.iloc[:0],r.iloc[:0])[('20261008','A')])
        prior=self.raw('20260930');prior['tag']='跌停'
        self.assertIsNone(concept_share_delta_map(c,r,self.members('20260930'),prior)[('20261008','A')])
    def test_invalid_heat_rejected_at_native_entrypoint(self):
        for value in (None,float('nan'),float('inf'),-1,.5,True,'invalid'):
            c=self.members().astype({'hot_num':object});c.loc[0,'hot_num']=value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError,'heat'):
                concept_day_metrics(c,stock_event_day(self.raw()))
    def test_duplicate_members_and_events_rejected(self):
        c=self.members();r=self.raw()
        with self.assertRaisesRegex(ValueError,'duplicate'):
            concept_day_metrics(pd.concat([c,c.iloc[:1]]),stock_event_day(r))
        with self.assertRaisesRegex(ValueError,'duplicate'):
            stock_event_day(pd.concat([r,r.iloc[:1]]))
    def test_invalid_key_and_conflicting_names_rejected(self):
        c=self.members();c.loc[0,'con_code']=' '
        with self.assertRaisesRegex(ValueError,'key'):prepare_concepts(c)
        c=self.members();c.loc[2,'name']='conflict'
        with self.assertRaisesRegex(ValueError,'conflicting'):prepare_concepts(c)
    def test_wrong_or_multiple_previous_session_rejected(self):
        for days in (['20261008'],['20261009'],['20260929','20260930']):
            prior=pd.concat([self.members(d) for d in days])
            raw=pd.concat([self.raw(d) for d in days])
            with self.subTest(days=days), self.assertRaisesRegex(ValueError,'session'):
                concept_share_delta_map(self.members(),self.raw(),prior,raw)
    def test_inputs_unchanged_and_zero_observed(self):
        c=self.members();c['hot_num']=0;before=c.copy(deep=True)
        m=concept_day_metrics(c,stock_event_day(self.raw()))
        self.assertTrue(m.hot_num.eq(0).all());pd.testing.assert_frame_equal(c,before)

class M6SelectionGateTests(unittest.TestCase):
    def frame(self):
        return pd.DataFrame([dict(excluded=False,theme_leader=True,overheat=False,
            market_state_up=False,is_sel_f4=True,layer='L1',is_signal=True,
            ll_first_time=SEL_F4_FIRST_TIME_MEDIAN,max_board_height=3,trade_date='20261008')])
    def test_main_l1_f4_valid_and_rejects_l2_selection(self):
        f=self.frame();check_signal_semantics(f,'main_l1_f4')
        f['layer']='L2'
        with self.assertRaises(RuntimeError):check_signal_semantics(f,'main_l1_f4')
        f['is_signal']=False;check_signal_semantics(f,'main_l1_f4')
    def test_main_l1_f4_rejects_late_seal(self):
        f=self.frame();f['is_sel_f4']=False;f['ll_first_time']=SEL_F4_FIRST_TIME_MEDIAN+1
        with self.assertRaises(RuntimeError):check_signal_semantics(f,'main_l1_f4')
        f['is_signal']=False;check_signal_semantics(f,'main_l1_f4')
    def test_main_and_sel_f4_retained(self):
        f=self.frame();f['layer']='L2'
        check_signal_semantics(f,'main');check_signal_semantics(f,'sel_f4')
    def test_unknown_selection_rejected_even_for_empty_input(self):
        with self.assertRaises(ValueError):check_signal_semantics(pd.DataFrame(),'typo')

if __name__=='__main__':unittest.main()
