"""Build an offline, reviewable catalog gap package; never a publication plan."""
from pathlib import Path
import csv,json,shutil,subprocess,sys
import pandas as pd
from capture_factor_snapshot import read,write,sha,seal,verify
from research_catalog_closeout import closeout
from research_catalog_coverage import validated
ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'reports/catalog_scope_closeout_20261101'
PARENT=ROOT/'reports/catalog_coverage_20261027_v2'
DAYS=['20260817','20260824']
FIELDS=['ts_code','name','con_name','con_code','trade_date','desc','hot_num']
def main():
    if (OUT/'frozen').exists():raise ValueError('new offline package required')
    for folder in [PARENT,OUT/'capture',OUT/'replayed_queries']:verify(folder)
    capture_plan=read(OUT/'capture_plan.json')
    if sha(PARENT/'checksums.json')!=capture_plan['parent_manifest_sha256']:raise ValueError('prior evidence changed')
    codes=['scripts/build_catalog_closeout.py','scripts/research_catalog_closeout.py',
        'tests/test_catalog_closeout.py','scripts/research_catalog_coverage.py',
        'scripts/research_expanded_integrity.py','scripts/capture_catalog_closeout.py',
        'scripts/prepare_kpl_concept_cons_publication.py']
    source_files=[OUT/'capture_plan.json',OUT/'capture/checksums.json',OUT/'replayed_queries/checksums.json',
        PARENT/'checksums.json',PARENT/'frozen/database_targets.json']
    source_files += [OUT/'capture'/(day+'.json') for day in DAYS]
    frozen=OUT/'frozen';frozen.mkdir()
    plan=dict(policy_id='bounded_catalog_closeout_no_publication',dates=DAYS,
        code_sha256={p:sha(ROOT/p) for p in codes},
        source_sha256={str(p.relative_to(ROOT)):sha(p) for p in source_files},
        protected_tracked_sha256=capture_plan['protected_tracked_sha256'],
        python=sys.version.split()[0],pandas=pd.__version__,
        whole_market_catalog_certified=False,publication_ready=False,production_writes=0,new_api_requests=0)
    for p in codes:
        dest=frozen/'execution_code'/p;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(ROOT/p,dest)
    write(frozen/'plan.json',plan);seal(frozen)
    def require():
        for p,h in {**plan['code_sha256'],**plan['source_sha256'],**plan['protected_tracked_sha256']}.items():
            if sha(ROOT/p)!=h:raise ValueError('dependency or protected file changed: '+p)
    require();results=[];files=[]
    old_targets=read(PARENT/'frozen/database_targets.json')
    for day in DAYS:
        for name in [day+'.json']:
            if (OUT/'replayed_queries'/name).read_bytes()!=(PARENT/'replay'/name).read_bytes():
                raise ValueError('replayed query output differs')
        reviewed=read(OUT/'replayed_queries'/(day+'.json'))
        current=read(OUT/'capture'/(day+'.json'));candidate=reviewed['candidate_rows']
        if validated(current,day)!=validated(old_targets[day],day):raise ValueError('target business state changed since prior review')
        result=closeout(day,current,candidate,reviewed['summary'])
        if result!=closeout(day,current[::-1],candidate[::-1],reviewed['summary']):
            raise ValueError('order-sensitive closeout')
        folder=OUT/'staged'/day;folder.mkdir(parents=True)
        full=validated(candidate,day)
        for label,rows in [('candidate_partition',[full[k] for k in sorted(full)]),('missing_memberships',result['addition_rows'])]:
            path=folder/(label+'.csv')
            with path.open('w',newline='',encoding='utf-8') as stream:
                writer=csv.DictWriter(stream,fieldnames=FIELDS,lineterminator='\n');writer.writeheader();writer.writerows(rows)
            files.append(dict(path=str(path.relative_to(OUT)),sha256=sha(path),rows=len(rows),
                meaning='business fields only; not original raw CSV or executable publication input'))
        write(folder/'review_plan.json',dict(status='review_only_not_formal_publication_plan',
            current_rows=result['current_rows'],candidate_rows=result['candidate_rows'],
            missing_membership_keys=result['missing_membership_keys'],
            current_semantic_sha256=result['current_semantic_sha256'],
            candidate_semantic_sha256=result['candidate_semantic_sha256'],
            original_rows_backup_required=True,compare_current_before_apply_required=True,
            metadata_and_partition_consistency_required=True,
            operation='none' if not result['missing_membership_keys'] else 'review atomic replacement of full partition with fresh run provenance',
            requires_partial_target_publication_workflow=bool(result['missing_membership_keys']),
            current_formal_preparer_supports_this_nonempty_target=False if result['missing_membership_keys'] else None,
            whole_market_catalog_certified=False,historical_availability_verified=False,
            executable=False,publication_ready=False,production_writes=0))
        results.append(result)
    if [r['missing_membership_keys'] for r in results]!=[0,2046] or len(results[1]['missing_concept_codes'])!=44:
        raise ValueError('unexpected current target delta')
    write(OUT/'partition_closeouts.json',results);write(OUT/'staged_files.json',files)
    require()
    write(OUT/'offline_package_validation.json',dict(target_days=2,original_replayed_query_count=544,
        replayed_business_outputs_equal=True,current_business_snapshots_equal_20261027=True,
        missing_membership_keys=2046,missing_concept_codes=44,
        candidate_gap_has_no_field_conflicts_or_removed_keys=True,order_invariant=True,
        original_target_rows_unchanged=True,protected_tracked_files_unchanged=True,
        whole_market_catalog_certified=False,publication_ready=False,production_writes=0,new_api_requests=0))
    print('CATALOG_PACKAGE_READY',[(r['date'],r['current_rows'],r['candidate_rows'],r['missing_membership_keys']) for r in results],flush=True)
if __name__=='__main__':main()
