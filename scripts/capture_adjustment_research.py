"""Bounded provider adjustment evidence and offline null-only position sensitivity."""
from collections import defaultdict
from datetime import datetime,timezone
import argparse
import fcntl
import gzip
import json
from pathlib import Path
import shutil
import time

from capture_factor_snapshot import read,write,sha,verify,seal,new_output
from capture_catalog_coverage import envelope
from research_factor_snapshot import number
from research_adjustment_overlay import validate_factor_rows,build_overlay,compare_windows,check_order_invariance

ROOT=Path(__file__).resolve().parents[1]
RULES='schemas/research_adjustment_overlay_v1.json'
CODE=[RULES,'scripts/capture_adjustment_research.py','scripts/research_adjustment_overlay.py',
      'tests/test_research_adjustment_overlay.py','tests/test_capture_adjustment_research.py',
      'scripts/capture_factor_snapshot.py','scripts/research_factor_snapshot.py',
      'scripts/capture_catalog_coverage.py','scripts/research_catalog_coverage.py',
      'scripts/research_expanded_integrity.py','scripts/probe_limit_event_sources.py',
      'scripts/runtime.py','scripts/git_repro.py']
CODE+=['scripts/m6_daily_signal.py','scripts/s2_6_daily_signal.py','scripts/s2_7_daily_signal.py']


def stamp(): return datetime.now(timezone.utc).isoformat()


def write_rows(path,rows):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('wb') as raw:
        with gzip.GzipFile(filename='',mode='wb',fileobj=raw,mtime=0) as out:
            for row in rows: out.write((json.dumps(row,sort_keys=True,ensure_ascii=False,allow_nan=False)+'\n').encode())


def load_parent(parent):
    return read(parent/'capture/position_history_before.jsonl.gz')+read(parent/'capture/position_history_window.jsonl.gz')


def make_queries(anchor_days,target_days,rules):
    result=[]; size=rules['pagination']['requested_page_size']
    if set(anchor_days)&set(target_days): raise ValueError('this fixed protocol expects disjoint anchor and missing dates')
    for phase,days in [('anchors',anchor_days),('targets',target_days)]:
        for day in sorted(days):
            for page in range(rules['pagination']['fixed_pages_per_day']):
                result.append(dict(id=f'q{len(result):04d}',phase=phase,day=day,
                    params=dict(trade_date=day,limit=size,offset=page*size)))
    if len(result)*rules['max_attempts_per_query_including_resumes']>rules['request_budget']:
        raise ValueError('worst-case requests exceed frozen budget')
    return result


def require_plan(plan):
    parent=ROOT/plan['parent']
    if sha(parent/'checksums.json')!=plan['parent_manifest_sha256']: raise ValueError('parent snapshot changed')
    for path,value in plan['parent_files'].items():
        if sha(parent/path)!=value: raise ValueError('parent raw input changed')
    for path,value in plan['code_sha256'].items():
        if sha(ROOT/path)!=value: raise ValueError('active research code changed; freeze a new version')


def prepare(output):
    parent=ROOT/'reports/factor_snapshot_20261028'; verify(parent)
    rules=read(ROOT/RULES); history=load_parent(parent)
    indexed={(r['ts_code'],r['trade_date']):r for r in history}
    if len(indexed)!=len(history): raise ValueError('duplicate parent history keys')
    targets=read(parent/'missing_adjustment_keys.jsonl.gz')
    codes={r['ts_code'] for r in targets}
    if len({(r['ts_code'],r['trade_date']) for r in targets})!=len(targets): raise ValueError('duplicate target keys')
    if any(indexed[(r['ts_code'],r['trade_date'])]['adj_factor'] is not None for r in targets):
        raise ValueError('target was not raw null')
    anchors=[dict(ts_code=r['ts_code'],trade_date=r['trade_date']) for r in history if r['ts_code'] in codes and r['adj_factor'] is not None]
    anchor_days=sorted({r['trade_date'] for r in anchors}); target_days=sorted({r['trade_date'] for r in targets})
    if (len(targets),len(codes),len(target_days),len(anchors),len(anchor_days))!=(38978,1300,79,73889,57):
        raise ValueError('declared target/overlap closure changed')
    previous=read(parent/'frozen/plan.json')
    event_info=previous['inherited']['events']
    event_file=ROOT/event_info['relative_root']/'normalized_events.json'
    if sha(event_file)!=event_info['files']['normalized_events.json']: raise ValueError('frozen U events changed')
    windows=[dict(ts_code=r['ts_code'],trade_date=r['trade_date']) for r in read(event_file)
             if r['trade_date'] in previous['signal_days'] and r['event_type']=='U']
    if len(windows)!=2601: raise ValueError('U observation upper bound changed')
    plan=dict(policy=rules,parent=rules['parent'],parent_manifest_sha256=sha(parent/'checksums.json'),
        parent_files={name:sha(parent/name) for name in ['capture/position_history_before.jsonl.gz',
            'capture/position_history_window.jsonl.gz','missing_adjustment_keys.jsonl.gz','replay/summary.json']},
        signal_days=previous['signal_days'],anchor_days=anchor_days,target_days=target_days,
        queries=make_queries(anchor_days,target_days,rules),created_at=stamp(),
        code_sha256={name:sha(ROOT/name) for name in CODE})
    if len(plan['queries'])!=rules['expected_queries']: raise ValueError('query count changed')
    new_output(output)
    write_rows(output/'targets.jsonl.gz',sorted(targets,key=lambda r:(r['ts_code'],r['trade_date'])))
    write_rows(output/'anchors.jsonl.gz',sorted(anchors,key=lambda r:(r['ts_code'],r['trade_date'])))
    write(output/'windows.json',sorted(windows,key=lambda r:(r['trade_date'],r['ts_code'])))
    for name in CODE:
        path=output/'execution_code'/name; path.parent.mkdir(parents=True,exist_ok=True); shutil.copyfile(ROOT/name,path)
    write(output/'plan.json',plan); seal(output)
    print('ADJUSTMENT_PLAN_FROZEN',len(targets),'null keys',len(anchors),'overlap keys',len(plan['queries']),'queries',flush=True)


def validate_ledger(plan,journal):
    known={q['id']:q for q in plan['queries']}; counts=defaultdict(int); done=set()
    if len(journal['attempts'])>plan['policy']['request_budget']: raise ValueError('request budget exceeded')
    for item in journal['attempts']:
        key=item['query']; counts[key]+=1
        if (key not in known or item.get('params')!=known[key]['params'] or item['attempt']!=counts[key]
                or counts[key]>plan['policy']['max_attempts_per_query_including_resumes']
                or item['status'] not in ('started','success','transport_failed','hard_failed') or key in done):
            raise ValueError('invalid cumulative request ledger')
        if item['status']=='success': done.add(key)


def response_rows(captured,item):
    path=(captured/item['path']).resolve()
    if not path.is_relative_to(captured.resolve()) or sha(path)!=item['sha256']:
        raise ValueError('captured response changed')
    if item.get('http_status')!=200 or type(item.get('provider_code')) is not int or item.get('provider_code')!=0:
        raise ValueError('successful receipt lacks success status')
    rows=envelope(read(path))
    if item.get('rows')!=len(rows): raise ValueError('receipt row count differs from raw response')
    return rows


def collect(plan,captured,journal,phase):
    known={q['id']:q for q in plan['queries']}; result=[]; seen=set()
    # Project only after validating every returned row and pagination key. Raw
    # market responses remain immutable; only the declared research keys enter
    # the repeated positional calculations.
    bundle=Path(journal['bundle'])
    keys=read(bundle/('anchors.jsonl.gz' if phase=='anchors' else 'targets.jsonl.gz'))
    wanted={(r['ts_code'],r['trade_date']) for r in keys}
    for item in journal['attempts']:
        q=known[item['query']]
        if item['status']=='success' and q['phase']==phase:
            rows=response_rows(captured,item)
            for row in validate_factor_rows(rows,trade_date=q['day']):
                key=row['ts_code'],row['trade_date']
                if key in seen: raise ValueError('duplicate business key across response pages')
                seen.add(key)
                if key in wanted: result.append(row)
    # A business key duplicated across pages is evidence of bad pagination, even if values agree.
    return validate_factor_rows(result)


def overlap_gate(history,provider,anchors):
    old={(r['ts_code'],r['trade_date']):r['adj_factor'] for r in history}
    seen={(r['ts_code'],r['trade_date']):r['adj_factor'] for r in provider}
    missing=[]; conflicts=[]
    for r in anchors:
        key=r['ts_code'],r['trade_date']
        if key not in seen: missing.append(r)
        elif number(seen[key])!=number(old[key]):
            conflicts.append(dict(**r,stored=old[key],provider=seen[key]))
    return dict(status='matched' if not missing and not conflicts else 'blocked',
                anchor_keys=len(anchors),matched=len(anchors)-len(missing)-len(conflicts),missing=missing,conflicts=conflicts,
                rescaled=False)


class HardEvidenceError(ValueError): pass


def capture(bundle,output,resume=False):
    import requests
    from runtime import required_setting
    verify(bundle); plan=read(bundle/'plan.json'); require_plan(plan); rules=plan['policy']
    if not resume: new_output(output)
    elif not output.is_dir() or not output.resolve().is_relative_to(ROOT/'reports') or (output/'checksums.json').exists():
        raise ValueError('only unfinished isolated capture can resume')
    with (output/'.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        journal=read(output/'journal.json') if resume else dict(bundle=str(bundle.resolve()),bundle_manifest_sha256=sha(bundle/'checksums.json'),
            started_at=stamp(),status='running',attempts=[])
        if (journal['bundle_manifest_sha256']!=sha(bundle/'checksums.json')
                or Path(journal['bundle']).resolve()!=bundle.resolve()):
            raise ValueError('wrong frozen bundle')
        validate_ledger(plan,journal)
        token=required_setting('TUSHARE_TOKEN'); session=requests.Session(); last=time.monotonic()
        history=load_parent(ROOT/plan['parent']); anchors=read(bundle/'anchors.jsonl.gz')
        gate_checked=False
        try:
            for i,q in enumerate(plan['queries']):
                if q['phase']=='targets' and not gate_checked:
                    gate=overlap_gate(history,collect(plan,output,journal,'anchors'),anchors)
                    write(output/'overlap_gate.json',gate); gate_checked=True
                    if gate['status']!='matched':
                        journal.update(status='blocked_overlap',finished_at=stamp()); write(output/'journal.json',journal); seal(output)
                        print('ADJUSTMENT_OVERLAP_BLOCKED',gate['matched'],'/',gate['anchor_keys'],flush=True); return 2
                    print('ADJUSTMENT_OVERLAP_MATCHED',gate['matched'],flush=True)
                previous=[x for x in journal['attempts'] if x['query']==q['id']]
                if any(x['status']=='hard_failed' for x in previous): raise HardEvidenceError('prior hard failure requires a new reviewed experiment')
                success=[x for x in previous if x['status']=='success']
                if success: response_rows(output,success[0]); continue
                done=False
                while len(previous)<rules['max_attempts_per_query_including_resumes']:
                    if len(journal['attempts'])>=rules['request_budget']: raise RuntimeError('request budget exhausted')
                    if q['params']['offset']==0: require_plan(plan)
                    time.sleep(max(0,rules['minimum_request_interval_seconds']-(time.monotonic()-last)))
                    item=dict(query=q['id'],attempt=len(previous)+1,params=q['params'],started_at=stamp(),status='started')
                    journal['attempts'].append(item); write(output/'journal.json',journal)
                    try:
                        response=session.post(rules['api_url'],json=dict(api_name=rules['endpoint'],token=token,
                            params=q['params'],fields=rules['field_list']),timeout=rules['http_timeout_seconds'])
                        item['http_status']=response.status_code
                        if response.status_code==429 or response.status_code>=500: raise requests.RequestException('transient status')
                        if response.status_code!=200: raise HardEvidenceError('non-success HTTP status')
                        try: payload=response.json()
                        except ValueError as exc: raise HardEvidenceError('non-JSON response') from exc
                        item['provider_code']=payload.get('code') if isinstance(payload,dict) and type(payload.get('code')) is int else None
                        try: rows=envelope(payload)
                        except ValueError as exc: raise HardEvidenceError('API error or malformed envelope') from exc
                        path=output/'responses'/f"{q['id']}_{item['attempt']}.json"
                        write(path,dict(code=payload['code'],data=payload['data']))
                        item.update(path=str(path.relative_to(output)),sha256=sha(path),rows=len(rows))
                        try: validate_factor_rows(rows,trade_date=q['day'])
                        except ValueError as exc: raise HardEvidenceError('invalid factor observation') from exc
                        item['status']='success'; done=True
                    except requests.RequestException:
                        item['status']='transport_failed'
                    except HardEvidenceError:
                        item['status']='hard_failed'; raise
                    finally:
                        last=time.monotonic(); item['finished_at']=stamp(); write(output/'journal.json',journal)
                    previous.append(item)
                    if done: break
                if not done: raise RuntimeError('transport attempts exhausted: '+q['id'])
                if (i+1)%18==0 or i==len(plan['queries'])-1:
                    print('ADJUSTMENT_CAPTURE',i+1,'/',len(plan['queries']),q['phase'],'attempts',len(journal['attempts']),flush=True)
            require_plan(plan); collect(plan,output,journal,'targets')
            journal.update(status='captured',finished_at=stamp()); write(output/'journal.json',journal); seal(output)
            return 0
        except BaseException as exc:
            journal.update(status='incomplete',error_type=type(exc).__name__,finished_at=stamp()); write(output/'journal.json',journal)
            raise RuntimeError('adjustment capture incomplete; inspect status/type receipts') from None
        finally: session.close()


def replay(bundle,captured,output):
    verify(bundle); verify(captured); plan=read(bundle/'plan.json'); require_plan(plan)
    journal=read(captured/'journal.json'); validate_ledger(plan,journal)
    if (journal['bundle_manifest_sha256']!=sha(bundle/'checksums.json')
            or Path(journal['bundle']).resolve()!=bundle.resolve()
            or journal['status'] not in ('captured','blocked_overlap')):
        raise ValueError('unsealed or unrelated capture')
    success={x['query']:x for x in journal['attempts'] if x['status']=='success'}
    expected={q['id'] for q in plan['queries'] if journal['status']=='captured' or q['phase']=='anchors'}
    if set(success)!=expected: raise ValueError('query receipt closure mismatch')
    history=load_parent(ROOT/plan['parent']); anchors=read(bundle/'anchors.jsonl.gz'); targets=read(bundle/'targets.jsonl.gz')
    provider_anchors=collect(plan,captured,journal,'anchors')
    gate=overlap_gate(history,provider_anchors,anchors)
    new_output(output); write(output/'overlap_gate.json',gate)
    if gate['status']!='matched':
        write(output/'summary.json',dict(status='blocked_overlap_no_overlay',matched=gate['matched'],
            conflicts=len(gate['conflicts']),missing=len(gate['missing']),production_writes=0,returns_computed=False)); seal(output); return
    provider=provider_anchors+collect(plan,captured,journal,'targets')
    overlay=build_overlay(history,provider,targets,anchors,require_complete=False)
    write(output/'overlay_audit.json',overlay)
    if overlay['status']!='evidence_complete':
        write(output/'summary.json',dict(status='blocked_incomplete_target_keys_no_overlay_applied',
            missing_target_keys=len(overlay['missing_target_keys']),
            missing_anchor_keys=len(overlay['missing_anchor_keys']),production_writes=0,
            overlay_applied=False,signals_generated=False,returns_computed=False))
        seal(output); return
    # Interfaces of the pure module are frozen alongside this orchestrator.
    overlay_rows=overlay['overlay_rows']
    windows=read(bundle/'windows.json')
    comparison=compare_windows(history,overlay_rows,windows)
    invariant=check_order_invariance(history,provider,targets,anchors,windows)
    if invariant['overlay']!=overlay or invariant['comparison']!=comparison:
        raise ValueError('invariance baseline differs from saved business result')
    write(output/'position_comparison.json',comparison)
    write(output/'order_invariance.json',{k:v for k,v in invariant.items() if k not in ('overlay','comparison')})
    write_rows(output/'supplemental_factors.jsonl.gz',overlay_rows)
    write(output/'summary.json',dict(status='research_null_overlay_replayed',target_keys=len(targets),
        anchor_keys=len(anchors),window_count=len(windows),query_count=len(success),requests_used=len(journal['attempts']),
        comparison_summary={k:v for k,v in comparison.items() if k!='windows'},
        overlay_summary={k:v for k,v in overlay.items() if k!='overlay_rows'},
        production_writes=0,database_connections=0,signals_generated=False,returns_computed=False,
        historical_availability=plan['policy']['historical_availability']))
    seal(output); print(json.dumps(read(output/'summary.json'),ensure_ascii=False))


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('action',choices=['prepare','capture','replay'])
    p.add_argument('--bundle',type=Path); p.add_argument('--capture',type=Path); p.add_argument('--output',type=Path,required=True); p.add_argument('--resume',action='store_true')
    a=p.parse_args()
    if a.action=='prepare': prepare(a.output); return 0
    if a.action=='capture': return capture(a.bundle,a.output,a.resume)
    replay(a.bundle,a.capture,a.output); return 0


if __name__=='__main__': raise SystemExit(main())
