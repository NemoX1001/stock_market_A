"""Pure calendar/presence preflight; positive counts never certify completeness."""
import statistics

from research_non_st_universe import date,dependency_calendar

SOURCE_TABLES = ('daily_price','raw_limit_list_d','raw_kpl_list','raw_kpl_concept_cons','stock_moneyflow')


def build_plan(protocol,calendar):
    if protocol.get('no_shortening') is not True or protocol.get('returns_computed') is not False:
        raise ValueError('invalid research protocol')
    start,end = protocol['window_start'],protocol['window_end']
    if date(start)>date(end):
        raise ValueError('invalid window')
    days = sorted(r['cal_date'] for r in calendar if r.get('is_open')==1 and start<=r['cal_date']<=end)
    previous = dependency_calendar(calendar,days)
    development = protocol['development_days']
    if len(set(development))!=len(development) or not set(development).issubset(days):
        raise ValueError('development days must be unique open dates inside window')
    opens = sorted(r['cal_date'] for r in calendar if r['is_open']==1)
    warmup = {}
    for day in days:
        last = [d for d in opens if d<=day][-21:]
        if len(last)!=21:
            raise ValueError('insufficient calendar warmup')
        warmup[day] = last
    return dict(protocol_id=protocol['protocol_id'],signal_days=days,previous=previous,
        dependency_dates=sorted(set(days)|set(previous.values())),warmup=warmup,
        warmup_dates=sorted({d for group in warmup.values() for d in group}),
        roles={d:'development' if d in development else 'historical_extension' for d in days},
        interpretation=protocol['interpretation'])


def assess(plan,coverage,index):
    """coverage[table][day] contains rows/unique_keys and optional concepts."""
    missing,review,days = [],[],[]
    concept_counts = [coverage.get('raw_kpl_concept_cons',{}).get(d,{}).get('concepts',0)
                      for d in plan['dependency_dates']]
    positive = [n for n in concept_counts if n>0]
    reference = statistics.median(positive) if positive else None
    for day in plan['dependency_dates']:
        entries = {}
        required = SOURCE_TABLES if day in plan['signal_days'] else SOURCE_TABLES[:-1]
        for table in required:
            row = coverage.get(table,{}).get(day,dict(rows=0,unique_keys=0))
            entries[table] = row
            n,u = row['rows'],row['unique_keys']
            if type(n) is not int or type(u) is not int or min(n,u)<0 or u>n:
                raise ValueError('invalid row counts')
            if n==0:
                missing.append(dict(date=day,table=table,reason='absent_or_unproven_empty'))
            elif n!=u:
                review.append(dict(date=day,table=table,reason='duplicate_business_keys'))
            if table=='raw_kpl_concept_cons' and n>0 and reference and row.get('concepts',0)<reference/2:
                review.append(dict(date=day,table=table,reason='small_concept_catalog_review',
                    concepts=row.get('concepts',0),median_reference=reference,
                    note='heuristic review trigger, not proof that a fixed catalog size is required'))
        days.append(dict(date=day,role=plan['roles'].get(day,'prior_dependency'),coverage=entries))
    warmup_issues = []
    for day in plan['warmup_dates']:
        prices = coverage.get('daily_price',{}).get(day,{}).get('rows',0)
        idx = index.get(day,{})
        if prices<=0:
            warmup_issues.append(dict(date=day,table='daily_price',reason='calendar_warmup_missing'))
        if idx.get('rows',0)!=1 or idx.get('nonnull_pct',0)!=1:
            warmup_issues.append(dict(date=day,table='index_daily',reason='index_warmup_missing_or_invalid'))
    return dict(status='blocked_preflight' if missing or review or warmup_issues else 'presence_pass_details_unverified',
        signal_days=plan['signal_days'],date_count=len(plan['signal_days']),
        development_count=sum(r=='development' for r in plan['roles'].values()),
        historical_extension_count=sum(r=='historical_extension' for r in plan['roles'].values()),
        days=days,missing=missing,review=review,warmup_issues=warmup_issues,
        detailed_identity_source_and_batch_certification=False,returns_computed=False,
        execution_ready=False,no_dates_skipped=True)
