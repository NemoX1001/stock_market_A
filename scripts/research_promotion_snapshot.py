"""Strict offline promotion calculation and effective-source coverage observations."""
from copy import deepcopy
import json
from pathlib import Path
import re

from historical_identity import _name
from research_non_st_universe import date

CONTRACT_PATH=Path(__file__).resolve().parents[1]/'schemas/research_promotion_snapshot_v1.json'


def definition():
    policy=json.loads(CONTRACT_PATH.read_text())
    if (policy['policy_id']!='research_promotion_snapshot_v1' or policy['source_gaps_waived'] is not False
            or policy['production_deployed'] is not False or policy['signals_generated'] is not False
            or policy['returns_computed'] is not False):
        raise ValueError('invalid dependency-only research policy')
    return policy


def source_for(day):
    date(day)
    assignment=definition()['source_assignment']
    return assignment.get(day,assignment['all_other_days'])


def codes(values):
    if (not isinstance(values,list) or values!=sorted(set(values))
            or any(not isinstance(c,str) or not re.fullmatch(r'\d{6}\.(SH|SZ|BJ)',c) for c in values)):
        raise ValueError('unsorted/duplicate/invalid dependency codes')
    return list(values)


def query_plan(dependencies):
    queries=[]
    seen=set()
    for dependency in dependencies:
        day,previous=dependency['date'],dependency['previous']
        date(day);date(previous)
        if day in seen or previous>=day: raise ValueError('invalid or duplicate dependency day')
        seen.add(day)
        before=codes(dependency['previous_first_board_codes_before'])
        after=codes(dependency['previous_first_board_codes_after'])
        for label,wanted in [('before',before),('after',after)]:
            desc=dependency['promotion_numerator_dependency_'+label]
            if desc!=dict(table='daily_price',field='limit_times',date=day,codes=wanted,predicate='>=2'):
                raise ValueError('promotion formula or dependency descriptor changed')
        queries.append(dict(date=day,previous=previous,database=source_for(day),
            before_codes=before,after_codes=after,query_codes=sorted(set(before)|set(after))))
    if [q['date'] for q in queries]!=sorted(seen):
        raise ValueError('dependency days not sorted')
    return queries


def promotion(day,wanted,rows):
    """Literal daily_price.limit_times>=2; never substitute event board counts."""
    date(day);wanted=codes(wanted)
    indexed={}
    invalid=[]
    for row in rows:
        code=row.get('ts_code')
        if row.get('trade_date')!=day or code not in wanted or code in indexed:
            raise ValueError('wrong-key/extra/duplicate price row')
        indexed[code]=row
        value=row.get('limit_times')
        if type(value) is not int or value<0:
            invalid.append(code)
    missing=sorted(set(wanted)-set(indexed))
    complete=not missing and not invalid
    promoted=sorted(code for code,row in indexed.items() if type(row.get('limit_times')) is int and row['limit_times']>=2)
    return dict(date=day,status='complete' if complete else 'blocked_missing_or_invalid_dependency',
        denominator=len(wanted),observed_rows=len(rows),missing_codes=missing,invalid_codes=sorted(invalid),
        numerator=len(promoted) if complete else None,observed_promoted_codes=promoted,
        promotion_rate=round(len(promoted)/len(wanted),6) if complete and wanted else None,
        predicate='daily_price.limit_times>=2',historical_availability='unverified')


def compare_promotion(query,rows):
    # Validate the union once, then each original denominator independently.
    promotion(query['date'],query['query_codes'],rows)
    before_rows=[r for r in rows if r['ts_code'] in query['before_codes']]
    after_rows=[r for r in rows if r['ts_code'] in query['after_codes']]
    before=promotion(query['date'],query['before_codes'],before_rows)
    after=promotion(query['date'],query['after_codes'],after_rows)
    complete=before['status']==after['status']=='complete'
    return dict(date=query['date'],previous=query['previous'],database=query['database'],
        before=before,after=after,numeric_rates_verified=complete,
        numeric_rates_equal=before['promotion_rate']==after['promotion_rate'] if complete else None,
        dependencies_equal=query['before_codes']==query['after_codes'])


def coverage_observation(day,rows,*,code,name_token,alias_digits=()):
    """Name/code hits are leads, not authorization to merge identities or fill gaps."""
    date(day)
    exact=[];name_hits=[];alias_hits=[];seen=set();bj=set()
    for row in rows:
        if row.get('trade_date')!=day:
            raise ValueError('wrong-day effective coverage row')
        symbol=row.get('ts_code','')
        key=(symbol,row.get('tag'))
        if key in seen: raise ValueError('duplicate effective KPL key')
        seen.add(key)
        if symbol.endswith('.BJ'): bj.add(symbol)
        if symbol==code: exact.append(deepcopy(row))
        if _name(name_token) in _name(row.get('name')): name_hits.append(deepcopy(row))
        if symbol.split('.')[0] in alias_digits: alias_hits.append(deepcopy(row))
    return dict(date=day,rows=len(rows),exact_code_rows=exact,name_token_rows=name_hits,
        historical_code_leads=alias_hits,bj_symbols=sorted(bj),
        absence_is_not_provider_coverage_policy=True,identity_remapping_applied=False)
