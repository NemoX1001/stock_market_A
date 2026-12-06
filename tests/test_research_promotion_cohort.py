from copy import deepcopy
import unittest

from research_promotion_cohort import definition,cohort,suspension_support,threshold_view


class PromotionCohortTests(unittest.TestCase):
    day='20260915'
    wanted=['000001.SZ','600001.SH','603400.SH']
    spec=dict(high=1.0,high_threshold=.3,mid=.5,mid_threshold=.15,default=0.0)

    def rows(self):
        return [dict(trade_date=self.day,ts_code='000001.SZ',limit_times=2),
                dict(trade_date=self.day,ts_code='600001.SH',limit_times=0)]

    def proof(self,code='603400.SH'):
        return dict(date=self.day,symbol=code,daily_response_complete=True,suspension_response_complete=True,
            daily=[],suspend_d=[dict(ts_code=code,trade_date=self.day,suspend_type='S',suspend_timing=None)],
            response_sha256=dict(daily='a'*64,suspend_d='b'*64))

    def build(self,rows=None,proof=None,wanted=None):
        return cohort(self.day,self.wanted if wanted is None else wanted,
            self.rows() if rows is None else rows,{'603400.SH':self.proof()} if proof is None else proof)

    def test_policy_is_separate_research_not_production_or_filled_prices(self):
        policy=definition()
        self.assertEqual(policy['extends'],'research_promotion_snapshot_v1')
        self.assertFalse(policy['production_deployed'] or policy['database_rows_filled'] or policy['signals_generated'] or policy['returns_computed'])

    def test_suspended_member_stays_in_primary_cohort_without_stored_zero(self):
        result=self.build()
        self.assertEqual(result['cohort_primary'],dict(numerator=1,denominator=3,exact_fraction='1/3',rate=.333333))
        member=result['members'][-1]
        self.assertEqual(member['promotion_contribution'],0)
        self.assertIsNone(member['stored_limit_times']);self.assertFalse(member['price_row_present'])
        self.assertEqual(member['outcome'],'suspension_observed_no_promotion_research_rule')

    def test_comparator_removes_only_evidence_supported_suspension_from_denominator(self):
        result=self.build()
        self.assertEqual(result['excluding_observed_suspension_comparator'],dict(numerator=1,denominator=2,exact_fraction='1/2',rate=.5))
        self.assertTrue(result['comparator_is_not_certified_tradable_universe'])

    def test_strict_v1_missing_price_and_null_rate_remain_unchanged(self):
        result=self.build()
        self.assertEqual(result['strict_v1']['missing_codes'],['603400.SH'])
        self.assertIsNone(result['strict_v1']['promotion_rate'])
        self.assertEqual(result['strict_v1']['denominator'],3)

    def test_no_evidence_missing_member_never_implicitly_counts_zero(self):
        result=self.build(proof={})
        self.assertEqual(result['status'],'blocked_unknown_or_conflict')
        self.assertIsNone(result['cohort_primary']['rate'])
        self.assertIsNone(result['members'][-1]['promotion_contribution'])

    def test_empty_suspension_response_is_not_negative_trade_state_proof(self):
        proof=self.proof();proof['suspend_d']=[]
        self.assertFalse(suspension_support(self.day,'603400.SH',proof)[0])
        self.assertIsNone(self.build(proof={'603400.SH':proof})['cohort_primary']['rate'])

    def test_incomplete_response_flags_and_missing_hashes_do_not_resolve(self):
        for key,value in [('daily_response_complete',False),('suspension_response_complete',None),
                          ('daily_response_complete','true'),('response_sha256',{}),('response_sha256',dict(daily='bad',suspend_d='b'*64))]:
            proof=self.proof();proof[key]=value
            with self.subTest(key=key,value=value):
                self.assertFalse(suspension_support(self.day,'603400.SH',proof)[0])

    def test_wrong_envelope_day_or_symbol_is_not_applied(self):
        for key,value in [('date','20260916'),('symbol','603401.SH')]:
            proof=self.proof();proof[key]=value
            self.assertFalse(suspension_support(self.day,'603400.SH',proof)[0])

    def test_wrong_raw_suspension_day_or_symbol_is_not_applied(self):
        for key,value in [('trade_date','20260916'),('ts_code','603401.SH')]:
            proof=self.proof();proof['suspend_d'][0][key]=value
            self.assertFalse(suspension_support(self.day,'603400.SH',proof)[0])

    def test_missing_explicit_timing_column_not_treated_as_null(self):
        proof=self.proof();del proof['suspend_d'][0]['suspend_timing']
        self.assertFalse(suspension_support(self.day,'603400.SH',proof)[0])

    def test_intraday_resume_unknown_and_mixed_records_do_not_resolve(self):
        for mode in ['intraday','resume','unknown','mixed','duplicate']:
            proof=self.proof()
            if mode=='intraday':proof['suspend_d'][0]['suspend_timing']='09:30-10:00'
            if mode=='resume':proof['suspend_d'][0]['suspend_type']='R'
            if mode=='unknown':proof['suspend_d'][0]['suspend_type']='unknown'
            if mode=='mixed':proof['suspend_d'].append(dict(proof['suspend_d'][0],suspend_type='R'))
            if mode=='duplicate':proof['suspend_d']*=2
            with self.subTest(mode=mode):self.assertFalse(suspension_support(self.day,'603400.SH',proof)[0])

    def test_fresh_daily_exists_requires_reconciliation_not_rescue(self):
        proof=self.proof();proof['daily']=[dict(ts_code='603400.SH',trade_date=self.day,close=10)]
        self.assertIsNone(self.build(proof={'603400.SH':proof})['cohort_primary']['rate'])

    def test_stored_price_and_full_S_observation_conflict(self):
        rows=self.rows()+[dict(trade_date=self.day,ts_code='603400.SH',limit_times=2)]
        for daily in [[],[dict(close=10)]]:
            proof=self.proof();proof['daily']=daily
            result=self.build(rows=rows,proof={'603400.SH':proof})
            self.assertEqual(result['status'],'blocked_unknown_or_conflict')
            self.assertEqual(result['members'][-1]['reason'],'stored_price_conflicts_with_full_suspension_observation')

    def test_invalid_present_board_never_rescued_by_suspension(self):
        for value in [None,True,2.0,'2',-1]:
            rows=self.rows()+[dict(trade_date=self.day,ts_code='603400.SH',limit_times=value)]
            result=self.build(rows=rows)
            self.assertIsNone(result['cohort_primary']['rate'])

    def test_no_suspension_complete_case_matches_old_numeric_rate(self):
        rows=self.rows()+[dict(trade_date=self.day,ts_code='603400.SH',limit_times=1)]
        result=self.build(rows=rows,proof={})
        self.assertEqual(result['strict_v1']['promotion_rate'],result['cohort_primary']['rate'])
        self.assertEqual(result['cohort_primary'],result['excluding_observed_suspension_comparator'])

    def test_two_suspended_members_never_change_original_primary_denominator(self):
        result=self.build(rows=self.rows()[:1],proof={'600001.SH':self.proof('600001.SH'),'603400.SH':self.proof()})
        self.assertEqual(result['cohort_primary']['denominator'],3)
        self.assertEqual(result['excluding_observed_suspension_comparator']['denominator'],1)
        self.assertEqual(result['excluding_observed_suspension_comparator']['rate'],1)

    def test_unknown_member_is_not_removed_from_comparator(self):
        result=self.build(rows=self.rows()[:1])
        self.assertEqual(result['cohort_primary']['denominator'],3)
        self.assertEqual(result['excluding_observed_suspension_comparator']['denominator'],2)
        self.assertIsNone(result['excluding_observed_suspension_comparator']['rate'])

    def test_zero_promotions_is_real_zero_not_unknown_or_empty(self):
        rows=[dict(r,limit_times=0) for r in self.rows()]
        result=self.build(rows=rows)
        self.assertEqual(result['cohort_primary']['rate'],0)
        self.assertEqual(result['cohort_primary']['exact_fraction'],'0/3')

    def test_all_suspended_cohort_primary_zero_comparator_undefined(self):
        result=self.build(rows=[],wanted=['603400.SH'])
        self.assertEqual(result['cohort_primary']['rate'],0)
        self.assertEqual(result['excluding_observed_suspension_comparator']['denominator'],0)
        self.assertIsNone(result['excluding_observed_suspension_comparator']['rate'])

    def test_empty_cohort_has_two_null_rates(self):
        result=self.build(rows=[],proof={},wanted=[])
        self.assertIsNone(result['cohort_primary']['rate'])
        self.assertIsNone(result['excluding_observed_suspension_comparator']['rate'])

    def test_outside_cohort_extra_price_evidence_and_duplicate_rows_rejected(self):
        with self.assertRaises(ValueError):self.build(proof={'603401.SH':self.proof('603401.SH')})
        with self.assertRaises(ValueError):self.build(rows=self.rows()*2)
        with self.assertRaises(ValueError):self.build(rows=self.rows()+[dict(trade_date=self.day,ts_code='603401.SH',limit_times=0)])

    def test_exact_consumer_threshold_boundaries_and_null(self):
        self.assertEqual(threshold_view(.15,self.spec)['score_component'],.5)
        self.assertEqual(threshold_view(.3,self.spec)['score_component'],1)
        self.assertFalse(threshold_view(.4,self.spec)['report_gt_0_4'])
        self.assertTrue(threshold_view(.400001,self.spec)['report_gt_0_4'])
        self.assertEqual(threshold_view(None,self.spec),dict(score_component=None,report_gt_0_4=None))

    def test_existing_consumer_sees_rounded_six_decimal_fraction(self):
        wanted=[f'{i:06}.SZ' for i in range(7)]
        rows=[dict(trade_date=self.day,ts_code=c,limit_times=2 if i<2 else 0) for i,c in enumerate(wanted)]
        result=cohort(self.day,wanted,rows,{})
        self.assertEqual(result['cohort_primary']['rate'],.285714)
        self.assertEqual(result['cohort_primary']['exact_fraction'],'2/7')

    def test_order_invariance_and_no_input_mutation(self):
        rows=self.rows();proof={'603400.SH':self.proof()};before=deepcopy((rows,proof))
        self.assertEqual(self.build(rows=rows,proof=proof),self.build(rows=list(reversed(rows)),proof=proof))
        self.assertEqual((rows,proof),before)


if __name__=='__main__':unittest.main()
