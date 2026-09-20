import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd
from sqlalchemy import create_engine, text
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
os.environ.setdefault('STOCK_DB_URL', 'sqlite:///:memory:')
import business_rules as rules
from deep_fix_streak import calculate_updates, deep_fix_limit_streak
import fill_m6_trades as m6
import fill_s2_6_trades as a
import fill_s2_7_trades as bc
from trade_record_rules import write_signal_log


def signal(**kw):
    return dict(trade_date='20260910', ts_code='600000.SH', name='test', layer='L1',
                theme_leader=True, overheat=False, market_state_up=False,
                up_limit=10.0, is_sel_f4=True, one_word_t_open=False, **kw)


class Prices(unittest.TestCase):
    def test_one_cent_below_is_not_limit(self):
        self.assertFalse(rules.at_price_limit(10.99, 11))
    def test_equal_and_float_tail(self):
        self.assertTrue(rules.at_price_limit(11, 11))
        self.assertTrue(rules.at_price_limit(11-1e-10, 11))
    def test_missing_and_invalid(self):
        for v in [None, float('nan'), float('inf'), 0, -1, 'bad']:
            self.assertFalse(rules.at_price_limit(11, v))
    def test_down_limit_uses_price(self):
        self.assertTrue(rules.at_price_limit(9.5,9.5,down=True))
        self.assertFalse(rules.at_price_limit(9.51,9.5,down=True))
    def test_sql_and_python_agree(self):
        e=create_engine('sqlite:///:memory:')
        with e.connect() as c:
            for price,limit in [(11,11),(10.99,11),(None,11),(9.5,9.5),(0,0)]:
                for down in [False,True]:
                    sql=rules.limit_sql('p','l',down=down)
                    got=c.execute(text(f'SELECT {sql} FROM (SELECT :p AS p,:l AS l)'),{'p':price,'l':limit}).scalar()
                    self.assertEqual(bool(got),rules.at_price_limit(price,limit,down=down))


class Trades(unittest.TestCase):
    def test_pending_then_mature_all_lines(self):
        for module in [m6,a,bc]:
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as tmp:
                p=Path(tmp)/'log.csv'
                p.write_text('trade_date,fillable,filled,exited,notes\n20260910,,,,\n')
                first=module.prefill_trade_row(signal(),None,None,None)
                module.update_daily_log_prefill(p,pd.DataFrame([first]))
                self.assertEqual(pd.read_csv(p,keep_default_na=False).iloc[0].filled,'')
                matured=module.merge_existing(pd.DataFrame([first]),[module.prefill_trade_row(signal(),'20260911',9.8,9.8)])
                module.update_daily_log_prefill(p,matured)
                values=pd.read_csv(p,dtype=str,keep_default_na=False).iloc[0]
                self.assertEqual([values[c] for c in ['fillable','filled','exited']],['1']*3)
                before=p.read_bytes();module.update_daily_log_prefill(p,matured)
                self.assertEqual(before,p.read_bytes())
    def test_manual_fill_recomputes_returns_all_lines(self):
        for module in [m6,a,bc]:
            old=module.prefill_trade_row(signal(),'20260911',10.5,10.5)
            old['filled']='1'
            row=module.merge_existing(pd.DataFrame([old]),[module.prefill_trade_row(signal(),'20260911',10.5,10.5)]).iloc[0]
            self.assertEqual(row.filled_source,'manual')
            self.assertEqual(row.net_return,'0.048000')
    def test_manual_no_fill_clears_returns(self):
        for module in [m6,a,bc]:
            old=module.prefill_trade_row(signal(),'20260911',9.8,9.8);old['filled']='0'
            row=module.merge_existing(pd.DataFrame([old]),[module.prefill_trade_row(signal(),'20260911',9.8,9.8)]).iloc[0]
            self.assertEqual(row.net_return,'')
    def test_actual_pnl_requires_actual_prices_and_fees(self):
        old=m6.prefill_trade_row(signal(),'20260911',9.8,9.8)
        old.update(filled_source='manual',actual_entry_price='9',actual_exit_price='9.9',actual_fees='0.001')
        row=m6.merge_existing(pd.DataFrame([old]),[m6.prefill_trade_row(signal(),'20260911',9.8,9.8)]).iloc[0]
        self.assertEqual(row.actual_net_return,'0.099000')
        self.assertEqual(row.net_return,'-0.022000')
    def test_no_actual_prices_never_invents_actual_pnl(self):
        row=m6.merge_existing(pd.DataFrame(),[m6.prefill_trade_row(signal(),'20260911',9.8,9.8)]).iloc[0]
        self.assertEqual(row.actual_net_return,'')
    def test_auto_reclassification_does_not_freeze_old_fill(self):
        old=m6.prefill_trade_row(signal(),'20260911',9.8,9.8)
        row=m6.merge_existing(pd.DataFrame([old]),[m6.prefill_trade_row(signal(),'20260911',10.5,10.5)]).iloc[0]
        self.assertEqual(row.filled,'0');self.assertEqual(row.net_return,'')
    def test_unfilled_price_is_not_an_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'log.csv';p.write_text('trade_date\n20260910\n')
            m6.update_daily_log_prefill(p,pd.DataFrame([m6.prefill_trade_row(signal(),'20260911',10.5,10.5)]))
            self.assertEqual(pd.read_csv(p).iloc[0].exited,0)
    def test_formal_signal_clears_only_generated_preview_note(self):
        preview_note = 'kpl缺席预览：待9:25完整口径复核，预览≠下单依据'
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'log.csv'
            p.write_text(
                'trade_date,notes,filled,filled_source\n'
                f'20260917,{preview_note},,auto\n'
            )
            write_signal_log(
                p, dict(trade_date='20260917', notes='', filled=''),
                ['trade_date', 'notes', 'filled', 'filled_source'],
            )
            row = pd.read_csv(p, dtype=str, keep_default_na=False).iloc[0]
            self.assertEqual(row.notes, '')
            write_signal_log(
                p, dict(trade_date='20260917', notes='manual note', filled=''),
                ['trade_date', 'notes', 'filled', 'filled_source'],
            )
            write_signal_log(
                p, dict(trade_date='20260917', notes='', filled=''),
                ['trade_date', 'notes', 'filled', 'filled_source'],
            )
            row = pd.read_csv(p, dtype=str, keep_default_na=False).iloc[0]
            self.assertEqual(row.notes, 'manual note')

    def test_manual_log_and_provenance_survive_regeneration(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'log.csv'
            p.write_text('trade_date,filled,filled_source,auto_filled,notes\n20260910,2,manual,1,manual note\n')
            write_signal_log(p,dict(trade_date='20260910',filled='',notes=''),['trade_date','filled','notes'])
            row=pd.read_csv(p,dtype=str).iloc[0]
            self.assertEqual(row.filled,'2');self.assertEqual(row.filled_source,'manual')


class SchemaCompatibility(unittest.TestCase):
    def test_writer_schema_accepted_by_independent_verifier(self):
        from verify_m6_trades_fill import valid_trade_columns, TRADES_COLUMNS
        self.assertTrue(valid_trade_columns(m6.TRADES_COLUMNS))
        self.assertTrue(valid_trade_columns(TRADES_COLUMNS))
        self.assertFalse(valid_trade_columns(m6.TRADES_COLUMNS[:-1]))
    def test_pending_notes_are_refreshed(self):
        old=m6.prefill_trade_row(signal(),None,None,None)
        row=m6.merge_existing(pd.DataFrame([old]),[m6.prefill_trade_row(signal(),'20260911',9.8,9.8)]).iloc[0]
        self.assertNotIn('无 T+1',row.fill_reason)


class CalendarAndStreak(unittest.TestCase):
    def setUp(self):
        self.e=create_engine('sqlite:///:memory:')
        self.days=['20260904','20260907','20260908','20260909','20260910']
        self.cal=patch('business_rules.open_days',side_effect=lambda start,end:tuple(d for d in self.days if start<=d<=end));self.cal.start()
        with self.e.begin() as c:
            c.execute(text('CREATE TABLE daily_price(ts_code TEXT,trade_date TEXT,close REAL,up_limit REAL,limit_times INTEGER,is_limit BOOLEAN)'))
            c.execute(text('CREATE TABLE stock_basic(ts_code TEXT,list_date TEXT)'))
    def tearDown(self):self.cal.stop();self.e.dispose()
    def insert(self,day,height=1,close=10,code='A'):
        with self.e.begin() as c:
            c.execute(text('INSERT INTO daily_price VALUES(:c,:d,:p,10,:h,1)'),dict(c=code,d=day,p=close,h=height))
    def test_weekend_calendar(self):
        self.assertEqual(rules.adjacent_open_day('20260904',1),'20260907')
    def test_holiday_calendar(self):
        with patch('business_rules.open_days',return_value=('20260930','20261008')):
            self.assertEqual(rules.adjacent_open_day('20260930',1),'20261008')
    def test_calendar_failure_never_guesses(self):
        with patch('business_rules.open_days',side_effect=RuntimeError('unavailable')):
            with self.assertRaises(RuntimeError):rules.adjacent_open_day('20260904',1)
    def test_missing_global_day_stops_streak(self):
        self.insert('20260904');self.insert('20260908')
        with self.e.connect() as c,self.assertRaises(RuntimeError):calculate_updates(c,'20260908')
    def test_missing_global_day_stops_t1_fill(self):
        self.insert('20260904');self.insert('20260908')
        with self.e.connect() as c,self.assertRaises(RuntimeError):rules.next_stored_open_day(c,'20260904')
    def test_streak_boundary_and_is_limit_both_updated(self):
        self.insert('20260904',2);self.insert('20260907',3,9.99)
        with self.e.connect() as c:
            updates,_=calculate_updates(c,'20260907')
        self.assertEqual(updates[0]['limit_times'],0);self.assertFalse(updates[0]['is_limit'])
    def test_suspension_requires_evidence(self):
        self.insert('20260904',2);self.insert('20260907',1,code='B');self.insert('20260908',0)
        with self.e.connect() as c,patch('business_rules.full_day_suspensions',return_value=frozenset()):
            with self.assertRaises(RuntimeError):calculate_updates(c,'20260908')
    def test_confirmed_suspension_resumes_streak(self):
        self.insert('20260904',2);self.insert('20260907',1,code='B');self.insert('20260908',0)
        with self.e.connect() as c,patch('business_rules.full_day_suspensions',return_value=frozenset({'A'})):
            updates,resumed=calculate_updates(c,'20260908')
        self.assertEqual(updates[0]['limit_times'],3);self.assertEqual(resumed,['A'])
    def test_rebuild_rolls_back_all_days_on_gap(self):
        self.insert('20260904');self.insert('20260907',0);self.insert('20260909',0)
        with patch('deep_fix_streak.engine',self.e),self.assertRaises(RuntimeError):
            deep_fix_limit_streak('20260907',rebuild_through='20260909')
        with self.e.connect() as c:
            self.assertEqual(c.execute(text("SELECT limit_times FROM daily_price WHERE trade_date='20260907'")).scalar(),0)
    def test_rebuild_propagates_and_is_idempotent(self):
        self.insert('20260904');self.insert('20260907',0);self.insert('20260908',0)
        with patch('deep_fix_streak.engine',self.e):
            first=deep_fix_limit_streak('20260907',rebuild_through='20260908')
            second=deep_fix_limit_streak('20260907',rebuild_through='20260908')
        self.assertEqual(first[-1]['updates'][0]['limit_times'],3)
        self.assertTrue(all(not d['updates'] for d in second))


class Orchestration(unittest.TestCase):
    def test_plan_performs_no_execution(self):
        import run_daily
        with patch.object(sys,'argv',['run_daily.py','20260911','--plan']), patch('subprocess.run',side_effect=AssertionError('must not execute')):
            run_daily.main()
    def test_optional_failures_allow_core_tasks_and_rerun(self):
        import run_daily
        from unittest.mock import MagicMock
        import subprocess
        e=MagicMock()
        e.url.database = 'stock_db'
        calls=[]
        with patch.object(sys,'argv',['run_daily.py','20260911','--auto-commit-running-records']), patch('runtime.get_engine',return_value=e), patch('runtime.latest_stored_trade_date',return_value='20260911'), patch('business_rules.require_previous_partition',return_value='20260910'), patch('run_daily.auto_commit_running_records',side_effect=subprocess.CalledProcessError(1,'git')), patch('run_daily.run_four_sources_step',return_value=False), patch('run_daily.run_script',side_effect=lambda *a:calls.append(a[0]) or True):
            run_daily.main()
            first=list(calls);calls.clear();run_daily.main()
        self.assertEqual(calls,first)
        self.assertIn('update_today_all.py',calls)
        self.assertIn('fill_s2_7_trades.py',calls)
    def test_default_does_not_auto_commit(self):
        import run_daily
        from unittest.mock import MagicMock
        e = MagicMock()
        e.url.database = 'stock_db'
        with patch.object(sys, 'argv', ['run_daily.py', '20260911']), \
             patch('runtime.get_engine', return_value=e), \
             patch('runtime.latest_stored_trade_date', return_value='20260911'), \
             patch('business_rules.require_previous_partition', return_value='20260910'), \
             patch('run_daily.auto_commit_running_records') as auto_commit, \
             patch('run_daily.run_four_sources_step', return_value=False), \
             patch('run_daily.run_script', return_value=True):
            run_daily.main()
        auto_commit.assert_not_called()

    def test_core_failure_stops_following_tasks(self):
        import run_daily
        from unittest.mock import MagicMock
        calls=[]
        def fail(name,*args):
            calls.append(name)
            raise SystemExit(1)
        e=MagicMock()
        e.url.database = 'stock_db'
        with patch.object(sys,'argv',['run_daily.py','20260911','--skip-four-sources']), patch('runtime.get_engine',return_value=e), patch('runtime.latest_stored_trade_date',return_value='20260911'), patch('business_rules.require_previous_partition',return_value='20260910'), patch('run_daily.auto_commit_running_records',side_effect=AssertionError('skip must skip commit')), patch('run_daily.run_script',side_effect=fail):
            with self.assertRaises(SystemExit):run_daily.main()
        self.assertEqual(calls,['update_today_all.py'])
    def test_source_exception_is_isolated(self):
        import daily_four_sources as dfs
        calls=[]
        def runner(spec,*args):
            calls.append(spec['source'])
            if len(calls)==1:raise RuntimeError('source failure')
            return dict(source=spec['source'],status='ok',detail='ok')
        with patch.object(dfs,'run_source_chain',side_effect=runner):
            result=dfs.run_four_sources('20260911',engine=object())
        self.assertEqual(len(calls),4)
        self.assertEqual(result[0]['status'],'failed')
        self.assertEqual(result[-1]['status'],'ok')
    def test_nondefault_db_matches_artifacts(self):
        import daily_four_sources as dfs
        from pathlib import PurePath
        self.assertTrue(PurePath('limit_list_d_publication_plan_audit_db_run.json').match(dfs.PLAN_GLOB.format(source='limit_list_d',database='audit_db')))


if __name__=='__main__':unittest.main()
