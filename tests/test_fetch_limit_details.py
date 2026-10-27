"""Offline regression checks for published limit times and source recovery."""
import sys
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import fetch_limit_details as details
import recover_daily_sources as recovery


class PublishedDetailsTests(unittest.TestCase):
    def test_time_sentinels_and_formats(self):
        for value in (None, '', '0', '000000', 'bad', '25:00:00'):
            self.assertIsNone(details.format_source_time(value))
        self.assertEqual(details.format_source_time('92500'), '09:25:00')
        self.assertEqual(details.format_source_time('10:02:03'), '10:02:03')

    def test_unpublished_partition_is_not_consumed(self):
        engine = mock.Mock()
        with mock.patch.object(details, 'source_published', return_value=False):
            self.assertEqual(details.published_details(engine, '20261027'), {})
        engine.connect.assert_not_called()

    def test_only_target_day_published_up_limits_are_loaded(self):
        engine = mock.MagicMock()
        conn = engine.connect.return_value.__enter__.return_value
        conn.execute.return_value.mappings.return_value = [dict(ts_code='600000.SH',
            first_time='093100', last_time='140203', open_times=2)]
        with mock.patch.object(details, 'source_published', return_value=True):
            result = details.published_details(engine, '20261027')
        self.assertEqual(result['600000.SH'], dict(first_limit_time='09:31:00',
                        last_limit_time='14:02:03', open_times=2))
        sql, params = conn.execute.call_args.args
        self.assertIn('"limit" = \'U\'', str(sql))
        self.assertEqual(params, {'date': '20261027'})

    def test_published_exact_time_avoids_provider_and_preserves_amount_ratio(self):
        engine = mock.MagicMock()
        today = pd.DataFrame([dict(ts_code='600000.SH', name='fixture', high=11,
                        low=10, amount=200, limit_times=2)])
        previous = pd.DataFrame([dict(ts_code='600000.SH', prev_amount=100)])
        exact = {'600000.SH': dict(first_limit_time='09:31:00',
                                  last_limit_time='14:02:03', open_times=2)}
        with mock.patch.object(details, 'get_engine', return_value=engine), \
             mock.patch.object(details, 'published_details', return_value=exact), \
             mock.patch.object(details.pd, 'read_sql', side_effect=[today, previous]), \
             mock.patch.object(details, 'replace_trade_date_rows') as replace, \
             mock.patch.object(details.bs, 'login') as login, \
             mock.patch.object(details.bs, 'logout') as logout:
            details.fetch_limit_details_main('20261027')
        login.assert_not_called()
        logout.assert_not_called()
        frame = replace.call_args.args[3]
        row = frame.iloc[0]
        self.assertEqual(row['first_limit_time'], '09:31:00')
        self.assertEqual(row['last_limit_time'], '14:02:03')
        self.assertEqual(row['open_times'], 2)
        self.assertEqual(row['limit_amount'], 2.0)
        self.assertEqual(row['data_source'], 'limit_list_d真实时间')

    def test_recovery_refreshes_details_before_reports_without_price_updates(self):
        with mock.patch.object(recovery.subprocess, 'run') as run:
            recovery.rebuild_artifacts('20261027')
        commands = [call.args[0] for call in run.call_args_list]
        self.assertTrue(commands[0][1].endswith('fetch_limit_details.py'))
        self.assertEqual(commands[0][-2:], ['20261027', '--local-only'])
        self.assertTrue(commands[1][1].endswith('export_report.py'))
        self.assertFalse(any('update_today_all.py' in ' '.join(c) for c in commands))

    def test_uncovered_stock_does_not_reintroduce_provider_wait(self):
        engine = mock.MagicMock()
        today = pd.DataFrame([
            dict(ts_code='600000.SH', name='covered', high=11, low=10, amount=200, limit_times=2),
            dict(ts_code='600001.SH', name='uncovered', high=10.5, low=10, amount=100, limit_times=1)])
        previous = pd.DataFrame([dict(ts_code='600000.SH', prev_amount=100),
                                 dict(ts_code='600001.SH', prev_amount=100)])
        exact = {'600000.SH': dict(first_limit_time='09:31:00',
                                  last_limit_time='14:02:03', open_times=2)}
        with mock.patch.object(details, 'get_engine', return_value=engine), \
             mock.patch.object(details, 'published_details', return_value=exact), \
             mock.patch.object(details.pd, 'read_sql', side_effect=[today, previous]), \
             mock.patch.object(details, 'replace_trade_date_rows') as replace, \
             mock.patch.object(details.bs, 'login') as login:
            details.fetch_limit_details_main('20261027')
        login.assert_not_called()
        rows = replace.call_args.args[3].set_index('ts_code')
        self.assertEqual(rows.loc['600000.SH', 'first_limit_time'], '09:31:00')
        self.assertTrue(pd.isna(rows.loc['600001.SH', 'first_limit_time']))


if __name__ == '__main__':
    unittest.main()
