"""Offline full-window acceptance for the versioned event consumer."""
from pathlib import Path
from collections import Counter,defaultdict
from types import SimpleNamespace
import argparse,ast,csv,hashlib,json,shutil,sys
import numpy as np
import pandas as pd
import replay_native_strategy_factors as core
from capture_factor_snapshot import read,write,sha,verify,seal,new_output
from capture_adjustment_research import write_rows
from research_event_consumer_adoption import (definition,observe_events,scope_audit,
    market_counts,consumer_metrics,bind_native)
ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'reports/event_consumer_adoption_20261102'
REF=ROOT/'reports/concept_full_window_20261030_v3'
CASES=ROOT/'reports/event_case_resolution_20261101'
PRICES=ROOT/'reports/expanded_cases_20261023'
EXPECTED_REFERENCE='3a227c0684e7fffc8d07a0e49a5e0a2e7297b41d17036b53832260845b7d56ed'
MAIN_LINES=('m6/main_l1_f4','s26/a1','s27/bc1')
EXPECTED_RESOLVED=[['20260814','600683.SH'],['20260914','002790.SZ'],['20261022','002388.SZ']]

def values(value):
    if isinstance(value,dict):return {k:values(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)):return [values(v) for v in value]
    return core.clean(value)
def digest(value):
    return hashlib.sha256(json.dumps(values(value),ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(',',':')).encode()).hexdigest()
def save(path,value):write(path,values(value))

def evidence_inputs():
    verify(CASES);verify(PRICES)
    refs={str((CASES/'checksums.json').relative_to(ROOT)):sha(CASES/'checksums.json'),
          str((PRICES/'checksums.json').relative_to(ROOT)):sha(PRICES/'checksums.json')}
    evidence={}
    for receipt in read(PRICES/'capture/summary.json')['receipts']:
        if receipt['endpoint'] not in ('daily','stk_limit'):continue
        path=PRICES/'capture'/receipt['path']
        if receipt['status']!='captured' or sha(path)!=receipt['sha256']:
            raise ValueError('paired evidence receipt differs')
        refs[str(path.relative_to(ROOT))]=sha(path)
        key=receipt['params']['trade_date'],receipt['params']['ts_code']
        item=evidence.setdefault(key,dict(sha256={}))
        field='daily' if receipt['endpoint']=='daily' else 'limits'
        if field in item:raise ValueError('duplicate paired price receipt')
        item[field]=read(path);item['sha256'][receipt['endpoint']]=receipt['sha256']
    if len(evidence)!=12 or any(set(x)!={'daily','limits','sha256'} for x in evidence.values()):
        raise ValueError('targeted price evidence closure differs')
    return evidence,refs

def code_paths():
    paths=set(core.code_paths())
    pending=['replay_event_consumer_adoption','research_event_consumer_adoption',
        'fill_m6_trades','fill_s2_6_trades','fill_s2_7_trades']
    done=set()
    while pending:
        name=pending.pop()
        if name in done:continue
        done.add(name);path=ROOT/'scripts'/(name+'.py')
        if not path.is_file():continue
        paths.add(str(path.relative_to(ROOT)))
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8-sig'))):
            imports=([n.name for n in node.names] if isinstance(node,ast.Import) else
                [node.module] if isinstance(node,ast.ImportFrom) and node.level==0 else [])
            pending.extend(n.split('.')[0] for n in imports if n)
    paths.update(['tests/test_event_consumer_adoption.py','tests/test_event_case_resolution.py',
        'tests/test_research_multi_axis_events.py','tests/test_limit_event_normalized.py',
        'schemas/research_event_consumer_adoption_v1.json'])
    return sorted(paths)

def require(plan,bundle):
    if plan['runtime_versions']!=dict(python=sys.version.split()[0],pandas=pd.__version__,numpy=np.__version__):
        raise ValueError('runtime differs')
    for n,h in plan['code_sha256'].items():
        if sha(ROOT/n)!=h or sha(bundle/'execution_code'/n)!=h:raise ValueError('code changed: '+n)
    for n,h in plan['source_refs'].items():
        if sha(ROOT/n)!=h:raise ValueError('source changed: '+n)

def prepare(output):
    definition()
    if sha(REF/'checksums.json')!=EXPECTED_REFERENCE:raise ValueError('reference differs')
    verify(REF)
    native=read(REF/'frozen/plan.json')['native_plan']
    rules=native['policy'];sources=core.FrozenStrategySources(ROOT/rules['factor_parent'])
    if sources.source_refs!=native['source_refs']:raise ValueError('source reference differs')
    evidence,refs=evidence_inputs()
    observations=observe_events(sources.event_records,evidence)
    resolved=sorted([list(k) for k,v in observations.items() if v['resolution']=='compatible_failed_upper_lower_close'])
    if resolved!=EXPECTED_RESOLVED:raise ValueError('unreviewed explanation scope')
    refs.update(sources.source_refs)
    refs[str((REF/'checksums.json').relative_to(ROOT))]=EXPECTED_REFERENCE
    paths=code_paths()
    plan=dict(policy=definition(),runtime_versions=dict(python=sys.version.split()[0],pandas=pd.__version__,numpy=np.__version__),
        signal_days=sources.signal_days,dependency_days=sources.dependency_days,previous=sources.previous,
        factor_parent=rules['factor_parent'],version_parent=rules['version_parent'],factor_scenario='legacy',
        code_sha256={n:sha(ROOT/n) for n in paths},source_refs=refs,
        variants=['original','reverse'],lines=rules['lines'],main_lines=list(MAIN_LINES),
        expected_resolved=resolved,reference_manifest_sha256=EXPECTED_REFERENCE,
        protected_files=read(OUT/'protected_files_before.json'),
        scope='actual native assembler/markers; captured identical non-event inputs; no production CLI or DB')
    new_output(output)
    for n in paths:
        dest=output/'execution_code'/n;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(ROOT/n,dest)
    for n in ['m6/trades.csv','s26/trades.csv','s27/trades.csv']:
        dest=output/'ledgers'/n;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(ROOT/n,dest)
        if sha(dest)!=plan['protected_files']['files'][n]:raise ValueError('ledger changed before freeze')
    save(output/'plan.json',plan);seal(output)
    print('EVENT_CONSUMER_FROZEN',len(paths),len(sources.event_records),len(evidence),flush=True)

def recorded_trade_check(bundle,before,after):
    import fill_m6_trades as fm,fill_s2_6_trades as fa,fill_s2_7_trades as fb
    details=[];counts=Counter()
    for line,name,date_field,fill in [
        (MAIN_LINES[0],'m6/trades.csv','signal_date',fm.prefill_trade_row),
        (MAIN_LINES[1],'s26/trades.csv','trade_date',fa.prefill_trade_row),
        (MAIN_LINES[2],'s27/trades.csv','trade_date',fb.prefill_trade_row)]:
        for ledger in csv.DictReader((bundle/'ledgers'/name).open(newline='')):
            day,code=ledger[date_field],ledger['ts_code']
            if not '20260817'<=day<='20261022':continue
            counts['window_ledger_rows']+=1
            old=before.get((line,day,code));new=after.get((line,day,code))
            record=dict(line=line,day=day,ts_code=code)
            if old is None or not old['is_signal']:
                if (new is not None and new['is_signal']):raise ValueError('previously absent recorded signal introduced')
                record['status']='not_selected_in_frozen_baseline'
                counts['outside_frozen_selection']+=1
            else:
                if new is None or not new['is_signal']:raise ValueError('recorded signal lost')
                number=lambda v:None if v in ('',None) else float(v)
                args=(ledger.get('exit_date') or None,number(ledger.get('auction_price')),number(ledger.get('open_price')))
                extras=()
                if line==MAIN_LINES[1]:
                    extras=(ledger.get('cond_exit_date') or None,number(ledger.get('cond_exit_price')))
                a,b=fill(old,*args,*extras),fill(new,*args,*extras)
                if a!=b:raise ValueError('recorded-observation prefill differs')
                record.update(status='prefill_equal_given_recorded_observations',before_sha256=digest(a),after_sha256=digest(b))
                counts['matched_prefills_equal']+=1
            details.append(record)
    return dict(summary=dict(counts),rows=details,
        interpretation='Mechanical new/old equivalence using preserved ledger observations; not verification of auction provenance, fills or historical returns.',
        live_ledger_writes=0,performance_evaluated=False)

def replay(bundle,output):
    verify(bundle);plan=read(bundle/'plan.json');require(plan,bundle)
    import m6_daily_signal as m,s2_6_daily_signal as a,s2_7_daily_signal as b
    import fill_m6_trades as fm,fill_s2_6_trades as fa,fill_s2_7_trades as fb
    sources=core.FrozenStrategySources(ROOT/plan['factor_parent'])
    evidence,_=evidence_inputs();observations=observe_events(sources.event_records,evidence)
    if sorted([list(k) for k,v in observations.items() if v['resolution']=='compatible_failed_upper_lower_close'])!=plan['expected_resolved']:
        raise ValueError('explanation scope changed')
    new_scope=scope_audit(sources.scope,observations)
    if new_scope['cleared_legacy_conflict_keys']!=EXPECTED_RESOLVED or len(new_scope['issues'])!=2:
        raise ValueError('unreviewed scope change')
    if not all('non_st_source_gap' in x['reasons'] for x in new_scope['issues']):
        raise ValueError('source gaps not retained')
    base=core.FrozenStrategyInputs(ROOT/plan['factor_parent'],ROOT/plan['version_parent'])
    cached=dict(prices=base.prices,basic=base.basic,index=base.index,market_days=base.market_days,
        moneyflow=base.moneyflow,raw_history=base.raw_history,version_rows=base.version_rows)
    new_output(output)
    write_rows(output/'observations.jsonl.gz',[observations[k] for k in sorted(observations)])
    save(output/'scope_audit.json',new_scope)
    metric_checks=[]
    for day in sources.dependency_days:
        events=sources.events[sources.events.trade_date==day].copy()
        events['ll_limit_times']=pd.to_numeric(events.ll_limit_times,errors='coerce')
        prev=sources.previous.get(day)
        prior=sources.events[sources.events.trade_date==prev] if prev else sources.events.iloc[:0]
        promotion=base.promotion_inputs(day,prior)
        first=set(promotion['prev_first_board_codes']);promoted=promotion['observed_promotion_count']
        old=m.compute_day_metrics(events,first,promoted)
        new=consumer_metrics(events,first,promoted,observations)
        if old!=new:raise ValueError('unexpected native metric change '+day)
        rows=[v for k,v in observations.items() if k[0]==day]
        legacy=dict(upper_close=int((events.event_type=='U').sum()),lower_close=int((events.event_type=='D').sum()),
            failed_upper=int((events.event_type=='Z').sum()),event_conflicts=int(events.event_conflict.sum()))
        metric_checks.append(dict(day=day,before=legacy,after=market_counts(rows),native_before=old,native_after=new,
            previous_first_board_codes=sorted(first),promotion_inputs=promotion))
    save(output/'market_comparison.json',metric_checks)
    checks=[];invariance={};main_before={};main_after={};prefill_checks=[];totals={}
    for variant in plan['variants']:
        adapters={slot:core.FrozenStrategyInputs.from_rows(**cached,scenario='legacy',order_variant=variant)
            for slot in ('legacy','current_version')}
        logs=defaultdict(list);line_totals=defaultdict(Counter)
        for index,day in enumerate(sources.signal_days):
            assemblies=defaultdict(list);bc_inputs=[]
            def assemble(*args,**kwargs):
                assemblies[kwargs.get('selection','main')].append((args,kwargs))
                return m.assemble_day_signal(*args,**kwargs)
            def bc_mark(frame,delta,imbalance):
                bc_inputs.append((delta,imbalance))
                return b.add_bc1_markers(frame,delta,imbalance)
            old_modules=(SimpleNamespace(**{**vars(m),'assemble_day_signal':assemble}),a,
                SimpleNamespace(**{**vars(b),'add_bc1_markers':bc_mark}))
            results,daylogs,all_u,context=core.native_day(day,variant,sources,adapters,old_modules)
            old=results['legacy']
            if any(not frame.equals(results['current_version'][line]) for line,frame in old.items()):
                raise ValueError('legacy duplicate slots differ')
            consumer=bind_native(m,observations);new={}
            for selection in m.SELECTION_CHOICES:
                if len(assemblies[selection])!=2:raise ValueError('native call capture incomplete')
                args,kwargs=assemblies[selection][0]
                new['m6/'+selection]=core.finalize(consumer.assemble_day_signal(*args,**kwargs),m)
            marked=a.add_a_line_markers(new['m6/main'])
            for selection in a.SELECTION_CHOICES:
                new['s26/'+selection]=core.finalize(a.apply_selection(marked,selection),a)
            if len(bc_inputs)!=2:raise ValueError('BC1 call capture incomplete')
            new['s27/bc1']=core.finalize(b.apply_selection_bc1(b.add_bc1_markers(new['m6/main'],*bc_inputs[0])),b)
            for line,frame in new.items():
                strategy,selection=line.split('/')
                core.validate_native(frame,strategy,selection,(m,a,b))
                old_data=core.csv_bytes(core.export_frame(old[line],list(old[line].columns),m.fmt))
                ref=REF/'replay/original'/line/('T_'+day+'.csv')
                if old_data!=ref.read_bytes():raise ValueError('current baseline differs '+variant+' '+day+' '+line)
                data=core.csv_bytes(core.export_frame(frame,list(frame.columns),m.fmt))
                if data!=old_data:raise ValueError('unexpected event consumer CSV change '+day+' '+line)
                h=hashlib.sha256(data).hexdigest()
                key=day,line
                if variant=='original':invariance[key]=h
                elif h!=invariance[key]:raise ValueError('row order changed consumer output')
                dest=output/variant/line/ref.name;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(data)
                selected=sorted(frame.loc[frame.is_signal,'ts_code'])
                checks.append(dict(day=day,line=line,variant=variant,rows=len(frame),selected=selected,
                    baseline_sha256=hashlib.sha256(old_data).hexdigest(),consumer_sha256=h,
                    selected_added=[],selected_removed=[],all_fields_equal=True,reference_equal=True))
                line_totals[line].update(candidate_rows=len(frame),selected=len(selected))
                height=int(frame.max_board_height.iloc[0])
                log=(m.daily_log_row(day,frame,context['market_state'],height,height>=m.OVERHEAT_THRESHOLD)
                    if strategy=='m6' else a.daily_log_row(day,selection,frame,context['market_state'],height)
                    if strategy=='s26' else b.daily_log_row(day,frame,context['market_state'],height))
                if digest(log)!=digest(daylogs['legacy'][line]):raise ValueError('daily log changed')
                logs[line].append(log)
                if line in MAIN_LINES:
                    old_rows={r['ts_code']:r for r in old[line].to_dict('records')}
                    for row in frame.to_dict('records'):
                        code=row['ts_code'];previous=old_rows[code]
                        if variant=='original':
                            main_before[(line,day,code)]=previous;main_after[(line,day,code)]=row
                        if not row['is_signal']:continue
                        fill={MAIN_LINES[0]:fm.prefill_trade_row,MAIN_LINES[1]:fa.prefill_trade_row,MAIN_LINES[2]:fb.prefill_trade_row}[line]
                        up=m.to_float(row['up_limit'])
                        future=[d for d in base.market_days if d>day]
                        next_day=future[0] if future else None
                        cases=[('missing_auction',None),('below_limit',up*0.99 if up else None),
                            ('at_limit',up),('above_limit',up*1.01 if up else None)]
                        for label,auction in cases:
                            x,y=fill(previous,next_day,auction,up),fill(row,next_day,auction,up)
                            if x!=y:raise ValueError('trade prefill dependency differs')
                            prefill_checks.append(dict(day=day,line=line,ts_code=code,variant=variant,
                                scenario=label,equal=True,prefill_sha256=digest(y)))
            for line,rows in logs.items():
                if len(rows)!=index+1:raise ValueError('log closure differs')
            if (index+1)%5==0 or index+1==43:print('EVENT_CONSUMER',variant,index+1,'/43',flush=True)
        for line,rows in logs.items():save(output/variant/line/'daily_log.json',rows)
        totals[variant]={k:dict(v) for k,v in line_totals.items()}
        require(plan,bundle);sources.verify_inputs()
    save(output/'export_comparison.json',checks)
    save(output/'prefill_comparison.json',prefill_checks)
    recorded=recorded_trade_check(bundle,main_before,main_after)
    save(output/'recorded_trade_comparison.json',recorded)
    save(output/'summary.json',dict(status='research_consumer_validated_pending_production_integration',
        signal_days=43,dependency_days=44,event_rows=len(observations),targeted_price_cases=len(evidence),
        resolved_cases=EXPECTED_RESOLVED,scope_blockers_before=5,scope_blockers_after=2,
        variants=plan['variants'],lines=len(plan['lines']),main_lines=list(MAIN_LINES),totals=totals,
        export_checks=len(checks),candidate_rows_checked=sum(x['rows'] for x in checks),
        all_csv_fields_equal=True,baseline_reference_equal=True,selection_changes=0,order_invariant=True,
        native_metric_changes=0,lower_close_count_added=3,
        synthetic_prefill_checks=len(prefill_checks),recorded_trade_checks=recorded['summary'],
        production_deployed=False,production_writes=0,database_connections=0,api_requests=0,
        native_cli_executed=False,strict_project_admission=False,historical_availability_verified=False,
        performance_evaluated=False,prefill_return_fields_compared=True,
        trade_scope='Prefill equivalence with matched preserved ledger observations plus controlled scenarios; actual fills and returns not certified.'))
    for n,h in plan['protected_files']['files'].items():
        if sha(ROOT/n)!=h:raise ValueError('existing work changed: '+n)
    if core.TRANSPORT_ATTEMPTS:raise ValueError('transport attempted')
    require(plan,bundle);verify(CASES);verify(REF);seal(output)
    print('EVENT_CONSUMER_ACCEPTED',len(checks),sum(x['rows'] for x in checks),len(prefill_checks),flush=True)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['prepare','replay'])
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--bundle',type=Path)
    args=parser.parse_args();core.install_guards()
    if args.action=='prepare':prepare(args.output.resolve())
    else:replay(args.bundle.resolve(),args.output.resolve())
if __name__=='__main__':main()
