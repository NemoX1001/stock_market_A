"""Validated member heat and deterministic concept selection shared by production signals.

Heat belongs to a stock-concept membership. Aggregated heat is only a max-member
proxy; it must not replace member heat when choosing a stock's lead concept.
"""
import math
import pandas as pd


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
