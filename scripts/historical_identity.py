"""Conservative historical-name audit, not a legal ST-status certification.

Never substitute current stock_basic names. Missing/overlapping intervals,
unknown publication dates and contemporaneous name conflicts fail closed.
"""
import re
import unicodedata
from datetime import datetime


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{8}', value):
        raise ValueError('invalid date')
    datetime.strptime(value, '%Y%m%d')
    return value


def _name(value):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', value)).upper() if isinstance(value, str) else ''


def resolve_identity(symbol, day, records, *, event_names=()):
    """Inclusive effective dates. No proof of historical availability is implied."""
    _date(day)
    result = dict(symbol=symbol, date=day, status='unknown', name=None,
                  st_name_flag=None, eligible_non_st=False, reasons=[],
                  historical_availability='unverified')
    active = []
    for row in records:
        if row.get('ts_code') != symbol:
            continue
        try:
            start = _date(row.get('start_date'))
            end = _date(row['end_date']) if row.get('end_date') not in (None, '') else '99991231'
            if end < start or not _name(row.get('name')):
                raise ValueError('invalid interval/name')
        except (ValueError, TypeError):
            result['reasons'].append('invalid_history_row')
            continue
        if start <= day <= end:
            active.append(row)
    if result['reasons']:
        return result
    if len(active) != 1:
        result['reasons'] = ['missing_interval' if not active else 'overlapping_intervals']
        return result
    row = active[0]
    result['name'] = row['name']
    try:
        announcement = _date(row.get('ann_date'))
    except (ValueError, TypeError):
        result['reasons'] = ['unknown_announcement_date']
        return result
    if announcement > day:
        result['reasons'] = ['announcement_after_signal']
        return result
    if any(_name(n) and _name(n) != _name(row['name']) for n in event_names):
        result['status'] = 'conflict'
        result['reasons'] = ['event_name_disagrees']
        return result
    result['status'] = 'name_evidence_consistent'
    result['st_name_flag'] = bool(re.match(r'^(?:S\*?ST|\*?ST)', _name(row['name'])))
    result['eligible_non_st'] = not result['st_name_flag']
    return result
