"""Offline case explanations; no policy changes, database access or gate clearance."""
import argparse
from collections import Counter
from pathlib import Path

import m6_daily_signal as m6
from historical_identity_replay import sha,write_json
from replay_non_st_research import read
from research_case_diagnosis import price_facts,event_diagnosis,name_diagnosis
from research_expanded_integrity import reconcile
from verify_expanded_repair_candidates import verify_manifest
from capture_expanded_case_evidence import build_queries


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ['previous','repairs','capture','primary','output']:
        p.add_argument('--'+name,type=Path,required=True)
    a=p.parse_args()
    if a.output.exists() or not a.output.resolve().is_relative_to(m6.PROJECT_ROOT/'reports'):
        p.error('new isolated output directory required')
    for folder in [a.previous,a.repairs,a.capture]:
        verify_manifest(folder)
    plan=read(a.capture/'plan.json')
    old_scope=read(a.previous/'identity_final/scope_audit.json')
    if (plan['previous_manifest_sha256']!=sha(a.previous/'checksums.json') or plan['cases']!=old_scope['issues']
            or plan['queries']!=build_queries(old_scope['issues'])):
        raise ValueError('captured case plan changed')
    receipts=read(a.capture/'summary.json')['receipts']
    if (len(receipts)!=len(plan['queries']) or any(r['status']!='captured' or r['query_index']!=i
            or r['endpoint']!=plan['queries'][i]['endpoint'] or r['params']!=plan['queries'][i]['params']
            or r['purpose']!=plan['queries'][i]['purpose'] for i,r in enumerate(receipts))):
        raise ValueError('missing or unexpected evidence receipt')
    for r in receipts:
        if sha(a.capture/r['path'])!=r['sha256']:
            raise ValueError('response changed')
    def observations(endpoint,code=None,day=None,purpose=None):
        selected=[r for r in receipts if r['endpoint']==endpoint and
            (code is None or r['params'].get('ts_code')==code) and
            (day is None or r['params'].get('trade_date')==day) and
            (purpose is None or r['purpose']==purpose)]
        return [row for r in selected for row in read(a.capture/r['path'])]
    old_events={(r['trade_date'],r['ts_code']):r for r in read(a.previous/'evidence_final/normalized_events.json')}
    primary=read(a.primary)
    reviews={(r['date'],r['symbol']):r for r in primary['reviews']}
    name_keys={(r['date'],r['symbol']) for r in plan['cases'] if 'identity_unknown_or_conflict' in r['reasons']}
    if len(reviews)!=7 or set(reviews)!=name_keys or primary['policy_changes_applied'] is not False:
        raise ValueError('manual primary review scope changed')
    repairs={(r['date'],r['endpoint']):r for r in read(a.repairs/'summary.json')['targets']}
    result=dict(status='twelve_case_diagnosis_complete_gate_unchanged',cases=[],
        production_writes=0,rows_merged=False,signals_generated=False,returns_computed=False,
        policy_changes_applied=False,blockers_cleared=0,
        evidence_sha256=dict(previous_manifest=sha(a.previous/'checksums.json'),
            capture_manifest=sha(a.capture/'checksums.json'),primary_review=sha(a.primary),
            repairs_manifest=sha(a.repairs/'checksums.json')),
        interpretation='manual source review plus reproducible price/source facts; not exchange-tick validation or policy approval')
    for issue in plan['cases']:
        day,code=issue['date'],issue['symbol']
        event=old_events[(day,code)]
        kpl=observations('kpl_list',code,day,'case')
        limits=observations('limit_list_d',code,day,'case')
        daily=observations('daily',code,day,'case')
        bands=observations('stk_limit',code,day,'case')
        prices=price_facts(daily,bands,day,code)
        item=dict(date=day,symbol=code,original_reasons=issue['reasons'],price_facts=prices,
            observed_kpl_tags=sorted({r['tag'] for r in kpl}),observed_limit_types=sorted({r['limit'] for r in limits}),
            frozen_gate_disposition='blocked_unchanged',raw_source_comparisons=[])
        for endpoint,fresh in [('kpl_list',kpl),('limit_list_d',limits)]:
            if (day,endpoint) in repairs:
                target=repairs[(day,endpoint)]
                existing=read(a.repairs/target['path'])
                origin=dict(kind='frozen_staged_candidate',path=target['path'],sha256=target['sha256'])
            else:
                file=a.previous/'evidence_final/raw'/f'{endpoint}_{day}.json'
                existing=read(file)
                origin=dict(kind='frozen_database_snapshot',path=str(file),sha256=sha(file))
            existing=[r for r in existing if r['ts_code']==code]
            comparison=reconcile(endpoint,day,existing,fresh)
            comparison['origin']=origin
            item['raw_source_comparisons'].append(comparison)
        if (day,code) in reviews:
            item.update(name_diagnosis(reviews[(day,code)],event,
                observations('namechange',code),observations('dividend',code),primary['sources']))
        else:
            full=observations('kpl_list',day=day,purpose='full_day_gap_crosscheck')
            matched=[r for r in full if r['ts_code']==code]
            item['diagnosis']=event_diagnosis(issue['reasons'],kpl,limits,prices,matched)
            if 'non_st_source_gap' in issue['reasons']:
                queries=[r for r in receipts if r['purpose']=='full_day_gap_crosscheck' and r['params']['trade_date']==day]
                if len(queries)!=5:
                    raise ValueError('missing full five-tag crosscheck')
                item['full_day_crosscheck']=dict(rows=len(full),target_rows=len(matched),
                    symbols_by_exchange=dict(Counter(r['ts_code'].rsplit('.',1)[-1] for r in
                        {r['ts_code']:r for r in full}.values())),empty_is_not_global_absence_proof=True)
        result['cases'].append(item)
    result['diagnosis_counts']=dict(Counter(r['diagnosis'] for r in result['cases']))
    result['changed_raw_target_groups']=sum(bool(c['changes'] or c['added_keys'] or c['removed_keys'])
        for r in result['cases'] for c in r['raw_source_comparisons'])
    result['original_case_blockers_retained']=len(result['cases'])
    result['other_blockers_retained']=dict(concept_catalog_dates=['20260817','20260824'],
        source_chain_groups=read(a.previous/'validation.json')['source_chain_issues'])
    result['code_sha256']={str(f.relative_to(m6.PROJECT_ROOT)):sha(f) for f in
        [Path(__file__),Path(__file__).with_name('research_case_diagnosis.py')]}
    if any(sha(m6.PROJECT_ROOT/f)!=h for f,h in plan['frozen_rules'].items()):
        raise ValueError('frozen rules changed')
    a.output.mkdir(parents=True)
    write_json(a.output/'summary.json',result)
    write_json(a.output/'checksums.json',{'summary.json':sha(a.output/'summary.json')})
    print('CASE_DIAGNOSIS_DONE',result['diagnosis_counts'],'raw changed',result['changed_raw_target_groups'],
          'blockers cleared',0,flush=True)


if __name__=='__main__':
    main()
