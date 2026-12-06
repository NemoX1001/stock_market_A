"""Versioned research universe. No database, production gate or returns access."""
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from historical_identity import _name

CONTRACT_PATH = Path(__file__).resolve().parents[1] / 'schemas/research_non_st_universe_v1.json'
POLICY_ID = 'research_non_st_universe_v1'


def date(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{8}', value):
        raise ValueError('invalid date')
    return datetime.strptime(value, '%Y%m%d')


def dependency_calendar(rows, signal_days):
    """Never infer closed sessions from absence in daily_price."""
    if not signal_days or signal_days != sorted(set(signal_days)):
        raise ValueError('signal days must be sorted and unique')
    by_date = {}
    for row in rows:
        day = row['cal_date']
        date(day)
        if day in by_date or row.get('exchange') != 'SSE':
            raise ValueError('duplicate date or wrong exchange')
        if type(row.get('is_open')) is not int or row['is_open'] not in (0,1):
            raise ValueError('invalid is_open')
        by_date[day] = row
    first,last = min(by_date),max(by_date)
    cursor = date(first)
    while cursor <= date(last):
        if cursor.strftime('%Y%m%d') not in by_date:
            raise ValueError('calendar has a missing civil day')
        cursor += timedelta(days=1)
    if not first < signal_days[0] <= signal_days[-1] <= last:
        raise ValueError('calendar does not cover signal window and prior day')
    expected = sorted(d for d,r in by_date.items() if r['is_open'] and signal_days[0] <= d <= signal_days[-1])
    if expected != signal_days:
        raise ValueError('signal window silently skips an open day')
    previous = {}
    for day in signal_days:
        prior = sorted(d for d,r in by_date.items() if r['is_open'] and d < day)
        if not prior or by_date[day]['pretrade_date'] != prior[-1]:
            raise ValueError('previous session missing or inconsistent')
        previous[day] = prior[-1]
    return previous


def validate_st_snapshot(day, snapshot):
    date(day)
    if (snapshot.get('endpoint') != 'stock_st' or snapshot.get('response_complete') is not True
            or snapshot.get('trade_date') != day):
        raise ValueError('missing/incomplete ST snapshot')
    rows = snapshot.get('records')
    if not isinstance(rows,list) or not 0 < len(rows) < 1000:
        raise ValueError('empty or capped ST snapshot')
    found = {}
    for row in rows:
        code = row.get('ts_code')
        if (row.get('trade_date') != day or row.get('type') != 'ST'
                or not isinstance(code,str) or not re.fullmatch(r'\d{6}\.(SH|SZ|BJ)',code)
                or not _name(row.get('name')) or code in found):
            raise ValueError('invalid/duplicate ST row')
        found[code] = row['name']
    return found


def classify(events, snapshots, identities):
    """All events receive a scope decision; no silent removal on uncertainty."""
    st_by_day, issues, audit, omitted, seen = {}, [], [], set(), set()
    for day in sorted(set(events.trade_date.astype(str))):
        try:
            st_by_day[day] = validate_st_snapshot(day,snapshots.get(day,{}))
        except (ValueError,KeyError,TypeError) as exc:
            issues.append(dict(date=day,reason=str(exc)))
    for row in events.to_dict('records'):
        day,code = str(row['trade_date']),str(row['ts_code'])
        key = (day,code)
        if key in seen:
            raise ValueError('duplicate normalized event')
        seen.add(key)
        identity = identities.get(key,{})
        reasons = []
        member = code in st_by_day.get(day,{})
        if day not in st_by_day:
            reasons.append('st_snapshot_unavailable')
        if identity.get('status') != 'name_evidence_consistent':
            reasons.append('identity_unknown_or_conflict')
        elif type(identity.get('st_name_flag')) is not bool or identity['st_name_flag'] != member:
            reasons.append('st_list_history_disagreement')
        if member and _name(identity.get('name')) != _name(st_by_day[day][code]):
            reasons.append('st_list_name_disagreement')
        if type(row.get('event_conflict')) is not bool or row['event_conflict']:
            reasons.append('event_conflict_or_unknown')
        if type(row.get('source_gap')) is not bool:
            reasons.append('unknown_source_gap')
        if not member and row.get('source_gap'):
            reasons.append('non_st_source_gap')
        scope = 'blocked' if reasons else ('excluded_st_scope' if member else 'included_non_st')
        if scope == 'excluded_st_scope':
            omitted.add(key)
        if reasons:
            issues.append(dict(date=day,symbol=code,reasons=reasons))
        audit.append(dict(date=day,symbol=code,scope=scope,event_type=row['event_type'],
            source_presence=row['source_presence'],source_gap=row['source_gap'],
            historical_name=identity.get('name'),reasons=reasons))
    return dict(policy_id=POLICY_ID,status='blocked' if issues else 'scope_validated_research_only',
                audit=audit,issues=issues,omitted_keys=sorted(omitted),
                st_codes={d:sorted(rows) for d,rows in st_by_day.items()})


def filter_context(events, raw, concepts, classification):
    """One consistent universe for events and membership, including previous day."""
    if classification['status'] != 'scope_validated_research_only':
        raise ValueError('blocked universe cannot be recomputed or silently shortened')
    from source_coverage_sensitivity import without_events
    st = {d:set(codes) for d,codes in classification['st_codes'].items()}
    def keep(frame, column):
        return frame.loc[[str(c) not in st[str(d)] for d,c in
            zip(frame.trade_date,frame[column])]].copy()
    return (without_events(events,set(map(tuple,classification['omitted_keys']))),
            {d:keep(f,'ts_code') for d,f in raw.items()},
            {d:keep(f,'con_code') for d,f in concepts.items()})


def contract():
    result = json.loads(CONTRACT_PATH.read_text())
    if result['policy_id'] != POLICY_ID or result['outputs_preview'] is not True:
        raise ValueError('wrong research contract')
    return result
