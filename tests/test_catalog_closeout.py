import unittest
from copy import deepcopy
from research_catalog_coverage import validated
from research_expanded_integrity import digest
from research_catalog_closeout import closeout,MODES
DAY='20260824'
def row(code='000001.SZ',concept='000001.KP',**extra):
    return dict(ts_code=concept,name='题材',con_name='股',con_code=code,trade_date=DAY,desc='来源说明',hot_num=1,**extra)
def proof(rows):
    m=validated(rows,DAY);h=digest([m[k] for k in sorted(m)])
    return dict(day=DAY,issues=[],conflicts=[],overlaps=[],date_query_bookends_equal=True,
        union_rows=len(m),union_concepts=len({r['ts_code'] for r in m.values()}),
        whole_market_catalog_certified=False,modes={k:dict(rows=len(m),semantic_sha256=h) for k in MODES})
class CatalogCloseoutTests(unittest.TestCase):
    def test_equal_partition_is_not_full_catalog_certification(self):
        rows=[row()];r=closeout(DAY,rows,rows,proof(rows))
        self.assertEqual(r['status'],'no_business_delta');self.assertFalse(r['whole_market_catalog_certified'])
        self.assertFalse(r['publication_ready'])
    def test_missing_memberships_and_new_concepts_count_separately(self):
        current=[row()];candidate=current+[row('000002.SZ'),row('000003.SZ','000002.KP')]
        r=closeout(DAY,current,candidate,proof(candidate))
        self.assertEqual(r['missing_membership_keys'],2);self.assertEqual(r['missing_concept_codes'],['000002.KP'])
        self.assertEqual(r['preparation_constraint'],'existing formal preparer requires empty target')
        self.assertFalse(r['publication_ready']);self.assertEqual(r['production_writes'],0)
    def test_conflicting_existing_fields_block(self):
        current=[row()];candidate=deepcopy(current);candidate[0]['hot_num']=2
        r=closeout(DAY,current,candidate,proof(candidate))
        self.assertEqual(r['status'],'blocked_current_business_conflict');self.assertTrue(r['execution_blocked_by_conflicts'])
        self.assertEqual(r['proposed_business_action'],'none')
    def test_lost_current_key_blocks_even_without_field_changes(self):
        current=[row(),row('000002.SZ')];candidate=current[:1]
        r=closeout(DAY,current,candidate,proof(candidate))
        self.assertTrue(r['execution_blocked_by_conflicts']);self.assertEqual(len(r['removed_keys']),1)
    def test_proof_hash_mode_conflict_or_day_mismatch_rejected(self):
        rows=[row()]
        for field,value in [('day','20260817'),('issues',['bad']),('overlaps',[{}]),('date_query_bookends_equal',False),
                            ('whole_market_catalog_certified',True),('union_rows',2)]:
            p=proof(rows);p[field]=value
            with self.subTest(field=field),self.assertRaises(ValueError):closeout(DAY,rows,rows,p)
        p=proof(rows);p['modes'].pop('by_code')
        with self.assertRaises(ValueError):closeout(DAY,rows,rows,p)
        p=proof(rows);p['modes']['by_code']['semantic_sha256']='wrong'
        with self.assertRaises(ValueError):closeout(DAY,rows,rows,p)
    def test_wrong_date_and_duplicate_memberships_rejected(self):
        rows=[row()];bad=deepcopy(rows);bad[0]['trade_date']='20260817'
        with self.assertRaises(ValueError):closeout(DAY,bad,rows,proof(rows))
        with self.assertRaises(ValueError):closeout(DAY,rows+rows,rows,proof(rows))
    def test_order_independence_and_input_immutability(self):
        old=[row(),row('000002.SZ')];new=old+[row('000003.SZ','000002.KP')]
        before=deepcopy((old,new));a=closeout(DAY,old,new,proof(new));b=closeout(DAY,old[::-1],new[::-1],proof(new))
        self.assertEqual(a,b);self.assertEqual((old,new),before)
if __name__=='__main__':unittest.main()
