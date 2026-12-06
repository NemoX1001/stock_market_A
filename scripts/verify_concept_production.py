"""Offline acceptance of actual production modules against the sealed v3 research.
No historical CLI run, provider access, live DB, factor migration or performance claim.
"""
from pathlib import Path
from collections import defaultdict
import argparse,json,hashlib,shutil,sys,time
import pandas as pd
import replay_native_strategy_factors as core
from capture_factor_snapshot import read,write,verify,sha,seal,new_output
from concept_member_rules import lead_concepts
from kpl_concept_research import concept_day_metrics,stock_event_day
from verify_m6_daily_signal import check_signal_semantics
import m6_daily_signal as m,s2_6_daily_signal as a,s2_7_daily_signal as b

ROOT=Path(__file__).resolve().parents[1]
REFERENCE=ROOT/'reports/concept_full_window_20261030_v3'
EXPECTED='3a227c0684e7fffc8d07a0e49a5e0a2e7297b41d17036b53832260845b7d56ed'
OUTPUT=ROOT/'reports/concept_production_20261101'

def values(value):
    if isinstance(value,dict):return {k:values(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)):return [values(v) for v in value]
    return core.clean(value)

def fingerprint(value):
    return hashlib.sha256(json.dumps(values(value),sort_keys=True,ensure_ascii=False,
        allow_nan=False,separators=(',',':')).encode()).hexdigest()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=OUTPUT)
    output=parser.parse_args().output.resolve()
    baseline=read(ROOT/'backups/concept_production_20261030/baseline.json')
    protection_at_start={p:sha(ROOT/p) for p in baseline}
    started=time.monotonic()
    print('VERIFY_REFERENCE',flush=True)
    core.install_guards()
    if sha(REFERENCE/'checksums.json')!=EXPECTED:raise ValueError('reference manifest changed')
    verify(REFERENCE)
    print('LOAD_FROZEN_SOURCES',flush=True)
    native=read(REFERENCE/'frozen/plan.json')['native_plan'];rules=native['policy']
    sources=core.FrozenStrategySources(ROOT/rules['factor_parent'])
    if sources.source_refs!=native['source_refs']:raise ValueError('source references changed')
    base=core.FrozenStrategyInputs(ROOT/rules['factor_parent'],ROOT/rules['version_parent'])
    cached=dict(prices=base.prices,basic=base.basic,index=base.index,market_days=base.market_days,
        moneyflow=base.moneyflow,raw_history=base.raw_history,version_rows=base.version_rows)
    print('FROZEN_INPUTS_READY',round(time.monotonic()-started,1),flush=True)
    new_output(output)
    paths=core.code_paths()+['scripts/verify_m6_daily_signal.py','scripts/concept_member_rules.py',
        'scripts/verify_concept_production.py','tests/test_concept_production_rules.py',
        'tests/test_kpl_concept_research_dry_run.py']
    code={p:sha(ROOT/p) for p in sorted(set(paths))}
    for p in code:
        dest=output/'execution_code'/p;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(ROOT/p,dest)
    write(output/'plan.json',dict(code_sha256=code,reference_manifest_sha256=EXPECTED,
        protected_files_at_start=protection_at_start,
        source_refs=sources.source_refs,runtime_versions=native['runtime_versions'],
        factor_scenario='legacy',universe='full native market context',
        historical_identity='v3 explicit research override; not production CLI',
        scope='actual native modules original 43 days; metrics/full lead audits all five orders'))
    expected_metrics={d:read(REFERENCE/'replay/original/metrics'/(d+'.json')) for d in sources.dependency_days}
    expected_leads={d:read(REFERENCE/'replay/original/lead'/(d+'.jsonl.gz')) for d in sources.signal_days}
    checks=[]
    for variant in rules['variants']:
        metrics={}
        for metric_index,day in enumerate(sources.dependency_days):
            c=core.ordered(sources.concepts[day],variant);r=core.ordered(sources.raw[day],variant)
            metric=concept_day_metrics(c,stock_event_day(r))
            # The research-only alias is deliberately excluded from the production CSV schema.
            comparison=metric.assign(max_member_hot_num=metric.hot_num).to_dict('records')
            if fingerprint(comparison)!=fingerprint(expected_metrics[day]):raise ValueError('metric mismatch '+day+' '+variant)
            metrics[day]=metric
            if (metric_index+1)%10==0:print('METRICS',variant,metric_index+1,flush=True)
        for day in sources.signal_days:
            c=core.ordered(sources.concepts[day],variant);r=core.ordered(sources.raw[day],variant)
            prev=sources.previous[day]
            mapping,audit=lead_concepts(c,metrics[day],metrics[prev])
            if fingerprint(audit)!=fingerprint(expected_leads[day]):raise ValueError('lead audit mismatch '+day+' '+variant)
            actual=b.concept_share_delta_map(c,r,core.ordered(sources.concepts[prev],variant),
                core.ordered(sources.raw[prev],variant))
            if actual!=mapping:raise ValueError('native delta differs from audited lead')
        checks.append(dict(variant=variant,metric_days=len(metrics),lead_days=len(sources.signal_days),equal=True))
        print('CONCEPT_RULES_OK',variant,flush=True)
    write(output/'concept_rule_checks.json',checks)
    adapters={slot:core.FrozenStrategyInputs.from_rows(**cached,scenario='legacy',order_variant='original')
        for slot in ('legacy','current_version')}
    logs=defaultdict(list);exports=[];contexts=[];all_u=[]
    expected_context=read(REFERENCE/'replay/original/context.jsonl.gz')
    for index,day in enumerate(sources.signal_days):
        results,daylogs,ua,context=core.native_day(day,'original',sources,adapters,(m,a,b))
        context.pop('variant');context['factor_scenario']='legacy_in_both_internal_slots'
        if fingerprint(context)!=fingerprint(expected_context[index]):raise ValueError('context mismatch '+day)
        contexts.append(context);all_u.extend(ua)
        for line,frame in results['legacy'].items():
            if not frame.equals(results['current_version'][line]):raise ValueError('legacy slots differ')
            if line.startswith('m6/'):check_signal_semantics(frame,line.split('/')[1])
            data=core.csv_bytes(core.export_frame(frame,list(frame.columns),m.fmt))
            ref=REFERENCE/'replay/original'/line/('T_'+day+'.csv')
            if data!=ref.read_bytes():raise ValueError('native CSV mismatch '+day+' '+line)
            target=output/'replay'/line/ref.name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data)
            exports.append(dict(day=day,line=line,rows=len(frame),sha256=hashlib.sha256(data).hexdigest(),equal=True))
            logs[line].append(daylogs['legacy'][line])
        if (index+1)%5==0 or index+1==43:print('PRODUCTION_CORE_OK',index+1,'/43',flush=True)
    for line,rows in logs.items():
        if fingerprint(rows)!=fingerprint(read(REFERENCE/'replay/original'/line/'daily_log.json')):
            raise ValueError('daily logs mismatch '+line)
        write(output/'replay'/line/'daily_log.json',rows)
    if fingerprint(sorted(all_u,key=lambda r:(r['trade_date'],r['ts_code'])))!=fingerprint(read(REFERENCE/'replay/original/all_U.jsonl.gz')):
        raise ValueError('all U coverage differs')
    for p,digest in code.items():
        if sha(ROOT/p)!=digest:raise ValueError('active patch changed during regression '+p)
    verify(REFERENCE);sources.verify_inputs()
    if core.TRANSPORT_ATTEMPTS:raise ValueError('transport attempted')
    baseline=protection_at_start
    intended={'scripts/kpl_concept_research.py','scripts/s2_7_daily_signal.py',
        'scripts/verify_m6_daily_signal.py','schemas/kpl_concept_research_v1.json','tests/test_kpl_concept_research_dry_run.py'}
    changed=[p for p,digest in baseline.items() if p not in intended and sha(ROOT/p)!=digest]
    if changed:raise ValueError('unrelated files changed '+str(changed))
    write(output/'export_checks.json',exports)
    write(output/'validation.json',dict(status='production_patch_matches_sealed_deterministic_reference',
        signal_days=43,lines=9,csv_files=len(exports),candidate_rows=sum(r['rows'] for r in exports),
        metrics_days=44,concept_order_variants=5,lead_audit_days_per_variant=43,
        csv_bytes_equal=True,daily_logs_equal=True,context_equal=True,all_U_equal=True,
        unrelated_tracked_files_unchanged=True,reference_unchanged=True,
        api_requests=0,database_connections=0,live_data_writes=0,native_cli_executed=False,
        strict_project_admission=False,returns_computed=False))
    seal(output);print('PRODUCTION_ACCEPTED',len(exports),flush=True)

if __name__=='__main__':main()

