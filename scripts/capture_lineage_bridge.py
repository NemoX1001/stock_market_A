"""Bounded read-only lineage metadata capture for two historical sessions."""
from pathlib import Path
from datetime import datetime,timezone
import json,hashlib,subprocess,sys
from sqlalchemy import text
from limit_list_d_publication import engine_for_database
from capture_expanded_integrity import json_rows
from capture_factor_snapshot import write,seal,sha
ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'reports/source_lineage_20261101_v3'
IDS=['ff1fe656-b549-4080-acc1-dc3b257eea1d','c3654523-6d12-4525-8f09-45e0486650bc','adc650db-a20e-4fd3-b0b8-605c3b55bdb1','a810534d-fcc8-4436-92bd-a3702e66d43a']
DATABASES=['stock_db','stock_research_20261021_1008_1009']
RUN_SQL="""SELECT run_id::text,run_mode,source_endpoint,status,start_date,end_date,
 code_commit,git_dirty,script_sha256,manifest_sha256,
 jsonb_build_object('plan_sha256',source_parameters->>'plan_sha256',
 'dry_run_manifest_sha256',source_parameters->>'dry_run_manifest_sha256',
 'dry_run_summary_sha256',source_parameters->>'dry_run_summary_sha256',
 'dry_run_git_commit',source_parameters->>'dry_run_git_commit') AS source_parameters,
 quality_summary,request_count,received_row_count,written_row_count,
 published_partition_count,empty_partition_count,failed_partition_count,
 started_at,completed_at,created_at
 FROM limit_event_ingest_runs WHERE run_id::text=ANY(:ids) ORDER BY run_id"""
PART_SQL='SELECT * FROM limit_event_partitions WHERE run_id::text=ANY(:ids) ORDER BY run_id,trade_date,partition_key'

def main():
    if OUT.exists():raise ValueError('new isolated directory required')
    OUT.mkdir();capture=OUT/'capture';capture.mkdir()
    tracked=subprocess.check_output(['git','diff','--name-only'],text=True).splitlines()
    protected={p:sha(ROOT/p) for p in tracked}
    refs=['reports/expanded_integrity_20261023/evidence_final/checksums.json',
        'reports/expanded_integrity_20261023/raw_archive_verified/checksums.json',
        'reports/research_admission_20261101/checksums.json']
    write(OUT/'plan.json',dict(created_at=datetime.now(timezone.utc).isoformat(),
        databases=DATABASES,run_ids=IDS,dates=['20261008','20261009'],
        source_sha256={p:sha(ROOT/p) for p in refs},protected_tracked_sha256=protected,
        code_sha256=sha(Path(__file__)),queries=dict(runs=RUN_SQL,partitions=PART_SQL),
        scope='metadata and current source rows for explicit run IDs; no API and no writes'))
    snapshots=[]
    for database in DATABASES:
        engine=engine_for_database(database)
        try:
            with engine.connect() as conn:
                conn.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
                conn.execute(text("SET LOCAL statement_timeout='30s'"))
                identity=conn.execute(text("SELECT current_database(),current_user,current_setting('transaction_read_only'),txid_current_snapshot()::text")).one()
                if identity[0]!=database or identity[2]!='on':raise ValueError('unexpected database/read-only identity')
                present=conn.execute(text("SELECT to_regclass('limit_event_ingest_runs') IS NOT NULL AND to_regclass('limit_event_partitions') IS NOT NULL")).scalar_one()
                info=dict(database=database,read_only=True,snapshot=identity[3],lineage_tables_present=bool(present),queries=[])
                for label,sql in [('runs',RUN_SQL),('partitions',PART_SQL)]:
                    rows=json_rows(conn.execute(text(sql),dict(ids=IDS))) if present else []
                    path=capture/(database+'_'+label+'.json');write(path,rows)
                    info['queries'].append(dict(kind=label,rows=len(rows),sha256=sha(path)))
                for endpoint in ['limit_list_d','kpl_list']:
                    sql='SELECT * FROM raw_'+endpoint+' WHERE ingest_run_id::text=ANY(:ids) ORDER BY trade_date,ts_code'+',source_row_hash'
                    rows=json_rows(conn.execute(text(sql),dict(ids=IDS)))
                    path=capture/(database+'_'+endpoint+'.json');write(path,rows)
                    info['queries'].append(dict(kind=endpoint,rows=len(rows),sql=sql,sha256=sha(path)))
                conn.rollback();snapshots.append(info)
                print('CAPTURE',database,[(x['kind'],x['rows']) for x in info['queries']],flush=True)
        except Exception as exc:
            write(OUT/'capture_failure.json',dict(database=database,error_class=type(exc).__name__,
                production_writes=0,exception_text_omitted=True))
            raise RuntimeError('read-only lineage capture failed: '+type(exc).__name__) from None
        finally:engine.dispose()
    if protected!={p:sha(ROOT/p) for p in tracked}:raise ValueError('tracked files changed during capture')
    write(capture/'summary.json',dict(snapshots=snapshots,production_writes=0,api_requests=0))
    seal(capture)
    print('CAPTURE_DONE',flush=True)
if __name__=='__main__':main()
