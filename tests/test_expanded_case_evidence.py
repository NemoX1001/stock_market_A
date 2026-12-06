import unittest
import pandas as pd

from capture_expanded_case_evidence import build_queries,validate_response,DAILY_FIELDS
from probe_limit_event_sources import REQUIRED_COLUMNS,KPL_TAGS


class CaseEvidenceTests(unittest.TestCase):
    def issues(self):
        rows=[]
        for i in range(12):
            reason='identity_unknown_or_conflict' if i<7 else 'event_conflict_or_unknown' if i<10 else 'non_st_source_gap'
            rows.append(dict(date='20260907',symbol=f'{i:06d}.SZ',reasons=[reason]))
        return rows

    def test_fixed_scope_requires_exact_twelve_unique_keys(self):
        for rows in [self.issues()[:-1],self.issues()+self.issues()[:1],self.issues()[:-1]+self.issues()[:1]]:
            with self.assertRaises(ValueError):
                build_queries(rows)

    def test_every_case_has_all_five_tags_and_three_limit_types(self):
        rows=self.issues();queries=build_queries(rows)
        for issue in rows:
            scoped=[q for q in queries if q['purpose']=='case' and q['params'].get('ts_code')==issue['symbol']]
            self.assertEqual(len(scoped),10)
            self.assertEqual({q['params']['tag'] for q in scoped if q['endpoint']=='kpl_list'},set(KPL_TAGS))
        self.assertTrue(any(q['purpose']=='full_day_gap_crosscheck' for q in queries))

    def test_empty_filtered_partition_is_observation_not_capture_failure(self):
        q=dict(endpoint='kpl_list',params=dict(trade_date='20260907',ts_code='000001.SZ',tag=KPL_TAGS[0],
               fields=','.join(REQUIRED_COLUMNS['kpl_list'])))
        self.assertTrue(validate_response(q,pd.DataFrame(columns=REQUIRED_COLUMNS['kpl_list'])).empty)

    def test_daily_missing_wrong_symbol_or_wrong_day_rejected(self):
        q=dict(endpoint='daily',params=dict(trade_date='20260907',ts_code='000001.SZ',fields=DAILY_FIELDS))
        row=dict.fromkeys(DAILY_FIELDS.split(','),1)
        row.update(trade_date='20260907',ts_code='000001.SZ')
        self.assertEqual(len(validate_response(q,pd.DataFrame([row]))),1)
        for frame in [pd.DataFrame(columns=row),pd.DataFrame([dict(row,trade_date='20260908')]),
                      pd.DataFrame([dict(row,ts_code='000002.SZ')]),pd.DataFrame([row,row])]:
            with self.assertRaises(ValueError):
                validate_response(q,frame)

    def test_filtered_response_cannot_return_another_tag(self):
        q=dict(endpoint='kpl_list',params=dict(trade_date='20260907',ts_code='000001.SZ',tag='涨停',
               fields=','.join(REQUIRED_COLUMNS['kpl_list'])))
        row=dict.fromkeys(REQUIRED_COLUMNS['kpl_list'])
        row.update(trade_date='20260907',ts_code='000001.SZ',tag='跌停')
        with self.assertRaises(ValueError):
            validate_response(q,pd.DataFrame([row]))

    def test_daily_schema_and_source_caps_fail_closed(self):
        q=dict(endpoint='daily',params=dict(trade_date='20260907',ts_code='000001.SZ',fields=DAILY_FIELDS))
        with self.assertRaises(ValueError):
            validate_response(q,pd.DataFrame([dict(trade_date='20260907',ts_code='000001.SZ')]))
        q=dict(endpoint='kpl_list',params=dict(trade_date='20260907',tag='涨停',fields=','.join(REQUIRED_COLUMNS['kpl_list'])))
        rows=[dict.fromkeys(REQUIRED_COLUMNS['kpl_list']) for _ in range(8000)]
        for i,row in enumerate(rows):
            row.update(trade_date='20260907',ts_code=f'{i:06d}.SZ',tag='涨停')
        with self.assertRaises(ValueError):
            validate_response(q,pd.DataFrame(rows))


if __name__=='__main__':
    unittest.main()
