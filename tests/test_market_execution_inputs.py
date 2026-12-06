import unittest
from scripts.market_execution_inputs import build_market_inputs, session_state
from scripts.portfolio_execution import simulate


class MarketInputTests(unittest.TestCase):
    days = ['20261008','20261009','20261012','20261013']
    code = '000001.SZ'

    def prices(self):
        return [dict(date=d,symbol=self.code,open=10.,close=10.,up_limit=11.,
                     down_limit=9.,adj_factor=1.) for d in self.days]

    def suspension(self, records=()):
        return dict(responses={d:dict(columns=['ts_code','trade_date','suspend_type','suspend_timing'],
                    rows=[r for r in records if r['trade_date']==d]) for d in self.days},failures={})

    def event(self, day, kind='S', timing=None):
        return dict(ts_code=self.code,trade_date=day,suspend_type=kind,suspend_timing=timing)

    def auction(self, day, **changes):
        row=dict(date=day,symbol=self.code,price=10.,vol=1000.,amount=10000.,
                 source_endpoint='stk_auction',source_row_hash='a'*64,row_hash_verified=True)
        row.update(changes)
        return row

    def build(self, prices=None, records=(), factors=(), **kwargs):
        return build_market_inputs(self.days,[self.code],self.prices() if prices is None else prices,
                                   self.suspension(records),factors=factors,**kwargs)

    def run_model(self, data):
        return simulate(self.days,[dict(signal_date=self.days[0],symbol=self.code,rank=1)],
                        {(b['date'],b['symbol']):b for b in data['bars']},buy_bps=0,sell_bps=0)

    def test_full_suspension_needs_no_fabricated_open_or_close(self):
        day=self.days[1]
        data=self.build(prices=[r for r in self.prices() if r['date']!=day],records=[self.event(day)])
        bar=data['bars'][1]
        self.assertTrue(bar['suspended'])
        self.assertIsNone(bar['open'])
        self.assertIsNone(bar['close'])
        self.assertEqual(self.run_model(data)['events'][0]['status'],'entry_suspended')

    def test_missing_bar_is_not_suspension(self):
        data=self.build(prices=self.prices()[1:])
        self.assertIsNone(data['bars'][0]['suspended'])

    def test_api_failure_does_not_turn_empty_response_into_tradable(self):
        source=self.suspension()
        source['failures'][self.days[1]]='TimeoutError'
        data=build_market_inputs(self.days,[self.code],self.prices(),source)
        self.assertEqual(self.run_model(data)['status'],'incomplete')

    def test_capped_response_is_unverified(self):
        source=self.suspension()
        source['responses'][self.days[1]]['rows']=[self.event(self.days[1])]*5000
        data=build_market_inputs(self.days,[self.code],self.prices(),source)
        self.assertIsNone(data['bars'][1]['suspended'])

    def test_full_suspension_and_price_is_conflict(self):
        data=self.build(records=[self.event(self.days[1])])
        self.assertIsNone(data['bars'][1]['suspended'])

    def test_intraday_open_halt_prevents_open_fill(self):
        data=self.build(records=[self.event(self.days[1],timing='09:30-10:00')])
        self.assertFalse(data['bars'][1]['open_tradable'])
        self.assertTrue(data['bars'][1]['close_tradable'])
        self.assertEqual(self.run_model(data)['events'][0]['status'],'entry_open_unavailable')

    def test_midday_halt_does_not_block_daily_endpoints(self):
        state=session_state([self.event(self.days[1],timing='10:00-10:30')],
                            response_complete=True,observed_price=True)
        self.assertTrue(state['open_tradable'] and state['close_tradable'])

    def test_close_halt_defers_exit_but_uses_observed_mark(self):
        data=self.build(records=[self.event(self.days[2],timing='14:30-15:00')])
        result=self.run_model(data)
        self.assertIn('exit_deferred',[e['status'] for e in result['events']])
        self.assertEqual(result['events'][-1]['date'],self.days[3])

    def test_resumption_does_not_prove_opening_access(self):
        data=self.build(records=[self.event(self.days[1],kind='R')])
        self.assertIsNone(data['bars'][1]['open_tradable'])
        self.assertEqual(self.run_model(data)['status'],'incomplete')

    def test_resumption_with_daily_bar_allows_close_research_exit(self):
        data=self.build(records=[self.event(self.days[2],kind='R')])
        result=self.run_model(data)
        self.assertEqual(result['events'][-1]['status'],'sold')
        self.assertEqual(result['events'][-1]['date'],self.days[2])

    def test_suspended_valuation_records_actual_previous_mark_date(self):
        day=self.days[2]
        data=self.build(prices=[r for r in self.prices() if r['date']!=day],
                        records=[self.event(day)],factors=[dict(date=day,symbol=self.code,adj_factor=1.)])
        result=self.run_model(data)
        self.assertEqual(result['status'],'research_complete')
        self.assertEqual(result['equity'][3]['carried_marks'][0]['as_of'],self.days[1])
        self.assertIsNone(data['bars'][2]['close'])

    def test_missing_current_factor_cannot_be_forward_filled(self):
        day=self.days[2]
        data=self.build(prices=[r for r in self.prices() if r['date']!=day],records=[self.event(day)])
        self.assertEqual(self.run_model(data)['status'],'incomplete')
        self.assertIsNone(data['bars'][2]['adj_factor'])

    def test_factor_change_during_suspension_still_rejects_return(self):
        day=self.days[2]
        data=self.build(prices=[r for r in self.prices() if r['date']!=day],
                        records=[self.event(day)],factors=[dict(date=day,symbol=self.code,adj_factor=2.)])
        result=self.run_model(data)
        self.assertEqual(result['status'],'incomplete')
        self.assertIsNone(result['total_return'])

    def test_unknown_timing_and_mixed_events_are_not_tradable(self):
        for rows in [[self.event(self.days[1],timing='unknown')],
                     [self.event(self.days[1]),self.event(self.days[1],kind='R')]]:
            data=self.build(records=rows)
            self.assertIsNone(data['bars'][1]['suspended'])

    def test_duplicate_prices_rejected(self):
        with self.assertRaises(ValueError):
            self.build(prices=self.prices()+[self.prices()[0]])

    def test_future_valuation_reference_rejected(self):
        with self.assertRaises(ValueError):
            self.build(references=[dict(date=self.days[0],symbol=self.code,close=10.,adj_factor=1.)])

    def test_wrong_response_day_is_unverified(self):
        source=self.suspension()
        source['responses'][self.days[1]]['rows']=[self.event(self.days[0])]
        data=build_market_inputs(self.days,[self.code],self.prices(),source)
        self.assertEqual(self.run_model(data)['status'],'incomplete')

    def test_conflicting_factor_sources_do_not_override_each_other(self):
        data=self.build(factors=[dict(date=self.days[1],symbol=self.code,adj_factor=2.)])
        self.assertIsNone(data['bars'][1]['adj_factor'])
        self.assertEqual(self.run_model(data)['status'],'incomplete')

    def test_invalid_factor_type_invalidates_metrics_without_crashing(self):
        prices=self.prices()
        prices[1]['adj_factor']='unknown'
        result=self.run_model(self.build(prices=prices))
        self.assertEqual(result['status'],'incomplete')
        self.assertIsNone(result['total_return'])

    def test_verified_resumption_auction_confirms_opening_access(self):
        day=self.days[1]
        data=self.build(records=[self.event(day,kind='R')],auctions=[self.auction(day)])
        self.assertTrue(data['bars'][1]['open_tradable'])
        self.assertEqual(self.run_model(data)['events'][0]['status'],'bought')

    def test_conflicting_auction_does_not_prove_opening_access(self):
        day=self.days[1]
        data=self.build(records=[self.event(day,kind='R')],auctions=[self.auction(day,price=10.5,amount=10500.)])
        self.assertIsNone(data['bars'][1]['open_tradable'])
        self.assertEqual(self.run_model(data)['status'],'incomplete')

    def test_unverified_or_zero_volume_auction_does_not_prove_open(self):
        day=self.days[1]
        for changes in [dict(row_hash_verified=False),dict(vol=0.),dict(amount=1.)]:
            data=self.build(records=[self.event(day,kind='R')],auctions=[self.auction(day,**changes)])
            self.assertIsNone(data['bars'][1]['open_tradable'])

    def test_resumption_auction_does_not_override_limit_up_rule(self):
        day=self.days[1]
        prices=self.prices()
        prices[1]['open']=11.
        data=self.build(prices=prices,records=[self.event(day,kind='R')],
                        auctions=[self.auction(day,price=11.,amount=11000.)])
        self.assertEqual(self.run_model(data)['events'][0]['status'],'entry_limit_up')


if __name__=='__main__':
    unittest.main()
