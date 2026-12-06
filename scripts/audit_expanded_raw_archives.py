"""Offline exact CSV row-hash reconciliation for frozen DB event snapshots."""
import argparse
import csv
import gzip
import hashlib
import json
from pathlib import Path

import m6_daily_signal as m6
from historical_identity_replay import sha,write_json
from probe_limit_event_sources import KEY_COLUMNS,REQUIRED_COLUMNS
from replay_non_st_research import read
from research_expanded_integrity import keyed,reconcile
from verify_expanded_repair_candidates import verify_manifest


def original_csv_hash(endpoint,row):
    payload=[row[f] for f in REQUIRED_COLUMNS[endpoint]]
    if any(not isinstance(v,str) for v in payload):
        raise ValueError('original CSV values must remain strings')
    return hashlib.sha256(json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def verify_archive(endpoint,day,file):
    meta_path=file.with_name(day+'.json')
    meta=read(meta_path)
    if (meta.get('source_endpoint')!=endpoint or meta.get('trade_date')!=day
            or meta.get('file')!=file.name or meta.get('file_sha256')!=sha(file)):
        raise ValueError('archive metadata/file checksum mismatch')
    manifest_path=file.parent.parent/'manifest.json'
    manifest=read(manifest_path)
    summary_path=file.parent.parent/'summary.csv'
    if (manifest.get('source_endpoint')!=endpoint or manifest.get('status')!='complete'
            or manifest.get('summary_sha256')!=sha(summary_path)):
        raise ValueError('archive manifest/summary mismatch')
    with summary_path.open(encoding='utf-8',newline='') as stream:
        matches=[r for r in csv.DictReader(stream) if r['trade_date']==day]
    if len(matches)!=1 or matches[0]['file_sha256']!=sha(file):
        raise ValueError('archive not linked to manifest summary')
    with gzip.open(file,'rt',encoding='utf-8',newline='') as stream:
        rows=list(csv.DictReader(stream))
    keyed(endpoint,rows,day)
    if (len(rows)!=meta['rows'] or len(rows)!=int(matches[0]['rows'])
            or any(original_csv_hash(endpoint,r)!=r.get('source_row_hash') for r in rows)):
        raise ValueError('original CSV row hash/count mismatch')
    return rows,{str(p):sha(p) for p in [file,meta_path,manifest_path,summary_path]}


def match_database_rows(endpoint,day,database,archive):
    keys=KEY_COLUMNS[endpoint]
    raw={tuple(r[f] for f in keys):r for r in archive}
    existing={tuple(r[f] for f in keys):r for r in database}
    semantic=reconcile(endpoint,day,database,archive)
    return (set(raw)==set(existing) and semantic['common_semantic_hash_equal']
            and all(existing[k]['source_row_hash']==raw[k]['source_row_hash'] for k in existing))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--evidence',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    if a.output.exists() or not a.output.resolve().is_relative_to(m6.PROJECT_ROOT/'reports'):
        p.error('new isolated output required')
    verify_manifest(a.evidence)
    capture=read(a.evidence/'summary.json')
    runs={r['run_id']:r for label in ['production','supplemental']
          for r in read(a.evidence/(label+'_runs.json'))}
    a.output.mkdir(parents=True)
    archive_index={}
    for file in sorted((m6.PROJECT_ROOT/'reports').rglob('*.csv.gz')):
        if file.parent.name=='partitions':
            for endpoint in REQUIRED_COLUMNS:
                if file.parent.parent.name.startswith(endpoint+'_backfill_dry_run_'):
                    archive_index.setdefault((endpoint,file.name[:8]),[]).append(file)
    plan_index={}
    for file in sorted((m6.PROJECT_ROOT/'reports').rglob('*publication_plan_*.json')):
        plan=read(file)
        if plan.get('publication_run_id'):
            plan_index.setdefault(plan['publication_run_id'],[]).append(file)
    result=dict(production_writes=0,rows_merged=False,signals_generated=False,returns_computed=False,
        evidence_manifest_sha256=sha(a.evidence/'checksums.json'),checks=[],archive_hashes={},issues=[])
    for file in sorted((a.evidence/'raw').glob('*.json')):
        endpoint,day=file.stem.rsplit('_',1)
        rows=read(file)
        item=dict(date=day,endpoint=endpoint,database_rows=len(rows),matching_archives=[],
                  original_source_hash_recomputed=False,db_anchored_publication_plan=False,candidates=[])
        if not rows:
            item['status']='no_existing_rows_to_reconcile'
            result['checks'].append(item)
            continue
        archives=archive_index.get((endpoint,day),[])
        for archive in archives:
            candidate=dict(path=str(archive),status='not_verified')
            try:
                raw,hashes=verify_archive(endpoint,day,archive)
                result['archive_hashes'].update(hashes)
                if match_database_rows(endpoint,day,rows,raw):
                    candidate['status']='exact_csv_hash_and_semantics_match'
                    item['matching_archives'].append(str(archive))
                else:
                    candidate['status']='different_snapshot_not_selected'
            except Exception as exc:
                candidate.update(status='archive_validation_failed',error=type(exc).__name__)
            item['candidates'].append(candidate)
        item['original_source_hash_recomputed']=bool(item['matching_archives'])
        run_ids=sorted({r['ingest_run_id'] for r in rows})
        plan_checks=[]
        for run_id in run_ids:
            paths=plan_index.get(run_id,[])
            anchored=[]
            for plan_file in paths:
                plan=read(plan_file)
                run=runs.get(run_id,{})
                params=run.get('source_parameters',{})
                if (params.get('plan_sha256')!=sha(plan_file) or plan.get('publication_run_id')!=run_id
                        or plan.get('status')!='validated' or plan.get('dry_run_manifest_sha256')!=params.get('dry_run_manifest_sha256')):
                    continue
                # Historical worktrees may be archived/relocated. Resolve by verified
                # content hash inside reports, never by following an arbitrary old path.
                manifests=[Path(f).parent.parent/'manifest.json' for f in item['matching_archives']]
                matched=[m for m in manifests if sha(m)==plan['dry_run_manifest_sha256']]
                if matched:
                    anchored.append(str(plan_file))
                    result['archive_hashes'][str(plan_file)]=sha(plan_file)
            plan_checks.append(dict(run_id=run_id,db_anchored_plans=anchored))
        item['plan_checks']=plan_checks
        item['db_anchored_publication_plan']=all(x['db_anchored_plans'] for x in plan_checks)
        item['status']=('exact_raw_hash_and_db_plan_verified' if item['original_source_hash_recomputed']
            and item['db_anchored_publication_plan'] else 'exact_raw_hash_verified_chain_unresolved'
            if item['original_source_hash_recomputed'] else 'original_raw_hash_unresolved')
        if item['status']!='exact_raw_hash_and_db_plan_verified':
            result['issues'].append(dict(date=day,endpoint=endpoint,reason=item['status']))
        result['checks'].append(item)
    result.update(status='archive_audit_complete_not_full_replay_approval',
        nonempty_snapshots=sum(x['database_rows']>0 for x in result['checks']),
        exact_hash_snapshots=sum(x['original_source_hash_recomputed'] for x in result['checks']),
        db_plan_anchored_snapshots=sum(x['db_anchored_publication_plan'] for x in result['checks']),
        lineage_issues_retained=capture['lineage_issues'],catalog_reviews_retained=capture['catalog_reviews_retained'],
        code_sha256={str(Path(__file__).relative_to(m6.PROJECT_ROOT)):sha(Path(__file__))})
    verify_manifest(a.evidence)
    if any(sha(Path(f))!=h for f,h in result['archive_hashes'].items()):
        raise ValueError('raw archives changed during audit')
    write_json(a.output/'summary.json',result)
    write_json(a.output/'checksums.json',{'summary.json':sha(a.output/'summary.json')})
    print('EXACT_RAW_AUDIT',result['nonempty_snapshots'],'nonempty;',result['exact_hash_snapshots'],
          'exact;',result['db_plan_anchored_snapshots'],'anchored;',len(result['issues']),'unresolved',flush=True)


if __name__=='__main__':
    main()
