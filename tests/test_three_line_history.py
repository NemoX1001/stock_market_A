import os
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
os.environ.setdefault('TUSHARE_TOKEN', 'test-token')
from three_line_history import audit_history, freeze_orders, run_bundle, validate_signal


def fixture(line='M6', **updates):
    import m6_daily_signal as m6
    import s2_6_daily_signal as a1
    import s2_7_daily_signal as bc1
    module = {'M6': m6, 'A1': a1, 'BC1': bc1}[line]
    columns = [c for c in module.SIGNAL_COLUMNS if c != 'row_hash']
    row = {c: 0 for c in columns}
    row.update({c: False for c in module.BOOL_COLUMNS})
    row.update(trade_date='20260929', ts_code='000001.SZ', name='fixture',
               layer='L1' if line == 'M6' else 'L2', is_signal=True,
               is_sel_f4=True, theme_leader=line == 'M6',
               decision_time_scope='post_close', auction_scope='post_close_only',
               market_state='down', sentiment='冷', limit_amount_ratio=.2, price_pct_60=.5,
               seal_med=.1, theme_diffusion_ge3=True, is_a1=True,
               theme_lead_share_delta=.02, lg_imb=-.1, is_bc1=True)
    row.update(updates)
    frame = pd.DataFrame([row])[columns]
    frame['row_hash'] = m6.hash_series(frame, columns)
    return frame.to_csv(index=False).encode()


class HistoryAdapterTests(unittest.TestCase):
    def test_all_three_contracts(self):
        for line in ('M6', 'A1', 'BC1'):
            with self.subTest(line=line):
                frame = validate_signal(fixture(line), line, '20260929')
                self.assertEqual(len(freeze_orders(frame, '20260929')), 1)

    def test_a1_does_not_gain_a_first_board_filter(self):
        frame = validate_signal(fixture('A1', layer='L2'), 'A1', '20260929')
        self.assertEqual(len(freeze_orders(frame, '20260929')), 1)

    def test_m6_broader_legacy_line_rejected(self):
        with self.assertRaises(ValueError):
            validate_signal(fixture(layer='L2'), 'M6', '20260929')

    def test_preview_zero_signal_day_is_not_admitted(self):
        with self.assertRaisesRegex(ValueError, 'preview'):
            validate_signal(fixture(preview=True, is_signal=False), 'M6', '20260929')

    def test_source_gap_rejected(self):
        with self.assertRaisesRegex(ValueError, 'source gap'):
            validate_signal(fixture(source_gap=True), 'M6', '20260929')

    def test_corrupted_row_hash_rejected(self):
        raw = fixture().replace(b'fixture', b'changed')
        with self.assertRaises(RuntimeError):
            validate_signal(raw, 'M6', '20260929')

    def test_wrong_date_rejected(self):
        with self.assertRaises(ValueError):
            validate_signal(fixture(), 'M6', '20260930')

    def test_missing_file_never_becomes_empty_strategy(self):
        with tempfile.TemporaryDirectory() as directory:
            bundle, snapshots = audit_history(directory, ['20260929'])
        self.assertEqual(len(bundle['blockers']), 3)
        self.assertIsNone(bundle['orders'])
        self.assertEqual(snapshots, {})

    def test_missing_day_blocks_all_orders_and_preserves_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            for line, folder in [('M6', 'm6'), ('A1', 's26'), ('BC1', 's27')]:
                path = Path(directory) / folder / 'signals' / 'T_20260929.csv'
                path.parent.mkdir(parents=True)
                path.write_bytes(fixture(line))
            bundle, snapshots = audit_history(directory, ['20260929', '20260930'])
        self.assertEqual(len(bundle['blockers']), 3)
        self.assertIsNone(bundle['orders'])
        self.assertEqual(len(snapshots), 3)

    def test_ranking_cannot_read_future_returns(self):
        frame = pd.DataFrame(dict(ts_code=['000002.SZ', '000001.SZ'],
                                  is_signal=[True, True], row_hash=['b', 'a'], future_return=[1, -1]))
        before = freeze_orders(frame, '20260929')
        frame['future_return'] = [-1, 1]
        self.assertEqual(before, freeze_orders(frame, '20260929'))
        self.assertEqual(before[0]['symbol'], '000001.SZ')

    def test_end_to_end_three_independent_portfolios(self):
        with tempfile.TemporaryDirectory() as directory:
            for line, folder in [('M6', 'm6'), ('A1', 's26'), ('BC1', 's27')]:
                path = Path(directory) / folder / 'signals' / 'T_20260929.csv'
                path.parent.mkdir(parents=True)
                path.write_bytes(fixture(line))
            bundle, _ = audit_history(directory, ['20260929'])
        days = ['20260929', '20260930', '20261008']
        market = dict(calendar=days, provenance='synthetic test', bars=[
            dict(date=d, symbol='000001.SZ', open=10., close=10., up_limit=11., down_limit=9.,
                 adj_factor=1., suspended=False) for d in days])
        result = run_bundle(bundle, days, market)
        self.assertEqual(set(result), {'M6', 'A1', 'BC1'})
        self.assertTrue(all(r['status'] == 'research_complete' for r in result.values()))
        self.assertTrue(all(r['total_return'] < 0 for r in result.values()))
        market['bars'].append(market['bars'][0])
        with self.assertRaises(ValueError):
            run_bundle(bundle, days, market)

    def test_blocked_bundle_cannot_simulate(self):
        with self.assertRaises(ValueError):
            run_bundle(dict(status='blocked', orders=None), [], {})


if __name__ == '__main__':
    unittest.main()
