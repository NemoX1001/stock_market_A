import unittest
import pandas as pd
from test_m6_daily_signal import AssembleDaySignalTest, FROZEN_TEST_DATE
from m6_daily_signal import assemble_day_signal
from s2_6_daily_signal import add_a_line_markers


class HistoricalIdentityIntegrationTests(unittest.TestCase):
    def build(self, identities=None, current_name=None):
        fixture = AssembleDaySignalTest()
        code = '000001.SZ'
        basic = fixture._basic(code)
        if current_name is not None:
            basic.loc[code,'name'] = current_name
        return assemble_day_signal(pd.DataFrame([fixture._event(code)]),set(),0,
            {(FROZEN_TEST_DATE,code):True},pd.DataFrame(),fixture._prices(code),
            basic,.5,'range',identity_map=identities)

    def test_default_production_behavior_is_unchanged(self):
        frame = self.build()
        self.assertFalse(frame.iloc[0].excluded)
        self.assertTrue(frame.iloc[0].is_signal)

    def test_historical_st_is_excluded_before_signal(self):
        frame = self.build({'000001.SZ':dict(status='name_evidence_consistent',
                           name='*ST测试',st_name_flag=True)})
        self.assertTrue(frame.iloc[0].excluded)
        self.assertIn('st_excluded',frame.iloc[0].exclude_reasons)
        self.assertFalse(frame.iloc[0].is_signal)

    def test_unknown_does_not_fall_back_to_current_name(self):
        frame = self.build({})
        self.assertIsNone(frame.iloc[0]['name'])
        self.assertIn('historical_identity_unknown',frame.iloc[0].exclude_reasons)
        self.assertFalse(frame.iloc[0].is_signal)

    def test_conflict_cannot_be_selected(self):
        frame = self.build({'000001.SZ':dict(status='conflict',name='测试',st_name_flag=None)})
        self.assertIn('historical_identity_conflict',frame.iloc[0].exclude_reasons)
        self.assertFalse(frame.iloc[0].is_signal)

    def test_current_st_name_does_not_override_historical_non_st(self):
        frame = self.build({'000001.SZ':dict(status='name_evidence_consistent',
                           name='历史名称',st_name_flag=False)},current_name='ST当前')
        self.assertFalse(frame.iloc[0].excluded)
        self.assertEqual(frame.iloc[0]['name'],'历史名称')

    def test_identity_changes_eligibility_before_seal_median(self):
        fixture = AssembleDaySignalTest()
        codes = ['000001.SZ','000002.SZ']
        events = pd.DataFrame([fixture._event(c,ll_fd_amount=60000 if i==0 else 800000)
                               for i,c in enumerate(codes)])
        prices = pd.concat([fixture._prices(c) for c in codes],ignore_index=True)
        basic = pd.concat([fixture._basic(c) for c in codes])
        args = (events,set(),0,{},pd.DataFrame(),prices,basic,.5,'range')
        baseline = add_a_line_markers(assemble_day_signal(*args))
        identities = {'000001.SZ':dict(status='name_evidence_consistent',name='测试',st_name_flag=False)}
        updated = add_a_line_markers(assemble_day_signal(*args,identity_map=identities))
        self.assertGreater(baseline.seal_med.iloc[0],updated.seal_med.iloc[0])
        self.assertTrue(updated.excluded.iloc[1])


if __name__ == '__main__':
    unittest.main()
