from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from capture_adjustment_research import make_queries,validate_ledger,overlap_gate,response_rows,collect,write_rows
from capture_factor_snapshot import write,sha


class AdjustmentCaptureTests(unittest.TestCase):
    def setUp(self):
        self.rules=dict(pagination=dict(requested_page_size=1000,fixed_pages_per_day=6),
                        request_budget=2000,max_attempts_per_query_including_resumes=2)

    def test_fixed_shape_has_bound_and_anchor_phase_first(self):
        q=make_queries(['20260728'],['20260727'],self.rules)
        self.assertEqual(len(q),12)
        self.assertTrue(all(x['phase']=='anchors' for x in q[:6]))
        self.assertEqual([x['params']['offset'] for x in q[:6]],[0,1000,2000,3000,4000,5000])
        with self.assertRaises(ValueError): make_queries(['20260728'],['20260728'],self.rules)
        with self.assertRaises(ValueError): make_queries(['20260728'],['20260727'],dict(self.rules,request_budget=1))

    def test_started_attempt_counts_and_hard_failures_not_success(self):
        queries=make_queries(['20260728'],['20260727'],self.rules)
        plan=dict(queries=queries,policy=self.rules); q=queries[0]
        first=dict(query=q['id'],params=q['params'],attempt=1,status='started')
        second=dict(first,attempt=2,status='success')
        validate_ledger(plan,dict(attempts=[first,second]))
        for bad in [[first,dict(second,attempt=1)],[dict(first,status='success'),second],
                    [first,dict(second,params={})],[first,second,dict(second,attempt=3)]]:
            with self.assertRaises(ValueError): validate_ledger(plan,dict(attempts=bad))

    def test_overlap_requires_every_key_and_no_scale_correction(self):
        history=[dict(ts_code='600000.SH',trade_date='20260728',adj_factor=2.0,close=10)]
        anchors=[dict(ts_code='600000.SH',trade_date='20260728')]
        self.assertEqual(overlap_gate(history,[dict(anchors[0],adj_factor='2.000')],anchors)['status'],'matched')
        result=overlap_gate(history,[dict(anchors[0],adj_factor=1)],anchors)
        self.assertEqual(result['status'],'blocked'); self.assertEqual(len(result['conflicts']),1)
        self.assertFalse(result['rescaled'])
        self.assertEqual(len(overlap_gate(history,[],anchors)['missing']),1)

    def test_success_receipt_cannot_forge_rows_or_boolean_code(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp); path=folder/'response.json'
            write(path,dict(code=0,data=dict(fields=['ts_code','trade_date','adj_factor'],items=[])))
            item=dict(path=path.name,sha256=sha(path),http_status=200,provider_code=0,rows=0)
            self.assertEqual(response_rows(folder,item),[])
            with self.assertRaises(ValueError): response_rows(folder,dict(item,rows=1))
            with self.assertRaises(ValueError): response_rows(folder,dict(item,provider_code=False))
            path.write_text('{}')
            with self.assertRaises(ValueError): response_rows(folder,item)

    def test_projection_does_not_hide_duplicate_extra_market_keys(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp); bundle=folder/'frozen'; bundle.mkdir()
            write_rows(bundle/'anchors.jsonl.gz',[dict(ts_code='600000.SH',trade_date='20260728')])
            q=make_queries(['20260728'],['20260727'],self.rules)[:2]
            items=[]
            for i,query in enumerate(q):
                path=folder/f'{i}.json'
                # The extra non-study key still must not overlap across pages.
                data=[['600001.SH','20260728',1]]
                if i==0: data.append(['600000.SH','20260728',2])
                write(path,dict(code=0,data=dict(fields=['ts_code','trade_date','adj_factor'],items=data)))
                items.append(dict(query=query['id'],status='success',path=path.name,sha256=sha(path),http_status=200,provider_code=0,rows=len(data)))
            plan=dict(queries=q); journal=dict(bundle=str(bundle),attempts=items)
            with self.assertRaises(ValueError): collect(plan,folder,journal,'anchors')


if __name__=='__main__': unittest.main()
