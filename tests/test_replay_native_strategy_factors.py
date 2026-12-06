from copy import deepcopy
import unittest
import pandas as pd

import m6_daily_signal as m
import s2_6_daily_signal as a
import s2_7_daily_signal as b
from replay_native_strategy_factors import compare_frames,finalize,validate_native,ordered


class NativeFactorReplayTests(unittest.TestCase):
    def frame(self,module=m,**updates):
        row={c:None for c in module.SIGNAL_COLUMNS}
        row.update(trade_date='20260817',ts_code='600000.SH',name='sample',excluded=False,
            theme_leader=True,overheat=False,market_state_up=False,market_state='range',
            is_sel_f4=True,layer='L1',is_signal=True,one_word_t_open=False,
            price_pct_60=.5,gain_5d=.1,low_pos_weak=False,ll_first_time=100000)
        for c in module.BOOL_COLUMNS:
            if row.get(c) is None:
                row[c]=False
        if module in (a,b):
            row.update(seal_med=.5,limit_amount_ratio=.5,sentiment='中',theme_diffusion_ge3=True,
                is_a1=True,is_a2=True,is_a3=False,is_a4=False,is_b1=True)
        if module is b:
            row.update(theme_lead_share_delta=.0161,lg_imb=0,is_bc1=True)
        row.update(updates)
        return finalize(pd.DataFrame([row]),module)

    def test_main_l1_f4_rejects_l2_selection_and_accepts_exclusion(self):
        valid=self.frame(layer='L2',is_signal=False)
        validate_native(valid,'m6','main_l1_f4',(m,a,b))
        bad=self.frame(layer='L2',is_signal=True)
        with self.assertRaises(ValueError):
            validate_native(bad,'m6','main_l1_f4',(m,a,b))

    def test_m6_keeps_actual_one_word_semantics(self):
        frame=self.frame(one_word_t_open=True,is_signal=True)
        validate_native(frame,'m6','main',(m,a,b))

    def test_a1_and_bc1_apply_one_word_filter(self):
        for module,strategy,selection in ((a,'s26','a1'),(b,'s27','bc1')):
            with self.subTest(strategy=strategy):
                frame=self.frame(module,one_word_t_open=True,is_signal=False)
                validate_native(frame,strategy,selection,(m,a,b))

    def test_bc1_threshold_boundary_and_independent_marker_check(self):
        validate_native(self.frame(b),'s27','bc1',(m,a,b))
        with self.assertRaises(ValueError):
            validate_native(self.frame(b,theme_lead_share_delta=.01609999),'s27','bc1',(m,a,b))
        validate_native(self.frame(b,theme_lead_share_delta=.01609999,is_bc1=False,is_signal=False),'s27','bc1',(m,a,b))

    def test_position_only_change_and_native_hash_are_separate(self):
        before=self.frame(); after=self.frame(price_pct_60=.2,low_pos_weak=True)
        result=compare_frames(before,after,m.fmt)
        self.assertTrue(result['selection_equal']); self.assertTrue(result['expected_observation_only'])
        self.assertIn('row_hash',result['changed_columns'])
        self.assertEqual(result['changes'][0]['unexpected_columns'],[])

    def test_gain_float_microchange_can_leave_hash_token_unchanged(self):
        before=self.frame(); after=self.frame(gain_5d=.10000000000000002)
        result=compare_frames(before,after,m.fmt)
        self.assertEqual(result['changed_columns'],{'gain_5d':1})
        self.assertEqual(result['changes'][0]['token_changed_columns'],[])

    def test_selection_or_candidate_change_is_reported_not_hidden(self):
        before=self.frame(); after=self.frame(is_signal=False)
        result=compare_frames(before,after,m.fmt)
        self.assertFalse(result['selection_equal']); self.assertFalse(result['expected_observation_only'])
        self.assertIn('is_signal',result['changes'][0]['unexpected_columns'])
        removed=compare_frames(before,before.iloc[:0],m.fmt)
        self.assertEqual(removed['changed_columns']['candidate_presence'],1)
        self.assertFalse(removed['expected_observation_only'])

    def test_duplicate_native_key_is_rejected(self):
        frame=self.frame()
        with self.assertRaises(ValueError):
            compare_frames(pd.concat([frame,frame]),frame,m.fmt)

    def test_finalization_rehashes_preview_before_export(self):
        frame=self.frame()
        self.assertTrue(frame['preview'].iloc[0])
        changed=frame.copy(); changed.loc[0,'preview']=False
        with self.assertRaises(ValueError):
            validate_native(changed,'m6','main',(m,a,b))

    def test_observation_and_first_seal_marker_inconsistency_rejected(self):
        for updates in (dict(price_pct_60=None,low_pos_weak=True),dict(ll_first_time=None,is_sel_f4=True)):
            with self.subTest(updates=updates),self.assertRaises(ValueError):
                validate_native(self.frame(**updates),'m6','main',(m,a,b))

    def test_fixed_order_variants_are_repeatable_without_input_mutation(self):
        frame=pd.DataFrame({'value':list(range(20))}); before=frame.copy()
        self.assertEqual(ordered(frame,'reverse')['value'].tolist(),list(reversed(range(20))))
        self.assertTrue(ordered(frame,'shuffle_1').equals(ordered(frame,'shuffle_1')))
        self.assertTrue(frame.equals(before))


if __name__=='__main__':
    unittest.main()
