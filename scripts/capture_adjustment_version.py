"""Freeze and capture a full current-provider factor scenario, then compare offline."""
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
import argparse
import fcntl
import hashlib
import json
import shutil
import time

from capture_factor_snapshot import read, write, sha, verify, seal, new_output
from capture_adjustment_research import write_rows, load_parent
from capture_catalog_coverage import envelope
from research_adjustment_overlay import validate_factor_rows
from research_response_evidence import (request_evidence, read_evidence_payload,
    TransientHTTP, TransportFailure, HardResponseError)
from research_adjustment_version import derive_scope, build_version, compare_version, check_order_invariance

ROOT = Path(__file__).resolve().parents[1]
RULE = 'schemas/research_adjustment_version_v1.json'
CODE = [RULE, 'scripts/capture_adjustment_version.py', 'scripts/research_adjustment_version.py',
    'scripts/research_response_evidence.py', 'tests/test_capture_adjustment_version.py',
    'tests/test_research_adjustment_version.py', 'tests/test_research_response_evidence.py',
    'scripts/capture_factor_snapshot.py', 'scripts/capture_adjustment_research.py',
    'scripts/capture_catalog_coverage.py', 'scripts/research_catalog_coverage.py',
    'scripts/research_factor_snapshot.py', 'scripts/research_adjustment_overlay.py',
    'scripts/research_expanded_integrity.py', 'scripts/probe_limit_event_sources.py',
    'scripts/runtime.py', 'scripts/git_repro.py',
    'scripts/m6_daily_signal.py', 'scripts/s2_6_daily_signal.py', 'scripts/s2_7_daily_signal.py',
    'scripts/verify_adjustment_position_parity.py', 'scripts/verify_adjustment_version_parity.py']


def stamp():
    return datetime.now(timezone.utc).isoformat()


def keyset(rows):
    return {(r['ts_code'], r['trade_date']) for r in rows}


def make_queries(days, sentinels, rules):
    result = []
    if len(set(days)) != len(days) or not set(sentinels) <= set(days):
        raise ValueError('invalid fixed query days')
    size = rules['pagination']['requested_page_size']
    for phase, selected in [('full', sorted(days)), ('closing', sorted(sentinels))]:
        for day in selected:
            for page in range(rules['pagination']['fixed_pages_per_day']):
                result.append(dict(id=f'q{len(result):04d}', phase=phase, day=day,
                    params=dict(trade_date=day, limit=size, offset=page * size)))
    if len(result) * rules['max_attempts_per_query_including_resumes'] > rules['request_budget']:
        raise ValueError('worst-case requests exceed budget')
    return result


def require_plan(plan):
    for label in ('parent', 'prior_experiment'):
        root = ROOT / plan['policy'][label]
        if sha(root / 'checksums.json') != plan[label + '_manifest_sha256']:
            raise ValueError('prior evidence manifest changed')
    for name, digest in plan['parent_files'].items():
        if sha(ROOT / plan['policy']['parent'] / name) != digest:
            raise ValueError('parent evidence changed')
    for name, digest in plan['code_sha256'].items():
        if sha(ROOT / name) != digest:
            raise ValueError('active code changed; freeze a new experiment')


def prepare(output):
    rules = read(ROOT / RULE)
    parent = ROOT / rules['parent']; prior = ROOT / rules['prior_experiment']
    verify(parent); verify(prior)
    history = load_parent(parent)
    windows = read(prior / 'frozen/windows.json')
    scope = derive_scope(history, windows)
    expected = scope['expected_keys']
    panel = scope['dependency_history_rows']
    days = sorted({r['trade_date'] for r in expected})
    observed = (len(windows), len(expected), len({r['ts_code'] for r in expected}), len(days),
                sum(r['adj_factor'] is None for r in panel))
    if observed != (2601, 87286, 1312, 136, 38996):
        raise ValueError('fixed panel dimensions changed')
    sentinels = [days[0], days[len(days) // 2], days[-1]]
    if sentinels != rules['closing_sentinel_days']:
        raise ValueError('sentinel selection changed')
    plan = dict(policy=rules, created_at=stamp(), days=days, sentinels=sentinels,
        parent_manifest_sha256=sha(parent / 'checksums.json'),
        prior_experiment_manifest_sha256=sha(prior / 'checksums.json'),
        parent_files={name: sha(parent / name) for name in [
            'capture/position_history_before.jsonl.gz', 'capture/position_history_window.jsonl.gz',
            'capture/schema_stock_db.jsonl.gz', 'missing_adjustment_keys.jsonl.gz',
            'short_history_observations.json']},
        queries=make_queries(days, sentinels, rules), code_sha256={name: sha(ROOT / name) for name in CODE})
    if len(plan['queries']) != rules['expected_queries']:
        raise ValueError('query count changed')
    new_output(output)
    write_rows(output / 'expected_keys.jsonl.gz', expected)
    write_rows(output / 'panel_raw.jsonl.gz', panel)
    write(output / 'windows.json', windows)
    write(output / 'scope_audit.json', {k: v for k, v in scope.items()
        if k not in ('expected_keys', 'dependency_history_rows')})
    for name in CODE:
        dest = output / 'execution_code' / name
        dest.parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(ROOT / name, dest)
    write(output / 'plan.json', plan); seal(output)
    print('VERSION_PLAN_FROZEN', len(expected), 'keys', len(plan['queries']), 'queries', flush=True)


def validate_ledger(plan, journal):
    known = {q['id']: q for q in plan['queries']}; counts = defaultdict(int); done = set()
    if len(journal['attempts']) > plan['policy']['request_budget']:
        raise ValueError('request budget exceeded')
    for item in journal['attempts']:
        ident = item['query']; counts[ident] += 1
        if (ident not in known or item['params'] != known[ident]['params'] or item['attempt'] != counts[ident]
                or counts[ident] > plan['policy']['max_attempts_per_query_including_resumes']
                or ident in done or item['status'] not in ('started', 'success', 'retryable_failure', 'hard_failed')):
            raise ValueError('invalid cumulative request ledger')
        if item['status'] == 'success':
            done.add(ident)


def response_rows(captured, item):
    path = (captured / item['path']).resolve()
    if not path.is_relative_to(captured.resolve()):
        raise ValueError('evidence path outside capture')
    payload = read_evidence_payload(path, item['sha256'])
    if item['http_status'] != 200 or type(item.get('provider_code')) is not int or item['provider_code'] != 0:
        raise ValueError('invalid successful receipt status')
    rows = envelope(payload)
    if item['rows'] != len(rows):
        raise ValueError('response row count changed')
    return rows


def collect(plan, captured, journal, phase, expected):
    known = {q['id']: q for q in plan['queries']}
    wanted = keyset(expected); seen = set(); result = []
    for item in journal['attempts']:
        q = known[item['query']]
        if item['status'] != 'success' or q['phase'] != phase:
            continue
        for row in validate_factor_rows(response_rows(captured, item), trade_date=q['day']):
            key = row['ts_code'], row['trade_date']
            if key in seen:
                raise ValueError('duplicate business key across pages')
            seen.add(key)
            if key in wanted:
                result.append(row)
    return validate_factor_rows(result)


def coverage(expected, observed):
    missing = keyset(expected) - keyset(observed)
    return dict(status='complete' if not missing else 'blocked_missing_keys', expected=len(expected),
        observed=len(keyset(expected) & keyset(observed)),
        missing=[dict(ts_code=c, trade_date=d) for c, d in sorted(missing)])


def stability_gate(full, closing, expected, days):
    wanted = [r for r in expected if r['trade_date'] in days]
    result = coverage(wanted, closing)
    left = {(r['ts_code'], r['trade_date']): r['adj_factor'] for r in full}
    right = {(r['ts_code'], r['trade_date']): r['adj_factor'] for r in closing}
    conflicts = [dict(ts_code=c, trade_date=d, first=left[c, d], closing=right[c, d])
        for c, d in sorted(keyset(wanted) & right.keys()) if left[c, d] != right[c, d]]
    result.update(status='matched' if not result['missing'] and not conflicts else 'blocked_stability',
        conflicts=conflicts, atomic_provider_snapshot_certified=False)
    return result


class CaptureHardError(ValueError):
    pass


def observation_fingerprints(comparison):
    """Hashes cover only the declared observations, never a signal CSV row."""
    rows = []
    changed = dict(current_vs_legacy=0, current_vs_strict_original=0)
    for row in comparison['windows']:
        result = {name: row[name] for name in ('ts_code', 'trade_date')}
        for mode in ('legacy', 'strict_original', 'current_version'):
            payload = dict(values=row[mode]['values'], low_pos_weak=row['low_pos_weak'][mode])
            encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                 separators=(',', ':'), allow_nan=False).encode()
            result[mode] = hashlib.sha256(encoded).hexdigest()
        changed['current_vs_legacy'] += result['current_version'] != result['legacy']
        changed['current_vs_strict_original'] += result['current_version'] != result['strict_original']
        rows.append(result)
    return dict(scope='position values and low_pos_weak only', signal_csv_row_hashes_recomputed=False,
                changed_counts=changed, windows=rows)


def safe_receipt(receipt, output):
    result = dict(receipt)
    path = Path(result['path']).resolve()
    if not path.is_relative_to(output.resolve()) or sha(path) != result['sha256']:
        raise ValueError('unrelated response evidence')
    result['path'] = str(path.relative_to(output.resolve()))
    return result


def run_queries(plan, bundle, output, session, token, *, resume=False, validate_inputs=lambda: None):
    """Budget-preserving core; caller validates/fixes output location and holds lock."""
    rules = plan['policy']
    journal = read(output / 'journal.json') if resume else dict(bundle=str(bundle.resolve()),
        bundle_manifest_sha256=sha(bundle / 'checksums.json'), started_at=stamp(), status='running', attempts=[])
    if (journal['bundle_manifest_sha256'] != sha(bundle / 'checksums.json')
            or Path(journal['bundle']).resolve() != bundle.resolve()):
        raise ValueError('unrelated frozen input')
    validate_ledger(plan, journal)
    expected = read(bundle / 'expected_keys.jsonl.gz')
    last = time.monotonic(); full_checked = False
    try:
        for i, query in enumerate(plan['queries']):
            if query['phase'] == 'closing' and not full_checked:
                full = collect(plan, output, journal, 'full', expected)
                complete = coverage(expected, full)
                write(output / 'full_coverage.json', complete); full_checked = True
                if complete['status'] != 'complete':
                    journal.update(status='blocked_missing_keys', finished_at=stamp())
                    write(output / 'journal.json', journal); seal(output); return 2
                print('VERSION_FULL_COVERAGE', complete['observed'], flush=True)
            previous = [x for x in journal['attempts'] if x['query'] == query['id']]
            if any(x['status'] == 'hard_failed' for x in previous):
                raise CaptureHardError('prior hard failure requires a new experiment')
            success = [x for x in previous if x['status'] == 'success']
            if success:
                validate_factor_rows(response_rows(output, success[0]), trade_date=query['day']); continue
            done = False
            while len(previous) < rules['max_attempts_per_query_including_resumes']:
                if len(journal['attempts']) >= rules['request_budget']:
                    raise RuntimeError('cumulative budget exhausted')
                if query['params']['offset'] == 0:
                    validate_inputs()
                time.sleep(max(0, rules['minimum_request_interval_seconds'] - (time.monotonic() - last)))
                item = dict(query=query['id'], params=query['params'], attempt=len(previous) + 1,
                    started_at=stamp(), status='started')
                journal['attempts'].append(item); write(output / 'journal.json', journal)
                try:
                    path = output / 'responses' / f"{query['id']}_{item['attempt']}.json"
                    payload, receipt = request_evidence(session, rules['api_url'], api_name=rules['endpoint'],
                        token=token, params=query['params'], fields=rules['field_list'],
                        timeout=rules['http_timeout_seconds'], output_path=path)
                    item.update(safe_receipt(receipt, output))
                    item['provider_code'] = payload.get('code') if isinstance(payload, dict) and type(payload.get('code')) is int else None
                    try:
                        rows = envelope(payload)
                        validate_factor_rows(rows, trade_date=query['day'])
                    except (ValueError, TypeError, KeyError) as exc:
                        raise CaptureHardError('API error or invalid factor response') from exc
                    item.update(status='success', rows=len(rows)); done = True
                except (TransientHTTP, TransportFailure) as exc:
                    item.update(safe_receipt(exc.evidence, output)); item['status'] = 'retryable_failure'
                except HardResponseError as exc:
                    item.update(safe_receipt(exc.evidence, output)); item['status'] = 'hard_failed'
                    raise CaptureHardError('hard HTTP or JSON evidence failure') from None
                except CaptureHardError:
                    item['status'] = 'hard_failed'; raise
                finally:
                    last = time.monotonic(); item['finished_at'] = stamp(); write(output / 'journal.json', journal)
                previous.append(item)
                if done:
                    break
            if not done:
                raise RuntimeError('cumulative attempts exhausted')
            if (i + 1) % 36 == 0 or i == len(plan['queries']) - 1:
                print('VERSION_CAPTURE', i + 1, '/', len(plan['queries']), query['phase'],
                    'attempts', len(journal['attempts']), flush=True)
        validate_inputs()
        full = collect(plan, output, journal, 'full', expected)
        complete = coverage(expected, full); write(output / 'full_coverage.json', complete)
        if complete['status'] != 'complete':
            journal.update(status='blocked_missing_keys', finished_at=stamp())
            write(output / 'journal.json', journal); seal(output); return 2
        gate = stability_gate(full, collect(plan, output, journal, 'closing', expected), expected, plan['sentinels'])
        write(output / 'stability_gate.json', gate)
        journal.update(status='captured' if gate['status'] == 'matched' else 'blocked_stability', finished_at=stamp())
        write(output / 'journal.json', journal); seal(output)
        return 0 if gate['status'] == 'matched' else 2
    except BaseException as exc:
        journal.update(status='incomplete', error_type=type(exc).__name__, finished_at=stamp())
        write(output / 'journal.json', journal)
        raise RuntimeError('capture incomplete; inspect safe receipts') from None


def capture(bundle, output, resume=False):
    import requests
    from runtime import required_setting
    verify(bundle); plan = read(bundle / 'plan.json'); require_plan(plan)
    if not resume:
        new_output(output)
    elif not output.is_dir() or not output.resolve().is_relative_to(ROOT / 'reports') or (output / 'checksums.json').exists():
        raise ValueError('only unfinished isolated capture may resume')
    with (output / '.lock').open('a') as lock, requests.Session() as session:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return run_queries(plan, bundle, output, session, required_setting('TUSHARE_TOKEN'),
            resume=resume, validate_inputs=lambda: require_plan(plan))


def replay(bundle, captured, output):
    verify(bundle); verify(captured); plan = read(bundle / 'plan.json'); require_plan(plan)
    journal = read(captured / 'journal.json'); validate_ledger(plan, journal)
    if (journal['bundle_manifest_sha256'] != sha(bundle / 'checksums.json')
            or Path(journal['bundle']).resolve() != bundle.resolve()
            or journal['status'] not in ('captured', 'blocked_missing_keys', 'blocked_stability')):
        raise ValueError('unrelated or unsealed capture')
    done = {x['query'] for x in journal['attempts'] if x['status'] == 'success'}
    needed = {q['id'] for q in plan['queries'] if journal['status'] != 'blocked_missing_keys' or q['phase'] == 'full'}
    if done != needed:
        raise ValueError('successful query closure mismatch')
    expected = read(bundle / 'expected_keys.jsonl.gz')
    full = collect(plan, captured, journal, 'full', expected)
    complete = coverage(expected, full)
    new_output(output); write(output / 'coverage.json', complete)
    if complete['status'] != 'complete':
        write(output / 'summary.json', dict(status='blocked_missing_no_version', missing=len(complete['missing']),
            production_writes=0, signals_generated=False, returns_computed=False)); seal(output); return
    gate = stability_gate(full, collect(plan, captured, journal, 'closing', expected), expected, plan['sentinels'])
    write(output / 'stability_gate.json', gate)
    if gate['status'] != 'matched':
        write(output / 'summary.json', dict(status='blocked_stability_no_version', conflicts=len(gate['conflicts']),
            missing=len(gate['missing']), production_writes=0, signals_generated=False, returns_computed=False)); seal(output); return
    history = load_parent(ROOT / plan['policy']['parent']); windows = read(bundle / 'windows.json')
    version = build_version(history, full, expected)
    # Stable pure-module interfaces and summary fields are finalized before freezing.
    rows = version['version_rows']
    comparison = compare_version(history, rows, windows)
    invariant = check_order_invariance(history, full, windows)
    if invariant['version'] != version or invariant['comparison'] != comparison:
        raise ValueError('order-invariance baseline differs from saved results')
    write_rows(output / 'current_provider_factors.jsonl.gz', full)
    write_rows(output / 'version_panel.jsonl.gz', rows)
    write_rows(output / 'factor_audit.jsonl.gz', version['factor_audit'])
    write(output / 'version_audit.json', {k: v for k, v in version.items() if k not in ('version_rows', 'factor_audit')})
    write(output / 'position_comparison.json', comparison)
    write(output / 'observation_fingerprints.json', observation_fingerprints(comparison))
    write(output / 'order_invariance.json', {k: v for k, v in invariant.items() if k not in ('scope', 'version', 'comparison')})
    write(output / 'summary.json', dict(status='independent_current_provider_scenario_replayed',
        query_count=len(done), requests_used=len(journal['attempts']), panel_keys=len(expected), window_count=len(windows),
        comparison_summary={k: v for k, v in comparison.items() if k != 'windows'},
        version_summary={k: v for k, v in version.items() if k not in ('version_rows', 'factor_audit')},
        atomic_provider_snapshot_certified=False, semantic_compatibility_certified=False,
        production_writes=0, database_connections=0, signals_generated=False, returns_computed=False,
        historical_availability=plan['policy']['historical_availability']))
    seal(output); print('VERSION_REPLAY_COMPLETE', len(expected), len(windows), flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=['prepare', 'capture', 'replay'])
    p.add_argument('--bundle', type=Path); p.add_argument('--capture', type=Path)
    p.add_argument('--output', type=Path, required=True); p.add_argument('--resume', action='store_true')
    a = p.parse_args()
    if a.action == 'prepare':
        prepare(a.output); return 0
    if a.action == 'capture':
        return capture(a.bundle, a.output, a.resume)
    replay(a.bundle, a.capture, a.output); return 0


if __name__ == '__main__':
    raise SystemExit(main())
