import unittest

import pandas as pd

from research_concept_determinism import (
    canonical,contract,deterministic_metrics,lead_concepts,prepare_concepts,
)


class ConceptDeterminismTests(unittest.TestCase):
    day = '20261008'

    def members(self):
        return pd.DataFrame([
            dict(trade_date=self.day,ts_code='000002.KP',name='B',con_code='000001.SZ',hot_num=10),
            dict(trade_date=self.day,ts_code='000001.KP',name='A',con_code='000001.SZ',hot_num=10),
            dict(trade_date=self.day,ts_code='000001.KP',name='A',con_code='000002.SZ',hot_num=90)])

    def raw(self):
        return pd.DataFrame([dict(trade_date=self.day,ts_code=c,tag='涨停',lu_time='10:00:00',
            bid_amount=1,status='首板',limit_order=1,lu_limit_order=1)
            for c in ['000001.SZ','000002.SZ']])

    def shares(self,values,day=None):
        return pd.DataFrame([dict(trade_date=day or self.day,concept_code=c,u_market_share=v)
                             for c,v in values.items()])

    def test_contract_explicit_proxy_and_no_threshold_recalibration(self):
        c = contract()
        self.assertIn('proxy',c['concept_summary'])
        self.assertIn('0.0161',c['strategy_conditions'])
        self.assertTrue(c['outputs_preview'])
        self.assertFalse(c['returns_computed'])

    def test_aggregate_is_max_not_first_and_keeps_counts(self):
        m = deterministic_metrics(self.members(),self.raw()).set_index('concept_code')
        self.assertEqual(m.loc['000001.KP','max_member_hot_num'],90)
        self.assertEqual(m.loc['000001.KP','hot_num'],90)
        self.assertEqual(m.loc['000002.KP','hot_num'],10)
        self.assertEqual(m.loc['000001.KP','u_member_count'],2)
        self.assertEqual(m.loc['000002.KP','u_market_share'],.5)

    def test_metrics_ignore_member_and_event_order(self):
        expected = deterministic_metrics(self.members(),self.raw())
        for seed in range(5):
            actual = deterministic_metrics(self.members().sample(frac=1,random_state=seed),
                                           self.raw().iloc[::-1])
            pd.testing.assert_frame_equal(actual,expected)

    def test_tie_uses_concept_code_not_favorable_delta(self):
        now = self.shares({'000001.KP':.1,'000002.KP':.9})
        previous = self.shares({'000001.KP':.2,'000002.KP':.1},'20260930')
        values,audit = lead_concepts(self.members(),now,previous)
        self.assertEqual(values[(self.day,'000001.SZ')],-.1)
        self.assertEqual(audit[0]['concept'],'000001.KP')
        self.assertEqual(audit[0]['tied_top_concepts'],['000001.KP','000002.KP'])

    def test_lead_choice_ignores_member_order(self):
        now = self.shares({'000001.KP':.1,'000002.KP':.9})
        prev = self.shares({'000001.KP':.2,'000002.KP':.1},'20260930')
        expected = lead_concepts(self.members(),now,prev)
        for seed in range(5):
            self.assertEqual(lead_concepts(self.members().sample(frac=1,random_state=seed),
                             now.iloc[::-1],prev.iloc[::-1]),expected)

    def test_member_heat_not_replaced_by_aggregate_heat(self):
        members = self.members()
        members.loc[members.ts_code.eq('000002.KP'),'hot_num']=20
        now = self.shares({'000001.KP':.1,'000002.KP':.9})
        values,audit = lead_concepts(members,now,now.assign(trade_date='20260930'))
        self.assertEqual(audit[0]['concept'],'000002.KP')
        self.assertEqual(values[(self.day,'000001.SZ')],0)

    def test_missing_previous_selected_concept_does_not_switch_to_alternative(self):
        now = self.shares({'000001.KP':.1,'000002.KP':.9})
        prev = self.shares({'000002.KP':.1},'20260930')
        values,audit = lead_concepts(self.members(),now,prev)
        self.assertIsNone(values[(self.day,'000001.SZ')])
        self.assertEqual(audit[0]['concept'],'000001.KP')

    def test_unknown_share_remains_missing_not_zero(self):
        now = self.shares({'000001.KP':pd.NA,'000002.KP':.9})
        prev = self.shares({'000001.KP':.1,'000002.KP':.1},'20260930')
        values,_ = lead_concepts(self.members(),now,prev)
        self.assertIsNone(values[(self.day,'000001.SZ')])

    def test_invalid_heat_fails_closed(self):
        for value in [None,float('nan'),float('inf'),-1,.5,True,'invalid']:
            with self.subTest(value=value):
                frame = self.members().astype({'hot_num':object})
                frame.loc[0,'hot_num']=value
                with self.assertRaisesRegex(ValueError,'heat'):
                    prepare_concepts(frame)

    def test_zero_heat_is_observed_value_not_missing(self):
        frame = self.members()
        frame['hot_num']=0
        self.assertTrue(prepare_concepts(frame).hot_num.eq(0).all())

    def test_duplicate_membership_is_not_silently_deduplicated(self):
        frame = pd.concat([self.members(),self.members().iloc[[0]]])
        with self.assertRaisesRegex(ValueError,'duplicate'):
            prepare_concepts(frame)

    def test_conflicting_names_block_instead_of_taking_first(self):
        frame = self.members()
        frame.loc[2,'name']='different'
        with self.assertRaisesRegex(ValueError,'conflicting'):
            prepare_concepts(frame)

    def test_event_duplicates_block_and_input_is_not_mutated(self):
        raw = self.raw()
        with self.assertRaisesRegex(ValueError,'duplicate'):
            deterministic_metrics(self.members(),pd.concat([raw,raw.iloc[[0]]]))
        original = self.members()
        before = original.copy(deep=True)
        deterministic_metrics(original,raw)
        pd.testing.assert_frame_equal(original,before)

    def test_invalid_share_and_multiple_sessions_rejected(self):
        now = self.shares({'000001.KP':1.5,'000002.KP':.9})
        previous = now.assign(trade_date='20260930',u_market_share=.1)
        with self.assertRaisesRegex(ValueError,'share'):
            lead_concepts(self.members(),now,previous)
        two = pd.concat([now,now.assign(trade_date='20261009')])
        with self.assertRaisesRegex(ValueError,'session'):
            lead_concepts(self.members(),two,previous)

    def test_wrong_current_or_future_previous_session_is_blocked(self):
        now = self.shares({'000001.KP':.1,'000002.KP':.9})
        previous = now.assign(trade_date='20260930')
        with self.assertRaisesRegex(ValueError,'current share session'):
            lead_concepts(self.members(),now.assign(trade_date='20261009'),previous)
        for future in ['20261008','20261009']:
            with self.assertRaisesRegex(ValueError,'previous share session'):
                lead_concepts(self.members(),now,previous.assign(trade_date=future))

    def test_multiple_membership_sessions_cannot_share_one_factor_map(self):
        frame = pd.concat([self.members(),self.members().assign(trade_date='20261009')])
        now = self.shares({'000001.KP':.1,'000002.KP':.9})
        with self.assertRaisesRegex(ValueError,'membership session'):
            lead_concepts(frame,now,now.assign(trade_date='20260930'))


if __name__=='__main__':
    unittest.main()
