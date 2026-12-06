"""Deterministic concept factors, opt-in research only. Never patches legacy code."""
import json
import math
from pathlib import Path

import pandas as pd

import m6_daily_signal as m6
import s2_6_daily_signal as a1
import s2_7_daily_signal as bc1
from historical_identity_replay import LINES
from kpl_concept_research import concept_day_metrics, stock_event_day
from source_coverage_sensitivity import context_metrics

CONTRACT_PATH = Path(__file__).resolve().parents[1]/'schemas/research_concept_determinism_v1.json'


def contract():
    value = json.loads(CONTRACT_PATH.read_text())
    if value['policy_id']!='research_concept_determinism_v1' or value['outputs_preview'] is not True:
        raise ValueError('invalid deterministic research contract')
    return value


def canonical(frame,keys):
    if not set(keys).issubset(frame.columns) or frame[keys].isna().any().any():
        raise ValueError('missing business key')
    if frame.duplicated(keys).any():
        raise ValueError('duplicate business key')
    if any(not isinstance(x,str) or not x.strip() for c in keys for x in frame[c]):
        raise ValueError('invalid business key')
    return frame.sort_values(keys,kind='stable').reset_index(drop=True).copy()


def prepare_concepts(frame):
    out = canonical(frame,['trade_date','ts_code','con_code'])
    if not {'hot_num','name'}.issubset(out.columns):
        raise ValueError('missing concept attributes')
    values = []
    for value in out.hot_num:
        try:
            if isinstance(value,bool):
                raise ValueError('boolean heat')
            number = float(value)
            if not math.isfinite(number) or number<0 or not number.is_integer():
                raise ValueError('invalid heat')
        except (TypeError,ValueError,OverflowError) as exc:
            raise ValueError('missing or invalid member heat') from exc
        values.append(number)
    out['hot_num'] = values
    if out.name.isna().any() or out.name.map(lambda x:not isinstance(x,str) or not x.strip()).any():
        raise ValueError('missing concept name')
    if out.groupby(['trade_date','ts_code'])['name'].nunique().gt(1).any():
        raise ValueError('conflicting concept names')
    return out


def deterministic_metrics(concepts,raw):
    """Counts/shares retain frozen semantics; only heat summary is replaced."""
    concepts = prepare_concepts(concepts)
    raw = canonical(raw,['trade_date','ts_code','tag'])
    metrics = concept_day_metrics(concepts,stock_event_day(raw))
    aggregate = concepts.groupby(['trade_date','ts_code']).hot_num.max()
    metrics['max_member_hot_num'] = [aggregate.loc[(d,c)] for d,c in
        zip(metrics.trade_date,metrics.concept_code)]
    metrics['hot_num'] = metrics.max_member_hot_num
    metrics['hot_rank'] = metrics.groupby('trade_date').hot_num.rank(method='min',ascending=False).astype(int)
    return metrics.sort_values(['trade_date','concept_code'],kind='stable').reset_index(drop=True)


def lead_concepts(concepts,now,previous):
    """Never choose a tie using share changes, availability or future returns."""
    frame = prepare_concepts(concepts)
    if frame.trade_date.nunique()!=1:
        raise ValueError('one membership session required')
    for metrics in (now,previous):
        if metrics.duplicated(['trade_date','concept_code']).any():
            raise ValueError('duplicate concept metrics')
        if metrics.trade_date.nunique()>1:
            raise ValueError('one session per concept-metrics input required')
    day = str(frame.trade_date.iloc[0])
    if not now.empty and not now.trade_date.eq(day).all():
        raise ValueError('current share session does not match membership')
    if not previous.empty and not previous.trade_date.lt(day).all():
        raise ValueError('previous share session must precede membership')
    current = now.set_index('concept_code').u_market_share.to_dict()
    prior = previous.set_index('concept_code').u_market_share.to_dict()
    chosen = frame.sort_values(['trade_date','con_code','hot_num','ts_code'],
        ascending=[True,True,False,True],kind='stable').drop_duplicates(['trade_date','con_code'])
    maxima = frame.groupby(['trade_date','con_code']).hot_num.transform('max')
    ties = frame[frame.hot_num.eq(maxima)].groupby(['trade_date','con_code']).ts_code.agg(
        lambda values:sorted(values)).to_dict()
    def share(value):
        if value is None or pd.isna(value):
            return None
        number = float(value)
        if not math.isfinite(number) or not 0<=number<=1:
            raise ValueError('invalid concept share')
        return number
    mapping,audit = {},[]
    for row in chosen.itertuples(index=False):
        x,y = share(current.get(row.ts_code)),share(prior.get(row.ts_code))
        delta = round(x-y,8) if x is not None and y is not None else None
        key = (str(row.trade_date),str(row.con_code))
        mapping[key] = delta
        audit.append(dict(date=key[0],symbol=key[1],concept=row.ts_code,
            member_hot_num=row.hot_num,tied_top_concepts=ties[key],share_now=x,share_previous=y,
            delta=delta,reason='selected' if delta is not None else 'missing_share_dependency'))
    return mapping,audit


def concept_features(concepts,raw,candidates,metrics):
    # Frozen non-heat calculations are reused; the heat observation is replaced
    # without broadcasting aggregate heat into member rows used by BC1.
    leader,group = m6.concept_theme_features(concepts,raw,candidates)
    if not group.empty:
        heat = metrics.set_index(['trade_date','concept_code']).max_member_hot_num
        members = concepts[['trade_date','ts_code','con_code']].copy()
        members['heat_proxy'] = [heat.loc[(d,c)] for d,c in zip(members.trade_date,members.ts_code)]
        maximum = members.groupby(['trade_date','con_code']).heat_proxy.max()
        group['max_hot_num'] = [maximum.loc[key] for key in group.index]
    return leader,group


def build_lines(events,raw,concepts,prices,basic,positions,identities,day,prev,index_pct,market_value,lg_imb):
    events = canonical(events,['trade_date','ts_code'])
    prices = canonical(prices,['trade_date','ts_code'])
    cs = {d:prepare_concepts(concepts[d]) for d in (prev,day)}
    ev = {d:canonical(raw[d],['trade_date','ts_code','tag']) for d in (prev,day)}
    first,promotion,market_metrics,_ = context_metrics(events,ev,cs,prices,day,prev)
    metrics = {d:deterministic_metrics(cs[d],ev[d]) for d in (prev,day)}
    now = events[events.trade_date.eq(day)].copy()
    codes = set(prices.ts_code)
    candidates = set()
    for row in now[now.event_type.eq('U')].to_dict('records'):
        streak = m6.board_streak_from_event(row)
        if streak is not None and not pd.isna(streak) and int(streak)<=4 and row['ts_code'] in codes:
            candidates.add((day,row['ts_code']))
    leader,group = concept_features(cs[day],ev[day],candidates,metrics[day])
    frame = m6.assemble_day_signal(now,first,promotion,leader,group,prices,basic,index_pct,
        market_value,selection='main_l1_f4',position_map=positions,identity_map=identities)
    frames = dict(m6=frame,s26=a1.apply_selection(a1.add_a_line_markers(frame.copy()),'a1'))
    delta,audit = lead_concepts(cs[day],metrics[day],metrics[prev])
    frames['s27'] = bc1.apply_selection_bc1(bc1.add_bc1_markers(frame.copy(),delta,lg_imb))
    for folder,module,_ in LINES:
        for column in module.BOOL_COLUMNS:
            frames[folder][column] = frames[folder][column].astype(bool)
        frames[folder]['preview'] = 1
    return frames,market_metrics,metrics,audit


def encoded_signal(frame,folder):
    module = next(m for f,m,_ in LINES if f==folder)
    columns = [c for c in module.SIGNAL_COLUMNS if c!='row_hash']
    out = frame.copy()
    out['preview'] = 1
    out['row_hash'] = m6.hash_series(out,columns)
    if folder!='m6':
        out = pd.DataFrame({c:[m6.fmt(v) for v in out[c]] for c in columns+['row_hash']})
    return out[columns+['row_hash']].to_csv(index=False).encode('utf-8')
