import unittest

from scripts.portfolio_execution import compare_three_lines, simulate


class PortfolioTests(unittest.TestCase):
    days = ['20261008', '20261009', '20261012', '20261013']

    def data(self):
        return {(d, s): dict(open=10., close=10., up_limit=11., down_limit=9.,
                             adj_factor=1., suspended=False)
                for d in self.days for s in ('A', 'B', 'C')}

    def run_model(self, bars=None, orders=None, **kwargs):
        return simulate(self.days, orders if orders is not None else [
            dict(signal_date=self.days[0], symbol='A', rank=1)],
            bars if bars is not None else self.data(), buy_bps=0, sell_bps=0, **kwargs)

    def test_t_plus_one_and_daily_marks(self):
        bars = self.data()
        bars[(self.days[1], 'A')]['close'] = 9.5
        result = self.run_model(bars)
        self.assertEqual(result['events'][-1]['date'], self.days[2])
        self.assertAlmostEqual(result['max_drawdown'], -.025)
        self.assertEqual(len(result['equity']), 5)

    def test_limit_down_delays_exit_and_marks_loss(self):
        bars = self.data()
        bars[(self.days[2], 'A')]['close'] = 9.
        result = self.run_model(bars)
        self.assertIn('exit_deferred', [e['status'] for e in result['events']])
        self.assertEqual(result['events'][-1]['date'], self.days[3])
        self.assertAlmostEqual(result['max_drawdown'], -.05)

    def test_suspension_carries_last_mark(self):
        bars = self.data()
        bars[(self.days[2], 'A')].update(suspended=True, close=None)
        result = self.run_model(bars)
        self.assertEqual(result['events'][-1]['date'], self.days[3])
        self.assertEqual(result['total_return'], 0)

    def test_missing_exit_invalidates_metrics(self):
        bars = self.data()
        del bars[(self.days[2], 'A')]
        result = self.run_model(bars)
        self.assertEqual(result['status'], 'incomplete')
        self.assertIsNone(result['total_return'])

    def test_corporate_action_fails_closed(self):
        bars = self.data()
        bars[(self.days[2], 'A')]['adj_factor'] = 2
        self.assertEqual(self.run_model(bars)['status'], 'incomplete')

    def test_limit_open_does_not_use_future_low_or_promote_rank(self):
        bars = self.data()
        bars[(self.days[1], 'A')].update(open=11, low=9)
        orders = [dict(signal_date=self.days[0], symbol=s, rank=r)
                  for r, s in enumerate(('A', 'B'), 1)]
        result = self.run_model(bars, orders)
        self.assertEqual([e['status'] for e in result['events']], ['entry_limit_up'])
        self.assertEqual(result['total_return'], 0)

    def test_closing_proceeds_cannot_fund_morning_entry(self):
        orders = [dict(signal_date=self.days[0], symbol=s, rank=r)
                  for r, s in enumerate(('A', 'B'), 1)]
        orders.append(dict(signal_date=self.days[1], symbol='C', rank=1))
        result = self.run_model(orders=orders, top_n=2)
        self.assertIn('no_cash_slot', [e['status'] for e in result['events']])

    def test_no_forced_sale_at_horizon(self):
        bars = self.data()
        for day in self.days[2:]:
            bars[(day, 'A')]['close'] = 9
        result = self.run_model(bars)
        self.assertEqual(result['status'], 'research_open_positions')
        self.assertEqual(result['open_positions'], 1)

    def test_duplicate_rank_rejected(self):
        orders = [dict(signal_date=self.days[0], symbol=s, rank=1) for s in ('A', 'B')]
        with self.assertRaises(ValueError):
            self.run_model(orders=orders)

    def test_cost_and_whole_lots(self):
        result = simulate(self.days, [dict(signal_date=self.days[0], symbol='A', rank=1)], self.data())
        self.assertEqual(result['events'][0]['quantity'], 4900)
        self.assertAlmostEqual(result['total_return'], -.00098)

    def test_three_lines_use_identical_independent_capital(self):
        order = dict(signal_date=self.days[0], symbol='A', rank=1)
        results = compare_three_lines(self.days, dict(M6=[order], A1=[order], BC1=[]), self.data())
        self.assertEqual(results['M6']['total_return'], results['A1']['total_return'])
        self.assertEqual(results['BC1']['total_return'], 0)
        self.assertEqual(results['BC1']['equity'][0]['equity'], 100000)

    def test_missing_strategy_is_not_silently_zero_signals(self):
        with self.assertRaises(ValueError):
            compare_three_lines(self.days, dict(M6=[], A1=[]), self.data())

    def test_missing_suspension_state_is_not_assumed_tradable(self):
        bars = self.data()
        del bars[(self.days[1], 'A')]['suspended']
        self.assertEqual(self.run_model(bars)['status'], 'incomplete')

    def test_open_suspension_cancels_entry(self):
        bars = self.data()
        bars[(self.days[1], 'A')].update(suspended=True, open=None)
        self.assertEqual(self.run_model(bars)['events'][0]['status'], 'entry_suspended')

    def test_calendar_must_cover_t_plus_one_exit(self):
        with self.assertRaises(ValueError):
            self.run_model(orders=[dict(signal_date=self.days[-2], symbol='A', rank=1)])


if __name__ == '__main__':
    unittest.main()
