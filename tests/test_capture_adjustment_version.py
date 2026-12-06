from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

import requests
from capture_factor_snapshot import read, write, sha, seal
from capture_adjustment_research import write_rows
from capture_adjustment_version import (make_queries, run_queries, validate_ledger,
    collect, stability_gate)


class Response:
    def __init__(self, status=200, payload=None, body=None):
        self.status_code = status
        self.content = body if body is not None else json.dumps(payload).encode()


def good(factor=2):
    return Response(payload=dict(code=0, data=dict(fields=['ts_code', 'trade_date', 'adj_factor'],
        items=[['600000.SH', '20260728', factor]])))


class Session:
    def __init__(self, responses):
        self.responses = list(responses); self.calls = []

    def post(self, url, **kwargs):
        self.calls.append(kwargs)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class VersionCaptureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name); self.bundle = self.base / 'frozen'; self.bundle.mkdir()
        self.output = self.base / 'capture'; self.output.mkdir()
        self.expected = [dict(ts_code='600000.SH', trade_date='20260728')]
        write_rows(self.bundle / 'expected_keys.jsonl.gz', self.expected); seal(self.bundle)
        self.rules = dict(pagination=dict(requested_page_size=1000, fixed_pages_per_day=1),
            max_attempts_per_query_including_resumes=2, request_budget=4,
            minimum_request_interval_seconds=0, api_url='http://example.invalid/dataapi/adj_factor',
            endpoint='adj_factor', field_list='ts_code,trade_date,adj_factor', http_timeout_seconds=20)
        self.plan = dict(policy=self.rules, sentinels=['20260728'],
            queries=make_queries(['20260728'], ['20260728'], self.rules))

    def run_capture(self, responses, resume=False):
        session = Session(responses)
        result = run_queries(self.plan, self.bundle, self.output, session, 'secret-test-token', resume=resume)
        return result, session

    def test_full_fresh_panel_and_closing_match(self):
        code, session = self.run_capture([good(), good()])
        journal = read(self.output / 'journal.json')
        self.assertEqual(code, 0); self.assertEqual(journal['status'], 'captured')
        self.assertEqual(len(session.calls), 2)
        self.assertTrue((self.output / 'checksums.json').exists())
        self.assertEqual(collect(self.plan, self.output, journal, 'full', self.expected)[0]['adj_factor'], '2')
        self.assertFalse(read(self.output / 'stability_gate.json')['atomic_provider_snapshot_certified'])

    def test_missing_full_key_stops_before_any_closing_query(self):
        empty = Response(payload=dict(code=0, data=dict(fields=['ts_code', 'trade_date', 'adj_factor'], items=[])))
        code, session = self.run_capture([empty])
        self.assertEqual(code, 2); self.assertEqual(len(session.calls), 1)
        self.assertEqual(read(self.output / 'journal.json')['status'], 'blocked_missing_keys')
        self.assertEqual(len(read(self.output / 'full_coverage.json')['missing']), 1)

    def test_closing_conflict_blocks_version_admission(self):
        code, _ = self.run_capture([good(2), good(3)])
        self.assertEqual(code, 2)
        self.assertEqual(read(self.output / 'journal.json')['status'], 'blocked_stability')
        self.assertEqual(len(read(self.output / 'stability_gate.json')['conflicts']), 1)

    def test_retry_retains_negative_body_and_uses_cumulative_attempt(self):
        code, session = self.run_capture([Response(429, body=b'rate limited'), good(), good()])
        self.assertEqual(code, 0); self.assertEqual(len(session.calls), 3)
        attempts = read(self.output / 'journal.json')['attempts']
        self.assertEqual([x['attempt'] for x in attempts], [1, 2, 1])
        self.assertEqual(attempts[0]['status'], 'retryable_failure')
        self.assertTrue((self.output / attempts[0]['path']).exists())

    def test_transport_exhaustion_cannot_reset_on_resume(self):
        session = Session([requests.Timeout('secret-test-token'), requests.Timeout('hidden')])
        with self.assertRaises(RuntimeError):
            run_queries(self.plan, self.bundle, self.output, session, 'secret-test-token')
        journal = read(self.output / 'journal.json')
        self.assertEqual(len(journal['attempts']), 2)
        resumed = Session([])
        with self.assertRaises(RuntimeError):
            run_queries(self.plan, self.bundle, self.output, resumed, 'secret-test-token', resume=True)
        self.assertFalse(resumed.calls)
        self.assertEqual(len(read(self.output / 'journal.json')['attempts']), 2)
        self.assertNotIn('secret-test-token', (self.output / journal['attempts'][0]['path']).read_text())

    def test_started_attempt_counts_after_interruption(self):
        query = self.plan['queries'][0]
        write(self.output / 'journal.json', dict(bundle=str(self.bundle.resolve()),
            bundle_manifest_sha256=sha(self.bundle / 'checksums.json'), status='incomplete',
            attempts=[dict(query=query['id'], params=query['params'], attempt=1, status='started')]))
        code, session = self.run_capture([good(), good()], resume=True)
        self.assertEqual(code, 0); self.assertEqual(len(session.calls), 2)
        self.assertEqual(read(self.output / 'journal.json')['attempts'][1]['attempt'], 2)

    def test_api_error_body_retained_and_hard_failure_not_retried(self):
        session = Session([Response(payload=dict(code=-2001, msg='denied', data=None))])
        with self.assertRaises(RuntimeError):
            run_queries(self.plan, self.bundle, self.output, session, 'secret-test-token')
        attempts = read(self.output / 'journal.json')['attempts']
        self.assertEqual(attempts[0]['status'], 'hard_failed')
        self.assertEqual(attempts[0]['provider_code'], -2001)
        self.assertTrue((self.output / attempts[0]['path']).exists())
        resumed = Session([])
        with self.assertRaises(RuntimeError):
            run_queries(self.plan, self.bundle, self.output, resumed, 'secret-test-token', resume=True)
        self.assertFalse(resumed.calls)

    def test_bad_json_and_wrong_date_body_saved_before_hard_failure(self):
        for case in ('json', 'date'):
            with self.subTest(case=case):
                output = self.base / case; output.mkdir()
                response = Response(body=b'bad JSON') if case == 'json' else Response(payload=dict(code=0,
                    data=dict(fields=['ts_code', 'trade_date', 'adj_factor'], items=[['600000.SH', '20260729', 2]])))
                session = Session([response])
                with self.assertRaises(RuntimeError):
                    run_queries(self.plan, self.bundle, output, session, 'secret-test-token')
                attempts = read(output / 'journal.json')['attempts']
                self.assertEqual(attempts[0]['status'], 'hard_failed')
                self.assertTrue((output / attempts[0]['path']).exists())

    def test_bad_ledger_and_budget_are_not_relaxed(self):
        query = self.plan['queries'][0]
        first = dict(query=query['id'], params=query['params'], attempt=1, status='success')
        with self.assertRaises(ValueError):
            validate_ledger(self.plan, dict(attempts=[first, dict(first, attempt=2)]))
        with self.assertRaises(ValueError):
            make_queries(['20260728'], ['20260728'], dict(self.rules, request_budget=3))
        with self.assertRaises(ValueError):
            make_queries(['20260728', '20260728'], ['20260728'], self.rules)

    def test_duplicate_market_extra_keys_cannot_be_hidden_by_projection(self):
        self.rules['pagination']['fixed_pages_per_day'] = 2
        self.rules['request_budget'] = 8
        self.plan['queries'] = make_queries(['20260728'], ['20260728'], self.rules)
        extra = Response(payload=dict(code=0, data=dict(fields=['ts_code', 'trade_date', 'adj_factor'],
            items=[['600000.SH', '20260728', 2], ['600001.SH', '20260728', 1]])))
        session = Session([extra, extra])
        with self.assertRaises(RuntimeError):
            run_queries(self.plan, self.bundle, self.output, session, 'secret-test-token')
        self.assertEqual(len(session.calls), 2)


if __name__ == '__main__':
    unittest.main()
