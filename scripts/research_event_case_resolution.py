"""Case-level evidence resolutions; never mutates legacy event flags."""
from copy import deepcopy
from probe_limit_event_sources import KPL_TAGS,KEY_COLUMNS
def classify_case(event,model):
    if (event['trade_date'],event['ts_code'],event['normalized_row_hash'])!=(model['trade_date'],model['ts_code'],model['raw_event_hash']):
        raise ValueError('case/model identity mismatch')
    result=dict(date=event['trade_date'],symbol=event['ts_code'],legacy_event_type=event['event_type'],
        legacy_event_conflict=event['event_conflict'],legacy_source_gap=event['source_gap'],
        legacy_gate_changed=False,production_eligible=False,raw_event_hash=event['normalized_row_hash'],
        model_status=model['status'],historical_availability_verified=False)
    compatible=(model['compatible_reinterpretation'] is True and not event['source_gap']
        and model['status']=='compatible_price_supported' and model['provider_close_claims']==['D']
        and model['upper_failed_source_claim'] is True and model['close_price_state']=='LOWER'
        and model['axis_contradictions']==[])
    result['resolution']='research_explanation_complete' if compatible else 'unresolved_retained'
    result['explanation']='upper-limit failure path and lower-limit close coexist' if compatible else 'no compatible evidence explanation'
    return result

def gap_observation(day,code,batches,*,name_token='',old_code_digits=()):
    if len({r['tag'] for r in batches})!=len(batches):raise ValueError('duplicate response tag')
    if set(r['tag'] for r in batches)!=set(KPL_TAGS):raise ValueError('five explicit response statuses required')
    complete=all(r['status']=='captured' and r.get('hit_source_limit') is False for r in batches)
    rows=[];seen=set()
    for batch in batches:
        if batch['status']!='captured':continue
        for row in batch['rows']:
            if row.get('trade_date')!=day or row.get('tag')!=batch['tag']:
                raise ValueError('wrong response key')
            key=tuple(row.get(k,'') for k in KEY_COLUMNS['kpl_list'])
            if any(not isinstance(v,str) or not v for v in key) or key in seen:raise ValueError('invalid/duplicate row key')
            seen.add(key);rows.append(row)
    exact=[deepcopy(r) for r in rows if r['ts_code']==code]
    leads=[deepcopy(r) for r in rows if r['ts_code']!=code and
        ((name_token and name_token in r.get('name','')) or any(x in r['ts_code'] for x in old_code_digits))]
    status='new_source_candidate_requires_review' if exact else 'absent_in_bounded_refresh' if complete else 'refresh_incomplete'
    return dict(date=day,symbol=code,status=status,all_five_partitions_captured=complete,
        observed_rows=len(rows),exact_rows=exact,name_or_old_code_leads=leads,alias_merge_applied=False,
        historical_absence_certified=False,provider_rule_inferred=False,production_eligible=False,
        legacy_gap_waived=False)
