from copy import deepcopy
from types import SimpleNamespace
import unittest
import pandas as pd
from limit_event_normalized import normalize_record
from test_limit_event_normalized import source_row
from research_event_consumer_adoption import (definition,observe_event,observe_events,
    market_counts,scope_audit,consumer_metrics,bind_native)

class EventConsumerAdoptionTests(unittest.TestCase):
    def event(self,**changes):
        values=dict(trade_date='20260814',ts_code='600683.SH',ll_limit='Z',ll_close='9',
            ll_pct_chg='-10',kpl_pct_chg_values=['-10'],kpl_tags=['炸板','跌停','竞价'])
        values.update(changes)
        return normalize_record(source_row(**values))
    def evidence(self,event=None,**changes):
        e=event or self.event()
        daily=dict(trade_date=e['trade_date'],ts_code=e['ts_code'],open='11',high='11',low='9',close='9',pre_close='10')
        daily.update(changes)
        limits=dict(trade_date=e['trade_date'],ts_code=e['ts_code'],up_limit='11',down_limit='9',pre_close='10')
        return dict(daily=[daily],limits=[limits],sha256=dict(daily='a'*64,stk_limit='b'*64))
    def key(self,e):return e['trade_date'],e['ts_code']
    def scope(self,e):
        return dict(policy_id='legacy',audit=[dict(date=e['trade_date'],symbol=e['ts_code'],event_type=e['event_type'],
            reasons=['event_conflict_or_unknown','independent_blocker'],scope='blocked')],
            issues=[dict(date=e['trade_date'],symbol=e['ts_code'],reasons=['event_conflict_or_unknown','independent_blocker']),
                dict(date=e['trade_date'],reason='global_missing_ST')],
            st_codes={e['trade_date']:[]})
    def test_contract_preserves_production_and_pit_blockers(self):
        p=definition()
        self.assertFalse(p['production_deployed'] or p['historical_availability_verified'] or p['strict_project_admission'])
    def test_evidence_resolves_axes_without_creating_upper_candidate(self):
        e=self.event();r=observe_event(e,self.evidence(e))
        self.assertFalse(r['effective_event_conflict'] or r['candidate_upper'] or r['consumer_upper_close'])
        self.assertTrue(r['consumer_lower_close'] and r['consumer_failed_upper'])
        self.assertTrue(e['event_conflict']);self.assertEqual(e['event_type'],'Z')
    def test_inputs_and_original_hash_are_immutable(self):
        e=self.event();p=self.evidence(e);before=deepcopy((e,p))
        r=observe_event(e,p);self.assertEqual((e,p),before);self.assertEqual(r['raw_event_hash'],e['normalized_row_hash'])
    def test_missing_prices_retain_conflict_and_unknown(self):
        r=observe_event(self.event())
        self.assertTrue(r['effective_event_conflict']);self.assertEqual(r['close_price_state'],'UNKNOWN')
        self.assertFalse(r['consumer_lower_close'])
    def test_source_gap_numeric_and_time_anomalies_cannot_clear(self):
        for changes in [dict(kpl_tags=[]),dict(kpl_pct_chg_values=['-9']),dict(ll_first_time='145500',ll_last_time='093000')]:
            e=self.event(**changes)
            self.assertEqual(observe_event(e,self.evidence(e))['resolution'],'legacy_retained')
    def test_price_contradiction_does_not_resolve(self):
        e=self.event(ll_close='10');r=observe_event(e,self.evidence(e,close='10'))
        self.assertTrue(r['effective_event_conflict']);self.assertEqual(r['model_status'],'axis_contradiction')
    def test_upper_price_without_seal_stays_non_candidate(self):
        e=self.event(ll_close='11',ll_pct_chg='10',kpl_tags=[],kpl_pct_chg_values=[])
        r=observe_event(e,self.evidence(e,close='11'))
        self.assertFalse(r['candidate_upper']);self.assertTrue(r['source_gap'])
    def test_bad_hash_or_wrong_price_key_rejected(self):
        e=self.event();e['ll_name']='tampered'
        with self.assertRaises(ValueError):observe_event(e)
        e=self.event();p=self.evidence(e);p['daily'][0]['ts_code']='000001.SZ'
        with self.assertRaises(ValueError):observe_event(e,p)
    def test_missing_or_invalid_paired_receipt_hash_rejected(self):
        for value in [{},dict(daily='a'*64),dict(daily='bad',stk_limit='b'*64)]:
            e=self.event();p=self.evidence(e);p['sha256']=value
            with self.assertRaises(ValueError):observe_event(e,p)
    def test_duplicate_and_orphan_keys_rejected(self):
        e=self.event()
        with self.assertRaises(ValueError):observe_events([e,e],{})
        with self.assertRaises(ValueError):observe_events([e],{('20260817','000001.SZ'):self.evidence()})
    def test_cross_axis_counts_keep_overlap(self):
        e=self.event();r=observe_event(e,self.evidence(e));c=market_counts([r])
        self.assertEqual((c['upper_close'],c['lower_close'],c['failed_upper'],c['lower_and_failed_overlap']),(0,1,1,1))
    def test_scope_removes_only_explained_reason_and_preserves_globals(self):
        e=self.event();base=self.scope(e);before=deepcopy(base)
        r=scope_audit(base,observe_events([e],{self.key(e):self.evidence(e)}))
        self.assertEqual(base,before);self.assertEqual(r['audit'][0]['reasons'],['independent_blocker'])
        self.assertIn(base['issues'][1],r['issues']);self.assertEqual(r['status'],'blocked')
    def test_scope_no_evidence_retains_conflict(self):
        e=self.event();r=scope_audit(self.scope(e),observe_events([e],{}))
        self.assertIn('event_conflict_or_unknown',r['audit'][0]['reasons'])
    def test_consumer_metric_handles_compatible_path_without_double_counting(self):
        e=self.event();frame=pd.DataFrame([e]);o=observe_events([e],{self.key(e):self.evidence(e)})
        r=consumer_metrics(frame,set(),0,o)
        self.assertEqual(r,dict(prev_first_board_count=0,broken_count=1,broken_rate=1.0,max_board_height=0,promotion_rate=None))
    def test_metric_rejects_wrong_binding_duplicate_or_changed_board(self):
        e=self.event();o=observe_events([e],{})
        for changes in [dict(event_type='U'),dict(source_gap=True),dict(ll_limit_times='4')]:
            row={**e,**changes}
            with self.assertRaises(ValueError):consumer_metrics(pd.DataFrame([row]),set(),0,o)
        with self.assertRaises(ValueError):consumer_metrics(pd.DataFrame([e,e]),set(),0,o)
    def test_native_binding_does_not_patch_original_globals(self):
        e=self.event();o=observe_events([e],{})
        def assembler(events,previous,promoted):
            return compute_day_metrics(events,previous,promoted)
        module=SimpleNamespace(assemble_day_signal=assembler)
        before=dict(assembler.__globals__)
        bound=bind_native(module,o)
        self.assertIs(module.assemble_day_signal,assembler)
        self.assertEqual(assembler.__globals__,before)
        self.assertEqual(bound.assemble_day_signal(pd.DataFrame([e]),set(),0)['broken_count'],1)
    def test_permutation_stability(self):
        e=self.event();d=self.event(ts_code='000001.SZ',ll_limit='D',kpl_tags=['跌停'])
        evidence={self.key(e):self.evidence(e)}
        a=observe_events([e,d],evidence);b=observe_events([d,e],evidence)
        self.assertEqual(a,b);self.assertEqual(market_counts(list(a.values())),market_counts(list(b.values())))

if __name__=='__main__':unittest.main()
