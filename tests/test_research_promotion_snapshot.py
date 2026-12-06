from copy import deepcopy
import unittest

from capture_promotion_dependencies import read_only_snapshot,SQL
from research_promotion_snapshot import (definition,source_for,query_plan,promotion,
    compare_promotion,coverage_observation)


class PromotionSnapshotTests(unittest.TestCase):
    day='20260817'
    wanted=['000001.SZ','600001.SH']

    def rows(self):
        return [dict(trade_date=self.day,ts_code=c,limit_times=i) for c,i in zip(self.wanted,[2,0])]

    def dependency(self):
        return dict(date=self.day,previous='20260814',previous_first_board_codes_before=list(self.wanted),
            previous_first_board_codes_after=list(self.wanted),
            promotion_numerator_dependency_before=dict(table='daily_price',field='limit_times',date=self.day,codes=list(self.wanted),predicate='>=2'),
            promotion_numerator_dependency_after=dict(table='daily_price',field='limit_times',date=self.day,codes=list(self.wanted),predicate='>=2'))

    def test_contract_dependency_only_and_not_deployed(self):
        policy=definition()
        self.assertFalse(policy['production_deployed'] or policy['source_gaps_waived'] or policy['returns_computed'])

    def test_source_assignment_fixed_before_data_and_no_fallback(self):
        for day in ['20261008','20261009']:
            self.assertEqual(source_for(day),'stock_research_20261021_1008_1009')
        self.assertEqual(source_for('20261012'),'stock_db')

    def test_numeric_promotion_uses_daily_price_integer_predicate(self):
        result=promotion(self.day,self.wanted,self.rows())
        self.assertEqual((result['numerator'],result['denominator'],result['promotion_rate']),(1,2,.5))
        self.assertEqual(result['status'],'complete')

    def test_missing_row_keeps_denominator_and_blocks_rate(self):
        result=promotion(self.day,self.wanted,self.rows()[:1])
        self.assertEqual(result['denominator'],2)
        self.assertEqual(result['missing_codes'],['600001.SH'])
        self.assertIsNone(result['numerator']);self.assertIsNone(result['promotion_rate'])

    def test_null_negative_boolean_float_string_and_nonfinite_boards_block(self):
        for value in [None,-1,True,2.0,'2',float('nan'),float('inf')]:
            rows=self.rows();rows[0]['limit_times']=value
            result=promotion(self.day,self.wanted,rows)
            self.assertEqual(result['invalid_codes'],['000001.SZ'])
            self.assertIsNone(result['promotion_rate'])

    def test_do_not_substitute_ll_limit_times_for_null_price_field(self):
        rows=self.rows();rows[0].update(limit_times=None,ll_limit_times=3)
        self.assertIsNone(promotion(self.day,self.wanted,rows)['promotion_rate'])

    def test_empty_denominator_has_null_rate_not_zero(self):
        result=promotion(self.day,[],[])
        self.assertEqual(result['numerator'],0);self.assertEqual(result['denominator'],0)
        self.assertIsNone(result['promotion_rate'])

    def test_duplicate_wrong_day_and_unexpected_code_fail(self):
        for rows in [self.rows()*2,[dict(self.rows()[0],trade_date='20260818')],
                     [dict(self.rows()[0],ts_code='000002.SZ')]]:
            with self.assertRaises(ValueError):promotion(self.day,self.wanted,rows)

    def test_unsorted_duplicate_invalid_dependency_codes_fail(self):
        for wanted in [list(reversed(self.wanted)),self.wanted*2,['not-a-symbol']]:
            with self.assertRaises(ValueError):promotion(self.day,wanted,[])

    def test_changed_predicate_table_field_or_day_not_accepted(self):
        for field,value in [('table','raw_limit_list_d'),('field','ll_limit_times'),('predicate','>=1'),('date','20260818')]:
            dependency=self.dependency();dependency['promotion_numerator_dependency_before'][field]=value
            with self.assertRaises(ValueError):query_plan([dependency])

    def test_duplicate_day_and_nonprior_dependency_fail(self):
        dependency=self.dependency()
        with self.assertRaises(ValueError):query_plan([dependency,dependency])
        dependency['previous']=self.day
        with self.assertRaises(ValueError):query_plan([dependency])

    def test_before_after_rates_computed_independently_and_can_differ(self):
        dependency=self.dependency();dependency['previous_first_board_codes_after']=['600001.SH']
        dependency['promotion_numerator_dependency_after']['codes']=['600001.SH']
        result=compare_promotion(query_plan([dependency])[0],self.rows())
        self.assertEqual(result['before']['promotion_rate'],.5)
        self.assertEqual(result['after']['promotion_rate'],0)
        self.assertFalse(result['numeric_rates_equal'] or result['dependencies_equal'])

    def test_incomplete_pair_does_not_misreport_two_nulls_as_equal_verified(self):
        query=query_plan([self.dependency()])[0]
        result=compare_promotion(query,[])
        self.assertFalse(result['numeric_rates_verified']);self.assertIsNone(result['numeric_rates_equal'])

    def test_row_order_does_not_change_results_or_mutate_inputs(self):
        rows=self.rows();query=query_plan([self.dependency()])[0];before=deepcopy((rows,query))
        self.assertEqual(compare_promotion(query,rows),compare_promotion(query,list(reversed(rows))))
        self.assertEqual((rows,query),before)

    def test_source_scan_preserves_name_and_old_code_leads_without_merge(self):
        rows=[dict(trade_date=self.day,ts_code='874617.NQ',name='N双英',tag='涨停')]
        out=coverage_observation(self.day,rows,code='920059.BJ',name_token='双英',alias_digits=('874617',))
        self.assertEqual(len(out['name_token_rows']),1);self.assertEqual(len(out['historical_code_leads']),1)
        self.assertEqual(out['exact_code_rows'],[]);self.assertFalse(out['identity_remapping_applied'])

    def test_other_bj_stock_is_not_a_target_observation(self):
        rows=[dict(trade_date=self.day,ts_code='920344.BJ',name='三元基因',tag='涨停')]
        out=coverage_observation(self.day,rows,code='920059.BJ',name_token='双英')
        self.assertEqual(out['exact_code_rows'],[]);self.assertEqual(out['bj_symbols'],['920344.BJ'])
        self.assertTrue(out['absence_is_not_provider_coverage_policy'])

    def test_duplicate_or_wrong_day_source_rows_fail(self):
        row=dict(trade_date=self.day,ts_code='920059.BJ',name='双英集团',tag='跌停')
        for rows in [[row,row],[dict(row,trade_date='20260818')]]:
            with self.assertRaises(ValueError):coverage_observation(self.day,rows,code='920059.BJ',name_token='双英')

    def test_read_only_guard_requires_matching_database_and_schema(self):
        class Result:
            def __init__(self,value):self.value=value
            def scalar_one(self):return self.value
            def __iter__(self):return iter(self.value)
        class Connection:
            def __init__(self,db='stock_db',mode='on',kind='integer'):
                self.db,self.mode,self.kind=db,mode,kind;self.calls=[]
            def execute(self,query):
                sql=str(query);self.calls.append(sql)
                if 'current_database' in sql:return Result(self.db)
                if 'transaction_read_only' in sql:return Result(self.mode)
                if 'information_schema' in sql:return Result([('limit_times',self.kind)])
                if 'snapshot' in sql:return Result('123:123:')
                return Result(None)
        conn=Connection();out=read_only_snapshot(conn,'stock_db')
        self.assertTrue(out['transaction_read_only'])
        self.assertEqual(conn.calls[0],'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        for conn in [Connection(db='test'),Connection(mode='off'),Connection(kind='text')]:
            with self.assertRaises(ValueError):read_only_snapshot(conn,'stock_db')

    def test_capture_sql_is_parameterized_minimal_select(self):
        self.assertIn('ts_code=ANY(:codes)',SQL);self.assertIn('trade_date=:day',SQL)
        self.assertNotIn('raw_limit_list_d',SQL)
        self.assertTrue(SQL.startswith('SELECT '))


if __name__=='__main__':unittest.main()
