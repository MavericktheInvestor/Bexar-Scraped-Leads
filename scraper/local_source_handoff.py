"""Validate a complete local browser collection before downstream processing."""
import gzip
import hashlib
import io
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

MAX_COMPRESSED = 25 * 1024 * 1024
MAX_DECOMPRESSED = 128 * 1024 * 1024
MAX_RECORDS = 150000


def load_local_source(path, expected_sha256, expected_start_date, expected_end_date, now_utc=None):
    """Return raw records only after the entire bounded source passes validation."""
    if not isinstance(expected_sha256, str) or not re.fullmatch(r'[0-9a-f]{64}', expected_sha256):
        raise ValueError('Invalid source SHA256')
    start, end = _day(expected_start_date), _day(expected_end_date)
    if start > end:
        raise ValueError('Invalid expected date bounds')
    if now_utc is not None and (not isinstance(now_utc, datetime) or now_utc.tzinfo is None
                                or now_utc.utcoffset() != timedelta(0)):
        raise ValueError('Validation clock must be UTC-aware')
    try:
        with Path(path).open('rb') as stream:
            body = stream.read(MAX_COMPRESSED + 1)
        if len(body) > MAX_COMPRESSED:
            raise ValueError('Source exceeds compressed size limit')
        if hashlib.sha256(body).hexdigest() != expected_sha256:
            raise ValueError('Local source integrity mismatch')
        if body.startswith(b'\x1f\x8b'):
            with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
                body = stream.read(MAX_DECOMPRESSED + 1)
        if len(body) > MAX_DECOMPRESSED:
            raise ValueError('Source exceeds decompressed size limit')
        source = _decode_source(body)
    except (OSError, UnicodeError, EOFError, RecursionError) as exc:
        raise ValueError('Unreadable local source') from None
    now = now_utc if now_utc is not None else _utcnow()
    records = _validate_source(source, expected_start_date, expected_end_date, now)
    _validate_capture_time(source['captured_at'], now_utc if now_utc is not None else _utcnow())
    return records


def _decode_source(body):
    """Strict JSON decoding shared by bounded file reads and publication."""
    try:
        return json.loads(body.decode('utf-8'), object_pairs_hook=_unique_keys,
                          parse_constant=_reject_constant)
    except (UnicodeError, RecursionError):
        raise ValueError('Unreadable local source') from None


def _validate_source(source, expected_start_date, expected_end_date, now):
    """Validate every record in memory before returning any or publishing bytes."""
    start, end = _day(expected_start_date), _day(expected_end_date)
    if start > end:
        raise ValueError('Invalid expected date bounds')
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() != timedelta(0):
        raise ValueError('Validation clock must be UTC-aware')
    _keys(source, {'source_schema', 'collection_method', 'source_complete', 'start_date',
                   'end_date', 'captured_at', 'source_total', 'windows', 'records'})
    if type(source['source_schema']) is not int or source['source_schema'] != 1:
        raise ValueError('Unsupported source schema')
    if source['collection_method'] not in ('windows-browser-uia', 'windows-signed-in-uia') or source['source_complete'] is not True:
        raise ValueError('Source is not a complete local browser collection')
    if source['start_date'] != expected_start_date or source['end_date'] != expected_end_date:
        raise ValueError('Source does not match expected date bounds')
    _validate_capture_time(source['captured_at'], now)
    records, windows = source['records'], source['windows']
    if not isinstance(records, list) or len(records) > MAX_RECORDS:
        raise ValueError('Invalid source records count')
    _count(source['source_total'])
    if source['source_total'] != len(records):
        raise ValueError('Source record count mismatch')
    if not isinstance(windows, list) or not windows or len(windows) > (end-start).days + 1:
        raise ValueError('Invalid source windows')
    cursor, total, by_day = start, 0, {}
    for index, window in enumerate(windows):
        _keys(window, {'start_date', 'end_date', 'source_total', 'pages', 'source_complete'})
        ws, we = _day(window['start_date']), _day(window['end_date'])
        if ws != cursor or we < ws or we > end or (we-ws).days > 6:
            raise ValueError('Source windows must be contiguous and at most seven days')
        _count(window['source_total'])
        _count(window['pages'])
        if window['source_complete'] is not True or window['pages'] < 1:
            raise ValueError('Incomplete source window')
        window_total, pages = window['source_total'], window['pages']
        if window_total >= 10000:
            raise ValueError('Source window exceeds public UI result limit')
        minimum = max(1, (window_total + 49) // 50)
        maximum = max(1, (window_total + 24) // 25)
        if not minimum <= pages <= maximum:
            raise ValueError('Source window has impossible pagination')
        while cursor <= we:
            by_day[cursor] = index
            cursor += timedelta(days=1)
        total += window['source_total']
    if cursor != end + timedelta(days=1) or total != len(records):
        raise ValueError('Source windows do not cover full collection')
    counts, ids, identities = [0] * len(windows), set(), set()
    fields = {'source_record_id', 'doc_num', 'raw_type', 'filed', 'owner', 'grantee',
              'legal', 'prop_address', 'book', 'lot', 'block'}
    for record in records:
        _keys(record, fields)
        if any(not isinstance(record[k], str) for k in fields):
            raise ValueError('Source record fields must be strings')
        rid, doc = record['source_record_id'], record['doc_num']
        if not re.fullmatch(r'[0-9]+', rid) or not re.fullmatch(r'[0-9]{11}', doc) or not record['raw_type'].strip():
            raise ValueError('Invalid literal source record identity or type')
        filed = _day(record['filed'])
        if filed not in by_day:
            raise ValueError('Source record outside collection bounds')
        identity = (doc, record['raw_type'])
        if rid in ids or identity in identities:
            raise ValueError('Duplicate source record identity')
        ids.add(rid)
        identities.add(identity)
        counts[by_day[filed]] += 1
    if counts != [w['source_total'] for w in windows]:
        raise ValueError('Per-window source record count mismatch')
    return records


def _validate_capture_time(captured, now):
    """Check the unchanged capture timestamp against a UTC validation clock."""
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() != timedelta(0):
        raise ValueError('Validation clock must be UTC-aware')
    if not isinstance(captured, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)', captured, flags=re.ASCII):
        raise ValueError('Capture timestamp must be UTC-aware ISO')
    captured = datetime.fromisoformat(captured.replace('Z', '+00:00'))
    if captured > now + timedelta(minutes=5) or now - captured > timedelta(hours=24):
        raise ValueError('Source capture timestamp is stale or in the future')


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        raise ValueError('Invalid ISO source date')
    return date.fromisoformat(value)


def _count(value):
    if type(value) is not int or value < 0:
        raise ValueError('Invalid source count')


def _keys(value, keys):
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError('Invalid source field schema')


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON field')
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError('Non-finite JSON value')


REPOSITORY = 'MavericktheInvestor/Bexar-Scraped-Leads'
SOURCE_PATH = 'data/local_county_source.json.gz'


def _utcnow():
    return datetime.now(timezone.utc)


def _gh(args, payload=None, allow_missing=False):
    """Keep authentication in gh; never echo request bodies or CLI diagnostics."""
    import subprocess
    import os
    executable = 'C:/Program Files/GitHub CLI/gh.exe' if os.name == 'nt' else 'gh'
    try:
        result = subprocess.run([executable, *args], input=None if payload is None else json.dumps(payload).encode(),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError('GitHub CLI unavailable or timed out') from None
    if result.returncode:
        if allow_missing and b'(HTTP 404)' in result.stderr:
            return None
        raise RuntimeError('GitHub CLI request failed; no dispatch performed')
    return result.stdout


def publish_source(source_json, repo=REPOSITORY, *, progress=None):
    """Explicit external-write operation: validate, publish fixed path, verify, dispatch."""
    import base64
    if repo != REPOSITORY:
        raise ValueError('Repository is not allowlisted')
    try:
        from scraper.local_source_bounds import resolve_local_source_bounds
    except ModuleNotFoundError:
        from local_source_bounds import resolve_local_source_bounds
    with Path(source_json).open('rb') as stream:
        raw = stream.read(MAX_DECOMPRESSED + 1)
    if len(raw) > MAX_DECOMPRESSED:
        raise ValueError('Source exceeds decompressed size limit')
    source = _decode_source(raw)
    if not isinstance(source, dict) or not {'start_date', 'end_date'} <= source.keys():
        raise ValueError('Invalid source field schema')
    # Validate literal ASCII ISO bounds before deriving the explicit lookback.
    # A same-date diagnostic collection is valid locally, but not publishable.
    lookback_days = (_day(source['end_date']) - _day(source['start_date'])).days
    now = _utcnow()
    start, end = resolve_local_source_bounds(source['end_date'], lookback_days, now_utc=now)
    _validate_source(source, start, end, _utcnow())
    # Stable gzip header and exact validated JSON bytes; no account data is added.
    compressed = gzip.compress(raw, mtime=0)
    digest = hashlib.sha256(compressed).hexdigest()
    if len(compressed) > MAX_COMPRESSED:
        raise ValueError('Source exceeds compressed size limit')
    _gh(['auth', 'status', '--hostname', 'github.com'])
    endpoint = f'repos/{REPOSITORY}/contents/{SOURCE_PATH}'
    existing = _gh(['api', '--hostname', 'github.com', endpoint + '?ref=main'], allow_missing=True)
    payload = {'message': 'county: complete local source handoff', 'branch': 'main',
               'content': base64.b64encode(compressed).decode('ascii')}
    if existing is not None:
        try:
            sha = json.loads(existing)['sha']
        except (ValueError, KeyError, TypeError):
            raise RuntimeError('Invalid GitHub content metadata') from None
        if not isinstance(sha, str) or not re.fullmatch('[0-9a-f]{40}', sha):
            raise RuntimeError('Invalid GitHub content SHA')
        payload['sha'] = sha
    _validate_source(source, start, end, _utcnow())
    publish_now = _utcnow()
    resolve_local_source_bounds(end, lookback_days, now_utc=publish_now)
    _validate_capture_time(source['captured_at'], publish_now)
    uploaded = _gh(['api', '--hostname', 'github.com', endpoint, '--method', 'PUT', '--input', '-'], payload)
    if progress is not None:
        try:
            commit = json.loads(uploaded, object_pairs_hook=_unique_keys)['commit']['sha']
            if not isinstance(commit, str) or not re.fullmatch('[0-9a-f]{40}', commit):
                raise ValueError('Invalid commit')
        except (ValueError, KeyError, TypeError):
            raise RuntimeError('Upload commit unavailable; automatic dispatch disabled') from None
        progress({'state': 'uploaded', 'source_commit': commit})
    # Keep gzip bytes out of gh's raw stdout transport: resolve the exact target,
    # then retrieve that immutable blob as JSON/base64 from the allowlisted repo.
    try:
        metadata_json = _gh(['api', '--hostname', 'github.com', endpoint + '?ref=main'])
        if metadata_json is None:
            raise ValueError('Missing remote metadata')
        metadata = json.loads(metadata_json, object_pairs_hook=_unique_keys, parse_constant=_reject_constant)
        sha, size = metadata['sha'], metadata['size']
        if (not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{40}', sha)
                or type(size) is not int or not 0 < size <= MAX_COMPRESSED
                or size != len(compressed)):
            raise ValueError('Invalid remote metadata')
        blob_json = _gh(['api', '--hostname', 'github.com', f'repos/{REPOSITORY}/git/blobs/{sha}'])
        if blob_json is None:
            raise ValueError('Missing remote blob')
        blob = json.loads(blob_json, object_pairs_hook=_unique_keys, parse_constant=_reject_constant)
        if (blob['sha'] != sha or type(blob['size']) is not int or blob['size'] != size
                or blob['encoding'] != 'base64' or not isinstance(blob['content'], str)):
            raise ValueError('Invalid remote blob')
        encoded = blob['content']
        encoded_size = 4 * ((size + 2) // 3)
        # Permit protocol LF wrapping only, with a finite pre-decode bound.
        if len(encoded) > 2 * encoded_size:
            raise ValueError('Oversize remote blob')
        encoded = encoded.replace('\n', '').encode('ascii')
        if len(encoded) != encoded_size:
            raise ValueError('Invalid remote blob length')
        remote = base64.b64decode(encoded, validate=True)
        if (len(remote) != size or len(remote) > MAX_COMPRESSED
                or base64.b64encode(remote) != encoded
                or hashlib.sha256(remote).hexdigest() != digest
                or hashlib.sha1(b'blob ' + str(size).encode('ascii') + b'\0' + remote).hexdigest() != sha):
            raise ValueError('Remote blob mismatch')
    except (ValueError, TypeError, KeyError, RecursionError):
        raise RuntimeError('Remote source verification failed; no dispatch performed') from None
    if progress is not None:
        progress({'state': 'source_verified', 'source_blob_sha': sha})
    # The workflow is pinned to the available index, not the UTC calendar date.
    dispatch_now = _utcnow()
    resolve_local_source_bounds(end, lookback_days, now_utc=dispatch_now)
    _validate_source(source, start, end, dispatch_now)
    dispatch_payload = {'ref': 'main', 'inputs': {'source_mode': 'local', 'local_source_sha256': digest,
                        'lookback_days': str(lookback_days), 'local_source_end_date': end}}
    dispatch_args = ['api', '--hostname', 'github.com',
                     f'repos/{REPOSITORY}/actions/workflows/main.yml/dispatches',
                     '--method', 'POST', '--input', '-']
    if progress is not None:
        # Pin the older API contract that explicitly opts into run details.
        dispatch_args += ['--header', 'X-GitHub-Api-Version: 2022-11-28']
        dispatch_payload['return_run_details'] = True
        # GitHub run creation timestamps have second precision.
        progress({'state': 'dispatch_started', 'dispatch_started_at': dispatch_now.replace(microsecond=0).isoformat()})
    dispatched = _gh(dispatch_args, dispatch_payload)
    if progress is not None:
        # Empty 204 is normal; never invent an ID from that response.
        response = None
        if dispatched and dispatched.strip():
            try:
                response = json.loads(dispatched, object_pairs_hook=_unique_keys, parse_constant=_reject_constant)
                _validate_dispatch_response(response)
            except (ValueError, TypeError, RecursionError):
                raise RuntimeError('Dispatch response uncertain; inspect without retrying') from None
        progress({'state': 'dispatch_accepted', 'dispatch_response': response})
    return digest


def _validate_dispatch_response(response):
    if not isinstance(response, dict) or set(response) != {'workflow_run_id', 'run_url', 'html_url'}:
        raise ValueError('Unexpected dispatch response schema')
    rid = response['workflow_run_id']
    if (type(rid) is not int or rid <= 0
            or response['run_url'] != f'https://api.github.com/repos/{REPOSITORY}/actions/runs/{rid}'
            or response['html_url'] != f'https://github.com/{REPOSITORY}/actions/runs/{rid}'):
        raise ValueError('Dispatch response identity mismatch')


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Publish a validated local county source and dispatch GitHub processing')
    parser.add_argument('source_json', type=Path)
    args = parser.parse_args()
    try:
        digest = publish_source(args.source_json)
    except (ValueError, OSError, RuntimeError):
        parser.exit(1, 'Local source publication failed; inspect validation and gh authentication without logging record data.\n')
    print('Verified source SHA256: ' + digest)
    print('Workflow dispatch accepted; processing completion has not been verified.')


if __name__ == '__main__':
    main()
