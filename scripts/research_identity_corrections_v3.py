"""Exact case-derived research aliases. Never imported by production publishers.

No generic string stripping, complete corrected history, PIT certification or
daily marker certification is implied by a reviewed stock-day identity alias.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re

from historical_identity import _name, resolve_identity
from research_case_diagnosis import name_diagnosis
from research_identity_display_v2 import resolve_display_identity, definition as v2_definition
from research_non_st_universe import date

CONTRACT_PATH = Path(__file__).resolve().parents[1]/'schemas/research_identity_corrections_v3.json'


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def history_digest(records):
    return digest(sorted(records, key=lambda r: json.dumps(r, sort_keys=True, ensure_ascii=False)))


def raw_names(event):
    names = json.loads(event['kpl_names_json'])
    if (not isinstance(names, list) or any(not isinstance(n, str) or not n for n in names)
            or not isinstance(event['ll_name'], str)):
        raise ValueError('invalid raw source names')
    return dict(limit_list_d=event['ll_name'], kpl_list=sorted(names))


def names_for_identity(event):
    names = raw_names(event)
    return names['kpl_list'] + ([names['limit_list_d']] if names['limit_list_d'] else [])


def definition():
    policy = json.loads(CONTRACT_PATH.read_text())
    if (policy['extends'] != v2_definition()['policy_id']
            or policy['policy_id'] != 'research_identity_corrections_v3'
            or policy['outputs_preview'] is not True or policy['production_deployed'] is not False
            or policy['daily_marker_status_certified'] is not False
            or policy['returns_computed'] is not False):
        raise ValueError('invalid isolated research policy')
    keys = [tuple(k) for k in policy['reviewed_keys']]
    if len(set(keys)) != len(keys):
        raise ValueError('duplicate reviewed key')
    for day, code in keys:
        date(day)
        if not re.fullmatch(r'\d{6}\.(SH|SZ|BJ)', code):
            raise ValueError('invalid reviewed symbol')
    return policy


def validate_source(source, day, *, dated=False):
    if not source.get('url', '').startswith('https://') or not source.get('authorship'):
        raise ValueError('unsupported source')
    publication = source.get('publication_date')
    if publication is None:
        if dated:
            raise ValueError('dated issuer evidence required')
        return
    date(publication)
    if publication > day:
        raise ValueError('evidence published after case')


def validate_entry(entry):
    policy = definition()
    key = (entry['date'], entry['symbol'])
    payload = {k:v for k,v in entry.items() if k != 'entry_sha256'}
    if (key not in set(map(tuple, policy['reviewed_keys']))
            or entry['valid_from'] != key[0] or entry['valid_through'] != key[0]
            or entry['kind'] not in policy['allowed_kinds'] or digest(payload) != entry['entry_sha256']
            or entry['review']['date'] != key[0] or entry['review']['symbol'] != key[1]
            or entry['review']['kind'] != entry['kind']
            or entry['corrected_name'] != entry['review']['base_name']):
        raise ValueError('invalid or changed correction entry')
    if (entry['daily_marker_status_certified'] is not False
            or entry['external_documents_archived'] is not False
            or not entry['evidence_hashes']
            or any(not re.fullmatch(r'[a-f0-9]{64}', v) for v in entry['evidence_hashes'].values())):
        raise ValueError('unsupported certification or missing evidence')
    for source in entry['sources'].values():
        validate_source(source, key[0])
    if entry['kind'] == 'xd_display_difference_supported':
        for row in entry['dividend_corroboration']:
            if row.get('ex_date') == key[0] and row.get('ts_code') == key[1]:
                for field in ['ann_date', 'record_date', 'ex_date']:
                    date(row.get(field))
    if entry['kind'] == 'historical_name_interval_contradicted':
        confirmation = entry['supplemental_confirmation']
        if (not isinstance(confirmation, dict) or confirmation.get('kind') != 'single_day_issuer_name_confirmation'
                or (confirmation.get('date'),confirmation.get('symbol')) != key
                or confirmation.get('base_name') != entry['corrected_name'] or not confirmation.get('sources')):
            raise ValueError('positive single-day name confirmation required')
        for ref, source in confirmation['sources'].items():
            validate_source(source, key[0], dated=True)
            if entry['sources'].get(ref) != source:
                raise ValueError('positive source not retained')


def build_ledger(events, history, primary, dividends, supplement, evidence_hashes):
    """Compile reviewed aliases from immutable offline inputs, before replay.

    Hashes are provenance/integrity checks, not signatures or independent
    authentication of the manually reviewed external source documents.
    """
    policy = definition()
    if (primary.get('policy_changes_applied') is not False or history.get('errors')
            or primary.get('source_documents_archived') is not False):
        raise ValueError('unexpected evidence state')
    if not evidence_hashes or any(not re.fullmatch(r'[a-f0-9]{64}', v) for v in evidence_hashes.values()):
        raise ValueError('missing evidence hash')
    by_key = {}
    for event in events:
        key = (event['trade_date'], event['ts_code'])
        if key in by_key:
            raise ValueError('duplicate event')
        by_key[key] = event
    reviews = {(r['date'], r['symbol']): r for r in primary['reviews']}
    if len(reviews) != len(primary['reviews']) or set(reviews) != set(map(tuple, policy['reviewed_keys'])):
        raise ValueError('reviewed case scope changed')
    if (supplement.get('date'), supplement.get('symbol')) != ('20260907', '603030.SH'):
        raise ValueError('supplement scope changed')
    if supplement.get('base_name') != '\u5168\u7b51\u80a1\u4efd':
        raise ValueError('unexpected supplemental name')
    sources = deepcopy(primary['sources'])
    if set(supplement['sources']) & set(sources):
        raise ValueError('duplicate evidence reference')
    sources.update(supplement['sources'])
    entries = []
    for (day, code), review in sorted(reviews.items()):
        if review['kind'] not in policy['allowed_kinds']:
            raise ValueError('unsupported correction kind')
        event = by_key[(day, code)]
        records = [r for r in history['records'] if r['ts_code'] == code]
        original = resolve_display_identity(code, day, records, names_for_identity(event))
        if original['status'] != 'conflict' or original['reasons'] != ['event_name_disagrees']:
            raise ValueError('only isolated v2 name conflict may be reviewed')
        diagnosis = name_diagnosis(review, event, records, dividends.get(code, []), sources)
        # None of the seven reviews can authorize changing or removing ST.
        base = resolve_identity(code, day, records)
        if base['st_name_flag'] is not False or re.match(r'^(?:S\*?ST|\*?ST)', _name(review['base_name'])):
            raise ValueError('ST identity changes not permitted')
        refs = list(review['sources'])
        if review['kind'] == 'historical_name_interval_contradicted':
            if supplement.get('kind') != 'single_day_issuer_name_confirmation':
                raise ValueError('single-day positive name evidence required')
            refs += list(supplement['sources'])
        for ref in refs:
            validate_source(sources[ref], day)
        dated = [ref for ref in refs if sources[ref].get('publication_date')]
        if not dated:
            raise ValueError('dated source required')
        if review['kind'] == 'historical_name_interval_contradicted':
            for source in supplement['sources'].values():
                validate_source(source, day, dated=True)
        entry = dict(entry_id=day+'_'+code, date=day, symbol=code,
            kind=review['kind'], valid_from=day, valid_through=day,
            expected_raw_names=raw_names(event), expected_history_sha256=history_digest(records),
            historical_name=diagnosis['historical_name'], corrected_name=review['base_name'],
            review=deepcopy(review), sources={ref: sources[ref] for ref in refs},
            dividend_corroboration=deepcopy(dividends.get(code, [])) if review['kind']=='xd_display_difference_supported' else [],
            supplemental_confirmation=deepcopy(supplement) if review['kind']=='historical_name_interval_contradicted' else None,
            evidence_hashes=dict(evidence_hashes), external_documents_archived=False,
            daily_marker_status_certified=False, historical_availability='unverified')
        entry['entry_sha256'] = digest(entry)
        validate_entry(entry)
        entries.append(entry)
    return dict(policy_id=policy['policy_id'], policy_sha256=digest(policy),
        retrospective_case_derived=True, entries=entries)


def validate_ledger(ledger):
    policy = definition()
    if ledger.get('policy_id') != policy['policy_id'] or ledger.get('policy_sha256') != digest(policy):
        raise ValueError('ledger policy changed')
    indexed = {}
    for entry in ledger['entries']:
        validate_entry(entry)
        key = (entry['date'], entry['symbol'])
        if key in indexed:
            raise ValueError('duplicate correction entry')
        indexed[key] = entry
    if set(indexed) != set(map(tuple, policy['reviewed_keys'])):
        raise ValueError('incomplete reviewed ledger')
    return indexed


def resolve_reviewed_identity(event, records, entry=None):
    code, day = event['ts_code'], event['trade_date']
    original = resolve_display_identity(code, day, records, names_for_identity(event))
    if entry is None or original['status'] != 'conflict' or original['reasons'] != ['event_name_disagrees']:
        return original
    validate_entry(entry)
    # Fail closed if the underlying provider names or history change.
    if (entry['date'] != day or entry['symbol'] != code or entry['valid_from'] != day
            or entry['valid_through'] != day or entry['expected_raw_names'] != raw_names(event)
            or entry['expected_history_sha256'] != history_digest(records)):
        return original
    diagnosis = name_diagnosis(entry['review'], event, records,
        entry['dividend_corroboration'], entry['sources'])
    if diagnosis['historical_name'] != entry['historical_name'] or entry['corrected_name'] != entry['review']['base_name']:
        raise ValueError('correction name changed')
    base = resolve_identity(code, day, records)
    if base['st_name_flag'] is not False or re.match(r'^(?:S\*?ST|\*?ST)', _name(entry['corrected_name'])):
        return original
    result = dict(base, name=entry['corrected_name'])
    result['identity_correction'] = dict(policy='research_identity_corrections_v3',
        entry_id=entry['entry_id'], entry_sha256=entry['entry_sha256'],
        valid_from=day, valid_through=day, kind=entry['kind'],
        raw_source_names=raw_names(event), raw_historical_name=base['name'],
        raw_history=deepcopy(sorted(records, key=lambda r:json.dumps(r,sort_keys=True,ensure_ascii=False))), prior_v2=original,
        observed_markers=['U', 'W'] if entry['kind']=='uw_display_difference_supported' else
            (['XD'] if entry['kind']=='xd_display_difference_supported' else []),
        daily_marker_status_certified=False, historical_availability='unverified',
        evidence_hashes=entry['evidence_hashes'], source_refs=sorted(entry['sources']),
        external_documents_archived=False, retrospective_case_derived=True)
    return result


def event_identities(events, history, ledger):
    corrections = validate_ledger(ledger)
    by_symbol = {}
    for row in history['records']:
        by_symbol.setdefault(row['ts_code'], []).append(row)
    result = {}
    for event in events:
        key = (event['trade_date'], event['ts_code'])
        if key in result:
            raise ValueError('duplicate normalized event key')
        result[key] = resolve_reviewed_identity(event, by_symbol.get(key[1], []), corrections.get(key))
    return result
