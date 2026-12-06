import unittest
from types import SimpleNamespace
import pandas as pd
from replay_concept_full_window import ConceptScenario

class FullWindowTests(unittest.TestCase):
 def test_missing_audit_value_is_null_without_mutating_input(self):
  import math
  from replay_concept_full_window_v3 import json_values,digest
  value={'bid_amount':float('nan'),'nested':[None,1]}
  self.assertEqual(json_values(value),{'bid_amount':None,'nested':[None,1]})
  self.assertTrue(math.isnan(value['bid_amount']))
  self.assertEqual(digest(value),digest({'bid_amount':None,'nested':[None,1]}))
 def test_repeated_changed_field_counts_details_as_one_each(self):
  from collections import Counter
  from replay_concept_full_window_v2 import add_changed_fields
  c=Counter()
  for i in range(2):add_changed_fields(c,{'max_hot_num':{'before':i,'after':i+1}})
  self.assertEqual(c,{'max_hot_num':2})
 def test_explicit_facade_does_not_patch_original_modules(self):
  m=SimpleNamespace(concept_theme_features='original',value=1);b=SimpleNamespace(concept_share_delta_map='original')
  f,_,g=ConceptScenario().modules(m,None,b)
  self.assertEqual(m.concept_theme_features,'original');self.assertEqual(b.concept_share_delta_map,'original')
  self.assertTrue(callable(f.concept_theme_features));self.assertTrue(callable(g.concept_share_delta_map))
 def test_equal_hot_uses_code_not_share_or_availability(self):
  import research_concept_determinism as fixed
  c=pd.DataFrame([dict(trade_date='20260817',ts_code=code,con_code='600000.SH',hot_num=10,name=code) for code in ('B','A')])
  now=pd.DataFrame([dict(trade_date='20260817',concept_code=code,u_market_share=value) for code,value in [('A',.1),('B',.9)]])
  prev=pd.DataFrame([dict(trade_date='20260814',concept_code='B',u_market_share=.1)])
  mapping,audit=fixed.lead_concepts(c,now,prev)
  self.assertIsNone(mapping['20260817','600000.SH']);self.assertEqual(audit[0]['concept'],'A')
if __name__=='__main__':unittest.main()
