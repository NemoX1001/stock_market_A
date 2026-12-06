"""Explicit research cohort outcomes; no synthetic price rows or gate clearance."""
from copy import deepcopy
import json
from pathlib import Path
import re

from research_promotion_snapshot import promotion,codes

CONTRACT_PATH=Path(__file__).resolve().parents[1]/'schemas/research_promotion_cohort_v2.json'


def definition():
    policy=json.loads(CONTRACT_PATH.read_text())
    if (policy['policy_id']!='research_promotion_cohort_v2' or policy['extends']!='research_promotion_snapshot_v1'
            or any(policy[k] is not False for k in ['production_deployed','database_rows_filled','signals_generated','returns_computed'])):
        raise ValueError('invalid isolated cohort research policy')
    return policy


def suspension_support(day,code,evidence):
    if evidence is None:return False,'no_paired_observation'
    if not isinstance(evidence,dict):raise ValueError('invalid evidence envelope')
    if evidence.get('date')!=day or evidence.get('symbol')!=code:return False,'wrong_evidence_key'
    if (evidence.get('daily_response_complete') is not True
            or evidence.get('suspension_response_complete') is not True):
        return False,'incomplete_paired_response'
    hashes=evidence.get('response_sha256',{})
    if set(hashes)!={'daily','suspend_d'} or any(not isinstance(h,str) or not re.fullmatch(r'[a-f0-9]{64}',h) for h in hashes.values()):
        return False,'missing_response_hashes'
    daily,suspension=evidence.get('daily'),evidence.get('suspend_d')
    if not isinstance(daily,list) or not isinstance(suspension,list):return False,'missing_response_payload'
    if daily:return False,'fresh_daily_present_requires_reconciliation'
    if len(suspension)!=1:return False,'missing_duplicate_or_mixed_suspension'
    row=suspension[0]
    if not {'ts_code','trade_date','suspend_type','suspend_timing'}<=set(row):return False,'incomplete_suspension_schema'
    if row['ts_code']!=code or row['trade_date']!=day:return False,'wrong_suspension_key'
    if row['suspend_type']!='S' or row['suspend_timing'] not in (None,''):
        return False,'not_unambiguous_full_day_S_observation'
    return True,'provider_full_day_S_plus_empty_daily_research_assumption'


def rate(numerator,denominator,complete):
    return dict(numerator=numerator if complete else None,denominator=denominator,
        exact_fraction=f'{numerator}/{denominator}' if complete and denominator else None,
        rate=round(numerator/denominator,6) if complete and denominator else None)


def cohort(day,wanted,rows,evidence):
    wanted=codes(wanted)
    strict=promotion(day,wanted,rows)  # validate all original date/code keys and duplicates
    if set(evidence)-set(wanted):raise ValueError('out-of-cohort suspension evidence')
    indexed={row['ts_code']:row for row in rows}
    members=[];promoted=[];suspended=[];unknown=[]
    for code in wanted:
        row=indexed.get(code);proof=evidence.get(code)
        supported,reason=suspension_support(day,code,proof)
        item=dict(symbol=code,price_row_present=row is not None,
            stored_limit_times=row.get('limit_times') if row is not None else None,
            promotion_contribution=None,evidence=deepcopy(proof),reason=reason,
            historical_availability='unverified',derived_outcome_not_stored_price=True)
        full_S_with_price=bool(row is not None and isinstance(proof,dict)
            and isinstance(proof.get('suspend_d'),list)
            and any(r.get('trade_date')==day and r.get('ts_code')==code and r.get('suspend_type')=='S'
                and 'suspend_timing' in r and r['suspend_timing'] in (None,'') for r in proof['suspend_d']))
        if row is not None:
            if supported or full_S_with_price:
                item.update(outcome='unknown_or_conflict',reason='stored_price_conflicts_with_full_suspension_observation')
                unknown.append(code)
            elif type(row.get('limit_times')) is not int or row['limit_times']<0:
                item.update(outcome='unknown_or_conflict',reason='invalid_stored_board_count')
                unknown.append(code)
            else:
                contribution=int(row['limit_times']>=2)
                item.update(outcome='promoted_by_price_field' if contribution else 'not_promoted_by_price_field',
                    promotion_contribution=contribution,reason='valid_stored_daily_price_limit_times')
                if contribution:promoted.append(code)
        elif supported:
            item.update(outcome='suspension_observed_no_promotion_research_rule',promotion_contribution=0)
            suspended.append(code)
        else:
            item.update(outcome='unknown_or_conflict');unknown.append(code)
        members.append(item)
    complete=not unknown
    return dict(date=day,status='research_cohort_resolved' if complete else 'blocked_unknown_or_conflict',
        strict_v1=deepcopy(strict),members=members,promoted_codes=promoted,
        suspension_observed_codes=suspended,unknown_codes=unknown,
        cohort_primary=rate(len(promoted),len(wanted),complete),
        excluding_observed_suspension_comparator=rate(len(promoted),len(wanted)-len(suspended),complete),
        comparator_is_not_certified_tradable_universe=True,price_rows_filled=0,
        production_deployed=False,historical_availability='unverified')


def threshold_view(value,score_spec):
    if value is None:return dict(score_component=None,report_gt_0_4=None)
    if value>=score_spec['high_threshold']:score=score_spec['high']
    elif value>=score_spec['mid_threshold']:score=score_spec['mid']
    else:score=score_spec['default']
    return dict(score_component=score,report_gt_0_4=value>.4)
