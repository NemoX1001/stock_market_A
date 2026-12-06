"""Explicit deterministic concept scenario, full native context, legacy factors."""
from pathlib import Path
from types import SimpleNamespace
from collections import Counter,defaultdict
import argparse,csv,hashlib,json,shutil,sys
import pandas as pd
import replay_native_strategy_factors as core
import research_concept_determinism as fixed
from capture_factor_snapshot import read,write as _write,sha,verify,seal,new_output
from capture_adjustment_research import write_rows as _write_rows

ROOT=Path(__file__).resolve().parents[1]
POLICY='schemas/research_concept_full_window_v3.json'

def json_values(value):
    if isinstance(value,dict):return {k:json_values(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)):return [json_values(v) for v in value]
    return core.clean(value)

def write(path,value):_write(path,json_values(value))
def write_rows(path,rows):_write_rows(path,[json_values(r) for r in rows])

def add_changed_fields(counter, changes):
    counter.update(changes.keys())

def digest(value):
    return hashlib.sha256(json.dumps(json_values(value),sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()).hexdigest()

class ConceptScenario:
    def __init__(self):
        self.metrics={};self.inputs={};self.leads={}
    def metric(self,concepts,raw):
        concepts=fixed.prepare_concepts(concepts)
        raw=fixed.canonical(raw,['trade_date','ts_code','tag'])
        if concepts.trade_date.nunique()!=1:
            raise ValueError('one exact concept day required')
        day=str(concepts.trade_date.iloc[0])
        signature=digest(dict(concepts=concepts.to_dict('records'),raw=raw.to_dict('records')))
        if day in self.inputs and self.inputs[day]!=signature:
            raise ValueError('same day has inconsistent canonical context')
        if day not in self.metrics:
            self.metrics[day]=fixed.deterministic_metrics(concepts,raw)
            self.inputs[day]=signature
        return concepts,raw,self.metrics[day]
    def features(self,concepts,raw,candidates):
        c,r,m=self.metric(concepts,raw)
        return fixed.concept_features(c,r,candidates,m)
    def delta(self,c,r,previous_c,previous_r):
        c,r,now=self.metric(c,r)
        _,_,previous=self.metric(previous_c,previous_r)
        mapping,audit=fixed.lead_concepts(c,now,previous)
        self.leads[str(c.trade_date.iloc[0])]=audit
        return mapping
    def modules(self,m,a,b):
        # Explicit dependency injection: original module globals are never patched.
        return (SimpleNamespace(**{**vars(m),'concept_theme_features':self.features}),a,
                SimpleNamespace(**{**vars(b),'concept_share_delta_map':self.delta}))

def require(plan):
    core.require_plan(plan['native_plan'])
    for name,value in plan['code_sha256'].items():
        if sha(ROOT/name)!=value:raise ValueError('frozen code changed')
    if sha(ROOT/plan['policy']['native_parent']/'checksums.json')!=plan['native_manifest_sha256']:
        raise ValueError('native baseline changed')

def prepare(output):
    policy=read(ROOT/POLICY);parent=ROOT/policy['native_parent'];verify(parent)
    previous=read(parent/'frozen/plan.json');core.require_plan(previous)
    paths=set(previous['code_sha256'])
    paths.update(str(p.relative_to(ROOT)) for p in (ROOT/'scripts').glob('*.py'))
    paths.update([POLICY,'tests/test_concept_full_window.py','tests/test_research_concept_determinism.py'])
    plan=dict(policy=policy,native_plan=previous,native_manifest_sha256=sha(parent/'checksums.json'),
              code_sha256={n:sha(ROOT/n) for n in sorted(paths)})
    new_output(output)
    for name in paths:
        dest=output/'execution_code'/name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(ROOT/name,dest)
    write(output/'plan.json',plan);seal(output);print('FULL_CONCEPT_FROZEN',len(paths),flush=True)

def replay(bundle,output):
    verify(bundle);plan=read(bundle/'plan.json');require(plan)
    import m6_daily_signal as m,s2_6_daily_signal as a,s2_7_daily_signal as b
    native=plan['native_plan'];rules=native['policy'];parent=ROOT/plan['policy']['native_parent']
    sources=core.FrozenStrategySources(ROOT/rules['factor_parent'])
    base=core.FrozenStrategyInputs(ROOT/rules['factor_parent'],ROOT/rules['version_parent'])
    cached=dict(prices=base.prices,basic=base.basic,index=base.index,market_days=base.market_days,
        moneyflow=base.moneyflow,raw_history=base.raw_history,version_rows=base.version_rows)
    new_output(output);write(output/'source_profile.json',sources.profile)
    expected={};checks=[];comparisons=[];violations=[];totals={};manifest={}
    for variant in rules['variants']:
        require(plan);context=ConceptScenario();modules=context.modules(m,a,b)
        # The prior core has two slots; BOTH receive independent legacy adapters.
        # Only the first output is retained. No current-factor data is consumed.
        adapters={slot:core.FrozenStrategyInputs.from_rows(**cached,scenario='legacy',order_variant=variant)
                  for slot in ('legacy','current_version')}
        logs=defaultdict(list);daily_context=[];all_u=[];changes=[];counts={line:Counter() for line in rules['lines']}
        for index,day in enumerate(native['signal_days']):
            results,daylogs,ua,sidecar=core.native_day(day,variant,sources,adapters,modules)
            sidecar.pop('variant');sidecar['factor_scenario']='legacy_in_both_internal_slots'
            daily_context.append(sidecar);all_u.extend(ua)
            fingerprints={}
            for line,frame in results['legacy'].items():
                if not frame.equals(results['current_version'][line]):raise ValueError('fixed factor slots differ')
                data=core.csv_bytes(core.export_frame(frame,list(frame.columns),m.fmt))
                target=output/variant/line/('T_'+day+'.csv');target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data)
                fingerprints[line]=hashlib.sha256(data).hexdigest();logs[line].append(daylogs['legacy'][line])
                with (parent/'replay'/variant/'legacy'/line/('T_'+day+'.csv')).open(encoding='utf-8',newline='') as stream:
                    before=list(csv.DictReader(stream))
                old={r['ts_code']:r for r in before};new=core.export_frame(frame,list(frame.columns),m.fmt).to_dict('records')
                if set(old)!={r['ts_code'] for r in new}:raise ValueError('candidate scope changed')
                allowed={'max_hot_num','row_hash'}
                if line=='s27/bc1':allowed|={'theme_lead_share_delta','is_bc1','is_signal'}
                field_counts=Counter()
                for row in new:
                    changed={c:dict(before=old[row['ts_code']][c],after=row[c]) for c in row if old[row['ts_code']][c]!=row[c]}
                    add_changed_fields(field_counts,changed)
                    if changed:
                        changes.append(dict(day=day,line=line,ts_code=row['ts_code'],changes=changed))
                    if set(changed)-allowed:
                        violations.append(dict(day=day,line=line,ts_code=row['ts_code'],columns=sorted(set(changed)-allowed)))
                selected_old=sorted(r['ts_code'] for r in before if r['is_signal']=='1')
                selected_new=sorted(r['ts_code'] for r in new if r['is_signal']=='1')
                comparisons.append(dict(variant=variant,day=day,line=line,changed_fields=dict(field_counts),
                    selected_before=selected_old,selected_after=selected_new))
                counts[line]['selected']+=len(selected_new);counts[line]['candidate_rows']+=len(new)
            fingerprint=dict(exports=fingerprints,
                metrics={d:digest(f.to_dict('records')) for d,f in sorted(context.metrics.items()) if d in (day,sources.previous[day])},
                lead=digest(context.leads[day]),context=digest(sidecar),all_U=digest(sorted(ua,key=lambda r:r['ts_code'])),
                logs=digest(daylogs['legacy']))
            if variant=='original':expected[day]=fingerprint
            equal=fingerprint==expected[day]
            checks.append(dict(day=day,variant=variant,equal=equal,fingerprint=fingerprint))
            if not equal:
                write(output/'failed_invariance.json',dict(day=day,variant=variant,expected=expected[day],actual=fingerprint))
                raise ValueError('deterministic scenario changed under row order')
            if (index+1)%5==0 or index+1==43:print('FULL_CONCEPT',variant,index+1,'/43',flush=True)
        for line,rows in logs.items():write(output/variant/line/'daily_log.json',rows)
        for day,frame in context.metrics.items():write(output/variant/'metrics'/(day+'.json'),frame.to_dict('records'))
        for day,rows in context.leads.items():write_rows(output/variant/'lead'/ (day+'.jsonl.gz'),rows)
        write_rows(output/variant/'changes.jsonl.gz',changes)
        write_rows(output/variant/'all_U.jsonl.gz',sorted(all_u,key=lambda r:(r['trade_date'],r['ts_code'])))
        write_rows(output/variant/'context.jsonl.gz',daily_context)
        totals[variant]={line:dict(t) for line,t in counts.items()}
        sources.verify_inputs();require(plan)
    write(output/'comparisons.json',comparisons);write(output/'permutation_checks.json',checks)
    write(output/'unexpected_changes.json',violations)
    summary=dict(status='full_window_deterministic_research_completed',signal_days=43,lines=9,variants=5,
        permutation_checks=len(checks),permutation_invariant=all(r['equal'] for r in checks),
        unexpected_changes=len(violations),allowed_change_scope_passed=not violations,totals=totals,
        factor_scenario='legacy',native_cli_executed=False,strict_project_admission=False,
        production_writes=0,api_requests=0,database_connections=0,returns_computed=False,
        definition='full native market context; max member heat proxy; code ascending tie break',
        internal_core_slots='both legacy; second duplicate checked equal and discarded')
    if core.TRANSPORT_ATTEMPTS:raise ValueError('transport guard triggered')
    write(output/'summary.json',summary);require(plan);sources.verify_inputs();seal(output)
    print('FULL_CONCEPT_DONE',summary['permutation_invariant'],summary['allowed_change_scope_passed'],flush=True)

def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=['prepare','replay'])
    p.add_argument('--bundle',type=Path);p.add_argument('--output',type=Path,required=True);args=p.parse_args()
    core.install_guards()
    if args.action=='prepare':prepare(args.output)
    else:replay(args.bundle,args.output)
if __name__=='__main__':main()
