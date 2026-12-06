import unittest
from copy import deepcopy

from research_case_diagnosis import price_facts,event_diagnosis,name_diagnosis


class CaseDiagnosisTests(unittest.TestCase):
    day='20260908'
    code='603083.SH'

    def prices(self):
        d=dict(trade_date=self.day,ts_code=self.code,open=11,high=11,low=9,close=9,pre_close=10)
        b=dict(trade_date=self.day,ts_code=self.code,up_limit=11,down_limit=9,pre_close=10)
        return d,b

    def history(self,name='剑桥科技'):
        return [dict(ts_code=self.code,name=name,start_date='20200101',end_date=None,ann_date='20191231')]

    def review(self,kind='xd_display_difference_supported'):
        r=dict(date=self.day,symbol=self.code,kind=kind,base_name='剑桥科技',event_name='XD剑桥科',
               sources=['issuer'],record_date='20260907',ex_date=self.day,cash_div_tax='0.09')
        e=dict(trade_date=self.day,ts_code=self.code,ll_name='XD剑桥科',kpl_names_json='["XD剑桥科"]')
        div=[dict(ts_code=self.code,div_proc='实施',ex_date=self.day,record_date='20260907',
                  ann_date='20260901',cash_div_tax=.09)]
        src=dict(issuer=dict(url='https://issuer.example/disclosure',publication_date='20260901'))
        return r,e,div,src

    def test_two_price_limit_touches_and_close_lower_preserved(self):
        d,b=self.prices();f=price_facts([d],[b],self.day,self.code)
        self.assertTrue(f['touched_upper'] and f['touched_lower'] and f['closed_lower'])
        self.assertFalse(f['closed_upper'])

    def test_price_equality_is_exact_not_a_favorable_epsilon(self):
        d,b=self.prices();d['close']='9.000000001'
        self.assertFalse(price_facts([d],[b],self.day,self.code)['closed_lower'])

    def test_nonfinite_boolean_missing_and_nonpositive_prices_fail(self):
        for bad in [None,True,float('nan'),'Infinity',0,-1]:
            d,b=self.prices();d['close']=bad
            with self.assertRaises(ValueError):
                price_facts([d],[b],self.day,self.code)

    def test_wrong_day_symbol_and_multiple_prices_fail(self):
        d,b=self.prices()
        for daily in [[],[d,d],[dict(d,trade_date='20260909')],[dict(d,ts_code='000001.SZ')]]:
            with self.assertRaises(ValueError):
                price_facts(daily,[b],self.day,self.code)

    def test_inconsistent_ohlc_bands_and_preclose_are_not_silently_repaired(self):
        d,b=self.prices()
        for daily,band in [(dict(d,high=8),b),(dict(d,high=12),b),(dict(d,low=8),b),
                           (d,dict(b,pre_close=9)),(d,dict(b,down_limit=12))]:
            with self.assertRaises(ValueError):
                price_facts([daily],[band],self.day,self.code)

    def test_multi_attribute_diagnosis_never_outputs_replacement_event_type(self):
        d,b=self.prices();f=price_facts([d],[b],self.day,self.code)
        verdict=event_diagnosis(['event_conflict_or_unknown'],[dict(tag='炸板'),dict(tag='跌停')],
                                [dict(limit='Z')],f,[])
        self.assertEqual(verdict,'multi_attribute_intraday_path_supported_not_rule_resolved')
        f['touched_upper']=False
        self.assertEqual(event_diagnosis(['event_conflict_or_unknown'],[dict(tag='炸板'),dict(tag='跌停')],
                         [dict(limit='Z')],f,[]),'event_conflict_unexplained')

    def test_new_kpl_observation_is_not_discarded_to_preserve_gap(self):
        d,b=self.prices();f=price_facts([d],[b],self.day,self.code)
        verdict=event_diagnosis(['non_st_source_gap'],[],[dict(limit='D')],f,[dict(tag='跌停')])
        self.assertEqual(verdict,'new_kpl_observation_requires_snapshot_reconciliation')

    def test_gap_remains_unproven_even_when_close_equals_upper(self):
        d,b=self.prices();d['close']=11;f=price_facts([d],[b],self.day,self.code)
        self.assertEqual(event_diagnosis(['non_st_source_gap'],[],[dict(limit='Z')],f,[]),
                         'repeated_source_gap_with_close_upper_z_boundary')

    def test_xd_requires_exact_dated_dividend_and_never_clears_gate(self):
        r,e,div,src=self.review();before=deepcopy((r,e,div,src))
        out=name_diagnosis(r,e,self.history(),div,src)
        self.assertEqual(out['frozen_gate_disposition'],'blocked_unchanged')
        self.assertFalse(out['daily_marker_state_certified'])
        self.assertEqual((r,e,div,src),before)
        for bad in [[],[dict(div[0],ex_date='20260909')],[dict(div[0],ann_date='20260909')],div*2]:
            with self.assertRaises(ValueError):
                name_diagnosis(r,e,self.history(),bad,src)

    def test_future_external_source_does_not_become_historical_evidence(self):
        r,e,div,src=self.review();src['issuer']['publication_date']='20260909'
        with self.assertRaises(ValueError):
            name_diagnosis(r,e,self.history(),div,src)

    def test_uw_review_does_not_strip_st_or_arbitrary_marker(self):
        r,e,div,src=self.review('uw_display_difference_supported')
        r['event_name']='剑桥科技-UW';e.update(ll_name=r['event_name'],kpl_names_json='["剑桥科技"]')
        self.assertEqual(name_diagnosis(r,e,self.history(),[],src)['diagnosis'],r['kind'])
        for invalid in ['ST剑桥科技-UW','剑桥科技-W','剑桥科技-U','剑桥科技-UWX']:
            with self.assertRaises(ValueError):
                name_diagnosis(r,dict(e,ll_name=invalid),self.history(),[],src)

    def test_rejected_proposal_is_diagnosis_not_a_history_overwrite(self):
        r,e,div,src=self.review('historical_name_interval_contradicted')
        r.update(base_name='旧名',reported_history_name='提议名',reported_history_start='20200101',
                 proposal_rejected_date='20200102')
        e.update(ll_name='旧名',kpl_names_json='["旧名"]')
        hist=self.history('提议名');before=deepcopy(hist)
        out=name_diagnosis(r,e,hist,[],src)
        self.assertEqual(out['diagnosis'],'historical_name_interval_contradicted')
        self.assertEqual(hist,before)
        self.assertEqual(out['frozen_gate_disposition'],'blocked_unchanged')


if __name__=='__main__':
    unittest.main()
