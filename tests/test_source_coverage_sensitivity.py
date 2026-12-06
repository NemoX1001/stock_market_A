import json
from io import BytesIO
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pandas as pd

from source_coverage_sensitivity import (
    context_metrics, difference, event_identities, export, omission_keys,
    without_events,
)
from s2_7_daily_signal import concept_share_delta_map
from three_line_history import validate_signal
from test_three_line_history import fixture


class SourceCoverageSensitivityTests(unittest.TestCase):
    def event(self, day='20261008', code='000001.SZ', **changes):
        row = dict(trade_date=day, ts_code=code, source_gap=True,
                   source_presence='kpl_only', event_conflict=False,
                   ll_name='', kpl_names_json=json.dumps(['ST Test']),
                   event_type='U', ll_limit_times='')
        row.update(changes)
        return row

    def identity(self, **changes):
        row = dict(status='name_evidence_consistent', st_name_flag=True)
        row.update(changes)
        return row

    def test_only_corroborated_st_kpl_only_can_be_omitted(self):
        event = self.event()
        key = (event['trade_date'], event['ts_code'])
        self.assertEqual(omission_keys(pd.DataFrame([event]), {key: self.identity()}), {key})
        for change in [dict(status='unknown'), dict(status='conflict'),
                       dict(st_name_flag=False), dict(st_name_flag=None)]:
            self.assertFalse(omission_keys(pd.DataFrame([event]), {key: self.identity(**change)}))
        self.assertFalse(omission_keys(pd.DataFrame([event]), {}))

    def test_authoritative_or_conflicted_events_are_not_omitted(self):
        key = ('20261008', '000001.SZ')
        for change in [dict(source_gap=False), dict(source_presence='both'),
                       dict(source_presence='limit_only'), dict(event_conflict=True)]:
            self.assertFalse(omission_keys(pd.DataFrame([self.event(**change)]),
                                           {key: self.identity()}))

    def test_identity_uses_history_and_event_names_not_current_name(self):
        events = pd.DataFrame([self.event()])
        history = {'records': [dict(ts_code='000001.SZ', name='ST Test',
            start_date='20200101', end_date=None, ann_date='20191231')]}
        result = event_identities(events, history)
        self.assertTrue(result[('20261008', '000001.SZ')]['st_name_flag'])
        events.loc[0, 'll_name'] = 'Different'
        self.assertEqual(event_identities(events, history)[('20261008', '000001.SZ')]['status'], 'conflict')

    def test_duplicate_normalized_event_rejected(self):
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            event_identities(pd.DataFrame([self.event(), self.event()]), {'records': []})

    def test_filter_removes_all_raw_tags_for_exact_stock_day_only(self):
        raw = pd.DataFrame([dict(trade_date=d, ts_code=c, tag=t) for d,c,t in [
            ('20261008','A','U'), ('20261008','A','auction'),
            ('20261009','A','U'), ('20261008','B','U')]])
        before = raw.copy(deep=True)
        result = without_events(raw, {('20261008','A')})
        self.assertEqual(list(result.ts_code), ['A','B'])
        pd.testing.assert_frame_equal(raw, before)

    def raw(self, day, codes):
        return pd.DataFrame([dict(trade_date=day, ts_code=c, tag='涨停',
            lu_time='10:00:00', bid_amount=1, status='首板',
            limit_order=1, lu_limit_order=1) for c in codes])

    def concepts(self, day):
        return pd.DataFrame([dict(trade_date=day, ts_code='C', name='Theme',
                                 con_code='A', hot_num=1)])

    def test_excluded_context_event_changes_market_and_theme_denominators(self):
        prev, day = '20260930', '20261008'
        events = pd.DataFrame([
            self.event(day, 'A', source_gap=False, ll_limit_times=1),
            self.event(day, 'ST'), self.event(day, 'Z', event_type='Z'),
            self.event(prev, 'A', source_gap=False, ll_limit_times=1)])
        raw = {day: self.raw(day,['A','ST']), prev: self.raw(prev,['A','ST'])}
        concepts = {d: self.concepts(d) for d in (prev,day)}
        prices = pd.DataFrame([dict(ts_code='A', limit_times=2)])
        _,_,before,concept_before = context_metrics(events,raw,concepts,prices,day,prev)
        omit = {(day,'ST'), (prev,'ST')}
        _,_,after,concept_after = context_metrics(without_events(events,omit),
            {d: without_events(f,omit) for d,f in raw.items()}, concepts,prices,day,prev)
        self.assertEqual(before['broken_rate'], .333333)
        self.assertEqual(after['broken_rate'], .5)
        self.assertEqual(concept_before[day].u_market_share.iloc[0], .5)
        self.assertEqual(concept_after[day].u_market_share.iloc[0], 1)
        self.assertEqual(before['promotion_rate'], after['promotion_rate'])

    def test_bc1_recomputes_previous_day_denominator_too(self):
        prev,day = '20260930','20261008'
        current,previous = self.raw(day,['A']),self.raw(prev,['A','ST'])
        old = concept_share_delta_map(self.concepts(day),current,self.concepts(prev),previous)
        new = concept_share_delta_map(self.concepts(day),current,self.concepts(prev),
                                     without_events(previous,{(prev,'ST')}))
        self.assertEqual(old[(day,'A')], .5)
        self.assertEqual(new[(day,'A')], 0)

    def test_cannot_silently_drop_eligible_or_add_candidates(self):
        before = pd.DataFrame(dict(ts_code=['A','B'], excluded=['0','1'],
            is_signal=['1','0'])).set_index('ts_code')
        self.assertEqual(difference(before,before.loc[['A']])['removed_candidates'], ['B'])
        with self.assertRaisesRegex(ValueError, 'eligible'):
            difference(before,before.loc[['B']])
        after = before.rename(index={'B':'C'})
        with self.assertRaisesRegex(ValueError, 'added'):
            difference(before,after)

    def test_preview_export_cannot_enter_strict_history_even_without_gaps(self):
        for folder,line in [('m6','M6'),('s26','A1'),('s27','BC1')]:
            with self.subTest(line=line), TemporaryDirectory() as directory:
                frame = pd.read_csv(BytesIO(fixture(line)), dtype={'trade_date':str})
                path = Path(directory) / 'signal.csv'
                # Actual six-file experiment exercises the real semantic checks.
                # Here isolate the preview/hash guard against a future refactor.
                with patch('source_coverage_sensitivity.validate_saved'):
                    export(frame,folder,path,preview=True)
                with self.assertRaisesRegex(ValueError, 'preview'):
                    validate_signal(path.read_bytes(),line,'20260929')


if __name__ == '__main__':
    unittest.main()
