from historical_identity import resolve_identity


def row(**kw):
    return dict(ts_code='603838.SH', name='*ST四通', start_date='20261001',
                end_date='20261009', ann_date='20260930', **kw)


def test_boundaries_and_st():
    for day in ['20261001', '20261009']:
        r = resolve_identity('603838.SH', day, [row()])
        assert r['st_name_flag'] is True and not r['eligible_non_st']
    assert resolve_identity('603838.SH', '20261010', [row()])['status'] == 'unknown'


def test_conflict_does_not_use_current_name():
    r = resolve_identity('603838.SH', '20261009', [row()], event_names=['四通股份'])
    assert r['status'] == 'conflict' and r['st_name_flag'] is None


def test_missing_overlapping_and_malformed():
    for records in [[], [row(), row()], [{**row(), 'start_date': 'bad'}], [{**row(), 'end_date': '20260901'}]]:
        assert not resolve_identity('603838.SH', '20261009', records)['eligible_non_st']


def test_publication_unknown_or_future():
    for ann in [None, '', '20261010', '20261301']:
        r = resolve_identity('603838.SH', '20261009', [{**row(), 'ann_date': ann}])
        assert r['status'] == 'unknown'


def test_non_st_and_other_symbol():
    records = [{**row(), 'name': '四通股份', 'end_date': None}, {**row(), 'ts_code': '000001.SZ'}]
    r = resolve_identity('603838.SH', '20261009', records, event_names=['四通股份'])
    assert r['eligible_non_st'] and r['historical_availability'] == 'unverified'


def test_fullwidth_and_whitespace_are_equivalent():
    records = [{**row(), 'name': '张裕A'}]
    result = resolve_identity('603838.SH', '20261009', records, event_names=['张  裕Ａ'])
    assert result['status'] == 'name_evidence_consistent'
    assert result['eligible_non_st']
