import json
from copy import deepcopy
import unittest

import pandas as pd

from research_identity_corrections_v3 import (build_ledger, definition, digest,
    event_identities, history_digest, resolve_reviewed_identity, validate_ledger)
from research_identity_display_v2 import resolve_display_identity
from research_non_st_universe import classify, filter_context


class IdentityCorrectionsV3Tests(unittest.TestCase):
    def setUp(self):
        self.events, self.rows, reviews, self.dividends = [], {}, [], {}
        cases = [
            ('20260827','301666.SZ','大普微','大普微-UW','uw'),
            ('20260827','688790.SH','昂瑞微','昂瑞微-UW','uw'),
            ('20260907','603030.SH','全筑股份','全筑股份','history'),
            ('20260908','603083.SH','剑桥科技','XD剑桥科','xd'),
            ('20260922','688781.SH','视涯科技','视涯科技-UW','uw'),
            ('20261019','301666.SZ','大普微','大普微-UW','uw'),
            ('20261022','603373.SH','安邦护卫','XD安邦护','xd')]
        for day, code, base, shown, kind in cases:
            historical = '云阙智算' if kind=='history' else base
            start = '20260513' if kind=='history' else '20200101'
            self.rows[code] = [dict(ts_code=code,name=historical,start_date=start,end_date=None,ann_date=start)]
            event = dict(trade_date=day,ts_code=code,ll_name=shown,
                kpl_names_json=json.dumps([base if kind=='uw' else shown]),
                event_type='U',event_conflict=False,source_gap=False,source_presence='both')
            self.events.append(event)
            review = dict(date=day,symbol=code,base_name=base,event_name=shown,sources=['issuer'])
            review['kind'] = dict(uw='uw_display_difference_supported',xd='xd_display_difference_supported',
                                 history='historical_name_interval_contradicted')[kind]
            if kind=='history':
                review.update(reported_history_name=historical,reported_history_start=start,proposal_rejected_date='20260520')
            if kind=='xd':
                previous = '20260907' if code=='603083.SH' else '20261021'
                review.update(record_date=previous,ex_date=day,cash_div_tax='0.09')
                self.dividends[code] = [dict(ts_code=code,ann_date='20260801',div_proc='实施',
                    record_date=previous,ex_date=day,cash_div_tax='0.09')]
            reviews.append(review)
        self.history = dict(records=[r for rows in self.rows.values() for r in rows],errors=[])
        source = dict(url='https://issuer.example/disclosure',publication_date='20260801',authorship='issuer')
        self.primary = dict(reviews=reviews,sources={'issuer':source},policy_changes_applied=False,source_documents_archived=False)
        self.supplement = dict(kind='single_day_issuer_name_confirmation',date='20260907',symbol='603030.SH',
            base_name='全筑股份',sources={'positive':dict(source)})
        self.hashes = {'primary':'a'*64,'capture':'b'*64}
        self.ledger = self.build()
        self.entries = validate_ledger(self.ledger)

    def build(self):
        return build_ledger(self.events,self.history,self.primary,self.dividends,self.supplement,self.hashes)

    def event(self,code='301666.SZ'):
        return deepcopy(next(e for e in self.events if e['ts_code']==code))

    def apply(self,event=None,rows=None,entry=None):
        event = self.event() if event is None else event
        key = (event['trade_date'],event['ts_code'])
        return resolve_reviewed_identity(event,self.rows.get(key[1],[]) if rows is None else rows,
            self.entries.get(key) if entry is None else entry)

    def resign(self,entry):
        entry['entry_sha256'] = digest({k:v for k,v in entry.items() if k!='entry_sha256'})
        return entry

    def test_exact_seven_stock_days_resolve_only_under_v3(self):
        result = event_identities(self.events,self.history,self.ledger)
        self.assertEqual(len(result),7)
        for event in self.events:
            key = (event['trade_date'],event['ts_code'])
            names = json.loads(event['kpl_names_json'])+[event['ll_name']]
            self.assertEqual(resolve_display_identity(key[1],key[0],self.rows[key[1]],names)['status'],'conflict')
            self.assertEqual(result[key]['status'],'name_evidence_consistent')
            self.assertFalse(result[key]['st_name_flag'])

    def test_policy_is_retrospective_preview_not_production_or_returns(self):
        policy = definition()
        self.assertTrue(policy['retrospective_case_derived'] and policy['outputs_preview'])
        self.assertFalse(policy['production_deployed'] or policy['returns_computed'] or policy['daily_marker_status_certified'])

    def test_markers_raw_names_history_and_evidence_are_retained(self):
        result = self.apply()
        audit = result['identity_correction']
        self.assertEqual(audit['observed_markers'],['U','W'])
        self.assertEqual(audit['raw_source_names']['limit_list_d'],'大普微-UW')
        self.assertEqual(audit['raw_historical_name'],'大普微')
        self.assertEqual(audit['evidence_hashes'],self.hashes)
        self.assertFalse(audit['daily_marker_status_certified'])

    def test_original_inputs_never_mutated(self):
        before = deepcopy((self.events,self.history,self.ledger))
        event_identities(self.events,self.history,self.ledger)
        self.assertEqual((self.events,self.history,self.ledger),before)

    def test_unreviewed_day_is_not_normalized(self):
        event = self.event(); entry = self.entries[(event['trade_date'],event['ts_code'])]
        event['trade_date'] = '20260828'
        self.assertEqual(self.apply(event,entry=entry)['status'],'conflict')

    def test_wrong_market_or_symbol_not_rescued(self):
        for code in ['301666.SH','000001.SZ','920059.BJ']:
            event = self.event(); entry = self.entries[(event['trade_date'],event['ts_code'])]
            event['ts_code'] = code
            rows = [dict(self.rows['301666.SZ'][0],ts_code=code)]
            self.assertEqual(self.apply(event,rows,entry)['status'],'conflict')

    def test_arbitrary_prefix_suffix_st_and_unknown_names_not_stripped(self):
        for shown in ['ST大普微-UW','*ST大普微-UW','N大普微-UW','大普微-W','大普微U','另一公司-UW','DR大普微']:
            event = self.event(); event['ll_name'] = shown
            self.assertEqual(self.apply(event)['status'],'conflict')

    def test_provider_role_swap_and_extra_disagreeing_name_fail_closed(self):
        event = self.event(); event['ll_name']='大普微';event['kpl_names_json']='["大普微-UW"]'
        self.assertEqual(self.apply(event)['status'],'conflict')
        event = self.event();event['kpl_names_json']='["大普微", "其他名称"]'
        self.assertEqual(self.apply(event)['status'],'conflict')

    def test_unknown_overlapping_future_and_invalid_history_not_rescued(self):
        rows = self.rows['301666.SZ']
        for changed in [[],rows*2,[dict(rows[0],ann_date=None)],
                        [dict(rows[0],ann_date='20270101')],[dict(rows[0],start_date='bad')]]:
            self.assertEqual(self.apply(rows=changed)['status'],'unknown')

    def test_valid_but_changed_history_fingerprint_fails_closed(self):
        changed = [dict(self.rows['301666.SZ'][0],change_reason='new')]
        self.assertEqual(self.apply(rows=changed)['status'],'conflict')

    def test_st_history_is_never_cleared(self):
        self.history['records'][0]['name']='ST大普微'
        with self.assertRaises(ValueError): self.build()

    def test_xd_exact_name_and_dividend_supported(self):
        result = self.apply(self.event('603083.SH'))
        self.assertEqual(result['name'],'剑桥科技')
        self.assertEqual(result['identity_correction']['observed_markers'],['XD'])

    def test_xd_missing_duplicate_or_wrong_dividend_rejected(self):
        good = deepcopy(self.dividends['603083.SH'])
        for rows in [[],good*2,[dict(good[0],cash_div_tax='0.1')],
                     [dict(good[0],ex_date='20260909')],[dict(good[0],div_proc='预案')]]:
            self.dividends['603083.SH']=rows
            with self.assertRaises(ValueError): self.build()

    def test_invalid_dividend_announcement_date_rejected(self):
        self.dividends['603083.SH'][0]['ann_date']='00000000'
        with self.assertRaises(ValueError): self.build()

    def test_xd_unreviewed_abbreviation_not_matched(self):
        event = self.event('603083.SH');event['ll_name']='XD剑桥科技'
        self.assertEqual(self.apply(event)['status'],'conflict')

    def test_history_correction_is_single_day_and_keeps_wrong_raw_interval(self):
        event = self.event('603030.SH'); result = self.apply(event)
        self.assertEqual(result['name'],'全筑股份')
        self.assertEqual(result['identity_correction']['raw_historical_name'],'云阙智算')
        event['trade_date']='20260908'
        self.assertEqual(self.apply(event)['status'],'conflict')
        self.assertEqual(self.rows['603030.SH'][0]['name'],'云阙智算')

    def test_missing_positive_confirmation_for_history_correction_rejected(self):
        self.supplement['sources']={}
        with self.assertRaises(ValueError): self.build()

    def test_future_unknown_or_http_positive_source_rejected(self):
        for changes in [dict(publication_date='20260908'),dict(publication_date=None),dict(url='http://issuer.example')]:
            original=deepcopy(self.supplement)
            self.supplement['sources']['positive'].update(changes)
            with self.assertRaises(ValueError): self.build()
            self.supplement=original

    def test_changed_wrong_interval_is_not_automatically_extended(self):
        self.history['records'] = [dict(r,start_date='20260514') if r['ts_code']=='603030.SH' else r for r in self.history['records']]
        with self.assertRaises(ValueError): self.build()

    def test_duplicate_missing_and_out_of_scope_ledger_rejected(self):
        for entries in [self.ledger['entries']*2,self.ledger['entries'][:-1]]:
            with self.assertRaises(ValueError): validate_ledger(dict(self.ledger,entries=entries))
        changed = deepcopy(self.ledger);changed['entries'][0]['date']='20260828'
        self.resign(changed['entries'][0])
        with self.assertRaises(ValueError): validate_ledger(changed)

    def test_tampered_entry_or_policy_hash_rejected(self):
        changed = deepcopy(self.ledger);changed['entries'][0]['corrected_name']='其他'
        with self.assertRaises(ValueError): validate_ledger(changed)
        with self.assertRaises(ValueError): validate_ledger(dict(self.ledger,policy_sha256='0'*64))

    def test_duplicate_event_and_duplicate_review_rejected(self):
        with self.assertRaises(ValueError): event_identities(self.events*2,self.history,self.ledger)
        self.primary['reviews'].append(deepcopy(self.primary['reviews'][0]))
        with self.assertRaises(ValueError): self.build()

    def test_missing_evidence_hash_and_future_primary_source_rejected(self):
        self.hashes={}
        with self.assertRaises(ValueError): self.build()
        self.hashes={'primary':'a'*64}
        self.primary['sources']['issuer']['publication_date']='20270101'
        with self.assertRaises(ValueError): self.build()

    def test_order_invariance_including_raw_history_audit(self):
        extra = dict(ts_code='603030.SH',name='ST全筑',start_date='20200101',end_date='20260512',ann_date='20200101')
        self.history['records'].append(extra)
        ledger=self.build()
        baseline=event_identities(self.events,self.history,ledger)
        history=deepcopy(self.history);history['records'].reverse()
        self.assertEqual(baseline,event_identities(list(reversed(self.events)),history,ledger))
        self.assertEqual(history_digest(self.history['records']),history_digest(history['records']))

    def test_event_conflict_and_source_gap_stay_blocked_after_name_resolution(self):
        events=[dict(self.event(),event_conflict=True,source_gap=True)]
        identities=event_identities(events,self.history,self.ledger)
        day=events[0]['trade_date']
        snapshots={day:dict(endpoint='stock_st',response_complete=True,trade_date=day,
            records=[dict(ts_code='600001.SH',trade_date=day,name='ST测试',type='ST')])}
        decision=classify(pd.DataFrame(events),snapshots,identities)
        self.assertEqual(decision['issues'][0]['reasons'],['event_conflict_or_unknown','non_st_source_gap'])
        with self.assertRaises(ValueError): filter_context(None,None,None,decision)

    def test_st_membership_mismatch_remains_a_gate(self):
        event=self.event();day=event['trade_date']
        snapshots={day:dict(endpoint='stock_st',response_complete=True,trade_date=day,
            records=[dict(ts_code=event['ts_code'],trade_date=day,name='ST大普微',type='ST')])}
        decision=classify(pd.DataFrame([event]),snapshots,event_identities([event],self.history,self.ledger))
        self.assertIn('st_list_history_disagreement',decision['issues'][0]['reasons'])


if __name__=='__main__':
    unittest.main()
