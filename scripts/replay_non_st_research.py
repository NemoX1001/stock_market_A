"""Offline full-window replay of research_non_st_universe_v1; no returns."""
import argparse
import json
from collections import Counter
from pathlib import Path

import pandas as pd

import m6_daily_signal as m6
import s2_7_daily_signal as bc1
from historical_identity_replay import LINES, compare, sha, write_json
from kpl_concept_research import stock_event_day
from research_non_st_universe import CONTRACT_PATH, classify, contract, dependency_calendar, filter_context
from source_coverage_sensitivity import build_lines,csv_frame,difference,event_identities,export
from three_line_history import audit_history


def read(path):
    return json.loads(path.read_text())


def verify_evidence(folder):
    checks = read(folder/'checksums.json')
    for relative,digest in checks.items():
        path = (folder/relative).resolve()
        if not path.is_relative_to(folder.resolve()) or not path.is_file() or sha(path)!=digest:
            raise ValueError('evidence file missing, escaped or checksum changed')
    meta = read(folder/'metadata.json')
    if meta['contract_sha256']!=sha(CONTRACT_PATH) or read(folder/'contract.json')!=contract():
        raise ValueError('contract does not match frozen evidence')
    for relative,digest in meta['code_sha256'].items():
        if sha(m6.PROJECT_ROOT/relative)!=digest:
            raise ValueError('capture dependency code changed')
    return meta,checks


def boundary_frame(frame):
    """Distances only, never ranking/selection or performance optimization."""
    columns = ['trade_date','ts_code','excluded','exclude_reasons','is_a1','is_bc1','is_signal',
               'theme_leader','one_word_t_open','market_state','overheat']
    out = frame[columns].copy()
    out['seal_margin'] = frame.limit_amount_ratio-frame.seal_med
    out['diffusion_margin'] = frame.max_u_member_count-3
    out['early_time_hhmmss_margin'] = m6.SEL_F4_FIRST_TIME_MEDIAN-frame.ll_first_time
    out['bc1_share_margin'] = frame.theme_lead_share_delta-bc1.B_SHARE_THRESHOLD
    out['bc1_imbalance_margin'] = -frame.lg_imb
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence',type=Path,required=True)
    parser.add_argument('--historical-baseline',type=Path,required=True)
    parser.add_argument('--archive',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--policy',choices=['v1','v2'],default='v1')
    args = parser.parse_args()
    if not args.output.resolve().is_relative_to(m6.PROJECT_ROOT/'reports'):
        parser.error('research artifacts must be isolated under reports')
    meta,input_hashes = verify_evidence(args.evidence)
    active_definition = contract()
    active_contract_path = CONTRACT_PATH
    resolve_events = event_identities
    if args.policy=='v2':
        from research_identity_display_v2 import (
            CONTRACT_PATH as v2_path,definition,event_identities as v2_identities,
        )
        active_definition,active_contract_path,resolve_events = definition(),v2_path,v2_identities
    days = meta['signal_days']
    previous = dependency_calendar(read(args.evidence/'calendar.json'),days)
    if previous!=meta['previous']:
        raise ValueError('dependency calendar changed')
    dependencies = sorted(set(days)|set(previous.values()))
    if dependencies!=meta['dependency_dates']:
        raise ValueError('dependency dates mismatch')
    args.output.mkdir(parents=True,exist_ok=False)
    events = pd.DataFrame(read(args.evidence/'normalized_events.json'))
    if sorted(set(events.trade_date))!=dependencies:
        raise ValueError('missing normalized dependency day')
    history = read(args.evidence/'name_history.json')
    identities = resolve_events(events,history)
    snapshots = {d:read(args.evidence/f'st_{d}.json') for d in dependencies
                 if (args.evidence/f'st_{d}.json').exists()}
    decision = classify(events,snapshots,identities)
    decision['policy_id'] = active_definition['policy_id']
    decision['display_comparisons'] = [dict(date=d,symbol=c,**i['display_comparison'])
        for (d,c),i in identities.items() if 'display_comparison' in i]
    write_json(args.output/'scope_audit.json',decision)
    raw = {d:pd.DataFrame(read(args.evidence/f'kpl_{d}.json')) for d in dependencies}
    concepts = {d:pd.DataFrame(read(args.evidence/f'concepts_{d}.json')) for d in dependencies}
    closure_issues = list(meta['errors'])
    normalized_keys = set(zip(events.trade_date,events.ts_code))
    for day in dependencies:
        for label,frame in [('raw',raw[day]),('concepts',concepts[day])]:
            if frame.empty or not frame.trade_date.eq(day).all():
                closure_issues.append(dict(date=day,reason=f'incomplete or wrong-date {label}'))
        stock_day = stock_event_day(raw[day])
        contributors = stock_day[stock_day.has_u|stock_day.has_d|stock_day.has_z]
        extra = set(zip(contributors.trade_date,contributors.ts_code))-normalized_keys
        if extra:
            closure_issues.append(dict(date=day,reason='unclassified KPL context contributors',keys=sorted(extra)))
        if concepts[day].duplicated(['trade_date','ts_code','con_code']).any():
            closure_issues.append(dict(date=day,reason='duplicate concept membership'))
    summary = dict(policy_id=active_definition['policy_id'],signal_days=days,previous=previous,
        status='blocked',returns_computed=False,production_writes=0,
        historical_availability='unverified reconstruction',scope_status=decision['status'],
        closure_issues=closure_issues,comparisons=[],archival_comparisons=[],
        verification='shared frozen calculations; saved schema/hash/semantics checks; not an independent second algorithm',
        evidence_checksums=input_hashes,contract_sha256=sha(active_contract_path),
        capture_contract_sha256=sha(CONTRACT_PATH),active_definition=active_definition)
    if closure_issues or decision['issues']:
        summary['scope_issues']=decision['issues']
        write_json(args.output/'summary.json',summary)
        print('NON_ST_BLOCKED',len(closure_issues),'closure issues',len(decision['issues']),'scope issues')
        return
    filtered,filtered_raw,filtered_concepts = filter_context(events,raw,concepts,decision)
    basic = pd.DataFrame(read(args.evidence/'stock_basic.json')).set_index('ts_code')
    originals = {}
    for day in days:
        data = read(args.evidence/f'features_{day}.json')
        prices = pd.DataFrame(read(args.evidence/f'prices_{day}.json'))
        day_ids = {c:identities[(day,c)] for c in data['codes']}
        shared = (prices,basic,data['positions'],day_ids,day,previous[day],
                  data['index_pct'],data['market_value'],data['imbalance'])
        inclusive,metrics,concept_metrics = build_lines(events,raw,concepts,*shared)
        non_st,non_st_metrics,non_st_concept_metrics = build_lines(
            filtered,filtered_raw,filtered_concepts,*shared)
        for version,frames in [('inclusive',concept_metrics),('non_st',non_st_concept_metrics)]:
            dest = args.output/'concept_metrics'/version
            dest.mkdir(parents=True,exist_ok=True)
            for d,f in frames.items():
                f.to_csv(dest/f'{d}.csv',index=False)
        summary.setdefault('days',[]).append(dict(date=day,inclusive_metrics=metrics,non_st_metrics=non_st_metrics))
        for version,frame in [('inclusive',inclusive['s27']),('non_st',non_st['s27'])]:
            dest = args.output/'boundaries'/version
            dest.mkdir(parents=True,exist_ok=True)
            boundary_frame(frame).to_csv(dest/f'{day}.csv',index=False)
        for folder,_,_ in LINES:
            before_path = args.output/'inclusive'/folder/'signals'/f'T_{day}.csv'
            after_path = args.output/'non_st'/folder/'signals'/f'T_{day}.csv'
            export(inclusive[folder],folder,before_path,preview=True)
            export(non_st[folder],folder,after_path,preview=True)
            before,after = csv_frame(before_path),csv_frame(after_path)
            changes = difference(before,after)
            changes.update(date=day,line=folder)
            summary['comparisons'].append(changes)
            before.loc[changes['removed_candidates']].to_csv(after_path.parent/f'excluded_st_{day}.csv')
            for label,base_dir in [('archive',args.archive),('historical_identity',args.historical_baseline)]:
                original = base_dir/folder/'signals'/f'T_{day}.csv'
                if not original.exists():
                    if label=='archive':
                        raise ValueError('complete archived baseline required')
                    continue
                originals[str(original)] = sha(original)
                copied = args.output/'baseline_inputs'/label/folder/'signals'/original.name
                copied.parent.mkdir(parents=True,exist_ok=True)
                copied.write_bytes(original.read_bytes())
                archived = csv_frame(original)
                common = archived.index.intersection(before.index)
                changed = compare(archived.loc[common].drop(columns=['preview']),
                                  before.loc[common].drop(columns=['preview']))
                added = sorted(set(before.index)-set(archived.index))
                removed = sorted(set(archived.index)-set(before.index))
                if label=='historical_identity' and (changed or added or removed):
                    raise ValueError(f'historical baseline reproduction changed {folder} {day}')
                summary['archival_comparisons'].append(dict(date=day,line=folder,label=label,
                    added_candidates=added,removed_candidates=removed,changes=changed,
                    note='archive differences are not attributed solely to universe policy'))
            print('NON_ST_REPLAY',day,folder,'excluded',len(changes['removed_candidates']),
                  'signals',changes['selected_before'],'->',changes['selected_after'],flush=True)
    summary['strict_audits'] = {version:audit_history(args.output/version,days)[0]
                               for version in ('inclusive','non_st')}
    if any(len(x['blockers'])!=len(days)*len(LINES) for x in summary['strict_audits'].values()):
        raise ValueError('research preview unexpectedly admitted by strict history gate')
    if any(sha(Path(p))!=digest for p,digest in originals.items()):
        raise ValueError('original baseline changed')
    verify_evidence(args.evidence)
    summary.update(status='full_declared_window_validated_preview_only',
        originals_unchanged=True,original_sha256=originals,
        scope_counts=dict(Counter(x['scope'] for x in decision['audit'])))
    summary['code_sha256'] = {str(p.relative_to(m6.PROJECT_ROOT)):sha(p) for p in
        [*sorted((m6.PROJECT_ROOT/'scripts').glob('*.py')),
         *sorted((m6.PROJECT_ROOT/'schemas').glob('*.json'))]}
    write_json(args.output/'summary.json',summary)
    write_json(args.output/'checksums.json',{str(p.relative_to(args.output)):sha(p)
        for p in sorted(args.output.rglob('*')) if p.is_file()})
    print('NON_ST_DONE',summary['status'],flush=True)


if __name__=='__main__':
    main()
