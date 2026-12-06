"""Accept saved native outputs without repeating historical computations."""
from pathlib import Path
import csv,difflib,hashlib,json,shutil,sys
import numpy as np
import pandas as pd
import replay_native_strategy_factors as core
from capture_factor_snapshot import read,write,sha,verify,seal,new_output
import m6_daily_signal as m,s2_6_daily_signal as a,s2_7_daily_signal as b
from verify_m6_daily_signal import check_signal_semantics
ROOT=Path(__file__).resolve().parents[1]
RUN=ROOT/'reports/concept_production_20261101'
REF=ROOT/'reports/concept_full_window_20261030_v3'
OUT=ROOT/'reports/concept_production_acceptance_20261101_v2'
EXPECTED='3a227c0684e7fffc8d07a0e49a5e0a2e7297b41d17036b53832260845b7d56ed'

def main():
    core.install_guards()
    old=read(ROOT/'backups/concept_production_20261030/baseline.json')
    protected={p:sha(ROOT/p) for p in old}
    plan=read(RUN/'plan.json')
    runtime=dict(python=sys.version.split()[0],pandas=pd.__version__,numpy=np.__version__)
    if runtime!=plan['runtime_versions']:raise ValueError('runtime differs')
    allowed='scripts/verify_concept_production.py'
    for p,digest in plan['code_sha256'].items():
        if sha(RUN/'execution_code'/p)!=digest:raise ValueError('frozen execution code changed')
        if p!=allowed and sha(ROOT/p)!=digest:raise ValueError('active production dependency changed: '+p)
    for p,digest in plan['source_refs'].items():
        if sha(ROOT/p)!=digest:raise ValueError('frozen source changed: '+p)
    if sha(REF/'checksums.json')!=EXPECTED:raise ValueError('reference changed')
    verify(REF)
    rules=read(RUN/'concept_rule_checks.json')
    if {r['variant'] for r in rules}!={'original','reverse','shuffle_0','shuffle_1','shuffle_2'}:
        raise ValueError('incomplete concept checks')
    if len(rules)!=5 or not all(r['equal'] and r['metric_days']==44 and r['lead_days']==43 for r in rules):
        raise ValueError('failed concept checks')
    intended={'scripts/kpl_concept_research.py','scripts/s2_7_daily_signal.py',
        'scripts/verify_m6_daily_signal.py','schemas/kpl_concept_research_v1.json','tests/test_kpl_concept_research_dry_run.py'}
    changed=[p for p,digest in old.items() if p not in intended and sha(ROOT/p)!=digest]
    expected_changed={'m6/daily_log.csv','s26/trades.csv','s27/daily_log.csv','s26/daily_log.csv'}
    if set(changed)!=expected_changed:raise ValueError('unreviewed old baseline difference')
    reconciled=[]
    for p in changed:
        modified=(ROOT/p).stat().st_mtime
        if modified>= (RUN/'plan.json').stat().st_mtime:raise ValueError('change does not predate run')
        reconciled.append(dict(path=p,old_20261030_sha256=old[p],current_sha256=sha(ROOT/p),
            mtime_epoch=modified,predates_run_plan=True,preserved=True))
    # Retain the failed guard verdict and seal the computation artifacts; never turn it into a successful original run.
    verify(RUN);run_manifest=sha(RUN/'checksums.json')
    new_output(OUT)
    shutil.copyfile(Path(__file__),OUT/'validator.py')
    old_code=(RUN/'execution_code'/allowed).read_text();new_code=(ROOT/allowed).read_text()
    (OUT/'validator_baseline_fix.diff').write_text(''.join(difflib.unified_diff(old_code.splitlines(True),
        new_code.splitlines(True),fromfile='frozen_verifier',tofile='current_verifier')))
    write(OUT/'reconciled_old_baseline.json',reconciled)
    exports=[];logs=0
    files=sorted((RUN/'replay').rglob('T_*.csv'))
    references=sorted((REF/'replay/original').rglob('T_*.csv'))
    if len(files)!=387 or {p.relative_to(RUN/'replay') for p in files}!={p.relative_to(REF/'replay/original') for p in references}:
        raise ValueError('incomplete output set')
    numeric=['price_pct_60','max_board_height','ll_first_time','limit_amount_ratio','seal_med','theme_lead_share_delta','lg_imb']
    for path in files:
        relative=path.relative_to(RUN/'replay');line=str(relative.parent)
        if path.read_bytes()!=(REF/'replay/original'/relative).read_bytes():raise ValueError('CSV differs '+str(relative))
        with path.open(newline='') as stream:
            reader=csv.DictReader(stream);columns=reader.fieldnames;rows=list(reader)
        for row in rows:
            token='|'.join(row[c] for c in columns if c!='row_hash')
            if hashlib.sha256(token.encode()).hexdigest()!=row['row_hash']:raise ValueError('invalid row hash')
        strategy,selection=line.split('/');module={'m6':m,'s26':a,'s27':b}[strategy]
        frame=pd.DataFrame(rows)
        for column in module.BOOL_COLUMNS:
            if not set(frame[column])<={'0','1'}:raise ValueError('invalid Boolean')
            frame[column]=frame[column].eq('1')
        for column in numeric:
            if column in frame:frame[column]=pd.to_numeric(frame[column],errors='coerce')
        core.validate_native(frame,strategy,selection,(m,a,b))
        if strategy=='m6':check_signal_semantics(frame,selection)
        exports.append(dict(path=str(relative),rows=len(rows),sha256=sha(path),equal=True))
    for path in (RUN/'replay').rglob('daily_log.json'):
        if read(path)!=read(REF/'replay/original'/path.relative_to(RUN/'replay')):raise ValueError('log differs')
        logs+=1
    if logs!=9:raise ValueError('incomplete logs')
    tests=read(ROOT/'backups/concept_production_20261030/tests_20261101.json')
    log=ROOT/'backups/concept_production_20261030/tests_20261101.log'
    if tests['exit_code']!=0 or 'Ran 111 tests' not in log.read_text():raise ValueError('tests failed')
    shutil.copyfile(log,OUT/'tests_111_passed.log')
    if protected!={p:sha(ROOT/p) for p in old}:raise ValueError('live files changed during final acceptance')
    verify(RUN);verify(REF)
    if core.TRANSPORT_ATTEMPTS:raise ValueError('transport attempted')
    write(OUT/'export_checks.json',exports)
    write(OUT/'validation.json',dict(status='production_patch_accepted_saved_output_recheck',
        signal_days=43,lines=9,csv_files=387,candidate_rows=sum(r['rows'] for r in exports),
        csv_bytes_equal=True,daily_logs_equal=True,daily_logs=logs,row_hashes_and_native_semantics_valid=True,
        concept_rule_order_variants=5,concept_metric_days=44,lead_audit_days_per_variant=43,
        unit_tests_passed=111,code_matches_frozen_execution_except_guard_baseline_fix=True,
        source_refs_unchanged=True,reference_manifest_sha256=EXPECTED,
        saved_run_manifest_sha256=run_manifest,reference_unchanged=True,protected_live_files_unchanged_during_final_recheck=True,
        old_baseline_csv_differences_preserved=4,api_requests=0,database_connections=0,live_data_writes=0,
        native_cli_executed=False,strict_project_admission=False,returns_computed=False,
        runtime_versions=runtime,active_verifier_sha256=sha(ROOT/allowed),validator_sha256=sha(Path(__file__))))
    seal(OUT)
    print('FINAL_ACCEPTANCE_OK',len(exports),sum(r['rows'] for r in exports),flush=True)
if __name__=='__main__':main()
