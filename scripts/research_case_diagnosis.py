"""Diagnostic price facts, not a replacement event classifier or eligibility rule."""
from decimal import Decimal,InvalidOperation
import json
from historical_identity import resolve_identity
from research_non_st_universe import date


def number(value):
    if value is None or isinstance(value,bool):
        raise ValueError('missing/boolean price')
    try:
        value=Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError('invalid price') from exc
    if not value.is_finite() or value<=0:
        raise ValueError('nonpositive or nonfinite price')
    return value


def price_facts(daily,limits,day,code):
    for rows in (daily,limits):
        if len(rows)!=1 or rows[0].get('trade_date')!=day or rows[0].get('ts_code')!=code:
            raise ValueError('nonunique or wrong-key price evidence')
    prices={f:number(daily[0].get(f)) for f in ('open','high','low','close','pre_close')}
    bands={f:number(limits[0].get(f)) for f in ('up_limit','down_limit','pre_close')}
    if (not bands['down_limit']<bands['up_limit'] or prices['pre_close']!=bands['pre_close']
            or not prices['low']<=prices['open']<=prices['high']
            or not prices['low']<=prices['close']<=prices['high']
            or prices['low']<bands['down_limit'] or prices['high']>bands['up_limit']):
        raise ValueError('OHLC/bands inconsistent; do not silently infer event type')
    return dict(open=str(prices['open']),high=str(prices['high']),low=str(prices['low']),
        close=str(prices['close']),up_limit=str(bands['up_limit']),down_limit=str(bands['down_limit']),
        touched_upper=prices['high']==bands['up_limit'],touched_lower=prices['low']==bands['down_limit'],
        closed_upper=prices['close']==bands['up_limit'],closed_lower=prices['close']==bands['down_limit'],
        prices_are_provider_reconstruction_not_independent_exchange_ticks=True)


def event_diagnosis(reasons,kpl,limits,prices,full_day_kpl):
    tags={r['tag'] for r in kpl}
    types={r['limit'] for r in limits}
    if 'event_conflict_or_unknown' in reasons:
        if (not {'炸板','跌停'}.issubset(tags) or types!={'Z'} or not prices['touched_upper']
                or not prices['touched_lower'] or not prices['closed_lower']):
            return 'event_conflict_unexplained'
        return 'multi_attribute_intraday_path_supported_not_rule_resolved'
    if 'non_st_source_gap' in reasons:
        if kpl or full_day_kpl:
            return 'new_kpl_observation_requires_snapshot_reconciliation'
        return 'repeated_source_gap_with_close_upper_z_boundary' if prices['closed_upper'] and types=={'Z'} else 'repeated_source_gap_coverage_cause_unproven'
    return 'name_evidence_review_required'


def name_diagnosis(review,event,history,dividends,sources):
    day,code=event['trade_date'],event['ts_code']
    if review['date']!=day or review['symbol']!=code or not review.get('sources'):
        raise ValueError('name review key/evidence mismatch')
    for ref in review['sources']:
        source=sources[ref]
        if not source['url'].startswith('https://'):
            raise ValueError('unsupported evidence URL')
        publication=source.get('publication_date')
        if publication:
            date(publication)
            if publication>day:
                raise ValueError('source published after case date; no implicit historical substitution')
    active=resolve_identity(code,day,history)
    if active['status']!='name_evidence_consistent':
        raise ValueError('history interval unresolved independently of event name')
    names=[n for n in [event['ll_name'],*json.loads(event['kpl_names_json'])] if n]
    kind=review['kind']
    if kind=='uw_display_difference_supported':
        if (active['name']!=review['base_name'] or review['event_name']!=review['base_name']+'-UW'
                or review['event_name'] not in names or not set(names)<={review['base_name'],review['event_name']}):
            raise ValueError('reviewed UW pair does not match observed names')
    elif kind=='xd_display_difference_supported':
        if (active['name']!=review['base_name'] or set(names)!={review['event_name']}
                or review['ex_date']!=day or not review['record_date']<day):
            raise ValueError('dated XD review does not match observed names')
        matching=[r for r in dividends if r.get('ts_code')==code and r.get('div_proc')=='实施'
            and r.get('ex_date')==day and r.get('record_date')==review['record_date']
            and r.get('ann_date') and r['ann_date']<=day
            and number(r.get('cash_div_tax'))==number(review['cash_div_tax'])]
        if len(matching)!=1:
            raise ValueError('missing/nonunique dated dividend corroboration')
    elif kind=='historical_name_interval_contradicted':
        if (active['name']!=review['reported_history_name'] or set(names)!={review['base_name']}
                or not review['reported_history_start']<review['proposal_rejected_date']<=day
                or not any(r.get('start_date')==review['reported_history_start'] and
                           r.get('name')==review['reported_history_name'] for r in history)):
            raise ValueError('contradicted historical interval no longer matches capture')
    else:
        raise ValueError('unsupported manual diagnosis, never normalize arbitrary names')
    return dict(diagnosis=kind,manual_review=review,observed_names=names,
        historical_name=active['name'],current_policy_unchanged=True,
        frozen_gate_disposition='blocked_unchanged',daily_marker_state_certified=False)
