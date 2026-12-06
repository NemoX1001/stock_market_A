"""Save credential-free HTTP response evidence before interpreting the response.

No provider business-code policy lives here. A HTTP-200 JSON API error remains
available to the caller, with its immutable body already saved. Redirects are
not followed, so the caller's request budget counts every actual HTTP request.
"""
import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

import requests


VERSION = 'research_response_evidence_v1'
_JSON_STRING = re.compile(rb'"(?:[^"\\]|\\.)*"')


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _stamp():
    return datetime.now(timezone.utc).isoformat()


class EvidenceError(RuntimeError):
    retryable = False
    message = 'HTTP response evidence rejected'

    def __init__(self, evidence):
        self.evidence = dict(evidence)
        super().__init__(self.message)


class TransientHTTP(EvidenceError):
    retryable = True
    message = 'transient HTTP status; response evidence saved'


class TransportFailure(EvidenceError):
    retryable = True
    message = 'request transport failed; failure type saved'


class HardResponseError(EvidenceError):
    message = 'response cannot be admitted; evidence saved'


def _redact(raw, token):
    """Preserve bytes except secrets, including equivalent JSON string escapes.

    A JSON literal containing a secret is re-encoded after replacing the decoded
    secret. Other literals and nonsecret body bytes are left exactly as received.
    Raw/standard escaped variants also protect malformed or non-JSON responses.
    """
    variants = {token}
    # API error messages sometimes embed a serialized request inside a JSON
    # string. Cover those extra standard escape layers without storing it.
    for _ in range(3):
        variants.update(json.dumps(value, ensure_ascii=True)[1:-1] for value in tuple(variants))
        variants.update(json.dumps(value, ensure_ascii=False)[1:-1] for value in tuple(variants))
    ordered = sorted(variants, key=len, reverse=True)

    def replace_literal(match):
        literal = match.group(0)
        try:
            value = json.loads(literal)
        except (ValueError, UnicodeError):
            return literal
        if isinstance(value, str):
            changed = value
            for variant in ordered:
                changed = changed.replace(variant, '[REDACTED]')
            if changed != value:
                return json.dumps(changed, ensure_ascii=True).encode('ascii')
        return literal

    stored = _JSON_STRING.sub(replace_literal, raw)
    for variant in ordered:
        stored = stored.replace(variant.encode('utf-8'), b'[REDACTED]')
    return stored, stored != raw


def _save(path, record):
    """Exclusive creation; filesystem failures stay filesystem failures."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(record, sort_keys=True, ensure_ascii=True, indent=2,
                       allow_nan=False) + '\n').encode('utf-8')
    # Never overwrite a prior attempt, even if it contains an invalid response.
    with path.open('xb') as stream:
        stream.write(data)
    return dict(path=str(path), sha256=_sha(data),
                http_status=record['http_status'], received_at=record['received_at'],
                body_sha256=record.get('body_sha256'),
                raw_body_sha256=record.get('raw_body_sha256'),
                body_redacted=record.get('body_redacted', False),
                response_received=record['response_received'])


def request_evidence(session, url, *, api_name, token, params, fields, timeout, output_path):
    """Return ``(payload, receipt)`` or a classified exception with ``.evidence``.

    Receipt ``path`` is exactly the supplied path representation. Callers may
    convert it to a capture-relative path before saving their own request ledger.
    Tokens, request headers/bodies, URLs and response headers are never recorded.
    """
    if not isinstance(token, str) or not token:
        raise ValueError('nonempty API token required')
    if Path(output_path).exists():
        raise FileExistsError('response evidence path already exists')
    try:
        response = session.post(url, json=dict(api_name=api_name, token=token,
            params=params, fields=fields), timeout=timeout, allow_redirects=False)
    except requests.RequestException as exc:
        # Some custom Session hooks raise HTTPError with the response attached.
        # Such an actual response still deserves its body/status evidence.
        response = getattr(exc, 'response', None)
        if response is None:
            receipt = _save(output_path, dict(schema=VERSION, response_received=False,
                http_status=None, received_at=_stamp(), failure_class=type(exc).__name__))
            raise TransportFailure(receipt) from None
    # Requests normally has buffered content before returning. If body transport
    # itself fails, retain the received status and safe failure type, not its msg.
    try:
        raw = response.content
    except requests.RequestException as exc:
        receipt = _save(output_path, dict(schema=VERSION, response_received=True,
            http_status=response.status_code, received_at=_stamp(),
            failure_class=type(exc).__name__, body_unavailable=True))
        raise TransportFailure(receipt) from None
    if not isinstance(raw, bytes):
        raise TypeError('HTTP response content must be bytes')
    stored, redacted = _redact(raw, token)
    record = dict(schema=VERSION, response_received=True, http_status=response.status_code,
        received_at=_stamp(), raw_body_sha256=_sha(raw), raw_body_bytes=len(raw),
        body_sha256=_sha(stored), body_bytes=len(stored), body_redacted=redacted,
        body_base64=base64.b64encode(stored).decode('ascii'))
    receipt = _save(output_path, record)
    status = response.status_code
    if type(status) is not int:
        raise HardResponseError(receipt)
    if status == 429 or 500 <= status <= 599:
        raise TransientHTTP(receipt)
    if status != 200 or redacted:
        # Admitting a redacted success body could silently alter business data.
        raise HardResponseError(receipt)
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeError):
        raise HardResponseError(receipt) from None
    return payload, receipt


def read_evidence_payload(path, expected_sha256):
    """Read a successful unredacted JSON body after file and body verification.

    API business code/envelope/fields are deliberately checked by the caller.
    Negative, transport-only, changed and credential-redacted evidence cannot
    become successful business observations through this entrypoint.
    """
    data = Path(path).read_bytes()
    if _sha(data) != expected_sha256:
        raise ValueError('response evidence file changed')
    record = json.loads(data)
    if (record.get('schema') != VERSION or record.get('response_received') is not True
            or type(record.get('http_status')) is not int or record['http_status'] != 200
            or record.get('body_redacted') is not False or record.get('body_unavailable')):
        raise ValueError('evidence is not an unredacted HTTP-200 body')
    try:
        body = base64.b64decode(record['body_base64'], validate=True)
    except (ValueError, KeyError, TypeError):
        raise ValueError('invalid evidence body encoding') from None
    if (len(body) != record.get('body_bytes') or len(body) != record.get('raw_body_bytes')
            or _sha(body) != record.get('body_sha256')
            or _sha(body) != record.get('raw_body_sha256')):
        raise ValueError('response body changed')
    return json.loads(body)
