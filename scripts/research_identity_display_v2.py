"""Narrow, versioned display-name comparison; frozen v1 remains unchanged."""
import json
import re
from pathlib import Path

from historical_identity import _name, resolve_identity
from research_non_st_universe import contract, date

CONTRACT_PATH = Path(__file__).resolve().parents[1]/'schemas/research_non_st_universe_v2.json'


def display_core(code,day,name):
    date(day)
    value = _name(name)
    if re.fullmatch(r'688\d{3}\.SH',code) and day>='20250713' and value.endswith('-U'):
        return value[:-2]
    return value


def resolve_display_identity(code,day,records,event_names):
    original = resolve_identity(code,day,records,event_names=event_names)
    if original['status']!='conflict' or original['reasons']!=['event_name_disagrees']:
        return original
    adjusted_records = [dict(r,name=display_core(code,day,r.get('name'))) for r in records]
    adjusted_names = [display_core(code,day,n) for n in event_names]
    adjusted = resolve_identity(code,day,adjusted_records,event_names=adjusted_names)
    if adjusted['status']!='name_evidence_consistent':
        return original
    if not any(display_core(code,day,n)!=_name(n) for n in [*event_names,original['name']]):
        return original
    adjusted['name'] = original['name']
    adjusted['display_comparison'] = dict(policy='sse_688_terminal_u_v2',
        event_names=list(event_names),historical_name=original['name'],
        normalized_event_names=adjusted_names,original_status=original['status'])
    return adjusted


def event_identities(events,history):
    by_symbol = {}
    for row in history['records']:
        by_symbol.setdefault(row['ts_code'],[]).append(row)
    result = {}
    for row in events.to_dict('records'):
        names = json.loads(row['kpl_names_json'])
        if row['ll_name']:
            names.append(row['ll_name'])
        key = (str(row['trade_date']),str(row['ts_code']))
        if key in result:
            raise ValueError('duplicate normalized event key')
        result[key] = resolve_display_identity(key[1],key[0],by_symbol.get(key[1],[]),names)
    return result


def definition():
    base = contract()
    overlay = json.loads(CONTRACT_PATH.read_text())
    if overlay['extends']!=base['policy_id'] or overlay['policy_id']!='research_non_st_universe_v2':
        raise ValueError('invalid v2 definition')
    return dict(base,**overlay)
