import copy
import json
from pathlib import Path
import tempfile
import unittest

from research_catalog_coverage import queries,validated,compare
from capture_catalog_coverage import envelope,validate_journal,checks,verify


def row(code='000001.KP',stock='600000.SH',**kw):
    return dict(ts_code=code,name='fixture',con_name='member',con_code=stock,
                trade_date='20260817',desc='',hot_num=1,**kw)


def query(mode,code=None,offset=0):
    params=dict(trade_date='20260817',limit=3000,offset=offset)
    if code: params['ts_code']=code
    return dict(id=mode+str(offset)+str(code),day='20260817',mode=mode,params=params)


class CatalogCoverageTests(unittest.TestCase):
    def setUp(self):
        self.rules=json.loads((Path(__file__).resolve().parents[1]/'schemas/research_catalog_coverage_v1.json').read_text())

    def test_plan_is_bounded_and_queries_past_short_pages(self):
        result=queries(['000002.KP','000001.KP','000001.KP'],self.rules)
        self.assertEqual(result,queries(['000001.KP','000002.KP'],self.rules))
        self.assertEqual(len(result),46)
        self.assertTrue(any(q['mode']=='date_3000' and q['params']['offset']==9000 for q in result))
        self.assertEqual([q['mode'] for q in result[-2:]],['repeat_date_3000']*2)
        rules=dict(self.rules,request_budget=1)
        with self.assertRaises(ValueError): queries(['000001.KP'],rules)

    def test_envelope_does_not_turn_api_error_into_empty_success(self):
        for payload in [dict(code=1,data=dict(fields=[],items=[])),
                        dict(code=False,data=dict(fields=[],items=[])),{},dict(code=0,data=None),
                        dict(code=0,data=dict(fields=['a','a'],items=[])),
                        dict(code=0,data=dict(fields=['a'],items=[[]]))]:
            with self.subTest(payload=payload),self.assertRaises(ValueError): envelope(payload)
        self.assertEqual(envelope(dict(code=0,data=dict(fields=[],items=[]))),[])

    def test_wrong_day_code_duplicates_and_bad_popularity_rejected(self):
        cases=[]
        for field,value in [('trade_date','20260818'),('hot_num',None),('hot_num',True),
                            ('hot_num',-1),('hot_num',1.5),('hot_num','NaN')]:
            sample=row(); sample[field]=value; cases.append([sample])
        cases.append([row(),row()])
        for rows in cases:
            with self.subTest(rows=rows),self.assertRaises(ValueError): validated(rows,'20260817')
        with self.assertRaises(ValueError): validated([row()],'20260817','000002.KP')
        sample=row(); sample['hot_num']=0
        self.assertEqual(len(validated([sample],'20260817')),1)

    def observations(self,extra=True):
        base=row(); other=row('000002.KP','600001.SH')
        return [(query('date_3000'),[base]),(query('date_1000'),[base]),
                (query('by_code','000001.KP'),[base]),
                (query('by_code','000002.KP'),[other] if extra else []),
                (query('repeat_date_3000'),[base])]

    def test_directed_discovery_is_evidence_of_undercoverage_not_certification(self):
        out=compare('20260817',[row()],self.observations())
        self.assertEqual(out['summary']['status'],'query_shape_undercoverage_observed')
        self.assertEqual(out['summary']['directed_keys_absent_from_both_date_queries'],1)
        self.assertEqual(out['summary']['additional_concepts'],['000002.KP'])
        self.assertFalse(out['summary']['whole_market_catalog_certified'])
        self.assertEqual(out['union_reconciliation']['removed_keys'],[])

    def test_no_discovery_does_not_certify_the_market(self):
        out=compare('20260817',[row()],self.observations(False))
        self.assertEqual(out['summary']['status'],'no_undercoverage_found_within_observed_universe')
        self.assertFalse(out['summary']['whole_market_catalog_certified'])

    def test_revised_fields_or_bookends_or_page_overlap_stay_blocked(self):
        changes=self.observations(); altered=copy.deepcopy(changes[2][1][0]); altered['hot_num']=2
        changes[2]=(changes[2][0],[altered])
        self.assertIn('cross_query_field_conflicts',compare('20260817',[row()],changes)['summary']['issues'])
        changes=self.observations(); changes[-1]=(changes[-1][0],[])
        self.assertIn('date_query_changed_between_bookends',compare('20260817',[row()],changes)['summary']['issues'])
        changes=self.observations()+[(query('date_3000',offset=3000),[row()])]
        self.assertIn('within_mode_duplicate_keys',compare('20260817',[row()],changes)['summary']['issues'])

    def test_ledger_keeps_started_attempts_in_resumed_budget(self):
        plan=dict(policy=self.rules,queries=[query('date_3000')])
        q=plan['queries'][0]
        def item(n,status): return dict(query=q['id'],params=q['params'],attempt=n,status=status)
        validate_journal(plan,dict(attempts=[item(1,'started'),item(2,'success')]))
        for attempts in [[item(1,'failed'),item(1,'success')],
                         [item(1,'failed'),item(2,'failed'),item(3,'success')],
                         [item(1,'success'),item(2,'success')]]:
            with self.assertRaises(ValueError): validate_journal(plan,dict(attempts=attempts))

    def test_frozen_checks_detect_tampering_and_path_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp); (path/'data.json').write_text('[]'); checks(path); verify(path)
            (path/'data.json').write_text('[1]')
            with self.assertRaises(ValueError): verify(path)
            (path/'checksums.json').write_text(json.dumps({'../outside.json':'bad'}))
            with self.assertRaises(ValueError): verify(path)


if __name__=='__main__': unittest.main()
