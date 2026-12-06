import copy
from datetime import datetime,timedelta
import unittest

from research_window_coverage import SOURCE_TABLES,assess,build_plan


class ExpandedWindowCoverageTests(unittest.TestCase):
    def protocol(self):
        return dict(protocol_id='test',window_start='20260817',window_end='20260821',
                    development_days=['20260818'],interpretation='retrospective',
                    no_shortening=True,returns_computed=False)

    def calendar(self):
        cursor,end = datetime(2026,7,1),datetime(2026,8,21)
        prior = '20260630'
        rows = []
        while cursor<=end:
            day = cursor.strftime('%Y%m%d')
            opened = int(cursor.weekday()<5)
            rows.append(dict(exchange='SSE',cal_date=day,is_open=opened,pretrade_date=prior))
            if opened:
                prior = day
            cursor += timedelta(days=1)
        return rows

    def inputs(self):
        plan = build_plan(self.protocol(),self.calendar())
        coverage = {t:{d:dict(rows=100,unique_keys=100) for d in plan['dependency_dates']}
                    for t in SOURCE_TABLES}
        for d in plan['warmup_dates']:
            coverage['daily_price'][d]=dict(rows=100,unique_keys=100)
        for d in plan['dependency_dates']:
            coverage['raw_kpl_concept_cons'][d]['concepts']=10
        index = {d:dict(rows=1,nonnull_pct=1) for d in plan['warmup_dates']}
        return plan,coverage,index

    def test_full_calendar_with_development_roles_and_prior_day(self):
        plan,_,_ = self.inputs()
        self.assertEqual(len(plan['signal_days']),5)
        self.assertEqual(plan['previous']['20260817'],'20260814')
        self.assertEqual(plan['roles']['20260818'],'development')
        self.assertEqual(plan['roles']['20260817'],'historical_extension')
        self.assertEqual(len(plan['warmup']['20260817']),21)

    def test_positive_counts_are_not_certified_complete(self):
        plan,cov,idx = self.inputs()
        r = assess(plan,cov,idx)
        self.assertEqual(r['status'],'presence_pass_details_unverified')
        self.assertFalse(r['detailed_identity_source_and_batch_certification'])
        self.assertFalse(r['execution_ready'])

    def test_missing_signal_date_is_recorded_not_skipped(self):
        plan,cov,idx = self.inputs()
        del cov['raw_kpl_list']['20260819']
        r = assess(plan,cov,idx)
        self.assertEqual(r['date_count'],5)
        self.assertTrue(r['no_dates_skipped'])
        self.assertIn(dict(date='20260819',table='raw_kpl_list',reason='absent_or_unproven_empty'),r['missing'])

    def test_missing_previous_day_blocks_dependent_window(self):
        plan,cov,idx = self.inputs()
        del cov['raw_kpl_list']['20260814']
        self.assertTrue(assess(plan,cov,idx)['missing'])

    def test_prior_day_does_not_require_current_signal_moneyflow(self):
        plan,cov,idx = self.inputs()
        del cov['stock_moneyflow']['20260814']
        self.assertFalse(assess(plan,cov,idx)['missing'])

    def test_duplicate_keys_raise_review_not_pass(self):
        plan,cov,idx = self.inputs()
        cov['raw_kpl_list']['20260817']['unique_keys']=99
        self.assertEqual(assess(plan,cov,idx)['review'][0]['reason'],'duplicate_business_keys')

    def test_nonempty_small_catalog_needs_review_not_assumed_full(self):
        plan,cov,idx = self.inputs()
        cov['raw_kpl_concept_cons']['20260817']['concepts']=2
        r = assess(plan,cov,idx)
        self.assertTrue(any(x['reason']=='small_concept_catalog_review' for x in r['review']))
        self.assertEqual(r['status'],'blocked_preflight')

    def test_warmup_gap_outside_signal_window_is_not_ignored(self):
        plan,cov,idx = self.inputs()
        day = plan['warmup_dates'][0]
        del cov['daily_price'][day]
        idx[day]['nonnull_pct']=0
        self.assertEqual(len(assess(plan,cov,idx)['warmup_issues']),2)

    def test_calendar_hole_and_missing_warmup_rejected(self):
        rows = self.calendar()
        with self.assertRaises(ValueError):
            build_plan(self.protocol(),[r for r in rows if r['cal_date']!='20260816'])
        with self.assertRaisesRegex(ValueError,'warmup'):
            build_plan(self.protocol(),[r for r in rows if r['cal_date']>='20260801'])

    def test_development_dates_cannot_be_outside_window(self):
        p = self.protocol()
        p['development_days']=['20260816']
        with self.assertRaises(ValueError):
            build_plan(p,self.calendar())

    def test_invalid_count_and_protocol_types_block(self):
        plan,cov,idx = self.inputs()
        cov['raw_kpl_list']['20260817']['rows']=True
        with self.assertRaises(ValueError):
            assess(plan,cov,idx)
        p = self.protocol()
        p['no_shortening']=False
        with self.assertRaises(ValueError):
            build_plan(p,self.calendar())

    def test_input_data_not_mutated_and_new_statistics_exclude_development(self):
        plan,cov,idx = self.inputs()
        original = copy.deepcopy(cov)
        result = assess(plan,cov,idx)
        self.assertEqual(result['development_count'],1)
        self.assertEqual(result['historical_extension_count'],4)
        self.assertEqual(cov,original)


if __name__=='__main__':
    unittest.main()
