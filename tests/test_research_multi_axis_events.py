from copy import deepcopy
import unittest

import pandas as pd

from limit_event_normalized import normalize_record,normalized_row_hash
from test_limit_event_normalized import source_row
from research_multi_axis_events import (definition,model_event,model_events,
    scope_sensitivity,compare_metrics,daily_sets)
from research_non_st_universe import classify,filter_context


class MultiAxisEventTests(unittest.TestCase):
    def event(self,**changes):
        source=source_row(trade_date='20260814',ts_code='600683.SH',ll_limit='Z',ll_close='9',
            ll_pct_chg='-10',kpl_pct_chg_values=['-10'],kpl_tags=['炸板','跌停','竞价'])
        source.update(changes)
        return normalize_record(source)

    def evidence(self,event=None,**daily_changes):
        event=self.event() if event is None else event
        daily=dict(ts_code=event['ts_code'],trade_date=event['trade_date'],open='11',high='11',
                   low='9',close='9',pre_close='10')
        daily.update(daily_changes)
        bands=dict(ts_code=event['ts_code'],trade_date=event['trade_date'],up_limit='11',down_limit='9',pre_close='10')
        return dict(daily=[daily],limits=[bands],sha256=dict(daily='a'*64,stk_limit='b'*64))

    def baseline(self,event):
        day,code=event['trade_date'],event['ts_code']
        snapshots={day:dict(endpoint='stock_st',response_complete=True,trade_date=day,
            records=[dict(trade_date=day,ts_code='600001.SH',type='ST',name='ST测试')])}
        identities={(day,code):dict(status='name_evidence_consistent',name=event['ll_name'],st_name_flag=False)}
        return classify(pd.DataFrame([event]),snapshots,identities)

    def test_frozen_contract_is_preview_only(self):
        policy=definition()
        self.assertTrue(policy['outputs_preview'] and policy['retrospective_case_derived'])
        self.assertFalse(policy['production_deployed'] or policy['signals_generated'] or policy['returns_computed'])

    def test_lower_close_and_failed_upper_path_coexist(self):
        event=self.event();model=model_event(event,self.evidence(event))
        self.assertTrue(model['compatible_reinterpretation'])
        self.assertEqual(model['provider_close_claims'],['D'])
        self.assertEqual(model['close_price_state'],'LOWER')
        self.assertTrue(model['upper_failed_source_claim'])
        self.assertEqual(model['legacy_event_type'],'Z')
        self.assertEqual(model['raw_source_assertions']['kpl_tags'],['炸板','竞价','跌停'])

    def test_model_does_not_modify_raw_or_price_inputs(self):
        event=self.event();evidence=self.evidence(event);before=deepcopy((event,evidence))
        model_event(event,evidence)
        self.assertEqual((event,evidence),before)

    def test_no_price_evidence_no_conflict_clearance(self):
        model=model_event(self.event())
        self.assertFalse(model['compatible_reinterpretation'])
        self.assertEqual(model['close_price_state'],'UNKNOWN')
        self.assertEqual(model['status'],'legacy_conflict_retained')

    def test_close_equal_upper_does_not_certify_seal_or_execution(self):
        event=self.event(ll_close='11',ll_pct_chg='10',kpl_tags=[],kpl_pct_chg_values=[])
        model=model_event(event,self.evidence(event,close='11'))
        self.assertEqual(model['close_price_state'],'UPPER')
        self.assertEqual(model['status'],'upper_price_boundary_not_seal_certified')
        self.assertEqual(model['provider_close_claims'],[])
        self.assertEqual(model['legacy_event_type'],'Z')
        self.assertFalse(model['execution_eligible'] or model['compatible_reinterpretation'])

    def test_disagreeing_price_and_reported_close_is_new_contradiction(self):
        event=self.event(ll_close='10')
        model=model_event(event,self.evidence(event,close='10'))
        self.assertIn('price_disagrees_with_provider_close_D',model['axis_contradictions'])
        self.assertFalse(model['compatible_reinterpretation'])

    def test_opposite_close_claims_remain_conflicted(self):
        event=self.event(ll_limit='U',ll_close='11',kpl_tags=['跌停'],ll_pct_chg='10')
        model=model_event(event,self.evidence(event,close='11'))
        self.assertIn('opposite_provider_close_claims',model['axis_contradictions'])
        self.assertFalse(model['compatible_reinterpretation'])

    def test_failed_upper_without_price_touch_is_not_resolved(self):
        event=self.event();model=model_event(event,self.evidence(event,open='10',high='10'))
        self.assertIn('failed_upper_claim_without_price_touch',model['axis_contradictions'])
        self.assertFalse(model['compatible_reinterpretation'])

    def test_wrong_key_nonunique_missing_and_bad_prices_rejected(self):
        event=self.event()
        for kind in ['wrong_date','wrong_symbol','duplicate','missing','nonfinite','boolean','out_of_band']:
            evidence=self.evidence(event)
            if kind=='wrong_date': evidence['daily'][0]['trade_date']='20260817'
            if kind=='wrong_symbol': evidence['daily'][0]['ts_code']='000001.SZ'
            if kind=='duplicate': evidence['daily']*=2
            if kind=='missing': evidence['limits']=[]
            if kind=='nonfinite': evidence['daily'][0]['high']='NaN'
            if kind=='boolean': evidence['daily'][0]['close']=True
            if kind=='out_of_band': evidence['daily'][0]['high']='12'
            with self.subTest(kind=kind),self.assertRaises(ValueError): model_event(event,evidence)

    def test_event_daily_close_mismatch_fails_not_overwritten(self):
        with self.assertRaises(ValueError): model_event(self.event(),self.evidence(close='10'))

    def test_material_numeric_disagreement_is_not_excused_by_axes(self):
        event=self.event(kpl_pct_chg_values=['-9'])
        self.assertTrue(event['attribute_conflict'])
        self.assertFalse(model_event(event,self.evidence(event))['compatible_reinterpretation'])

    def test_bad_time_order_is_not_excused(self):
        event=self.event(ll_first_time='145500',ll_last_time='093000')
        self.assertFalse(model_event(event,self.evidence(event))['compatible_reinterpretation'])

    def test_u_resealing_open_count_is_not_failed_terminal_state(self):
        event=self.event(ll_limit='U',ll_close='11',kpl_tags=['涨停'],ll_pct_chg='10',kpl_pct_chg_values=['10'],ll_open_times='2')
        model=model_event(event,self.evidence(event,close='11'))
        self.assertTrue(model['upper_opening_observed'])
        self.assertFalse(model['upper_failed_source_claim'])
        self.assertEqual(model['provider_close_claims'],['U'])

    def test_d_open_count_is_not_upper_open_count(self):
        event=self.event(ll_limit='D',kpl_tags=['跌停'],ll_open_times='5')
        model=model_event(event,self.evidence(event))
        self.assertFalse(model['upper_opening_observed'] or model['upper_failed_source_claim'])

    def test_scope_preview_only_removes_compatible_conflict(self):
        event=self.event();baseline=self.baseline(event);before=deepcopy(baseline)
        model=model_events([event],{(event['trade_date'],event['ts_code']):self.evidence(event)})
        preview=scope_sensitivity(baseline,model)
        self.assertEqual(baseline,before)
        self.assertEqual(preview['audit'][0]['scope'],'included_non_st')
        self.assertTrue(preview['hypothetical_research_preview'])
        self.assertEqual(preview['audit'][0]['event_type'],'Z')

    def test_other_identity_and_gap_reasons_are_never_removed(self):
        event=self.event();baseline=self.baseline(event)
        baseline['audit'][0]['reasons']+=['identity_unknown_or_conflict','non_st_source_gap']
        model=model_events([event],{(event['trade_date'],event['ts_code']):self.evidence(event)})
        preview=scope_sensitivity(baseline,model)
        self.assertEqual(preview['audit'][0]['reasons'],['identity_unknown_or_conflict','non_st_source_gap'])
        self.assertEqual(preview['status'],'blocked')
        with self.assertRaises(ValueError): filter_context(None,None,None,preview)

    def test_global_missing_st_snapshot_issue_not_lost(self):
        event=self.event();baseline=self.baseline(event)
        baseline['issues'].append(dict(date=event['trade_date'],reason='missing ST snapshot'))
        models=model_events([event],{})
        preview=scope_sensitivity(baseline,models)
        self.assertIn(baseline['issues'][-1],preview['issues'])
        self.assertEqual(preview['status'],'blocked')

    def test_axis_contradiction_adds_gate_even_if_legacy_was_clean(self):
        event=self.event(ll_limit='D',kpl_tags=['跌停'],ll_close='10')
        baseline=self.baseline(event)
        models=model_events([event],{(event['trade_date'],event['ts_code']):self.evidence(event,close='10')})
        self.assertIn('research_axis_contradiction',scope_sensitivity(baseline,models)['audit'][0]['reasons'])

    def test_unknown_tag_presence_or_invalid_hash_rejected(self):
        event=self.event();event['ll_name']='tampered'
        with self.assertRaises(ValueError): model_event(event)
        event=self.event(kpl_tags=['神秘标签'])
        with self.assertRaises(ValueError): model_event(event)
        event=self.event();event['source_gap']=True;event['normalized_row_hash']=normalized_row_hash(event)
        with self.assertRaises(ValueError): model_event(event)

    def test_duplicate_or_orphan_evidence_rejected(self):
        event=self.event()
        with self.assertRaises(ValueError): model_events([event,event],{})
        with self.assertRaises(ValueError): model_events([event],{('20260817','000001.SZ'):self.evidence()})

    def test_metric_overlap_adds_down_without_deleting_failed_path(self):
        event=self.event();key=(event['trade_date'],event['ts_code'])
        models=model_events([event],{key:self.evidence(event)})
        calendar=dict(dependency_dates=[event['trade_date']],signal_days=[],previous={})
        metrics=compare_metrics([event],models,self.baseline(event),calendar)['daily'][0]
        self.assertEqual(metrics['legacy_counts'],dict(U=0,D=0,Z=1))
        self.assertEqual(metrics['axis_counts']['D'],1)
        self.assertEqual(metrics['axis_counts']['failed_upper'],1)
        self.assertEqual(metrics['lower_and_failed_overlap'],[event['ts_code']])
        self.assertEqual(metrics['legacy_broken_rate'],metrics['axis_failed_claim_rate'])

    def test_first_board_and_promotion_dependencies_not_surrogate_rates(self):
        prior=self.event(ll_limit='U',ll_close='11',kpl_tags=['涨停'],ll_pct_chg='10',kpl_pct_chg_values=['10'])
        today=self.event(trade_date='20260817',ll_limit='U',ll_close='11',kpl_tags=['涨停'],ll_pct_chg='10',kpl_pct_chg_values=['10'],ll_limit_times='2')
        events=[prior,today];models=model_events(events,{})
        calendar=dict(dependency_dates=['20260814','20260817'],signal_days=['20260817'],previous={'20260817':'20260814'})
        baseline=dict(omitted_keys=[])
        result=compare_metrics(events,models,baseline,calendar)
        dependency=result['promotion_dependencies'][0]
        self.assertTrue(dependency['same_previous_first_board_codes'])
        self.assertEqual(dependency['promotion_numerator_dependency_before'],dependency['promotion_numerator_dependency_after'])
        self.assertIsNone(dependency['numeric_promotion_rate'])
        self.assertFalse(dependency['promotion_rate_recomputed'])

    def test_st_omissions_are_consistent_for_each_axis(self):
        event=self.event();key=(event['trade_date'],event['ts_code'])
        self.assertEqual(daily_sets([event],model_events([event],{}),{key}),{})


if __name__=='__main__': unittest.main()
