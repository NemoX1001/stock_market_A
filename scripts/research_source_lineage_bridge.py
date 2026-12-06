"""Explicit provenance checks for published batches and research-only imports."""
import hashlib,json,re
from datetime import datetime
import pandas as pd
from probe_limit_event_sources import KEY_COLUMNS,REQUIRED_COLUMNS,KPL_TAGS
from research_expanded_integrity import keyed
from backfill_kpl_list_dry_run import normalize_source_frame,source_row_hash

def exact_rows(endpoint,day,run_id,source,observations):
    """Source must contain the archived text values, never DB numeric reformatting."""
    if not source or not observations:raise ValueError("nonempty source and observations required")
    expected=keyed(endpoint,source,day)
    source_index={tuple(r[k] for k in KEY_COLUMNS[endpoint]):r for r in source}
    hashes={}
    for key,row in source_index.items():
        payload=[row[f] for f in REQUIRED_COLUMNS[endpoint]]
        if any(not isinstance(v,str) for v in payload):raise ValueError('source representation is not text')
        hashes[key]=hashlib.sha256(json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
        if row.get('source_row_hash')!=hashes[key]:raise ValueError('source row hash mismatch')
    for label,rows in observations.items():
        if keyed(endpoint,rows,day)!=expected:raise ValueError('business facts differ: '+label)
        for row in rows:
            key=tuple(row[k] for k in KEY_COLUMNS[endpoint])
            if row.get('source_endpoint')!=endpoint or row.get('ingest_run_id')!=run_id:
                raise ValueError('wrong endpoint or run: '+label)
            if row.get('source_row_hash')!=hashes[key]:raise ValueError('stored row hash differs: '+label)
    return dict(rows=len(source),business_keys_and_values_equal=True,source_row_hashes_equal=True,
                observations=sorted(observations))

def formal_metadata(day,run_id,count,run,part,plan,receipt,meta,hashes):
    if not isinstance(count,int) or isinstance(count,bool) or count<1 or any(
        not re.fullmatch("[0-9a-f]{64}",str(hashes.get(k,""))) for k in ("archive","manifest","summary","plan")):
        raise ValueError("invalid count or digest")
    require=[
        meta.get("source_endpoint")=="limit_list_d",meta.get("trade_date")==day,
        meta.get("rows")==count,meta.get("file_sha256")==hashes["archive"],
        run.get('run_id')==run_id,run.get('source_endpoint')=='limit_list_d',
        run.get('status')=='published',run.get('start_date')==day==run.get('end_date'),
        run.get('git_dirty') is False,run.get('written_row_count')==count,
        run.get('published_partition_count')==1,run.get('failed_partition_count')==0,
        part.get('run_id')==run_id,part.get('trade_date')==day,
        part.get('source_endpoint')=='limit_list_d',part.get('status')=='published',
        part.get('hit_source_limit') is False,part.get('raw_row_count')==count,
        part.get('validated_row_count')==count,
        part.get('partition_sha256')==hashes['archive'],
        part.get('request_parameters_sha256')==meta.get('request_parameters_sha256'),
        plan.get('publication_run_id')==run_id,plan.get('target_database')=='stock_db',
        plan.get('status')=='validated',plan.get('raw_rows')==count,
        plan.get('start_date')==day==plan.get('end_date'),plan.get('git_dirty') is False,
        plan.get('publication_git_commit')==run.get('code_commit'),
        plan.get('dry_run_manifest_sha256')==hashes['manifest']==run.get('manifest_sha256'),
        plan.get('dry_run_summary_sha256')==hashes['summary'],
        plan.get('script_sha256',{}).get('scripts/publish_limit_list_d.py')==run.get('script_sha256'),
        receipt.get('publication_run_id')==run_id,receipt.get('status')=='published',
        receipt.get('target_database')=='stock_db',receipt.get('raw_rows')==count,
        receipt.get('transaction_committed') is True,receipt.get('plan_sha256')==hashes['plan'],
        receipt.get('dry_run_manifest_sha256')==hashes['manifest']]
    params=run.get('source_parameters',{})
    require.extend(params.get(k)==hashes[v] for k,v in [
        ('plan_sha256','plan'),('dry_run_manifest_sha256','manifest'),('dry_run_summary_sha256','summary')])
    if not all(require):raise ValueError('formal metadata chain mismatch')
    return dict(origin='published_stock_db_batch',formal_publication_verified=True,
        strict_snapshot_registry_local=False,upstream_registry_database='stock_db')

def research_import(day,run_id,payloads,observations,progress,captured_at):
    if len(payloads)!=len(KPL_TAGS):raise ValueError('five tagged responses required')
    frames=[]
    for tag,payload in zip(KPL_TAGS,payloads):
        rows=payload.get('data')
        if not isinstance(rows,list) or len(rows)>=8000:raise ValueError('invalid or capped response')
        if any(r.get('trade_date')!=day or r.get('tag')!=tag for r in rows):
            raise ValueError('wrong response date/tag')
        if rows:frames.append(pd.DataFrame(rows))
    if not frames:raise ValueError('empty research import')
    source=normalize_source_frame(pd.concat(frames,ignore_index=True))
    source['source_row_hash']=source.apply(source_row_hash,axis=1)
    records=source.to_dict('records')
    imports=[r for r in progress.get('imports',[]) if r.get('date')==day]
    if progress.get('database')!='stock_research_20261021_1008_1009' or imports!=[dict(date=day,rows=len(records))]:
        raise ValueError('research import receipt mismatch')
    result=exact_rows('kpl_list',day,run_id,records,observations)
    stamp=datetime.fromisoformat(captured_at)
    if stamp.tzinfo is None:raise ValueError("capture timezone required")
    for rows in observations.values():
        for row in rows:
            if (datetime.fromisoformat(row['fetched_at'])!=stamp or row.get('available_at') is not None
                or row.get('availability_quality')!='unknown' or row.get('history_quality')!='availability_unknown'):
                raise ValueError('research availability metadata mismatch')
    return dict(**result,origin='retrospective_research_import',formal_publication_verified=False,
        raw_response_reconstruction_verified=True,original_csv_archive_claimed=False,
        historical_availability_verified=False)
