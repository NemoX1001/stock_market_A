"""Full native decision-core factor sensitivity; offline research previews only."""
from collections import Counter, defaultdict
from pathlib import Path
from unittest.mock import patch
import argparse
import ast
import csv
import hashlib
import io
import json
import random
import shutil
import sys

import pandas as pd
import numpy as np
from capture_factor_snapshot import read, write, verify, seal, sha, new_output
from capture_adjustment_research import write_rows
from research_strategy_inputs import FrozenStrategyInputs
from research_strategy_sources import FrozenStrategySources

ROOT=Path(__file__).resolve().parents[1]
RULE='schemas/research_strategy_factor_sensitivity_v1.json'
OBSERVATIONS={'price_pct_60','gain_5d','low_pos_weak','row_hash'}
CONCEPT_SQL='SELECT trade_date, ts_code, name, con_code, hot_num FROM raw_kpl_concept_cons WHERE trade_date = :date'
RAW_SQL='SELECT trade_date, ts_code, tag, lu_time, bid_amount, status, limit_order, lu_limit_order, theme FROM raw_kpl_list WHERE trade_date = :date'
TRANSPORT_ATTEMPTS=[]


def install_guards():
    import requests
    import sqlalchemy.engine
    def deny(*a,**kw):
        TRANSPORT_ATTEMPTS.append('transport_entrypoint')
        raise RuntimeError('offline strategy core attempted transport')
    def audit(event,args):
        if event in ('socket.connect','sqlite3.connect'):
            TRANSPORT_ATTEMPTS.append(event)
            raise RuntimeError('offline strategy core attempted connection')
    requests.Session.request=deny
    sqlalchemy.engine.Engine.connect=deny
    sys.addaudithook(audit)


def code_paths():
    pending=['replay_native_strategy_factors','research_strategy_inputs','research_strategy_sources',
             'm6_daily_signal','s2_6_daily_signal','s2_7_daily_signal']
    found=set()
    while pending:
        module=pending.pop(); name='scripts/'+module+'.py'; path=ROOT/name
        if name in found or not path.is_file():
            continue
        found.add(name)
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8-sig'))):
            modules=[n.name for n in node.names] if isinstance(node,ast.Import) else [node.module] if isinstance(node,ast.ImportFrom) and node.level==0 else []
            pending.extend(m.split('.')[0] for m in modules if m and (ROOT/'scripts'/(m.split('.')[0]+'.py')).is_file())
    found.update(str(p.relative_to(ROOT)) for p in (ROOT/'schemas').glob('*.json'))
    found.update(str(p.relative_to(ROOT)) for p in (ROOT/'sql').glob('*.sql'))
    found.update(['tests/test_research_strategy_inputs.py','tests/test_research_strategy_sources.py',
                  'tests/test_replay_native_strategy_factors.py','requirements.txt'])
    return sorted(found)


def require_plan(plan):
    if plan['runtime_versions']!=dict(python=sys.version.split()[0],pandas=pd.__version__,numpy=np.__version__):
        raise ValueError('runtime versions differ from frozen plan')
    for label,info in plan['parents'].items():
        if sha(ROOT/info['path']/'checksums.json')!=info['manifest_sha256']:
            raise ValueError('prior experiment manifest changed')
    for path,digest in plan['source_refs'].items():
        if sha(ROOT/path)!=digest:
            raise ValueError('declared raw source changed')
    for path,digest in plan['code_sha256'].items():
        if sha(ROOT/path)!=digest:
            raise ValueError('active frozen code changed')


def prepare(output):
    rules=read(ROOT/RULE)
    parents={}
    for key in ('factor_parent','version_parent'):
        path=ROOT/rules[key]; verify(path)
        parents[key]=dict(path=rules[key],manifest_sha256=sha(path/'checksums.json'))
    sources=FrozenStrategySources(ROOT/rules['factor_parent'])
    paths=code_paths()
    plan=dict(policy=rules,parents=parents,source_refs=sources.source_refs,
        signal_days=sources.signal_days,source_profile=sources.profile,
        runtime_versions=dict(python=sys.version.split()[0],pandas=pd.__version__,numpy=np.__version__),
        code_sha256={n:sha(ROOT/n) for n in paths})
    new_output(output)
    for name in paths:
        dest=output/'execution_code'/name
        dest.parent.mkdir(parents=True,exist_ok=True); shutil.copyfile(ROOT/name,dest)
    write(output/'plan.json',plan); seal(output)
    print('STRATEGY_PLAN_FROZEN',len(paths),'files',len(sources.signal_days),'days',flush=True)


def ordered(frame,variant):
    indexes=list(range(len(frame)))
    if variant=='reverse':
        indexes.reverse()
    elif variant.startswith('shuffle_'):
        random.Random(int(variant.split('_')[1])).shuffle(indexes)
    elif variant!='original':
        raise ValueError('unknown input variant')
    return frame.iloc[indexes].copy().reset_index(drop=True)


def clean(value):
    if value is None or pd.isna(value):
        return None
    return value.item() if hasattr(value,'item') else value


def export_frame(frame,columns,fmt):
    return pd.DataFrame({c:[fmt(v) for v in frame[c]] for c in columns})


def csv_bytes(frame):
    stream=io.StringIO(newline='')
    frame.to_csv(stream,index=False,lineterminator='\n')
    return stream.getvalue().encode('utf-8')


def compare_frames(left,right,fmt):
    def indexed(frame):
        values={}
        for row in frame.to_dict('records'):
            key=str(row['trade_date']),str(row['ts_code'])
            if key in values:
                raise ValueError('duplicate native candidate key')
            values[key]={k:clean(v) for k,v in row.items()}
        return values
    a,b=indexed(left),indexed(right); counts=Counter(); changes=[]
    for key in sorted(a.keys()|b.keys()):
        old,new=a.get(key),b.get(key)
        if old is None or new is None:
            changes.append(dict(trade_date=key[0],ts_code=key[1],candidate_presence_changed=True,
                                before=old,after=new)); counts['candidate_presence']+=1; continue
        raw={c:dict(before=old[c],after=new[c]) for c in old if old[c]!=new[c]}
        token=[c for c in old if fmt(old[c])!=fmt(new[c])]
        for column in raw:
            counts[column]+=1
        if raw:
            changes.append(dict(trade_date=key[0],ts_code=key[1],raw_changes=raw,
                token_changed_columns=token,unexpected_columns=sorted(set(raw)-OBSERVATIONS)))
    selected_a=sorted(k for k,r in a.items() if r['is_signal'])
    selected_b=sorted(k for k,r in b.items() if r['is_signal'])
    return dict(rows_before=len(a),rows_after=len(b),changed_columns=dict(counts),
        selected_before=[list(k) for k in selected_a],selected_after=[list(k) for k in selected_b],
        selection_equal=selected_a==selected_b,
        expected_observation_only=not (set(counts)-OBSERVATIONS),changes=changes)


def validate_native(frame,strategy,selection,modules):
    m,a,b=modules
    if frame.duplicated(['trade_date','ts_code']).any() or not frame['preview'].astype(bool).all():
        raise ValueError('native preview/key invariant failed')
    eligible=~frame['excluded'].astype(bool)
    pct=pd.to_numeric(frame['price_pct_60'],errors='coerce')
    first=pd.to_numeric(frame['ll_first_time'],errors='coerce')
    if not (pct.notna()&(pct<=1/3)).eq(frame['low_pos_weak'].astype(bool)).all():
        raise ValueError('native low_pos_weak invariant failed')
    if not (first.notna()&(first<=m.SEL_F4_FIRST_TIME_MEDIAN)).eq(frame['is_sel_f4'].astype(bool)).all():
        raise ValueError('native first-seal marker invariant failed')
    base=eligible&frame['theme_leader'].astype(bool)&~frame['overheat'].astype(bool)&~frame['market_state_up'].astype(bool)
    if strategy=='m6':
        expected=base
        if selection in ('sel_f4','main_l1_f4'):
            expected=expected&frame['is_sel_f4'].astype(bool)
        if selection=='main_l1_f4':
            expected=expected&frame['layer'].eq('L1')
    else:
        strong=frame['limit_amount_ratio'].notna()&frame['seal_med'].notna()&(frame['limit_amount_ratio']>=frame['seal_med'])
        early=frame['is_sel_f4'].astype(bool); diffusion=frame['theme_diffusion_ge3'].astype(bool)
        a1=eligible&strong&early&diffusion
        masks=dict(is_a1=a1,is_a2=a1&frame['theme_leader'].astype(bool),
            is_a3=a1&frame['sentiment'].eq('热'),is_a4=a1&frame['market_state'].eq('up'),
            is_b1=eligible&strong&early&diffusion&frame['layer'].eq('L1')&frame['market_state'].isin(['down','range']))
        for column,mask in masks.items():
            if not mask.eq(frame[column].astype(bool)).all():
                raise ValueError('native A-line marker invariant failed: '+column)
        if strategy=='s26':
            expected=eligible&masks['is_'+selection]&~frame['one_word_t_open'].astype(bool)
        else:
            bc=a1&frame['theme_lead_share_delta'].notna()&(frame['theme_lead_share_delta']>=b.B_SHARE_THRESHOLD)&frame['lg_imb'].notna()&(frame['lg_imb']<=0)
            if not bc.eq(frame['is_bc1'].astype(bool)).all():
                raise ValueError('native BC1 marker invariant failed')
            expected=eligible&bc&~frame['one_word_t_open'].astype(bool)
    if not expected.eq(frame['is_signal'].astype(bool)).all():
        raise ValueError('native selection invariant failed: '+strategy+'/'+selection)
    columns=(m if strategy=='m6' else a if strategy=='s26' else b).SIGNAL_COLUMNS
    columns=[c for c in columns if c!='row_hash']
    for row in frame.to_dict('records'):
        digest=hashlib.sha256('|'.join(m.fmt(row[c]) for c in columns).encode()).hexdigest()
        if digest!=row['row_hash']:
            raise ValueError('native row_hash is not reproducible')


def finalize(frame,module):
    frame=frame.copy(); frame['preview']=True
    for column in module.BOOL_COLUMNS:
        frame[column]=frame[column].astype(bool)
    columns=[c for c in module.SIGNAL_COLUMNS if c!='row_hash']
    frame['row_hash']=module.hash_series(frame,columns)
    return frame[columns+['row_hash']]


def native_day(day,variant,sources,inputs,modules):
    m,a,b=modules; prev=sources.previous[day]
    identity=sources.identity_map(day)
    day_events=ordered(sources.events[sources.events['trade_date']==day],variant)
    prev_events=ordered(sources.events[sources.events['trade_date']==prev],variant)
    frames={d:(ordered(sources.concepts[d],variant),ordered(sources.raw[d],variant)) for d in (prev,day)}
    context={}; positions={}; closures={}; promotions={}
    for scenario,adapter in inputs.items():
        def dispatch(sql,conn,params=None,**kwargs):
            statement=' '.join(str(sql).split()); params=params or {}
            if statement in (CONCEPT_SQL,RAW_SQL):
                if conn is not adapter or set(params)!={'date'} or kwargs or params['date'] not in frames:
                    raise ValueError('unrecognized native concept read')
                index=0 if statement==CONCEPT_SQL else 1
                result=frames[params['date']][index].copy()
                adapter.audit.append(dict(kind='concepts' if index==0 else 'raw_kpl',params=params,rows=len(result)))
                return result
            return adapter.read_sql_query(sql,conn,params=params,**kwargs)
        with patch.object(pd,'read_sql_query',dispatch):
            days=list(reversed(m.recent_trading_days(adapter.conn,day,21)))
            if len(days)!=21 or days[-2]!=prev or days[-1]!=day:
                raise ValueError('native calendar dependency differs')
            prices=m.load_day_prices(adapter.conn,day); basic=m.load_stock_basic(adapter.conn)
            index=m.load_sh_index(adapter.conn,days)
            current_concept,current_raw=m.load_concept_sources(adapter.conn,day)
            previous_concept,previous_raw=m.load_concept_sources(adapter.conn,prev)
        keys=set()
        price_codes=set(prices['ts_code'])
        for _,event in day_events[day_events['event_type']=='U'].iterrows():
            streak=m.board_streak_from_event(event)
            if streak is not None and pd.notna(streak) and int(streak)<=4 and str(event['ts_code']) in price_codes:
                keys.add((day,str(event['ts_code'])))
        codes=sorted(code for _,code in keys)
        positions[scenario]=m.load_position_features(adapter.conn,day,codes)
        lg=b.load_lg_imbalance(adapter.conn,day,codes)
        promotions[scenario]=adapter.promotion_inputs(day,prev_events)
        closures[scenario]=adapter.closure_audit(day,codes,promotions[scenario]['prev_first_board_codes'])
        sh_map={str(r.trade_date):m.to_float(r.pct_chg) for r in index.itertuples(index=False)}
        state=m.market_state(m.sh_cum20_single(sh_map,days),m.S2_CONTRACT)
        context[scenario]=dict(prices=prices,basic=basic,sh_map=sh_map,state=state,keys=keys,lg=lg,
            concepts=current_concept,raw=current_raw,previous_concepts=previous_concept,previous_raw=previous_raw)
    left,right=context.values()
    for field in ('prices','basic','concepts','raw','previous_concepts','previous_raw'):
        pd.testing.assert_frame_equal(left[field],right[field])
    if any(left[k]!=right[k] for k in ('sh_map','state','keys','lg')) or promotions['legacy']!=promotions['current_version']:
        raise ValueError('nonfactor scenario inputs differ')
    # Nonfactor native concept work is shared once within an order variant.
    theme,csd=m.concept_theme_features(left['concepts'],left['raw'],left['keys'])
    delta=b.concept_share_delta_map(left['concepts'],left['raw'],left['previous_concepts'],left['previous_raw'])
    results={}; logs={}
    for scenario in inputs:
        outputs={}
        for selection in m.SELECTION_CHOICES:
            outputs['m6/'+selection]=finalize(m.assemble_day_signal(day_events,
                set(promotions[scenario]['prev_first_board_codes']),promotions[scenario]['observed_promotion_count'],
                theme,csd,left['prices'],left['basic'],left['sh_map'].get(day),left['state'],selection=selection,
                position_map=positions[scenario],identity_map=identity),m)
        main=outputs['m6/main']
        a_marked=a.add_a_line_markers(main)
        for selection in a.SELECTION_CHOICES:
            outputs['s26/'+selection]=finalize(a.apply_selection(a_marked,selection),a)
        outputs['s27/bc1']=finalize(b.apply_selection_bc1(b.add_bc1_markers(main,delta,left['lg'])),b)
        results[scenario]=outputs; logs[scenario]={}
        for line,frame in outputs.items():
            strategy,selection=line.split('/'); validate_native(frame,strategy,selection,modules)
            height=int(frame['max_board_height'].iloc[0])
            logs[scenario][line]=(m.daily_log_row(day,frame,left['state'],height,height>=m.OVERHEAT_THRESHOLD) if strategy=='m6'
                else a.daily_log_row(day,selection,frame,left['state'],height) if strategy=='s26'
                else b.daily_log_row(day,frame,left['state'],height))
    all_u=[]; included=set(results['legacy']['m6/main']['ts_code'])
    for _,event in day_events[day_events['event_type']=='U'].iterrows():
        code=str(event['ts_code']); streak=m.board_streak_from_event(event)
        reason=None if code in included else 'board_streak_unknown' if streak is None or pd.isna(streak) else 'board_streak_above_4' if int(streak)>4 else 'T_price_missing'
        all_u.append(dict(trade_date=day,ts_code=code,native_candidate_included=code in included,skip_reason=reason,
            board_streak=clean(streak),historical_identity_status=identity.get(code,{}).get('status')))
    context_audit=dict(day=day,variant=variant,candidate_keys=[list(k) for k in sorted(left['keys'])],
        theme_leaders=[list(k) for k in sorted(k for k,v in theme.items() if v)],
        share_delta=[dict(trade_date=d,ts_code=code,value=clean(v)) for (d,code),v in sorted(delta.items()) if (d,code) in left['keys']],
        market_state=left['state'],promotions=promotions,closures=closures,
        admission=sources.gate_audit(day),native_cli_executed=False,nonfactor_concepts_shared_within_variant=True)
    return results,logs,all_u,context_audit


def replay(bundle,output):
    verify(bundle); plan=read(bundle/'plan.json'); require_plan(plan)
    import m6_daily_signal as m
    import s2_6_daily_signal as a
    import s2_7_daily_signal as b
    modules=m,a,b; rules=plan['policy']
    sources=FrozenStrategySources(ROOT/rules['factor_parent'])
    if sources.source_refs!=plan['source_refs']:
        raise ValueError('effective source references changed')
    new_output(output)
    write(output/'source_profile.json',sources.profile)
    base=FrozenStrategyInputs(ROOT/rules['factor_parent'],ROOT/rules['version_parent'])
    cached=dict(prices=base.prices,basic=base.basic,index=base.index,market_days=base.market_days,
        moneyflow=base.moneyflow,raw_history=base.raw_history,version_rows=base.version_rows)
    write(output/'input_cache_provenance.json',dict(**base.source_info,
        cache_semantics='verified once; from_rows deep-copies each scenario/variant; no mutable instances shared'))
    variant_summaries={}
    for variant in rules['variants']:
        require_plan(plan)
        adapters={s:FrozenStrategyInputs.from_rows(**cached,scenario=s,order_variant=variant) for s in rules['scenarios']}
        comparisons=[]; differences=[]; all_u=[]; contexts=[]; logs={s:defaultdict(list) for s in adapters}
        totals={line:Counter() for line in rules['lines']}
        for i,day in enumerate(plan['signal_days']):
            results,daily,ua,context=native_day(day,variant,sources,adapters,modules)
            all_u.extend(ua); contexts.append(context)
            for line in rules['lines']:
                old,new=(results[s][line] for s in rules['scenarios'])
                result=compare_frames(old,new,m.fmt); details=result.pop('changes')
                comparison=dict(day=day,line=line,**result,daily_log_equal=daily['legacy'][line]==daily['current_version'][line])
                comparisons.append(comparison)
                differences.extend(dict(line=line,**r) for r in details)
                t=totals[line]; t['candidate_rows']+=len(old); t['signals_legacy']+=int(old['is_signal'].sum()); t['signals_current']+=int(new['is_signal'].sum())
                t['selection_changed_days']+=not result['selection_equal']; t['nonposition_changed_days']+=not result['expected_observation_only']
                t['daily_log_changed_days']+=not comparison['daily_log_equal']
                for column,count in result['changed_columns'].items():
                    t['changed_'+column]+=count
                for scenario in adapters:
                    frame=results[scenario][line]
                    dest=output/variant/scenario/line/('T_'+day+'.csv'); dest.parent.mkdir(parents=True,exist_ok=True)
                    dest.write_bytes(csv_bytes(export_frame(frame,list(frame.columns),m.fmt)))
                    logs[scenario][line].append(daily[scenario][line])
            if (i+1)%5==0 or i==len(plan['signal_days'])-1:
                print('NATIVE_CORE',variant,i+1,'/',len(plan['signal_days']),flush=True)
        if len(all_u)!=2601 or len({(r['trade_date'],r['ts_code']) for r in all_u})!=2601:
            raise ValueError('all-U audit closure differs')
        for scenario in adapters:
            for line,rows in logs[scenario].items():
                write(output/variant/scenario/line/'daily_log.json',rows)
            write(output/variant/scenario/'query_audit.json',adapters[scenario].audit)
        write(output/variant/'comparisons.json',comparisons)
        write_rows(output/variant/'factor_differences.jsonl.gz',differences)
        write_rows(output/variant/'all_U_audit.jsonl.gz',all_u)
        write_rows(output/variant/'context_audit.jsonl.gz',contexts)
        summary=dict(variant=variant,signal_days=43,all_U_windows=2601,
            skipped_U_windows=sum(not r['native_candidate_included'] for r in all_u),
            lines={k:dict(v) for k,v in totals.items()},
            factor_selection_invariant=all(r['selection_equal'] for r in comparisons),
            factor_nonposition_invariant=all(r['expected_observation_only'] for r in comparisons),
            daily_logs_invariant=all(r['daily_log_equal'] for r in comparisons))
        write(output/variant/'summary.json',summary); variant_summaries[variant]=summary
        sources.verify_inputs(); require_plan(plan)
    order_results=[]
    for variant in rules['variants'][1:]:
        for scenario in rules['scenarios']:
            for line in rules['lines']:
                changed=Counter(); selected_changed=[]; row_changes=0
                for day in plan['signal_days']:
                    path=Path(scenario)/line/('T_'+day+'.csv')
                    original=pd.read_csv(output/'original'/path,dtype=str,keep_default_na=False)
                    other=pd.read_csv(output/variant/path,dtype=str,keep_default_na=False)
                    # CSV tokens intentionally remain strings; preserve is_signal semantics.
                    old_keys=set(zip(original.loc[original['is_signal']=='1','trade_date'],original.loc[original['is_signal']=='1','ts_code']))
                    new_keys=set(zip(other.loc[other['is_signal']=='1','trade_date'],other.loc[other['is_signal']=='1','ts_code']))
                    if old_keys!=new_keys:
                        selected_changed.append(dict(day=day,before=[list(k) for k in sorted(old_keys)],after=[list(k) for k in sorted(new_keys)]))
                    merged=original.merge(other,on=['trade_date','ts_code'],suffixes=('_before','_after'),validate='one_to_one')
                    if len(merged)!=len(original) or len(merged)!=len(other):
                        changed['candidate_presence']+=1
                    for column in original.columns:
                        if column not in ('trade_date','ts_code'):
                            count=int((merged[column+'_before']!=merged[column+'_after']).sum())
                            if count:
                                changed[column]+=count
                    row_changes+=int((merged['row_hash_before']!=merged['row_hash_after']).sum())
                order_results.append(dict(variant=variant,scenario=scenario,line=line,
                    changed_columns=dict(changed),row_hash_changed_rows=row_changes,selection_changed_days=selected_changed))
    write(output/'order_drift.json',order_results)
    summary=dict(status='native_decision_core_factor_sensitivity_completed',signal_days=43,scenarios=rules['scenarios'],
        variants=rules['variants'],lines=rules['lines'],research_candidate_outputs_generated=True,
        factor_selection_invariant=all(v['factor_selection_invariant'] for v in variant_summaries.values()),
        factor_nonposition_invariant=all(v['factor_nonposition_invariant'] for v in variant_summaries.values()),
        factor_daily_logs_invariant=all(v['daily_logs_invariant'] for v in variant_summaries.values()),
        native_signal_export_order_invariant=not any(r['changed_columns'] for r in order_results),
        native_selection_order_invariant=not any(r['selection_changed_days'] for r in order_results),
        order_comparison_scope='all signal CSV tokens/hashes and selected keys; not every intermediate or query receipt',
        variant_summaries=variant_summaries,transport_attempts=TRANSPORT_ATTEMPTS,
        strict_project_admission=False,native_cli_executed=False,production_writes=0,database_connections=0,
        api_requests=0,production_signals_generated=False,returns_computed=False)
    if TRANSPORT_ATTEMPTS:
        raise ValueError('offline transport guard was triggered')
    write(output/'summary.json',summary); require_plan(plan); sources.verify_inputs(); seal(output)
    print('NATIVE_CORE_COMPLETE',summary['factor_selection_invariant'],summary['native_signal_export_order_invariant'],flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['prepare','replay']); parser.add_argument('--bundle',type=Path)
    parser.add_argument('--output',type=Path,required=True); args=parser.parse_args()
    install_guards()
    if args.action=='prepare':
        prepare(args.output)
    else:
        replay(args.bundle,args.output)


if __name__=='__main__':
    main()
