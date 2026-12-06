"""Freeze then replay a case-derived identity overlay, entirely offline.

Prepare writes a checksummed ledger before replay. Replay reconstructs the
ledger and v2 baseline, and changes identity comparison only. Strategy context
filtering, event-model changes, signals and returns are deliberately absent.
"""
import argparse
from collections import Counter
from copy import deepcopy
from pathlib import Path
import random

import pandas as pd

from historical_identity_replay import sha, write_json
from limit_event_normalized import verify_normalized_row_hash
from replay_non_st_research import read
from research_identity_display_v2 import event_identities as v2_identities, definition as v2_definition
from research_identity_corrections_v3 import (build_ledger, definition, digest,
    event_identities, history_digest)
from research_non_st_universe import classify
from verify_expanded_repair_candidates import verify_manifest

ROOT = Path(__file__).resolve().parents[1]
CODE = ['scripts/research_identity_corrections_v3.py', 'scripts/replay_identity_corrections_v3.py',
    'schemas/research_identity_corrections_v3.json', 'docs/research_identity_v3_primary_supplement.json',
    'scripts/research_identity_display_v2.py', 'scripts/historical_identity.py',
    'scripts/research_case_diagnosis.py', 'scripts/research_non_st_universe.py',
    'scripts/historical_identity_replay.py', 'scripts/replay_non_st_research.py',
    'scripts/limit_event_normalized.py', 'scripts/verify_expanded_repair_candidates.py',
    'schemas/research_non_st_universe_v1.json', 'schemas/research_non_st_universe_v2.json']


def new_output(path):
    if path.exists() or not path.resolve().is_relative_to(ROOT/'reports'):
        raise ValueError('new isolated report output required')


def manifest(path):
    write_json(path/'checksums.json', {str(p.relative_to(path)):sha(p)
        for p in sorted(path.rglob('*')) if p.is_file() and p.name != 'checksums.json'})


def load_inputs(plan):
    paths = {k:Path(v) for k,v in plan['paths'].items()}
    for label, value in plan['manifest_sha256'].items():
        if sha(paths[label]/'checksums.json') != value:
            raise ValueError('input manifest changed')
        verify_manifest(paths[label])
    for file, value in plan['code_sha256'].items():
        if sha(ROOT/file) != value:
            raise ValueError('frozen implementation changed')
    previous, repairs, cases = paths['previous'], paths['repairs'], paths['cases']
    events = read(previous/'evidence_final/normalized_events.json')
    history = read(previous/'identity_final/name_history.json')
    primary = read(cases/'primary_evidence.json')
    receipts = read(cases/'capture/summary.json')['receipts']
    dividends = {}
    for receipt in receipts:
        if receipt['endpoint'] not in ['dividend', 'namechange']:
            continue
        if receipt['status'] != 'captured':
            raise ValueError('uncaptured supporting response')
        file = cases/'capture'/receipt['path']
        if sha(file) != receipt['sha256']:
            raise ValueError('supporting response changed')
        rows = read(file)
        code = receipt['params']['ts_code']
        if receipt['endpoint'] == 'dividend':
            if code in dividends:
                raise ValueError('duplicate dividend capture')
            dividends[code] = rows
        else:
            frozen = [r for r in history['records'] if r['ts_code']==code]
            if history_digest(frozen) != history_digest(rows):
                raise ValueError('case history disagrees with full-window evidence')
    supplement = read(ROOT/'docs/research_identity_v3_primary_supplement.json')
    evidence_hashes = dict(primary_review=sha(cases/'primary_evidence.json'),
        supplemental_review=sha(ROOT/'docs/research_identity_v3_primary_supplement.json'),
        capture_manifest=sha(cases/'capture/checksums.json'),
        events=sha(previous/'evidence_final/normalized_events.json'),
        history=sha(previous/'identity_final/name_history.json'))
    ledger = build_ledger(events, history, primary, dividends, supplement, evidence_hashes)
    calendar = read(previous/'evidence_final/plan.json')
    snapshots = {d:read(repairs/'st_snapshots'/f'{d}.json') for d in calendar['dependency_dates']}
    return paths, events, history, ledger, calendar, snapshots


def prepare(output):
    new_output(output)
    plan = dict(paths={
        'previous':str(ROOT/'reports/expanded_integrity_20261023'),
        'repairs':str(ROOT/'reports/expanded_window_20261023/raw_repairs'),
        'cases':str(ROOT/'reports/expanded_cases_20261023')},
        policy=definition(), retrospective_case_derived=True,
        scope='identity-only overlay of the frozen 4315-event window, not approval of the expanded-window protocol',
        production_writes=0, rows_merged=False, signals_generated=False, returns_computed=False)
    plan['manifest_sha256'] = {k:sha(Path(v)/'checksums.json') for k,v in plan['paths'].items()}
    plan['code_sha256'] = {file:sha(ROOT/file) for file in CODE}
    _, _, _, ledger, _, _ = load_inputs(plan)
    output.mkdir(parents=True)
    write_json(output/'plan.json', plan)
    write_json(output/'ledger.json', ledger)
    manifest(output)
    print('IDENTITY_V3_FROZEN', len(ledger['entries']), 'exact stock-days', flush=True)


def canonical_rows(identities):
    return [dict(event_key=[d,c], **v) for (d,c),v in sorted(identities.items())]


def replay(bundle, output):
    new_output(output)
    verify_manifest(bundle)
    bundle_hash = sha(bundle/'checksums.json')
    plan = read(bundle/'plan.json')
    if plan['policy'] != definition():
        raise ValueError('policy changed after ledger freeze')
    paths, events, history, ledger, calendar, snapshots = load_inputs(plan)
    if ledger != read(bundle/'ledger.json'):
        raise ValueError('ledger not reproducible from frozen evidence')
    frame = pd.DataFrame(events)
    if (not all(verify_normalized_row_hash(row) for row in events)
            or sorted(set(frame.trade_date)) != calendar['dependency_dates']):
        raise ValueError('normalized event or dependency calendar changed')
    baseline = v2_identities(frame, history)
    if canonical_rows(baseline) != read(paths['previous']/'identity_final/identities.json'):
        raise ValueError('v2 identity baseline changed')
    before = classify(frame, snapshots, baseline)
    before['policy_id'] = v2_definition()['policy_id']
    before['display_comparisons'] = [dict(date=d,symbol=c,**v['display_comparison'])
        for (d,c),v in baseline.items() if 'display_comparison' in v]
    if digest(before) != digest(read(paths['previous']/'identity_final/scope_audit.json')):
        raise ValueError('v2 scope baseline changed')
    identities = event_identities(events, history, ledger)
    changed = sorted(k for k in baseline if baseline[k] != identities[k])
    expected = sorted((r['date'],r['symbol']) for r in ledger['entries'])
    if changed != expected:
        raise ValueError('unexpected changed identity set')
    after = classify(frame, snapshots, identities)
    after['policy_id'] = definition()['policy_id']
    old_audit = {(r['date'],r['symbol']):r for r in before['audit']}
    new_audit = {(r['date'],r['symbol']):r for r in after['audit']}
    for key in old_audit:
        if key not in changed and new_audit[key] != old_audit[key]:
            raise ValueError('unreviewed scope row changed')
        if key in changed:
            old, new = old_audit[key], new_audit[key]
            if old['reasons'] != ['identity_unknown_or_conflict'] or new['reasons']:
                raise ValueError('name correction attempted to clear another gate')
            allowed = {'scope', 'historical_name', 'reasons'}
            if any(old[k] != new[k] for k in old if k not in allowed):
                raise ValueError('nonidentity event attributes changed')
    if before['omitted_keys'] != after['omitted_keys'] or before['st_codes'] != after['st_codes']:
        raise ValueError('ST universe changed')
    # Canonical audit is invariant to event, history, review and dividend order.
    permutations = []
    for mode in ['reverse', 'shuffle_seed_20261023']:
        copied_events, copied_history, copied_ledger = deepcopy(events), deepcopy(history), deepcopy(ledger)
        if mode == 'reverse':
            copied_events.reverse(); copied_history['records'].reverse(); copied_ledger['entries'].reverse()
        else:
            rng = random.Random(20261023)
            rng.shuffle(copied_events); rng.shuffle(copied_history['records']); rng.shuffle(copied_ledger['entries'])
        reordered = event_identities(copied_events, copied_history, copied_ledger)
        # Raw-history audit uses canonical order as well as order-insensitive fingerprinting.
        if digest(canonical_rows(reordered)) != digest(canonical_rows(identities)):
            raise ValueError('order-sensitive identity result')
        permutations.append(mode)
    after['audit'].sort(key=lambda r:(r['date'],r['symbol']))
    after['issues'].sort(key=lambda r:(r['date'],r.get('symbol','')))
    result = dict(status='research_identity_overlay_reproduced_full_window_still_blocked',
        policy_id=definition()['policy_id'], frozen_bundle_sha256=bundle_hash,
        events=len(events), dependency_days=len(snapshots), signal_days=len(calendar['signal_days']),
        baseline_policy=v2_definition()['policy_id'],
        before_counts=dict(Counter(r['scope'] for r in before['audit'])),
        after_counts=dict(Counter(r['scope'] for r in after['audit'])),
        identity_corrections_applied=len(changed), unchanged_identities=len(events)-len(changed),
        changed_keys=[list(k) for k in changed], remaining_event_issues=after['issues'],
        baseline_issues_retained_in_v2=len(before['issues']),
        unchanged_st_omissions=len(after['omitted_keys']), order_invariance=permutations,
        concept_catalog_blockers_retained=['20260817','20260824'],
        source_lineage_blocker_groups_retained=4,
        retrospective_case_derived=True, unseen_validation_claim=False,
        daily_marker_status_certified=False, external_documents_archived=False,
        historical_availability='unverified', production_deployed=False,
        production_writes=0, rows_merged=False, signals_generated=False, returns_computed=False,
        source_inputs_unchanged=True)
    # Recheck all original manifests, source evidence and code before emitting success.
    load_inputs(plan)
    verify_manifest(bundle)
    if sha(bundle/'checksums.json') != bundle_hash:
        raise ValueError('frozen bundle changed during replay')
    output.mkdir(parents=True)
    write_json(output/'identities.json', canonical_rows(identities))
    write_json(output/'scope_audit.json', after)
    write_json(output/'summary.json', result)
    manifest(output)
    print('IDENTITY_V3_REPLAY', result['before_counts'], '->', result['after_counts'], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['prepare','replay'])
    parser.add_argument('--bundle', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.mode == 'prepare':
        prepare(args.output)
    else:
        if args.bundle is None:
            parser.error('--bundle required for replay')
        replay(args.bundle, args.output)


if __name__ == '__main__':
    main()
