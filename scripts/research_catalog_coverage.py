"""Pure, bounded catalog query-shape review. No database or network operations."""
from decimal import Decimal
import re

from research_expanded_integrity import keyed, digest, reconcile

ENDPOINT = 'kpl_concept_cons'


def queries(codes, rules):
    codes = sorted(set(codes))
    if not codes or any(not re.fullmatch(r'\d{6}\.KP', code) for code in codes):
        raise ValueError('invalid observed concept universe')
    result = []
    def add(day, mode, params):
        result.append(dict(id=f'q{len(result):05d}', day=day, mode=mode, params=dict(trade_date=day, **params)))
    for mode in ('date_3000','date_1000'):
        shape = rules['query_shapes'][mode]
        for day in rules['target_days']:
            for page in range(shape['pages']):
                add(day,mode,dict(limit=shape['limit'],offset=page*shape['limit']))
    for code in codes:
        for day in rules['target_days']:
            add(day,'by_code',dict(ts_code=code,limit=3000,offset=0))
    for day in rules['target_days']:
        add(day,'repeat_date_3000',dict(limit=3000,offset=0))
    if len(result)*rules['max_attempts_per_query_including_resumes'] > rules['request_budget']:
        raise ValueError('planned worst-case attempts exceed frozen request budget')
    return result


def validated(rows, day, code=None):
    mapped = keyed(ENDPOINT,rows,day)
    names = {}
    for key,row in mapped.items():
        if not re.fullmatch(r'\d{6}\.KP',row['ts_code']) or not re.fullmatch(r'\d{6}\.(SH|SZ|BJ)',row['con_code']):
            raise ValueError('invalid source business key')
        if code and row['ts_code'] != code:
            raise ValueError('provider response differs from requested concept code')
        hot = row['hot_num']
        if hot == '' or Decimal(hot) < 0 or Decimal(hot) != Decimal(hot).to_integral_value():
            raise ValueError('missing, negative or fractional popularity')
        if not row['name'] or (row['ts_code'] in names and names[row['ts_code']] != row['name']):
            raise ValueError('empty or conflicting concept name')
        names[row['ts_code']] = row['name']
    return mapped


def compare(day, baseline, query_results):
    old = validated(baseline,day)
    modes, all_rows, conflicts, overlaps, bounds = {}, {}, [], [], []
    for query,rows in query_results:
        part = validated(rows,day,query['params'].get('ts_code'))
        mode = query['mode']
        group = modes.setdefault(mode,{})
        for key,row in part.items():
            if key in group:
                overlaps.append(dict(mode=mode,key=list(key)))
            if key in all_rows and row != all_rows[key]:
                conflicts.append(dict(query=query['id'],key=list(key),fields=[f for f in row if row[f] != all_rows[key][f]]))
            group[key] = row
            all_rows.setdefault(key,row)
        if len(rows) >= query['params']['limit']:
            bounds.append(dict(query=query['id'],rows=len(rows),limit=query['params']['limit']))
    # Cross-query overlaps are expected; within a pagination mode they are not.
    first = {k:v for k,v in modes.get('date_3000',{}).items()}
    repeat = modes.get('repeat_date_3000',{})
    initial_head = {}
    for query,rows in query_results:
        if query['mode'] == 'date_3000' and query['params']['offset'] == 0:
            initial_head = validated(rows,day)
    directed = modes.get('by_code',{})
    extra = sorted(directed.keys() - first.keys() - repeat.keys())
    comparisons = {mode:reconcile(ENDPOINT,day,baseline,list(rows.values())) for mode,rows in modes.items()}
    consistent_union = reconcile(ENDPOINT,day,baseline,list(all_rows.values()))
    issues = []
    if conflicts: issues.append('cross_query_field_conflicts')
    if overlaps: issues.append('within_mode_duplicate_keys')
    if consistent_union['changes'] or consistent_union['removed_keys']: issues.append('frozen_baseline_revision_or_loss')
    if any(b['rows'] > b['limit'] for b in bounds): issues.append('requested_limit_ignored')
    if any(b['query'] == q['id'] for b in bounds for q,_ in query_results if q['mode']=='by_code'):
        issues.append('directed_response_at_limit')
    stable = initial_head == repeat
    if not stable: issues.append('date_query_changed_between_bookends')
    summary = dict(day=day,baseline_rows=len(old),baseline_concepts=len({r['ts_code'] for r in old.values()}),
        modes={mode:dict(rows=len(rows),concepts=len({r['ts_code'] for r in rows.values()}),semantic_sha256=digest([rows[k] for k in sorted(rows)])) for mode,rows in modes.items()},
        union_rows=len(all_rows),union_concepts=len({r['ts_code'] for r in all_rows.values()}),
        directed_keys_absent_from_both_date_queries=len(extra),
        additional_concepts=sorted({directed[k]['ts_code'] for k in extra}),date_query_bookends_equal=stable,
        conflicts=conflicts,overlaps=overlaps,limit_observations=bounds,issues=issues,
        status='blocked_observation_conflicts' if issues else 'query_shape_undercoverage_observed' if extra else 'no_undercoverage_found_within_observed_universe',
        whole_market_catalog_certified=False,historical_availability='unverified reconstruction',
        production_gate_changed=False)
    return dict(summary=summary,comparisons=comparisons,union_reconciliation=consistent_union,
                directed_extra_keys=[list(k) for k in extra],
                candidate_rows=[all_rows[k] for k in sorted(all_rows)])
