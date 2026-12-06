import unittest
import pandas as pd

from check_missing_promotion_prices import missing_keys,validate,diagnose,FIELDS


class MissingPromotionPriceTests(unittest.TestCase):
    def query(self,endpoint='daily'):
        return dict(endpoint=endpoint,params=dict(ts_code='600929.SH',trade_date='20260831'))

    def test_missing_key_union_not_all_cohort_or_only_one_side(self):
        comparison=dict(date='20260831',before=dict(missing_codes=['600929.SH']),after=dict(missing_codes=['600929.SH','000001.SZ']))
        self.assertEqual(missing_keys([comparison]),[('20260831','000001.SZ'),('20260831','600929.SH')])

    def test_empty_daily_is_allowed_as_observation_not_complete_price(self):
        frame=pd.DataFrame(columns=FIELDS['daily'].split(','))
        self.assertTrue(validate(self.query(),frame).empty)
        self.assertEqual(diagnose([],[]),'daily_absent_cause_not_proven')

    def test_full_day_suspension_explains_absence_without_price_fill(self):
        self.assertEqual(diagnose([],[dict(suspend_type='S',suspend_timing=None)]),'daily_absent_full_day_suspension_observed')

    def test_intraday_or_resume_is_not_full_day_suspension(self):
        for row in [dict(suspend_type='S',suspend_timing='09:30-10:00'),dict(suspend_type='R',suspend_timing=None)]:
            self.assertEqual(diagnose([],[row]),'daily_absent_cause_not_proven')

    def test_daily_return_is_reconciliation_candidate_not_automatic_fill(self):
        self.assertEqual(diagnose([dict(close=10)],[]),'fresh_daily_exists_database_reconciliation_required')

    def test_missing_columns_and_wrong_symbol_or_day_rejected(self):
        with self.assertRaises(ValueError):validate(self.query(),pd.DataFrame())
        row={f:None for f in FIELDS['daily'].split(',')};row.update(ts_code='600929.SH',trade_date='20260830')
        with self.assertRaises(ValueError):validate(self.query(),pd.DataFrame([row]))
        row.update(trade_date='20260831',ts_code='000001.SZ')
        with self.assertRaises(ValueError):validate(self.query(),pd.DataFrame([row]))

    def test_unknown_suspend_type_rejected(self):
        row=dict(ts_code='600929.SH',trade_date='20260831',suspend_type='unknown',suspend_timing=None)
        with self.assertRaises(ValueError):validate(self.query('suspend_d'),pd.DataFrame([row]))


if __name__=='__main__':unittest.main()
