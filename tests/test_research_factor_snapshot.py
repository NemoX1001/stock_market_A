from copy import deepcopy
from datetime import datetime,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from research_factor_snapshot import number,index_rows,money_state,position_state,index_closure,opens_from_calendar,audit_day,PRICE_FIELDS
from capture_factor_snapshot import expected_receipts,validate_receipts,seal,verify


def history(n=61):
    start=datetime(2026,1,1)
    return [dict(trade_date=(start+timedelta(days=i)).strftime('%Y%m%d'),close=10+i,adj_factor=1) for i in range(n)]


class FactorRawAuditTests(unittest.TestCase):
    def test_null_and_real_zero_are_distinct(self):
        self.assertIsNone(number(None)); self.assertEqual(number(0),0)
        for value in [True,'NaN','Infinity','bad']:
            with self.assertRaises(ValueError): number(value)

    def test_duplicates_cannot_choose_last_row(self):
        result,duplicates=index_rows([dict(code='A',x=1),dict(code='A',x=2)],['code'])
        self.assertIsNone(result[('A',)]); self.assertEqual(duplicates,[['A']])
        with self.assertRaises(ValueError): index_rows([dict(code='A',trade_date='20261009')],['code'],'20261008')

    def test_moneyflow_raw_missing_never_becomes_zero(self):
        self.assertEqual(money_state(None),'row_missing_or_ambiguous')
        self.assertEqual(money_state(dict(buy_lg_amount=None,sell_lg_amount=1)),'one_side_null_legacy_fills_zero')
        self.assertEqual(money_state(dict(buy_lg_amount=0,sell_lg_amount=1)),'both_sides_observed')
        self.assertEqual(money_state(dict(buy_lg_amount=0,sell_lg_amount=0)),'zero_denominator')
        self.assertEqual(money_state(dict(buy_lg_amount=None,sell_lg_amount=None)),'both_sides_null')
        self.assertEqual(money_state(dict(buy_lg_amount=-1,sell_lg_amount=1)),'negative_amount')

    def test_position_needs_T_and_61_bars_future_cannot_rescue(self):
        rows=history(62); day=rows[60]['trade_date']
        self.assertEqual(position_state(rows,day),'raw_60_bar_inputs_observed')
        self.assertEqual(position_state(rows[1:],day),'fewer_than_61_observed_bars')
        self.assertEqual(position_state(rows[:60],day),'T_row_missing')
        self.assertEqual(position_state(rows+[rows[3]],day),'duplicate_history')

    def test_adj_factor_null_is_preserved_and_T_factor_not_used_for_Tminus1(self):
        rows=history(); day=rows[-1]['trade_date']
        rows[-1]['adj_factor']=None
        self.assertEqual(position_state(rows,day),'raw_60_bar_inputs_observed')
        rows[0]['adj_factor']=None
        self.assertEqual(position_state(rows,day),'adj_factor_null_legacy_fills_one')

    def test_index_calendar_must_be_independent_and_no_future_dependency(self):
        dates=[r['trade_date'] for r in history(22)]
        rows=[dict(trade_date=d,pct_chg=0) for d in dates]
        state=index_closure(dates[20],dates,rows+[rows[-1]],dates)
        self.assertTrue(state['complete'])
        self.assertFalse(index_closure(dates[20],dates,rows[:-2],dates)['complete'])
        self.assertFalse(index_closure(dates[20],dates,rows,dates[1:])['complete'])

    def test_invalid_calendar_or_boolean_open_flag_rejected(self):
        row=dict(exchange='SSE',cal_date='20260817',is_open=1)
        self.assertEqual(opens_from_calendar([row]),['20260817'])
        with self.assertRaises(ValueError): opens_from_calendar([row,row])
        with self.assertRaises(ValueError): opens_from_calendar([dict(row,is_open=True)])

    def test_day_audit_keeps_missing_event_member_in_denominator(self):
        dates=[r['trade_date'] for r in history()]; day=dates[-1]
        event=dict(trade_date=day,ts_code='600000.SH',event_type='U')
        result=audit_day(day,[],[],[event],{},dates,[dict(trade_date=d,pct_chg=0) for d in dates],dates)
        self.assertEqual(result['U_event_dependency_upper_bound'],1)
        self.assertEqual(result['U_price_missing_or_ambiguous'],['600000.SH'])
        self.assertEqual(result['U_moneyflow_states'],{'row_missing_or_ambiguous':1})

    def test_receipts_bind_each_source_and_all_dates_without_fallback(self):
        plan=dict(dependency_dates=['20260814','20261008','20261009'],signal_days=['20260817','20261022'],
                  observed_symbols=['600000.SH'],warmup_dates=['20260814'])
        expected=expected_receipts(plan)
        meta=dict(receipts=[dict(path=p,**v) for p,v in expected.items()],snapshots=[
            dict(database=db,read_only='on') for db in ['stock_db','stock_research_20261021_1008_1009']])
        validate_receipts(plan,meta)
        self.assertEqual(expected['prices/20261008.jsonl.gz']['database'],'stock_db')
        self.assertEqual(expected['concepts_database/20261008.jsonl.gz']['database'],'stock_research_20261021_1008_1009')
        altered=deepcopy(meta); altered['receipts'][0]['database']='other'
        with self.assertRaises(ValueError): validate_receipts(plan,altered)
        with self.assertRaises(ValueError): validate_receipts(plan,dict(meta,receipts=meta['receipts'][:-1]))

    def test_evidence_tampering_fails(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp); p=folder/'rows.json'; p.write_text('[]'); seal(folder); verify(folder)
            p.write_text('[1]')
            with self.assertRaises(ValueError): verify(folder)


if __name__=='__main__': unittest.main()
