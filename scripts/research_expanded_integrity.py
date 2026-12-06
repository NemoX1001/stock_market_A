"""Pure semantic reconciliation; never confuse semantic hashes with source hashes."""
from collections import Counter
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re

from probe_limit_event_sources import KEY_COLUMNS, REQUIRED_COLUMNS

TEXT_FIELDS = set('trade_date ts_code industry name first_time last_time up_stat limit '
    'lu_time ld_time open_time lu_desc tag theme status con_name con_code desc'.split())


def value(field, item):
    if item is None or item == '':
        return ''
    if field in TEXT_FIELDS:
        if not isinstance(item,str):
            raise ValueError('non-string textual source field')
        return item
    if isinstance(item,bool):
        raise ValueError('boolean numeric source value')
    try:
        number = Decimal(str(item))
    except InvalidOperation as exc:
        raise ValueError('invalid numeric source value') from exc
    if not number.is_finite():
        raise ValueError('nonfinite numeric source value')
    exact = format(number,'f')
    return (exact.rstrip('0').rstrip('.') if '.' in exact else exact) if number else '0'


def semantic_row(endpoint,row):
    fields = REQUIRED_COLUMNS[endpoint]
    if not set(fields).issubset(row):
        raise ValueError('source business fields missing')
    return {field:value(field,row[field]) for field in fields}


def digest(payload):
    return hashlib.sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True,
        separators=(',',':'),allow_nan=False).encode()).hexdigest()


def keyed(endpoint,rows,day):
    result = {}
    for row in rows:
        payload = semantic_row(endpoint,row)
        key = tuple(payload[f] for f in KEY_COLUMNS[endpoint])
        if payload['trade_date']!=day or any(not v for v in key) or key in result:
            raise ValueError('wrong day, empty or duplicate source business key')
        result[key] = payload
    return result


def reconcile(endpoint,day,existing,candidate):
    old,new = keyed(endpoint,existing,day),keyed(endpoint,candidate,day)
    common = sorted(old.keys()&new.keys())
    changes = [dict(key=list(key),field=f,existing=old[key][f],candidate=new[key][f])
        for key in common for f in REQUIRED_COLUMNS[endpoint] if old[key][f]!=new[key][f]]
    return dict(endpoint=endpoint,date=day,existing_rows=len(old),candidate_rows=len(new),
        common_keys=len(common),added_keys=[list(k) for k in sorted(new.keys()-old.keys())],
        removed_keys=[list(k) for k in sorted(old.keys()-new.keys())],changes=changes,
        changed_fields=dict(Counter(x['field'] for x in changes)),
        existing_semantic_hash=digest([old[k] for k in sorted(old)]),
        candidate_semantic_hash=digest([new[k] for k in sorted(new)]),
        common_semantic_hash_equal=digest([old[k] for k in common])==digest([new[k] for k in common]),
        semantic_hash_is_not_original_csv_hash=True,
        status='blocked_field_or_key_conflict' if changes or old.keys()-new.keys() else 'semantic_reconciliation_pass')


def lineage(endpoint,day,rows,runs,partitions):
    counts = Counter(str(r.get('ingest_run_id','')) for r in rows)
    issues = []
    for row in rows:
        if row.get('source_endpoint')!=endpoint or not re.fullmatch('[0-9a-f]{64}',str(row.get('source_row_hash',''))):
            issues.append(dict(reason='invalid_endpoint_or_stored_hash',symbol=row.get('ts_code')))
    for run_id,count in sorted(counts.items()):
        run = runs.get(run_id,{})
        parts = [p for p in partitions if str(p.get('run_id'))==run_id and p.get('trade_date')==day
                 and p.get('source_endpoint')==endpoint]
        if (run.get('source_endpoint')!=endpoint or run.get('status')!='published'
                or not run.get('start_date','99999999')<=day<=run.get('end_date','')
                or not parts or any(p.get('status')!='published' or p.get('hit_source_limit') is not False
                    or p.get('raw_row_count')!=p.get('validated_row_count') for p in parts)
                or sum(p.get('validated_row_count',0) for p in parts)!=count):
            issues.append(dict(reason='run_partition_chain_inconsistent',run_id=run_id,rows=count))
    return dict(date=day,endpoint=endpoint,rows=len(rows),run_count=len(counts),issues=issues,
        chain_status='blocked' if issues else 'stored_chain_consistent',
        original_source_hash_recomputed=False,
        caveat='stored hash syntax and batch chain only; database numeric casts lose original CSV representation')
