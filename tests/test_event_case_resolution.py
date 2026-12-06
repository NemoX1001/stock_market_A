import unittest
from copy import deepcopy
from research_event_case_resolution import classify_case,gap_observation
from probe_limit_event_sources import KPL_TAGS
class EventCaseResolutionTests(unittest.TestCase):
    def case(self):
        event=dict(trade_date='20260814',ts_code='600683.SH',normalized_row_hash='x',event_type='Z',event_conflict=True,source_gap=False)
        model=dict(trade_date='20260814',ts_code='600683.SH',raw_event_hash='x',status='compatible_price_supported',
            compatible_reinterpretation=True,provider_close_claims=['D'],upper_failed_source_claim=True,
            close_price_state='LOWER',axis_contradictions=[])
        return event,model
    def batches(self):
        return [dict(tag=t,status='captured',hit_source_limit=False,rows=[]) for t in KPL_TAGS]
    def test_compatible_case_explained_without_gate_change(self):
        e,m=self.case();before=deepcopy(e);r=classify_case(e,m)
        self.assertEqual(r['resolution'],'research_explanation_complete');self.assertFalse(r['legacy_gate_changed'])
        self.assertFalse(r['production_eligible']);self.assertEqual(e,before);self.assertEqual(e['event_type'],'Z')
    def test_missing_evidence_contradiction_or_gap_not_explained(self):
        for field,value in [('status','legacy_conflict_retained'),('close_price_state','UNKNOWN'),
            ('provider_close_claims',['U','D']),('axis_contradictions',['bad']),('compatible_reinterpretation',False)]:
            e,m=self.case();m[field]=value
            self.assertEqual(classify_case(e,m)['resolution'],'unresolved_retained')
        e,m=self.case();e['source_gap']=True
        self.assertEqual(classify_case(e,m)['resolution'],'unresolved_retained')
    def test_wrong_model_key_or_hash_rejected(self):
        for field in ['trade_date','ts_code','raw_event_hash']:
            e,m=self.case();m[field]='other'
            with self.assertRaises(ValueError):classify_case(e,m)
    def test_complete_absence_is_bounded_not_historical_proof(self):
        r=gap_observation('20260820','920059.BJ',self.batches())
        self.assertEqual(r['status'],'absent_in_bounded_refresh');self.assertFalse(r['historical_absence_certified'])
        self.assertFalse(r['provider_rule_inferred'])
    def test_failed_or_capped_partition_never_certifies_absence(self):
        for field,value in [('status','failed'),('hit_source_limit',True)]:
            b=self.batches();b[0][field]=value
            self.assertEqual(gap_observation('20260820','920059.BJ',b)['status'],'refresh_incomplete')
    def test_matching_row_is_candidate_only(self):
        b=self.batches();b[0]['rows']=[dict(trade_date='20260820',ts_code='920059.BJ',tag=KPL_TAGS[0],name='双英')]
        r=gap_observation('20260820','920059.BJ',b)
        self.assertEqual(r['status'],'new_source_candidate_requires_review');self.assertFalse(r['legacy_gap_waived'])
    def test_name_and_old_code_leads_are_not_alias_merges(self):
        b=self.batches();b[0]['rows']=[dict(trade_date='20260820',ts_code='874617.NQ',tag=KPL_TAGS[0],name='双英')]
        r=gap_observation('20260820','920059.BJ',b,name_token='双英',old_code_digits=['874617'])
        self.assertEqual(len(r['name_or_old_code_leads']),1);self.assertEqual(len(r['exact_rows']),0)
        self.assertFalse(r['alias_merge_applied'])
    def test_missing_duplicate_or_wrong_tag_rejected(self):
        for b in [self.batches()[:-1],self.batches()+self.batches()[:1]]:
            with self.assertRaises(ValueError):gap_observation('20260820','920059.BJ',b)
        for field,value in [('trade_date','20260821'),('tag','unknown')]:
            b=self.batches();b[0]['rows']=[dict(trade_date='20260820',ts_code='A',tag=KPL_TAGS[0])]
            b[0]['rows'][0][field]=value
            with self.assertRaises(ValueError):gap_observation('20260820','920059.BJ',b)
if __name__=='__main__':unittest.main()
