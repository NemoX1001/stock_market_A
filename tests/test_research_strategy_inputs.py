from copy import deepcopy
from datetime import date,timedelta
from unittest.mock import patch
import unittest

import pandas as pd

from research_strategy_inputs import (FrozenStrategyInputs, InputClosureError,
    POSITION_SQL, PRICES_SQL, BASIC_SQL, INDEX_SQL, MONEYFLOW_SQL,
    RECENT_SQL, LATEST_SQL)


def fixture(count=64):
    days=[(date(2026,1,1)+timedelta(days=i)).strftime('%Y%m%d') for i in range(count)]
    history=[dict(ts_code='600000.SH',trade_date=day,close=10+i,adj_factor=None if i<20 else 2,
                  source_row_count=100) for i,day in enumerate(days)]
    current=[dict(r,adj_factor='3') for r in history[-61:]]
    prices={days[-1]:[dict(trade_date=days[-1],ts_code='600000.SH',open=20,high=21,low=19,close=20,
        pre_close=19,pct_chg=5,vol=10,amount=2000000,limit_times=2,up_limit=20)]}
    return dict(prices=prices,basic=[dict(ts_code='600000.SH',name='测试',market='主板',list_date='19900101')],
        index=[dict(ts_code='000001.SH',trade_date=d,pct_chg=0.1) for d in days],market_days=days,
        moneyflow=[dict(ts_code='600000.SH',trade_date=days[-1],buy_lg_amount=2,sell_lg_amount=3)],
        raw_history=history,version_rows=current)


class StrategyInputTests(unittest.TestCase):
    def setUp(self):
        self.rows=fixture(); self.day=self.rows['market_days'][-1]

    def adapter(self,scenario='legacy',**changes):
        rows=deepcopy(self.rows); rows.update(changes)
        return FrozenStrategyInputs.from_rows(**rows,scenario=scenario)

    def test_native_loaders_use_exact_frozen_frames(self):
        import m6_daily_signal as m6
        a=self.adapter()
        with patch.object(pd,'read_sql_query',a.read_sql_query):
            prices=m6.load_day_prices(a,self.day)
            basic=m6.load_stock_basic(a)
            index=m6.load_sh_index(a,[self.day])
        self.assertEqual(prices.iloc[0]['limit_times'],2)
        self.assertEqual(basic.loc['600000.SH','name'],'测试')
        self.assertEqual(index.to_dict('records'),[dict(trade_date=self.day,pct_chg=0.1)])

    def test_native_position_full_replacement_without_old_context(self):
        import m6_daily_signal as m6
        old,new=self.adapter(),self.adapter('current_version')
        a=m6.load_position_features(old,self.day,['600000.SH'])
        b=m6.load_position_features(new,self.day,['600000.SH'])
        self.assertEqual(a['600000.SH']['gain_5d'],b['600000.SH']['gain_5d'])
        rows=new.execute(POSITION_SQL,dict(date=self.day,codes=['600000.SH'])).fetchall()
        self.assertEqual(len(rows),61)
        self.assertTrue(all(r[3]==3 for r in rows))
        self.assertTrue(new.audit[-1]['final_dependencies_all_current'])
        self.assertEqual(len(new.raw_history),64)

    def test_current_missing_one_declared_dependency_rejected_at_query(self):
        a=self.adapter('current_version',version_rows=self.rows['version_rows'][1:])
        with self.assertRaises(InputClosureError):
            a.execute(POSITION_SQL,dict(date=self.day,codes=['600000.SH']))

    def test_current_changed_price_or_null_factor_rejected(self):
        for field,value in [('close',999),('adj_factor',None),('adj_factor',0)]:
            with self.subTest(field=field,value=value):
                rows=deepcopy(self.rows['version_rows']);rows[0][field]=value
                with self.assertRaises(InputClosureError):
                    self.adapter('current_version',version_rows=rows)

    def test_current_never_uses_future_rows_to_repair_earlier_window(self):
        a=self.adapter('current_version')
        with self.assertRaises(InputClosureError):
            a.execute(POSITION_SQL,dict(date=self.rows['market_days'][-2],codes=['600000.SH']))

    def test_future_rows_not_returned_to_legacy(self):
        a=self.adapter();day=self.rows['market_days'][-3]
        rows=a.execute(POSITION_SQL,dict(date=day,codes=['600000.SH'])).fetchall()
        self.assertTrue(all(r[1]<=day for r in rows));self.assertEqual(len(rows),62)
        self.assertEqual(a.audit[-1]['future_rows'],0)

    def test_missing_T_row_is_explicit_for_both_scenarios(self):
        for scenario in ('legacy','current_version'):
            with self.assertRaises(InputClosureError):
                self.adapter(scenario).execute(POSITION_SQL,dict(date='20260331',codes=['600000.SH']))

    def test_short_history_kept_unavailable_by_native_function(self):
        import m6_daily_signal as m6
        rows=fixture(18)
        for scenario in ('legacy','current_version'):
            a=FrozenStrategyInputs.from_rows(**rows,scenario=scenario)
            self.assertEqual(m6.load_position_features(a,rows['market_days'][-1],['600000.SH']),{})

    def test_native_moneyflow_fields_retained_and_zero_denominator_unknown(self):
        import s2_7_daily_signal as s27
        a=self.adapter()
        self.assertEqual(s27.load_lg_imbalance(a,self.day,['600000.SH']),{'600000.SH':-0.2})
        money=[dict(ts_code='600000.SH',trade_date=self.day,buy_lg_amount=0,sell_lg_amount=0)]
        zero=self.adapter(moneyflow=money)
        self.assertEqual(s27.load_lg_imbalance(zero,self.day,['600000.SH']),{'600000.SH':None})
        self.assertEqual(zero.closure_audit(self.day,['600000.SH'])['true_zero_moneyflow_denominator_codes'],['600000.SH'])

    def test_one_sided_moneyflow_missing_is_not_filled_in_adapter(self):
        money=[dict(ts_code='600000.SH',trade_date=self.day,buy_lg_amount=None,sell_lg_amount=3)]
        a=self.adapter(moneyflow=money)
        returned=a.execute(MONEYFLOW_SQL,dict(date=self.day,codes=['600000.SH'])).fetchall()[0]
        self.assertIsNone(returned.buy_lg_amount)
        self.assertEqual(a.closure_audit(self.day,['600000.SH'])['one_sided_missing_moneyflow_codes'],['600000.SH'])

    def test_promotion_missing_row_does_not_become_certified_zero(self):
        a=self.adapter()
        prev=[dict(ts_code='600000.SH',event_type='U',ll_limit_times=1),
              dict(ts_code='600001.SH',event_type='U',ll_limit_times=1),
              dict(ts_code='600002.SH',event_type='Z',ll_limit_times=1)]
        result=a.promotion_inputs(self.day,prev)
        self.assertEqual(result['observed_promotion_count'],1)
        self.assertEqual(result['previous_first_board_count'],2)
        self.assertEqual(result['missing_price_codes'],['600001.SH'])
        self.assertFalse(result['promotion_input_complete'])
        self.assertTrue(result['missing_price_rows_not_synthesized'])
        self.assertTrue(result['native_promotion_rate_incomplete_lower_bound'])

    def test_null_promotion_limit_is_distinct_from_missing_row(self):
        prices=deepcopy(self.rows['prices']);prices[self.day][0]['limit_times']=None
        a=self.adapter(prices=prices)
        result=a.promotion_inputs(self.day,[dict(ts_code='600000.SH',event_type='U',ll_limit_times=1)])
        self.assertEqual(result['null_limit_times_codes'],['600000.SH'])
        self.assertEqual(result['missing_price_codes'],[])
        self.assertFalse(result['promotion_input_complete'])
        self.assertTrue(result['native_promotion_rate_incomplete_lower_bound'])

    def test_normalized_empty_event_count_stays_unknown_not_first_board(self):
        a=self.adapter()
        result=a.promotion_inputs(self.day,[dict(ts_code='600000.SH',event_type='U',ll_limit_times=''),
            dict(ts_code='600001.SH',event_type='U',ll_limit_times=None)])
        self.assertEqual(result['previous_first_board_count'],0)
        self.assertEqual(result['observed_promotion_count'],0)
        self.assertFalse(result['native_promotion_rate_incomplete_lower_bound'])

    def test_calendar_index_closure_and_native_recent_days(self):
        import m6_daily_signal as m6
        a=self.adapter()
        recent=m6.recent_trading_days(a,self.day,21)
        self.assertEqual(recent,self.rows['market_days'][-21:][::-1])
        self.assertEqual(m6.latest_trading_day(a),self.day)
        self.assertTrue(a.closure_audit(self.day,['600000.SH'])['calendar_21_closed'])
        a=self.adapter(index=self.rows['index'][:-1])
        self.assertEqual(a.closure_audit(self.day,['600000.SH'])['missing_index_days'],[self.day])

    def test_unknown_queries_parameters_and_foreign_connection_rejected(self):
        a=self.adapter()
        for sql,params in [('DELETE FROM daily_price',{}),(POSITION_SQL,dict(date=self.day,codes=[],extra=1)),
                           (RECENT_SQL,dict(date=self.day,limit=0))]:
            with self.assertRaises(InputClosureError):a.execute(sql,params)
        with self.assertRaises(InputClosureError):a.read_sql_query(PRICES_SQL,object(),dict(date=self.day))
        with self.assertRaises(InputClosureError):a.read_sql_query(BASIC_SQL,a,{},parse_dates=['list_date'])
        with self.assertRaises(InputClosureError):a.read_sql_query(PRICES_SQL,a,dict(date='20260101'))

    def test_duplicate_raw_basic_price_and_money_keys_rejected(self):
        for name in ('raw_history','basic','moneyflow'):
            with self.subTest(name=name):
                rows=deepcopy(self.rows[name]);rows.append(rows[0])
                with self.assertRaises(InputClosureError):self.adapter(**{name:rows})
        prices=deepcopy(self.rows['prices']);prices[self.day].append(prices[self.day][0])
        with self.assertRaises(InputClosureError):self.adapter(prices=prices)

    def test_rows_and_caller_inputs_not_mutated_and_order_invariant(self):
        import m6_daily_signal as m6
        before=deepcopy(self.rows); results=[]
        for variant in ('original','reverse','shuffle_0','shuffle_1'):
            a=FrozenStrategyInputs.from_rows(**self.rows,scenario='current_version',order_variant=variant)
            results.append(m6.load_position_features(a,self.day,['600000.SH']))
        self.assertTrue(all(r==results[0] for r in results));self.assertEqual(before,self.rows)

    def test_sql_any_filter_receipts_are_canonical_sets(self):
        a=self.adapter();b=self.adapter()
        left=dict(date=self.day,codes=['600001.SH','600000.SH','600001.SH'])
        right=dict(date=self.day,codes=['600000.SH','600001.SH'])
        self.assertEqual(a.execute(MONEYFLOW_SQL,left).fetchall(),b.execute(MONEYFLOW_SQL,right).fetchall())
        self.assertEqual(a.audit,b.audit)
        self.assertEqual(left['codes'],['600001.SH','600000.SH','600001.SH'])


if __name__=='__main__':
    unittest.main()
