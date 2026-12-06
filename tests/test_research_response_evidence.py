import base64
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import requests
from research_response_evidence import (request_evidence, read_evidence_payload,
    TransientHTTP, TransportFailure, HardResponseError)


class FakeResponse:
    def __init__(self, status, content):
        self.status_code = status
        self.content = content


class FakeSession:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error is not None:
            raise self.error
        return self.response


class ResponseEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'attempt.json'
        self.token = 'private-token-value'

    def call(self, session, **kwargs):
        return request_evidence(session, 'http://example.invalid/api', api_name='adj_factor',
            token=kwargs.get('token', self.token), params={'trade_date': '20260728'},
            fields='ts_code,trade_date,adj_factor', timeout=20, output_path=self.path)

    def record(self):
        return json.loads(self.path.read_text())

    def test_success_round_trip_preserves_exact_body(self):
        body = b'{"code":0,"data":{"fields":[],"items":[]},"msg":"ok"}\n'
        session = FakeSession(FakeResponse(200, body))
        payload, receipt = self.call(session)
        self.assertEqual(read_evidence_payload(self.path, receipt['sha256']), payload)
        record = self.record()
        self.assertEqual(base64.b64decode(record['body_base64']), body)
        self.assertEqual(record['raw_body_sha256'], hashlib.sha256(body).hexdigest())
        self.assertFalse(receipt['body_redacted'])
        self.assertTrue(receipt['response_received'])
        self.assertFalse(session.calls[0][1]['allow_redirects'])
        self.assertNotIn('url', record)
        self.assertNotIn('headers', record)
        self.assertNotIn(self.token, self.path.read_text())

    def test_api_error_json_retained_for_upper_layer(self):
        body = b'{"code":-2001,"msg":"not allowed","data":null}'
        payload, receipt = self.call(FakeSession(FakeResponse(200, body)))
        self.assertEqual(payload['code'], -2001)
        self.assertEqual(read_evidence_payload(self.path, receipt['sha256']), payload)
        self.assertEqual(base64.b64decode(self.record()['body_base64']), body)

    def test_transient_http_response_bodies_retained(self):
        for status in (429, 500, 503, 599):
            with self.subTest(status=status):
                self.path = Path(self.tmp.name) / f'{status}.json'
                body = f'failure {status}'.encode()
                with self.assertRaises(TransientHTTP) as raised:
                    self.call(FakeSession(FakeResponse(status, body)))
                error = raised.exception
                self.assertTrue(error.retryable)
                self.assertEqual(error.evidence['http_status'], status)
                self.assertEqual(base64.b64decode(self.record()['body_base64']), body)
                with self.assertRaises(ValueError):
                    read_evidence_payload(self.path, error.evidence['sha256'])

    def test_hard_http_and_redirect_bodies_retained(self):
        for status in (201, 301, 403, 600):
            with self.subTest(status=status):
                self.path = Path(self.tmp.name) / f'{status}.json'
                with self.assertRaises(HardResponseError) as raised:
                    self.call(FakeSession(FakeResponse(status, b'rejected')))
                self.assertFalse(raised.exception.retryable)
                self.assertEqual(base64.b64decode(self.record()['body_base64']), b'rejected')

    def test_bad_json_body_retained_before_failure(self):
        body = b'HTTP 200 but not JSON\xff'
        with self.assertRaises(HardResponseError) as raised:
            self.call(FakeSession(FakeResponse(200, body)))
        self.assertEqual(base64.b64decode(self.record()['body_base64']), body)
        self.assertNotIn('not JSON', str(raised.exception))

    def test_negative_raw_token_is_redacted(self):
        body = f'error token={self.token} trailing text'.encode()
        with self.assertRaises(HardResponseError) as raised:
            self.call(FakeSession(FakeResponse(403, body)))
        record = self.record()
        decoded = base64.b64decode(record['body_base64'])
        self.assertEqual(decoded, b'error token=[REDACTED] trailing text')
        self.assertTrue(raised.exception.evidence['body_redacted'])
        self.assertNotIn(self.token, self.path.read_text())
        self.assertNotIn(self.token, str(raised.exception))
        self.assertEqual(record['raw_body_sha256'], hashlib.sha256(body).hexdigest())

    def test_json_escaped_token_redacted_and_success_blocked(self):
        token = 'secret"quote\\slash雪'
        body = json.dumps({'code': 0, 'msg': f'before {token} after', 'keep': 'hello'}).encode()
        with self.assertRaises(HardResponseError) as raised:
            self.call(FakeSession(FakeResponse(200, body)), token=token)
        record = self.record()
        decoded = json.loads(base64.b64decode(record['body_base64']))
        self.assertEqual(decoded, {'code': 0, 'msg': 'before [REDACTED] after', 'keep': 'hello'})
        self.assertTrue(record['body_redacted'])
        with self.assertRaises(ValueError):
            read_evidence_payload(self.path, raised.exception.evidence['sha256'])

    def test_equivalent_unicode_escapes_redacted(self):
        token = 'sensitive-value'
        escaped = ''.join('\\u%04x' % ord(c) for c in token)
        body = ('{"code":403,"msg":"prefix ' + escaped + ' suffix"}').encode()
        with self.assertRaises(HardResponseError):
            self.call(FakeSession(FakeResponse(403, body)), token=token)
        record = self.record()
        decoded = json.loads(base64.b64decode(record['body_base64']))
        self.assertEqual(decoded['msg'], 'prefix [REDACTED] suffix')

    def test_nested_serialized_request_token_redacted(self):
        token = 'private"quoted\\token雪'
        embedded = json.dumps({'token': token, 'keep': 1})
        body = json.dumps({'code': 403, 'msg': 'request: ' + embedded}).encode()
        with self.assertRaises(HardResponseError):
            self.call(FakeSession(FakeResponse(403, body)), token=token)
        decoded = json.loads(base64.b64decode(self.record()['body_base64']))
        # The inner JSON remains parseable, with its only sensitive value gone.
        self.assertEqual(json.loads(decoded['msg'].removeprefix('request: ')),
                         {'token': '[REDACTED]', 'keep': 1})
        self.assertTrue(self.record()['body_redacted'])

    def test_transport_exception_type_only_is_saved(self):
        with self.assertRaises(TransportFailure) as raised:
            self.call(FakeSession(error=requests.Timeout('source contains ' + self.token)))
        error = raised.exception
        self.assertTrue(error.retryable)
        self.assertFalse(error.evidence['response_received'])
        record = self.record()
        self.assertEqual(record['failure_class'], 'Timeout')
        self.assertNotIn('body_base64', record)
        self.assertNotIn(self.token, self.path.read_text())
        self.assertNotIn(self.token, str(error))

    def test_http_error_with_response_still_retains_body(self):
        response = requests.Response()
        response.status_code = 429
        response._content = b'rate limited'
        with self.assertRaises(TransientHTTP):
            self.call(FakeSession(error=requests.HTTPError('hidden source', response=response)))
        self.assertEqual(base64.b64decode(self.record()['body_base64']), b'rate limited')

    def test_file_and_body_tampering_rejected(self):
        _, receipt = self.call(FakeSession(FakeResponse(200, b'{"code":0}')))
        with self.assertRaises(ValueError):
            read_evidence_payload(self.path, '0' * 64)
        record = self.record()
        record['body_base64'] = base64.b64encode(b'{"code":1}').decode()
        altered = json.dumps(record).encode()
        self.path.write_bytes(altered)
        with self.assertRaises(ValueError):
            read_evidence_payload(self.path, hashlib.sha256(altered).hexdigest())

    def test_existing_evidence_prevents_request_and_overwrite(self):
        self.path.write_bytes(b'keep existing failed attempt')
        session = FakeSession(FakeResponse(200, b'{}'))
        with self.assertRaises(FileExistsError):
            self.call(session)
        self.assertFalse(session.calls)
        self.assertEqual(self.path.read_bytes(), b'keep existing failed attempt')

    def test_disk_error_does_not_become_transport_error(self):
        self.path = Path(self.tmp.name) / 'not-a-directory' / 'attempt.json'
        self.path.parent.write_bytes(b'file blocks parent directory')
        with self.assertRaises(FileExistsError):
            self.call(FakeSession(FakeResponse(500, b'server failed')))


if __name__ == '__main__':
    unittest.main()
