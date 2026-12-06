"""Versioned research consumer for evidence-supported Z/lower-close coexistence.

The normalized source row remains immutable. Only a separate observation and
research scope audit may resolve its legacy cross-axis conflict.
"""
from copy import deepcopy
from pathlib import Path
from types import FunctionType, SimpleNamespace
import json
import re
import pandas as pd
from research_multi_axis_events import model_event

POLICY_ID = 'research_event_consumer_adoption_v1'
POLICY_PATH = Path(__file__).resolve().parents[1]/'schemas/research_event_consumer_adoption_v1.json'

def definition():
    policy = json.loads(POLICY_PATH.read_text())
    if (policy['policy_id'] != POLICY_ID or policy['production_deployed'] is not False
            or policy['historical_availability_verified'] is not False
            or policy['strict_project_admission'] is not False):
        raise ValueError('invalid isolated event consumer contract')
    return policy

def observe_event(event, evidence=None):
    if evidence is not None:
        hashes = evidence.get('sha256', {})
        if (set(hashes) != {'daily', 'stk_limit'}
                or any(not isinstance(v, str) or not re.fullmatch('[0-9a-f]{64}', v) for v in hashes.values())):
            raise ValueError('paired price receipt hashes required')
    model = model_event(event, evidence)
    resolved = model['compatible_reinterpretation'] is True
    return dict(policy_id=POLICY_ID, trade_date=event['trade_date'], ts_code=event['ts_code'],
        raw_event_hash=event['normalized_row_hash'], legacy_event_type=event['event_type'],
        legacy_event_conflict=event['event_conflict'], source_gap=event['source_gap'],
        legacy_research_eligible_post_close=event['research_eligible_post_close'],
        legacy_ll_limit_times=event['ll_limit_times'],
        resolution='compatible_failed_upper_lower_close' if resolved else 'legacy_retained',
        effective_event_conflict=event['event_conflict'] and not resolved,
        consumer_upper_close=event['event_type']=='U',
        consumer_lower_close=event['event_type']=='D' or resolved,
        consumer_failed_upper=event['event_type']=='Z',
        candidate_upper=event['event_type']=='U',
        close_price_state=model['close_price_state'], evidence_sha256=model['evidence_sha256'],
        model_status=model['status'], axis_contradictions=model['axis_contradictions'],
        production_deployed=False, historical_availability_verified=False)

def observe_events(events, evidence):
    result = {}
    for event in events:
        key = event['trade_date'], event['ts_code']
        if key in result:
            raise ValueError('duplicate event key')
        result[key] = observe_event(event, evidence.get(key))
    if set(evidence)-set(result):
        raise ValueError('orphan price evidence')
    return result

def market_counts(observations):
    return dict(upper_close=sum(r['consumer_upper_close'] for r in observations),
        lower_close=sum(r['consumer_lower_close'] for r in observations),
        failed_upper=sum(r['consumer_failed_upper'] for r in observations),
        lower_and_failed_overlap=sum(r['consumer_lower_close'] and r['consumer_failed_upper'] for r in observations),
        event_conflicts=sum(r['effective_event_conflict'] for r in observations),
        source_gaps=sum(r['source_gap'] for r in observations))

def scope_audit(baseline, observations):
    result = deepcopy(baseline)
    result.update(policy_id=POLICY_ID, hypothetical_research_preview=True,
        production_deployed=False, strict_project_admission=False)
    issues = [deepcopy(r) for r in baseline['issues'] if 'symbol' not in r]
    cleared = []
    audit_keys = {(r['date'], r['symbol']) for r in result['audit']}
    if len(audit_keys) != len(result['audit']) or audit_keys != set(observations):
        raise ValueError('scope observation closure mismatch')
    for row in result['audit']:
        key = row['date'], row['symbol']
        observation = observations[key]
        if (observation['resolution']=='compatible_failed_upper_lower_close'
                and 'event_conflict_or_unknown' in row['reasons']):
            row['reasons'].remove('event_conflict_or_unknown')
            cleared.append(list(key))
        if observation['axis_contradictions'] and 'research_axis_contradiction' not in row['reasons']:
            row['reasons'].append('research_axis_contradiction')
        if row['reasons']:
            row['scope'] = 'blocked'
            issues.append(dict(date=key[0], symbol=key[1], reasons=list(row['reasons'])))
        else:
            row['scope'] = 'excluded_st_scope' if key[1] in result['st_codes'][key[0]] else 'included_non_st'
    result['issues'] = sorted(issues, key=lambda r:(r['date'], r.get('symbol','')))
    result['cleared_legacy_conflict_keys'] = sorted(cleared)
    result['status'] = 'blocked' if issues else 'research_preview_only'
    return result

def consumer_metrics(events, previous_first, promoted, observations):
    """Same native metric schema, reading explicit consumer axes."""
    if events.empty:
        return dict(prev_first_board_count=len(previous_first), broken_count=0,
            broken_rate=None, max_board_height=0, promotion_rate=None)
    seen, upper, failed, heights = set(), 0, 0, []
    for row in events.to_dict('records'):
        key = str(row['trade_date']), str(row['ts_code'])
        if key in seen or key not in observations:
            raise ValueError('metric event closure mismatch')
        seen.add(key)
        observation = observations[key]
        if (row['normalized_row_hash'] != observation['raw_event_hash']
                or row['event_type'] != observation['legacy_event_type']
                or bool(row['event_conflict']) != observation['legacy_event_conflict']
                or bool(row['source_gap']) != observation['source_gap']):
            raise ValueError('metric event identity differs')
        expected = pd.to_numeric(observation['legacy_ll_limit_times'], errors='coerce')
        actual = pd.to_numeric(row['ll_limit_times'], errors='coerce')
        if not ((pd.isna(expected) and pd.isna(actual)) or expected==actual):
            raise ValueError('metric board count differs')
        upper += observation['consumer_upper_close']
        failed += observation['consumer_failed_upper']
        if observation['consumer_upper_close']:
            heights.append(actual)
    height = int(pd.Series(heights, dtype=float).max()) if heights else 0
    return dict(prev_first_board_count=len(previous_first), broken_count=int(failed),
        broken_rate=round(failed/(upper+failed),6) if upper+failed else None,
        max_board_height=height,
        promotion_rate=round(promoted/len(previous_first),6) if previous_first else None)

def bind_native(module, observations):
    """Bind the actual native assembler without changing its module globals."""
    original = module.assemble_day_signal
    namespace = dict(original.__globals__)
    namespace['compute_day_metrics'] = lambda events, previous, promoted: consumer_metrics(
        events, previous, promoted, observations)
    bound = FunctionType(original.__code__, namespace, original.__name__,
        original.__defaults__, original.__closure__)
    bound.__kwdefaults__ = deepcopy(original.__kwdefaults__)
    return SimpleNamespace(**{**vars(module), 'assemble_day_signal':bound})
