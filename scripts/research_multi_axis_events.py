"""Parallel research observations, not a replacement production event classifier."""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path

from historical_identity_replay import sha
from limit_event_normalized import verify_normalized_row_hash
from research_case_diagnosis import number, price_facts
from research_identity_corrections_v3 import digest

CONTRACT_PATH = Path(__file__).resolve().parents[1]/'schemas/research_multi_axis_events_v1.json'
TAGS = {'涨停','自然涨停','跌停','炸板','竞价'}


def definition():
    policy = json.loads(CONTRACT_PATH.read_text())
    if (policy['policy_id']!='research_multi_axis_events_v1' or policy['production_deployed'] is not False
            or policy['outputs_preview'] is not True or policy['signals_generated'] is not False
            or policy['returns_computed'] is not False):
        raise ValueError('invalid isolated research policy')
    return policy


def model_event(event, evidence=None):
    if not verify_normalized_row_hash(event):
        raise ValueError('invalid original normalized event hash')
    tags = json.loads(event['kpl_tags_json'])
    if not isinstance(tags,list) or len(set(tags))!=len(tags) or not set(tags)<=TAGS:
        raise ValueError('unknown/duplicate source tag')
    ll = event['ll_limit']
    if ll not in {'U','D','Z',''}:
        raise ValueError('unsupported authoritative assertion')
    for flag in ['event_conflict','source_gap','attribute_conflict','ll_first_time_after_last_time',
                 'll_zero_market_placeholder','limit_list_d_present','kpl_list_present']:
        if type(event.get(flag)) is not bool:
            raise ValueError('unknown source flag')
    if (event['limit_list_d_present'] != bool(ll) or event['kpl_list_present'] != bool(tags)
            or event['source_gap'] != (not ll or not tags)):
        raise ValueError('inconsistent presence flags')
    claims = set()
    if ll in {'U','D'}: claims.add(ll)
    if set(tags)&{'涨停','自然涨停'}: claims.add('U')
    if '跌停' in tags: claims.add('D')
    failed = ll=='Z' or '炸板' in tags
    facts, price_state, contradictions = None, 'UNKNOWN', []
    if len(claims)>1:
        contradictions.append('opposite_provider_close_claims')
    if evidence is not None:
        facts = price_facts(evidence['daily'],evidence['limits'],event['trade_date'],event['ts_code'])
        if ll and number(event['ll_close']) != number(facts['close']):
            raise ValueError('raw event close disagrees with captured daily close')
        price_state = 'UPPER' if facts['closed_upper'] else 'LOWER' if facts['closed_lower'] else 'INSIDE'
        for claim in claims:
            if price_state != {'U':'UPPER','D':'LOWER'}[claim]:
                contradictions.append('price_disagrees_with_provider_close_'+claim)
        if failed and not facts['touched_upper']:
            contradictions.append('failed_upper_claim_without_price_touch')
    # A D-row open_times counts lower-limit openings, never upper-limit openings.
    opened = failed
    if ll=='U' and event['ll_open_times']:
        try:
            times=Decimal(str(event['ll_open_times']))
            if not times.is_finite() or times<0 or times!=times.to_integral_value():
                raise ValueError('invalid opening count')
            opened = opened or times>0
        except InvalidOperation as exc:
            raise ValueError('invalid opening count') from exc
    compatible = bool(event['event_conflict'] and ll=='Z' and set(tags)-{'竞价'}=={'炸板','跌停'}
        and event['source_presence']=='both' and not event['source_gap'] and not event['attribute_conflict']
        and not event['ll_first_time_after_last_time'] and not event['ll_zero_market_placeholder']
        and claims=={'D'} and not contradictions and facts is not None
        and facts['touched_upper'] and facts['touched_lower'] and facts['closed_lower'])
    status = ('axis_contradiction' if contradictions else 'compatible_price_supported' if compatible
        else 'legacy_conflict_retained' if event['event_conflict'] else
        'upper_price_boundary_not_seal_certified' if failed and price_state=='UPPER' else 'unchanged_observations')
    return dict(trade_date=event['trade_date'],ts_code=event['ts_code'],
        raw_event_hash=event['normalized_row_hash'],legacy_event_type=event['event_type'],
        legacy_event_conflict=event['event_conflict'],source_gap=event['source_gap'],
        raw_source_assertions=dict(limit_list_d=ll,kpl_tags=tags,
            ll_first_time=event['ll_first_time'],ll_last_time=event['ll_last_time'],
            kpl_lu_times_json=event['kpl_lu_times_json'],kpl_ld_times_json=event['kpl_ld_times_json']),
        provider_close_claims=sorted(claims),upper_failed_source_claim=failed,
        upper_opening_observed=bool(opened),close_price_state=price_state,
        price_facts=facts,evidence_sha256=deepcopy(evidence['sha256']) if evidence else {},
        axis_contradictions=contradictions,compatible_reinterpretation=compatible,status=status,
        seal_state='not_independently_certified',execution_eligible=False,
        historical_availability='unverified',production_deployed=False)


def model_events(events,evidence):
    indexed={}
    for event in events:
        key=(event['trade_date'],event['ts_code'])
        if key in indexed: raise ValueError('duplicate event key')
        indexed[key]=model_event(event,evidence.get(key))
    if set(evidence)-set(indexed):
        raise ValueError('orphan price evidence')
    return indexed


def scope_sensitivity(baseline,models):
    """Separate hypothetical audit, not edits to normalized rows or old gate."""
    result=deepcopy(baseline)
    result['policy_id']=definition()['policy_id']
    result['hypothetical_research_preview']=True
    result['production_deployed']=False
    result['issues']=[]
    cleared=[]
    for row in result['audit']:
        key=(row['date'],row['symbol'])
        model=models[key]
        if model['compatible_reinterpretation'] and 'event_conflict_or_unknown' in row['reasons']:
            row['reasons'].remove('event_conflict_or_unknown')
            cleared.append(list(key))
        if model['axis_contradictions']:
            row['reasons'].append('research_axis_contradiction')
        if row['reasons']:
            row['scope']='blocked'
            result['issues'].append(dict(date=key[0],symbol=key[1],reasons=list(row['reasons'])))
        else:
            member=key[1] in result['st_codes'][key[0]]
            row['scope']='excluded_st_scope' if member else 'included_non_st'
    result['issues'].sort(key=lambda r:(r['date'],r['symbol']))
    result['status']='blocked' if result['issues'] else 'research_preview_only'
    result['cleared_legacy_conflict_keys']=sorted(cleared)
    # No uncertainty about a whole-day ST snapshot can disappear in the overlay.
    global_issues=[r for r in baseline['issues'] if 'symbol' not in r]
    result['issues'].extend(deepcopy(global_issues))
    if global_issues: result['status']='blocked'
    return result


def board(value):
    try: number_value=Decimal(str(value))
    except InvalidOperation: return None
    if not number_value.is_finite() or number_value<1 or number_value!=number_value.to_integral_value():
        return None
    return int(number_value)


def daily_sets(events,models,omitted):
    """All non-ST observations, including blocked rows; not a tradable universe."""
    result={}
    for event in events:
        day,code=event['trade_date'],event['ts_code']
        if (day,code) in omitted: continue
        item=result.setdefault(day,{k:set() for k in ['legacy_U','legacy_D','legacy_Z',
            'axis_U','axis_D','axis_failed','axis_opened','legacy_first','axis_first']})
        if event['event_type'] in {'U','D','Z'}: item['legacy_'+event['event_type']].add(code)
        model=models[(day,code)]
        for claim in model['provider_close_claims']: item['axis_'+claim].add(code)
        if model['upper_failed_source_claim']: item['axis_failed'].add(code)
        if model['upper_opening_observed']: item['axis_opened'].add(code)
        if board(event['ll_limit_times'])==1:
            if event['event_type']=='U': item['legacy_first'].add(code)
            if 'U' in model['provider_close_claims']: item['axis_first'].add(code)
    return result


def compare_metrics(events,models,baseline,calendar):
    omitted=set(map(tuple,baseline['omitted_keys']))
    sets=daily_sets(events,models,omitted)
    rows=[]
    for day in calendar['dependency_dates']:
        item=sets[day]
        old_u,old_z=item['legacy_U'],item['legacy_Z']
        new_u,new_z=item['axis_U'],item['axis_failed']
        old_den=len(old_u|old_z);new_den=len(new_u|new_z)
        max_height={}
        for label,up in [('legacy',old_u),('axis',new_u)]:
            values=[board(e['ll_limit_times']) for e in events if e['trade_date']==day and e['ts_code'] in up]
            max_height[label]=None if any(v is None for v in values) else max(values,default=0)
        rows.append(dict(date=day,legacy_counts={k:len(item['legacy_'+k]) for k in ['U','D','Z']},
            axis_counts=dict(U=len(new_u),D=len(item['axis_D']),failed_upper=len(new_z),
                upper_opening_observations=len(item['axis_opened'])),
            upper_sets_equal=old_u==new_u,failed_upper_sets_equal=old_z==new_z,
            lower_added=sorted(item['axis_D']-item['legacy_D']),lower_removed=sorted(item['legacy_D']-item['axis_D']),
            lower_and_failed_overlap=sorted(item['axis_D']&new_z),
            upper_and_failed_overlap=sorted(new_u&new_z),
            legacy_broken_rate=round(len(old_z)/old_den,6) if old_den else None,
            axis_failed_claim_rate=round(len(new_z)/new_den,6) if new_den else None,
            legacy_max_height=max_height['legacy'],axis_max_height=max_height['axis'],
            down_count_over_30_before=len(item['legacy_D'])>30,
            down_count_over_30_after=len(item['axis_D'])>30,
            scope='identity-consistent non-ST observations, including blocked records; diagnostic only'))
    dependencies=[]
    for day in calendar['signal_days']:
        previous=calendar['previous'][day]
        old,new=sets[previous]['legacy_first'],sets[previous]['axis_first']
        dependencies.append(dict(date=day,previous=previous,previous_first_board_codes_before=sorted(old),
            previous_first_board_codes_after=sorted(new),same_previous_first_board_codes=old==new,
            promotion_numerator_dependency_before=dict(table='daily_price',field='limit_times',date=day,codes=sorted(old),predicate='>=2'),
            promotion_numerator_dependency_after=dict(table='daily_price',field='limit_times',date=day,codes=sorted(new),predicate='>=2'),
            numeric_promotion_rate=None,promotion_rate_recomputed=False,
            interpretation='same functional inputs if sets equal; no daily_price snapshot, no numeric/PIT certification'))
    return dict(daily=rows,promotion_dependencies=dependencies,
        numeric_promotion_rates_recomputed=False,signals_generated=False,returns_computed=False)
