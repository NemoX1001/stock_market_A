"""Read-only current catalog targets; no API or publication."""
from pathlib import Path
from datetime import datetime,timezone
import subprocess
from sqlalchemy import text
from limit_list_d_publication import engine_for_database
from capture_factor_snapshot import read,write,sha,seal,verify
from capture_expanded_integrity import json_rows
ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'reports/catalog_scope_closeout_20261101'
PARENT=ROOT/'reports/catalog_coverage_20261027_v2'
DAYS=['20260817','20260824']
SQL='SELECT * FROM raw_kpl_concept_cons WHERE trade_date=ANY(:days) ORDER BY trade_date,ts_code,con_code'
def main():
    if OUT.exists():raise ValueError('new output required')
    verify(PARENT);OUT.mkdir()
    files=subprocess.check_output(['git','diff','--name-only'],text=True).splitlines()
    protected={p:sha(ROOT/p) for p in files}
    write(OUT/'capture_plan.json',dict(created_at=datetime.now(timezone.utc).isoformat(),
        database='stock_db',days=DAYS,sql=SQL,parent_manifest_sha256=sha(PARENT/'checksums.json'),
        script_sha256=sha(Path(__file__)),protected_tracked_sha256=protected,production_writes=0,new_api_requests=0))
    capture=OUT/'capture';capture.mkdir();engine=engine_for_database('stock_db')
    try:
        with engine.connect() as conn:
            conn.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
            conn.execute(text("SET LOCAL statement_timeout='30s'"))
            identity=conn.execute(text("SELECT current_database(),current_setting('transaction_read_only'),txid_current_snapshot()::text")).one()
            if identity[0]!='stock_db' or identity[1]!='on':raise ValueError('wrong identity/read-only state')
            rows=json_rows(conn.execute(text(SQL),dict(days=DAYS)))
            for day in DAYS:
                selected=[r for r in rows if r['trade_date']==day]
                write(capture/(day+'.json'),selected);print('CATALOG_TARGET',day,len(selected),flush=True)
            write(capture/'summary.json',dict(database=identity[0],read_only=True,snapshot=identity[2],rows=len(rows),
                production_writes=0,new_api_requests=0))
            conn.rollback()
    finally:engine.dispose()
    if protected!={p:sha(ROOT/p) for p in files}:raise ValueError('protected files changed')
    seal(capture)
if __name__=='__main__':main()
