"""Verify staged candidates and a hypothetical presence overlay, never merge."""
import argparse
from copy import deepcopy
from pathlib import Path

import pandas as pd

import m6_daily_signal as m6
from historical_identity_replay import sha,write_json
from probe_limit_event_sources import KEY_COLUMNS,KPL_TAGS,LIMIT_TYPES,validate_partition
from replay_non_st_research import read
from research_concept_determinism import prepare_concepts
from research_non_st_universe import validate_st_snapshot
from research_window_coverage import assess


def verify_manifest(folder):
    checks = read(folder/'checksums.json')
    for name,value in checks.items():
        p = (folder/name).resolve()
        if not p.is_relative_to(folder.resolve()) or sha(p)!=value:
            raise ValueError('staged artifact checksum mismatch')
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--preflight',type=Path,required=True)
    parser.add_argument('--repairs',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    if not args.output.resolve().is_relative_to(m6.PROJECT_ROOT/'reports') or args.output.exists():
        parser.error('a new isolated report directory is required')
    verify_manifest(args.preflight)
    verify_manifest(args.repairs)
    args.output.mkdir(parents=True)
    base = read(args.preflight/'effective_counts.json')
    overlay = deepcopy(base)
    capture = read(args.repairs/'summary.json')
    plan = read(args.preflight/'plan.json')
    checks,issues = [],[]
    for target in capture['targets']:
        endpoint,day = target['endpoint'],target['date']
        item = dict(date=day,table=target['table'],status='unresolved')
        if target['status']!='captured_not_merged':
            item['reason']='capture unresolved'
            issues.append(item)
            checks.append(item)
            continue
        p = args.repairs/target['path']
        if sha(p)!=target['sha256']:
            raise ValueError('target changed')
        frame = validate_partition(pd.DataFrame(read(p)),endpoint=endpoint,trade_date=day,allow_empty=False)
        if len(frame)!=target['rows']:
            raise ValueError('target count mismatch')
        folder = p.parent
        if endpoint!='kpl_concept_cons':
            expected = KPL_TAGS if endpoint=='kpl_list' else LIMIT_TYPES
            field = 'tag' if endpoint=='kpl_list' else 'limit'
            receipt = read(folder/'partitions.json')
            if [r['partition'] for r in receipt]!=list(expected):
                raise ValueError('missing source partition receipt')
            combined = []
            for i,part in enumerate(expected):
                rows = pd.DataFrame(read(folder/f'partition_{i}.json'))
                if not rows.empty and not rows[field].eq(part).all():
                    raise ValueError('partition response disagrees with requested filter')
                if len(rows)!=receipt[i]['rows'] or receipt[i]['capped']:
                    raise ValueError('partition capped or inconsistent')
                combined.extend(read(folder/f'partition_{i}.json'))
            if combined!=read(p):
                raise ValueError('combined source does not match partition evidence')
        else:
            prepare_concepts(frame[['trade_date','ts_code','name','con_code','hot_num']])
            pages = read(folder/'pages.json')
            if not pages or not pages[-1]['complete'] or sum(r['rows'] for r in pages)!=len(frame):
                raise ValueError('pagination evidence incomplete')
            key_check = target['key_comparison']
            if key_check['database_keys_not_in_capture'] or not key_check['row_count_matches_preflight']:
                item['reason']='historical key conflict or preflight state changed'
                issues.append(item)
                checks.append(item)
                continue
        row = dict(rows=len(frame),unique_keys=len(frame.drop_duplicates(KEY_COLUMNS[endpoint])),
                   source_database='hypothetical_staged_candidate_not_merged')
        if endpoint=='kpl_concept_cons':
            row['concepts']=int(frame.ts_code.nunique())
        overlay[target['table']][day]=row
        item.update(status='candidate_partition_checks_pass',rows=len(frame),
                    caveat='not identity/source-conflict/catalog completeness certification')
        checks.append(item)
    st = []
    for day in plan['dependency_dates']:
        p = args.repairs/'st_snapshots'/f'{day}.json'
        value = read(p)
        valid = validate_st_snapshot(day,value)
        st.append(dict(date=day,rows=len(valid),sha256=sha(p)))
    result = assess(plan,overlay,read(args.preflight/'index_counts.json'))
    result.update(overlay_is_hypothetical=True,rows_merged=False,production_writes=0,
        this_workflow_did_not_modify_database=True,candidate_checks=checks,st_snapshots=st,
        candidate_issues=issues,signals_generated=False,
        pending=['field-level comparison on overlapping keys','historical names for full event universe',
                 'normalized non-ST source agreement','two anomalous daily concept catalogs need review',
                 'full-window deterministic preview and boundary checks'])
    write_json(args.output/'hypothetical_overlay_counts.json',overlay)
    write_json(args.output/'summary.json',result)
    write_json(args.output/'checksums.json',{p.name:sha(p) for p in sorted(args.output.glob('*.json'))})
    print('STAGED_VERIFY',len(checks),'targets',len(issues),'candidate issues',
          len(result['missing']),'hypothetical missing',len(result['review']),'catalog reviews',flush=True)


if __name__=='__main__':
    main()
