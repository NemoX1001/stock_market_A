"""Atomic replacement of one partially populated KPL concept partition.

Old runs and partition receipts remain append-only history. Only target-day raw
rows move to a new run. Rollback removes that run and restores the exact raw
snapshot, including timestamps and provenance.
"""
from __future__ import annotations
import csv,gzip,hashlib,io,json,re,uuid
from datetime import datetime,timezone
from decimal import Decimal
from pathlib import Path
import pandas as pd
from sqlalchemy import text
from backfill_kpl_concept_cons_dry_run import SOURCE_FIELDS,normalize_source_frame,source_row_hash
from kpl_concept_cons_publication import atomic_write_json,sha256,git_state,require_clean_git,validate_database_name
from publish_kpl_concept_cons import _copy_partitions,_load_partition_metadata,_validate_staging,_insert_publication,LOCK_NAME
from concept_publication_inputs import validated,digest,verify_manifest
from runtime import PROJECT_ROOT,validate_trade_date

RAW='raw_kpl_concept_cons';PART='limit_event_partitions';RUN='limit_event_ingest_runs'
TABLES=(RAW,PART,RUN);SCRIPT='scripts/kpl_concept_partition_workflow.py'
ASSETS=(SCRIPT,'scripts/manage_kpl_concept_partition.py','scripts/publish_kpl_concept_cons.py',
 'scripts/kpl_concept_cons_publication.py','scripts/backfill_kpl_concept_cons_dry_run.py',
 'scripts/concept_publication_inputs.py',
 'scripts/probe_limit_event_sources.py','scripts/git_repro.py','scripts/runtime.py')

def plain(value):
    def convert(x):
        if isinstance(x,datetime):return x.astimezone(timezone.utc).isoformat()
        if isinstance(x,(uuid.UUID,Decimal)):return str(x)
        raise TypeError(type(x).__name__)
    return json.loads(json.dumps(value,default=convert,allow_nan=False))
def fingerprint(value):return hashlib.sha256(json.dumps(plain(value),sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
def assets():return {p:sha256(PROJECT_ROOT/p) for p in ASSETS}
def rows(conn,sql,params):return plain([dict(r) for r in conn.execute(text(sql),params).mappings()])
def table_name(table,namespace=None):
    if table not in TABLES or (namespace is not None and not re.fullmatch(r'public|pg_temp_\d+',namespace)):
        raise ValueError('invalid relation')
    return ('"'+namespace+'".' if namespace else '')+'"'+table+'"'
def context(conn,*,read_only=False):
    if read_only:conn.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
    conn.execute(text("SET LOCAL TIME ZONE 'UTC'"))
    conn.execute(text("SET LOCAL lock_timeout='10s'"))
    conn.execute(text("SET LOCAL statement_timeout='60s'"))
def snapshot(conn,day,namespace=None):
    validate_trade_date(day)
    relations={}
    for table in TABLES:
        name=table_name(table,namespace)
        record=conn.execute(text("SELECT c.oid::bigint,n.nspname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.oid=to_regclass(:name)"),dict(name=name)).one_or_none()
        if record is None:raise ValueError('missing publication relation')
        relations[table]=dict(oid=int(record[0]),namespace=record[1])
    raw=rows(conn,'SELECT * FROM '+table_name(RAW,namespace)+' WHERE trade_date=:day ORDER BY ts_code,con_code',dict(day=day))
    parts=rows(conn,'SELECT * FROM '+table_name(PART,namespace)+" WHERE source_endpoint='kpl_concept_cons' AND trade_date=:day ORDER BY run_id,partition_key,partition_id",dict(day=day))
    ids=sorted({r['ingest_run_id'] for r in raw}|{r['run_id'] for r in parts})
    runs=rows(conn,'SELECT * FROM '+table_name(RUN,namespace)+' WHERE run_id::text=ANY(:ids) ORDER BY run_id',dict(ids=ids)) if ids else []
    return dict(relations=relations,raw=raw,partitions=parts,runs=runs)
def business_hash(day,raw):
    values=validated(raw,day)
    return digest([values[k] for k in sorted(values)])
def check_superset(day,before,candidate):
    a,b=validated(before,day),validated(candidate,day)
    if not a or len(b)<=len(a) or not set(a)<set(b):raise ValueError('replacement must strictly extend a nonempty target')
    if any(a[k]!=b[k] for k in a):raise ValueError('replacement changes an existing business value')
    return len(b)-len(a)
def check_active_chain(day,state):
    run_map={r['run_id']:r for r in state['runs']}
    for run_id in {r['ingest_run_id'] for r in state['raw']}:
        run=run_map.get(run_id,{})
        parts=[p for p in state['partitions'] if p['run_id']==run_id]
        count=sum(r['ingest_run_id']==run_id for r in state['raw'])
        if (run.get('source_endpoint')!='kpl_concept_cons' or run.get('status')!='published'
            or not run.get('start_date','99999999')<=day<=run.get('end_date','')
            or not parts or sum(p['validated_row_count'] for p in parts)!=count
            or any(p['status']!='published' or p['hit_source_limit'] is not False for p in parts)):
            raise ValueError('active target provenance is inconsistent')
def assert_snapshot(actual,expected):
    if fingerprint(actual)!=fingerprint(expected):raise ValueError('target snapshot changed')
def write_bundle(review_root,day,dest):
    review_root=review_root.resolve();verify_manifest(review_root)
    checked=json.loads((review_root/'replayed_queries'/ (day+'.json')).read_text())
    candidate=checked['candidate_rows'];indexed=validated(candidate,day)
    signature=digest([indexed[k] for k in sorted(indexed)])
    proof=checked['summary']
    if (proof['issues'] or not proof['date_query_bookends_equal'] or proof['whole_market_catalog_certified'] is not False
        or len(proof['modes'])!=4 or any(v['semantic_sha256']!=signature for v in proof['modes'].values())):
        raise ValueError('reviewed bounded query proof differs')
    with (review_root/'staged'/day/'candidate_partition.csv').open(newline='') as stream:staged=list(csv.DictReader(stream))
    if validated(staged,day)!=indexed:raise ValueError('reviewed candidate CSV differs')
    frame=normalize_source_frame(pd.DataFrame([indexed[k] for k in sorted(indexed)]))
    frame['source_row_hash']=frame.apply(source_row_hash,axis=1)
    folder=dest/'partitions';folder.mkdir(parents=True)
    path=folder/(day+'.csv.gz')
    with path.open('wb') as target:
        with gzip.GzipFile(fileobj=target,mode='wb',filename='',mtime=0) as compressed:
            with io.TextIOWrapper(compressed,encoding='utf-8',newline='') as stream:
                frame.to_csv(stream,index=False,lineterminator='\n')
    parent=review_root.parent/'catalog_coverage_20261027_v2'
    verify_manifest(parent)
    capture_plan=json.loads((review_root/'capture_plan.json').read_text())
    if sha256(parent/'checksums.json')!=capture_plan['parent_manifest_sha256']:raise ValueError('upstream source manifest changed')
    journal=json.loads((parent/'capture/journal.json').read_text())
    fetched=max(r['finished_at'] for r in journal['attempts'] if r['status']=='success')
    item=dict(trade_date=day,file=path.name,file_sha256=sha256(path),rows=len(frame),
        request_parameters_sha256=fingerprint(dict(day=day,source_review_sha256=sha256(review_root/'checksums.json'))),
        empty=False,fetched_at=fetched)
    manifest=dict(mode='reviewed_bounded_catalog_candidate',source_review=str(review_root),
        source_review_manifest_sha256=sha256(review_root/'checksums.json'),day=day,rows=len(frame),
        source_fields=SOURCE_FIELDS,candidate_semantic_sha256=signature,partition=item,
        new_api_requests=0,whole_market_catalog_certified=False,historical_availability_verified=False)
    atomic_write_json(dest/'manifest.json',manifest)
    atomic_write_json(dest/'summary.json',dict(rows=len(frame),day=day,candidate_semantic_sha256=signature))
    return manifest,frame[SOURCE_FIELDS].to_dict('records')
def read_bundle(plan):
    path=Path(plan['run_dir']);manifest=json.loads((path/'manifest.json').read_text())
    if sha256(path/'manifest.json')!=plan['dry_run_manifest_sha256'] or sha256(path/'summary.json')!=plan['dry_run_summary_sha256']:
        raise ValueError('candidate bundle changed')
    review=Path(manifest['source_review']);verify_manifest(review)
    if sha256(review/'checksums.json')!=manifest['source_review_manifest_sha256'] or manifest['source_review_manifest_sha256']!=plan['source_review_manifest_sha256']:
        raise ValueError('review provenance changed')
    reviewed=json.loads((review/'replayed_queries'/(plan['start_date']+'.json')).read_text())
    if business_hash(plan['start_date'],reviewed['candidate_rows'])!=manifest['candidate_semantic_sha256']:
        raise ValueError('candidate is not the reviewed source dataset')
    item=manifest['partition'];data=(path/'partitions'/item['file']).resolve()
    if not data.is_relative_to((path/'partitions').resolve()):raise ValueError('candidate path escapes bundle')
    if item['trade_date']!=plan['start_date'] or sha256(data)!=item['file_sha256']:raise ValueError('candidate partition changed')
    with gzip.open(data,'rt',encoding='utf-8',newline='') as stream:
        reader=csv.DictReader(stream)
        if reader.fieldnames!=SOURCE_FIELDS+['source_row_hash']:raise ValueError('candidate column contract differs')
        source=list(reader)
    for row in source:
        if source_row_hash(pd.Series(row))!=row['source_row_hash']:raise ValueError('candidate row hash differs')
    if len(source)!=plan['raw_rows'] or business_hash(plan['start_date'],source)!=manifest['candidate_semantic_sha256']:
        raise ValueError('candidate scope differs')
    return manifest,source
def prepare(conn,*,database,day,review_root,output):
    validate_database_name(database);validate_trade_date(day)
    if conn.execute(text('SELECT current_database()')).scalar_one()!=database:raise ValueError('wrong plan database')
    if output.exists():raise ValueError('new plan directory required')
    before=snapshot(conn,day);check_active_chain(day,before)
    output.mkdir(parents=True);bundle,source=write_bundle(review_root,day,output/'bundle')
    added=check_superset(day,before['raw'],source)
    before_path=output/'before.json';atomic_write_json(before_path,before)
    commit,dirty=git_state()
    plan=dict(schema_version=1,mode='kpl_concept_partial_partition_plan',
        status='draft_dirty_code' if dirty else 'validated',publication_ready=not dirty,
        target_database=database,publication_run_id=str(uuid.uuid4()),publication_git_commit=commit,
        git_dirty=dirty,script_sha256=assets(),start_date=day,end_date=day,trade_dates=1,
        raw_rows=len(source),unique_keys=len(source),empty_partition_count=0,
        previous_rows=len(before['raw']),added_membership_rows=added,
        before_file=str(before_path.resolve()),before_file_sha256=sha256(before_path),
        before_snapshot_sha256=fingerprint(before),run_dir=str((output/'bundle').resolve()),
        dry_run_manifest_sha256=sha256(output/'bundle/manifest.json'),
        dry_run_summary_sha256=sha256(output/'bundle/summary.json'),dry_run_git_commit=commit,
        session_request_count=0,partition_request_count=0,
        source_review_manifest_sha256=bundle['source_review_manifest_sha256'],
        whole_market_catalog_certified=False,historical_availability_verified=False)
    atomic_write_json(output/'plan.json',plan);return plan
def read_plan(path,*,for_write=False):
    plan=json.loads(path.read_text())
    if plan.get('mode')!='kpl_concept_partial_partition_plan' or plan.get('schema_version')!=1:
        raise ValueError('unsupported partial-partition plan')
    validate_database_name(plan['target_database']);validate_trade_date(plan['start_date'])
    if plan['start_date']!=plan['end_date'] or plan['trade_dates']!=1:raise ValueError('one exact date required')
    if plan.get('whole_market_catalog_certified') is not False or plan.get('historical_availability_verified') is not False:
        raise ValueError('unsupported completeness/availability claim')
    if assets()!=plan['script_sha256']:raise ValueError('publication code changed')
    before_path=Path(plan['before_file'])
    if sha256(before_path)!=plan['before_file_sha256']:raise ValueError('before snapshot file changed')
    before=json.loads(before_path.read_text())
    if fingerprint(before)!=plan['before_snapshot_sha256']:raise ValueError('before snapshot changed')
    manifest,source=read_bundle(plan);check_active_chain(plan['start_date'],before)
    added=check_superset(plan['start_date'],before['raw'],source)
    if added!=plan['added_membership_rows'] or len(before['raw'])!=plan['previous_rows']:raise ValueError('planned delta differs')
    if for_write:
        if plan['publication_ready'] is not True or plan['git_dirty'] is not False or plan['status']!='validated':
            raise ValueError('publication requires a plan prepared from clean committed code')
        require_clean_git(plan['publication_git_commit'])
    return plan
def backup(conn,plan_path,output):
    plan=read_plan(plan_path)
    if conn.execute(text('SELECT current_database()')).scalar_one()!=plan['target_database']:raise ValueError('wrong backup database')
    state=snapshot(conn,plan['start_date'])
    before=json.loads(Path(plan['before_file']).read_text());assert_snapshot(state,before)
    if output.exists():raise ValueError('new backup directory required')
    output.mkdir(parents=True);data=output/'snapshot.json';atomic_write_json(data,state)
    manifest=dict(mode='kpl_concept_partial_partition_backup',database=plan['target_database'],
        plan_sha256=sha256(plan_path),publication_run_id=plan['publication_run_id'],
        day=plan['start_date'],snapshot_file=data.name,snapshot_file_sha256=sha256(data),
        snapshot_sha256=fingerprint(state),row_counts={k:len(state[k]) for k in ['raw','partitions','runs']},
        restore_mode='remove_new_run_and_restore_exact_old_raw_rows; retain_old_control_history')
    atomic_write_json(output/'manifest.json',manifest);return manifest
def read_backup(path,plan_path,plan):
    meta=json.loads(path.read_text())
    if meta.get('day')!=plan['start_date'] or meta.get('mode')!='kpl_concept_partial_partition_backup' or meta.get('plan_sha256')!=sha256(plan_path) or meta.get('database')!=plan['target_database'] or meta.get('publication_run_id')!=plan['publication_run_id']:
        raise ValueError('backup identity differs')
    file=(path.parent/meta['snapshot_file']).resolve()
    if not file.is_relative_to(path.parent.resolve()) or sha256(file)!=meta['snapshot_file_sha256']:raise ValueError('backup file changed')
    state=json.loads(file.read_text())
    if fingerprint(state)!=meta['snapshot_sha256'] or fingerprint(state)!=plan['before_snapshot_sha256']:
        raise ValueError('backup does not exactly match plan')
    if meta['row_counts']!={k:len(state[k]) for k in ['raw','partitions','runs']}:raise ValueError('backup counts differ')
    return state
def lock(conn):
    conn.execute(text('SELECT pg_advisory_xact_lock(hashtext(:name))'),dict(name=LOCK_NAME))
    conn.execute(text('LOCK TABLE raw_kpl_concept_cons,limit_event_partitions,limit_event_ingest_runs IN SHARE ROW EXCLUSIVE MODE'))
def verify_published(conn,plan,receipt):
    if receipt.get('mode')!='kpl_concept_partial_partition_receipt' or receipt.get('status') not in ['published','commit_prepared']:
        raise ValueError('published or recoverable commit receipt required')
    if receipt.get('target_database')!=plan['target_database'] or receipt.get('publication_run_id')!=plan['publication_run_id']:
        raise ValueError('receipt target differs')
    if conn.execute(text('SELECT current_database()')).scalar_one()!=plan['target_database']:raise ValueError('wrong verification database')
    manifest,source=read_bundle(plan);current=snapshot(conn,plan['start_date'])
    if fingerprint(current)!=receipt['after_snapshot_sha256']:raise ValueError('published snapshot changed')
    if business_hash(plan['start_date'],current['raw'])!=manifest['candidate_semantic_sha256']:
        raise ValueError('published business values differ')
    check_active_chain(plan['start_date'],current)
    expected={(r['trade_date'],r['ts_code'],r['con_code']):r for r in source}
    if any(r['source_row_hash']!=expected[(r['trade_date'],r['ts_code'],r['con_code'])]['source_row_hash'] for r in current['raw']):
        raise ValueError('stored source row hash differs from normalized candidate')
    if any(datetime.fromisoformat(r['fetched_at'])!=datetime.fromisoformat(manifest['partition']['fetched_at']) for r in current['raw']):
        raise ValueError('source fetched timestamp differs')
    run_id=plan['publication_run_id']
    if any(r['ingest_run_id']!=run_id or r['source_endpoint']!='kpl_concept_cons' or r['available_at'] is not None
        or r['availability_quality']!='unknown' or r['history_quality']!='documented_history' for r in current['raw']):
        raise ValueError('published raw provenance differs')
    new_parts=[r for r in current['partitions'] if r['run_id']==run_id]
    new_runs=[r for r in current['runs'] if r['run_id']==run_id]
    if len(new_parts)!=1 or len(new_runs)!=1 or new_parts[0]['partition_sha256']!=manifest['partition']['file_sha256']:
        raise ValueError('new control rows differ')
    run=new_runs[0];part=new_parts[0]
    if (run['source_endpoint']!='kpl_concept_cons' or run['status']!='published'
        or run['written_row_count']!=plan['raw_rows'] or run['published_partition_count']!=1
        or run['empty_partition_count']!=0 or run['manifest_sha256']!=plan['dry_run_manifest_sha256']
        or run['script_sha256']!=plan['script_sha256'][SCRIPT]
        or run['source_parameters'].get('plan_sha256')!=receipt['plan_sha256']
        or run['source_parameters'].get('backup_manifest_sha256')!=receipt['backup_manifest_sha256']
        or part['request_parameters_sha256']!=manifest['partition']['request_parameters_sha256']):
        raise ValueError('published run/partition metadata differs')
    original=json.loads(Path(plan['before_file']).read_text())
    if fingerprint([r for r in current['partitions'] if r['run_id']!=run_id])!=fingerprint(original['partitions']) or fingerprint([r for r in current['runs'] if r['run_id']!=run_id])!=fingerprint(original['runs']):
        raise ValueError('old control history changed')
    return current
def publish(conn,plan_path,backup_path,*,fault=None):
    plan=read_plan(plan_path);before=read_backup(backup_path,plan_path,plan)
    if conn.execute(text('SELECT current_database()')).scalar_one()!=plan['target_database']:raise ValueError('wrong publication database')
    manifest,source=read_bundle(plan);run_id=plan['publication_run_id']
    with conn.begin_nested():
        lock(conn);assert_snapshot(snapshot(conn,plan['start_date']),before)
        if conn.execute(text('SELECT 1 FROM limit_event_ingest_runs WHERE run_id=CAST(:id AS uuid)'),dict(id=run_id)).first():
            raise ValueError('new run ID already exists')
        conn.execute(text('DELETE FROM raw_kpl_concept_cons WHERE trade_date=:day'),dict(day=plan['start_date']))
        if fault:fault('after_delete')
        cursor=conn.connection.cursor()
        try:
            _copy_partitions(cursor,Path(plan['run_dir']),[manifest['partition']])
            _load_partition_metadata(cursor,run_id,[manifest['partition']])
            _validate_staging(conn,plan['raw_rows'],1,0)
            _insert_publication(conn,plan=plan,plan_sha=sha256(plan_path),backup_sha=sha256(backup_path),
                partitions=[manifest['partition']],publisher_script=SCRIPT,
                source_parameters_extra=dict(provenance_kind='reviewed_bounded_catalog_replacement',
                    source_review_manifest_sha256=plan['source_review_manifest_sha256'],
                    supersedes_raw_run_ids=sorted({r['ingest_run_id'] for r in before['raw']}),
                    before_snapshot_sha256=plan['before_snapshot_sha256']),
                quality_summary_extra=dict(whole_market_catalog_certified=False,historical_availability_verified=False))
        finally:cursor.close()
        previous=before['partitions']
        prior_hash=previous[0]['partition_sha256'] if len(previous)==1 else None
        conn.execute(text('UPDATE limit_event_partitions SET previous_partition_sha256=:hash WHERE run_id=CAST(:id AS uuid)'),dict(hash=prior_hash,id=run_id))
        if fault:fault('after_insert')
        after=snapshot(conn,plan['start_date'])
        receipt=dict(mode='kpl_concept_partial_partition_receipt',status='commit_prepared',
            target_database=plan['target_database'],publication_run_id=run_id,plan_file=str(plan_path.resolve()),
            plan_sha256=sha256(plan_path),backup_manifest=str(backup_path.resolve()),
            backup_manifest_sha256=sha256(backup_path),previous_rows=plan['previous_rows'],raw_rows=plan['raw_rows'],
            added_membership_rows=plan['added_membership_rows'],after_snapshot_sha256=fingerprint(after),
            before_snapshot_sha256=fingerprint(before),transaction_committed=False)
        verify_published(conn,plan,receipt)
        conn.execute(text('DROP TABLE pg_temp.kpl_concept_stage,pg_temp.kpl_concept_partition_stage'))
    return receipt
def restore_raw(conn,raw):
    if not raw:return
    columns=list(raw[0])
    if any(set(r)!=set(columns) for r in raw) or any(not re.fullmatch(r'[a-z_]+',c) for c in columns):raise ValueError('invalid backup columns')
    expected=[r[0] for r in conn.execute(text("SELECT a.attname FROM pg_attribute a WHERE a.attrelid='raw_kpl_concept_cons'::regclass AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum"))]
    if set(columns)!=set(expected):raise ValueError('raw schema changed since backup')
    sql='INSERT INTO raw_kpl_concept_cons ('+','.join('"'+c+'"' for c in columns)+') VALUES ('+','.join(':'+c for c in columns)+')'
    conn.execute(text(sql),raw)
def rollback(conn,plan_path,backup_path,receipt,*,fault=None):
    plan=read_plan(plan_path);before=read_backup(backup_path,plan_path,plan)
    if receipt.get('plan_sha256')!=sha256(plan_path) or receipt.get('backup_manifest_sha256')!=sha256(backup_path):
        raise ValueError('receipt artifact binding differs')
    with conn.begin_nested():
        lock(conn);verify_published(conn,plan,receipt)
        run_id=plan['publication_run_id']
        counts=[conn.execute(text(sql),dict(id=run_id)).scalar_one() for sql in [
            'SELECT count(*) FROM raw_kpl_concept_cons WHERE ingest_run_id=CAST(:id AS uuid)',
            'SELECT count(*) FROM limit_event_partitions WHERE run_id=CAST(:id AS uuid)']]
        if counts!=[plan['raw_rows'],1]:raise ValueError('new batch has rows outside the planned partition')
        conn.execute(text('DELETE FROM raw_kpl_concept_cons WHERE ingest_run_id=CAST(:id AS uuid)'),dict(id=run_id))
        conn.execute(text('DELETE FROM limit_event_partitions WHERE run_id=CAST(:id AS uuid)'),dict(id=run_id))
        conn.execute(text('DELETE FROM limit_event_ingest_runs WHERE run_id=CAST(:id AS uuid)'),dict(id=run_id))
        if fault:fault('after_rollback_delete')
        restore_raw(conn,before['raw'])
        assert_snapshot(snapshot(conn,plan['start_date']),before)
    return dict(mode='kpl_concept_partial_partition_rollback_receipt',status='commit_prepared',
        publication_run_id=run_id,target_database=plan['target_database'],
        restored_snapshot_sha256=fingerprint(before),transaction_committed=False)
