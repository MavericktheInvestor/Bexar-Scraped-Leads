"""Durable one-shot daily handoff; dispatch acceptance is NOT completion."""
from __future__ import annotations
import argparse
from contextlib import contextmanager
from datetime import date, datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid
import time
from contextvars import ContextVar


class Blocked(RuntimeError):
    """Operator must inspect existing state before another write."""


class Ambiguous(Blocked):
    """More than one run qualified; automatic selection is forbidden."""


_DEADLINE: ContextVar[float | None] = ContextVar('daily_monitor_deadline', default=None)


def _remaining(cap=60):
    deadline = _DEADLINE.get()
    remaining = cap if deadline is None else min(cap, deadline - time.monotonic())
    if remaining <= 0:
        raise Blocked('Monitor time budget exhausted; resume reads without republishing')
    return remaining


def _runtime_files(runtime_dir):
    runtime = Path(runtime_dir).resolve()
    required = ('local_edge_collector.py', 'local_source_handoff.py', 'local_source_bounds.py', 'local_daily_runner.py')
    if any(not (runtime / 'scraper' / name).is_file() for name in required):
        raise ValueError('Runtime is missing reviewed collector/handoff modules')
    files = {}
    for path in sorted((runtime / 'scraper').rglob('*.py')):
        if path.is_symlink() or not path.resolve().is_relative_to(runtime):
            raise ValueError('Runtime must not contain linked modules')
        files[path.relative_to(runtime).as_posix()] = path.read_bytes()
    return files


def _files_sha256(files):
    digest = hashlib.sha256()
    for name, body in sorted(files.items()):
        digest.update(name.encode('utf-8') + b'\0' + hashlib.sha256(body).digest())
    return digest.hexdigest()


def runtime_sha256(runtime_dir):
    """Read-only digest to pin the reviewed Python package before execution."""
    return _files_sha256(_runtime_files(runtime_dir))


def _save(path, receipt):
    pending = path.with_suffix('.tmp')
    with pending.open('w', encoding='utf-8', newline='\n') as stream:
        json.dump(receipt, stream, sort_keys=True, indent=2)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(pending, path)
    with (path.parent / 'status.log').open('a', encoding='utf-8') as stream:
        stream.write(datetime.now(timezone.utc).isoformat() + ' ' + receipt['state'] + '\n')
        stream.flush()
        os.fsync(stream.fileno())


@contextmanager
def _lock(workspace):
    path = workspace / 'daily.lock'
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise Blocked('Daily lock exists; inspect previous process before removing it') from None
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(str(os.getpid()))
            stream.flush()
            os.fsync(stream.fileno())
        yield
    finally:
        path.unlink()


_RESUMABLE = {'dispatch_started', 'dispatch_accepted', 'correlating', 'monitoring',
              'processing_verified', 'pages_dispatch_started', 'pages_monitoring'}


_RETRY_CATEGORIES = {'search_not_ready': {'startup', 'certification', 'search'},
                     'date_readback_pending': {'search'}}
_STAGES = {'startup', 'certification', 'search', 'pagination', 'finalization'}
_FAILURE_PREFIX = b'COUNTY_COLLECTOR_FAILURE '


def _collector_diagnostic(stderr):
    """Consume only a single bounded controlled marker, never retain stderr."""
    unknown = dict(version=1, category='unknown', stage='startup', retryable=False)
    if not isinstance(stderr, bytes) or len(stderr) > 65536:
        return unknown
    markers = [line[len(_FAILURE_PREFIX):] for line in stderr.splitlines()
               if line.startswith(_FAILURE_PREFIX)]
    if len(markers) != 1 or len(markers[0]) > 256:
        return unknown
    try:
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('Duplicate marker key')
                result[key] = value
            return result
        marker = json.loads(markers[0], object_pairs_hook=unique)
        if (not isinstance(marker, dict) or set(marker) != {'version', 'category', 'stage', 'retryable'}
                or type(marker['version']) is not int or marker['version'] != 1
                or not isinstance(marker['stage'], str) or marker['stage'] not in _STAGES
                or not isinstance(marker['category'], str) or type(marker['retryable']) is not bool):
            return unknown
        category, stage = marker['category'], marker['stage']
        if category == 'unknown' and marker['retryable'] is False:
            return marker
        if marker['retryable'] is True and stage in _RETRY_CATEGORIES.get(category, set()):
            return marker
    except (ValueError, TypeError, RecursionError):
        pass
    return unknown


def _complete_checkpoints(directory):
    """Count bounded checksum/schema-verified windows; never copy their rows."""
    from scraper.local_source_handoff import load_local_source
    if not directory.exists() or directory.is_symlink():
        return 0
    count = 0
    for index, path in enumerate(directory.glob('*.json')):
        if index >= 16:
            break
        try:
            match = re.fullmatch(r'(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})\.json', path.name)
            checksum = path.with_suffix('.sha256')
            if (not match or path.is_symlink() or checksum.is_symlink()
                    or path.stat().st_size > 16 * 1024 * 1024 or checksum.stat().st_size != 64):
                continue
            digest = checksum.read_text(encoding='ascii')
            raw = path.read_bytes()
            if not re.fullmatch('[0-9a-f]{64}', digest) or hashlib.sha256(raw).hexdigest() != digest:
                continue
            captured = _timestamp(json.loads(raw)['captured_at'])
            load_local_source(path, digest, *match.groups(), now_utc=captured)
            count += 1
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, RecursionError):
            continue
    return count


def _prepublication(receipt, path):
    # A failed collection must have neither accepted source nor mutation intent.
    allowed = {'schema', 'local_day', 'state', 'runtime_sha256', 'source_file', 'receipt_file',
               'processing_complete', 'downstream_complete', 'created_at',
               'collection_failed_at', 'collection_failure'}
    if set(receipt) - allowed or receipt.get('processing_complete') not in (None, False) or receipt.get('downstream_complete') not in (None, False):
        return False
    source = path.parent / 'source.json'
    if source.exists() or source.is_symlink() or source.with_suffix('.json.partial').exists():
        return False
    if receipt.get('source_file') is not None and Path(receipt['source_file']).resolve() != source.resolve():
        return False
    log = path.parent / 'status.log'
    if log.exists():
        if log.is_symlink() or log.stat().st_size > 1024 * 1024:
            return False
        if any(line.rsplit(' ', 1)[-1] not in {'collecting', 'collection_failed'}
               for line in log.read_text(encoding='utf-8').splitlines()):
            return False
    return True


def _guard_receipts(runs, day):
    completed, active, failures, today = None, [], [], 0
    processing_failed = False
    for folder in runs.iterdir():
        if folder.is_symlink() or not folder.is_dir():
            raise Blocked('Unexpected private run path')
        path = folder / 'receipt.json'
        try:
            if path.is_symlink() or path.stat().st_size > 65536:
                raise ValueError('Invalid receipt file')
            receipt = json.loads(path.read_text(encoding='utf-8'))
            state, old_day = receipt['state'], receipt['local_day']
            date.fromisoformat(old_day)
        except (OSError, ValueError, KeyError, TypeError):
            raise Blocked('Unreadable or incomplete receipt; inspect before retrying') from None
        if not isinstance(state, str):
            raise Blocked('Unknown receipt state')
        today += old_day == day
        if state in _RESUMABLE:
            if (not _sha(receipt.get('source_commit')) or not _sha(receipt.get('source_blob_sha'))
                    or not isinstance(receipt.get('source_sha256'), str)
                    or not re.fullmatch('[0-9a-f]{64}', receipt['source_sha256'])):
                raise Blocked('Resume receipt lacks source identity')
            _timestamp(receipt.get('dispatch_started_at'))
            receipt['receipt_file'] = str(path)
            active.append(receipt)
        elif state == 'completed':
            if receipt.get('processing_complete') is not True or receipt.get('downstream_complete') is not True:
                raise Blocked('Completion receipt lacks verified processing/downstream success')
            if old_day == day:
                completed = receipt
        elif state == 'collection_failed':
            if not _prepublication(receipt, path):
                raise Blocked('Collection failure has ambiguous publication/source evidence')
            failures.append(receipt)
        elif state == 'processing_failed':
            if old_day == day:
                processing_failed = True
        else:
            raise Blocked('Incomplete or ambiguous run; operator inspection required')
    if len(active) > 1 or (active and completed):
        raise Blocked('Multiple or conflicting unfinished runs; operator inspection required')
    if active:
        return active[0]  # Read-only resume takes priority; never launch collection.
    if completed:
        return completed
    if processing_failed:
        raise Blocked('Processing failure held; no automatic publication retry')
    if failures:
        stamps = []
        for receipt in failures:
            evidence = receipt.get('collection_failure')
            if (not isinstance(evidence, dict) or evidence.get('retryable') is not True
                    or evidence.get('timeout') is not False
                    or type(evidence.get('returncode')) is not int or evidence['returncode'] == 0
                    or _collector_diagnostic(_FAILURE_PREFIX + json.dumps({key: evidence.get(key)
                        for key in ('version', 'category', 'stage', 'retryable')}).encode())['retryable'] is not True):
                raise Blocked('Collection failure held; no allowlisted retry evidence')
            stamps.append(_timestamp(receipt.get('collection_failed_at')))
        if today >= 3:
            raise Blocked('Collection attempt limit reached for operating day')
        elapsed = (datetime.now(timezone.utc) - max(stamps)).total_seconds()
        if elapsed < 600:
            raise Blocked('Collection retry cooldown requires ten minutes')
    return None


def _publisher_child(source, receipt_file):
    from scraper.local_source_handoff import publish_source
    path = Path(receipt_file)
    receipt = json.loads(path.read_text(encoding='utf-8'))
    def progress(event):
        receipt.update(event)
        _save(path, receipt)
    return publish_source(source, progress=progress)


def _operating_day(now=None):
    from datetime import timedelta
    now = now if now is not None else datetime.now(timezone.utc)
    return (now.astimezone(timezone.utc) - timedelta(hours=12)).date().isoformat()


_PUBLISH_SCRIPT = ('import json,sys; from scraper.local_daily_runner import _publisher_child; '
                   'print(json.dumps(_publisher_child(sys.argv[1],sys.argv[2])))')


# All remote targets are fixed. Authentication remains inside gh.
REPOSITORY = 'MavericktheInvestor/Bexar-Scraped-Leads'
PREFIX = f'repos/{REPOSITORY}'
MAX_JSON = 16 * 1024 * 1024
MAX_RESPONSE = 50 * 1024 * 1024  # bounded base64 JSON for a 25 MiB source


def _json(raw):
    from scraper.local_source_handoff import _decode_source
    if len(raw) > MAX_RESPONSE:
        raise Blocked('Remote response exceeds bound')
    return _decode_source(raw)


def _cli(args):
    executable = 'C:/Program Files/GitHub CLI/gh.exe' if os.name == 'nt' else 'gh'
    try:
        result = subprocess.run([executable, *args], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=_remaining(), check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise Blocked('Remote request unavailable; receipt retained') from None
    if result.returncode or len(result.stdout) > MAX_RESPONSE:
        raise Blocked('Remote request failed; receipt retained')
    return result.stdout


def _api(endpoint):
    if not endpoint.startswith(PREFIX + '/'):
        raise ValueError('Remote target not allowlisted')
    return _json(_cli(['api', '--hostname', 'github.com', '--method', 'GET', endpoint]))


def _sha(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{40}', value) is not None


def _timestamp(value):
    if not isinstance(value, str):
        raise Blocked('Missing remote timestamp')
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise Blocked('Remote timestamp lacks timezone')
    return stamp


def _blob(path, ref):
    import base64
    from urllib.parse import quote
    meta = _api(f'{PREFIX}/contents/{path}?ref={quote(ref, safe="")}')
    sha, size = meta['sha'], meta['size']
    limit = 25 * 1024 * 1024 if path == 'data/local_county_source.json.gz' else MAX_JSON
    if not _sha(sha) or type(size) is not int or not 0 < size <= limit:
        raise Blocked('Invalid content metadata')
    obj = _api(f'{PREFIX}/git/blobs/{sha}')
    if obj['sha'] != sha or obj['size'] != size or obj['encoding'] != 'base64':
        raise Blocked('Invalid immutable blob metadata')
    encoded = obj['content'].replace('\n', '').encode('ascii')
    if len(encoded) != 4 * ((size + 2) // 3):
        raise Blocked('Invalid immutable blob length')
    body = base64.b64decode(encoded, validate=True)
    if (len(body) != size or base64.b64encode(body) != encoded
            or hashlib.sha1(b'blob ' + str(size).encode() + b'\0' + body).hexdigest() != sha):
        raise Blocked('Immutable blob integrity mismatch')
    return sha, body


def _repository_records():
    return _json(_blob('dashboard/records.json', 'main')[1])


def _public_records(run_id):
    import urllib.request
    # Redirects are refused entirely; no gh token/cookies are attached.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None
    url = ('https://mavericktheinvestor.github.io/Bexar-Scraped-Leads/'
           'records.json?daily_run=' + _id(run_id))
    opener = urllib.request.build_opener(NoRedirect)
    with opener.open(urllib.request.Request(url, headers={'Accept': 'application/json'}), timeout=_remaining(30)) as response:
        if response.geturl() != url or response.status != 200:
            raise Blocked('Unexpected public response')
        body = response.read(MAX_JSON + 1)
    if len(body) > MAX_JSON:
        raise Blocked('Public response exceeds bound')
    return _json(body)


def _id(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not re.fullmatch('[1-9][0-9]*', str(value)):
        raise Blocked('Invalid workflow ID')
    return str(value)


def _canonical(document, receipt):
    if (not isinstance(document, dict)
            or document.get('processing_run_id') != receipt['processing_run_id']
            or document.get('source_sha256') != receipt['source_sha256']
            or document.get('scrape_complete') is not True
            or not isinstance(document.get('records'), list)
            or type(document.get('total')) is not int
            or document['total'] != len(document['records'])):
        raise Blocked('Records provenance/completeness mismatch')
    return hashlib.sha256(json.dumps(document, sort_keys=True, separators=(',', ':'),
                                    ensure_ascii=False, allow_nan=False).encode('utf-8')).hexdigest()


def _qualified(run, receipt):
    if (not isinstance(run.get('repository'), dict)
            or run['repository'].get('full_name') != REPOSITORY
            or run.get('path') != '.github/workflows/main.yml'
            or run.get('event') != 'workflow_dispatch' or run.get('head_branch') != 'main'
            or _timestamp(run.get('created_at')) < _timestamp(receipt['dispatch_started_at'])
            or not _sha(run.get('head_sha'))):
        return False
    _id(run.get('id'))
    if run['head_sha'] == receipt['source_commit']:
        return True
    # A later head is admissible only with the exact uploaded immutable source.
    return _blob('data/local_county_source.json.gz', run['head_sha'])[0] == receipt['source_blob_sha']


def _correlate(receipt):
    response = receipt.get('dispatch_response')
    if response is not None:
        from scraper.local_source_handoff import _validate_dispatch_response
        _validate_dispatch_response(response)
        run = _api(f'{PREFIX}/actions/runs/{_id(response["workflow_run_id"])}')
        if not _qualified(run, receipt):
            raise Blocked('Returned run does not qualify')
        return _id(run['id'])
    from urllib.parse import quote
    found, seen = [], set()
    total = None
    for page in range(1, 4):
        data = _api(f'{PREFIX}/actions/workflows/main.yml/runs?event=workflow_dispatch&branch=main'
                    f'&created={quote(">=" + receipt["dispatch_started_at"], safe="")}&per_page=100&page={page}')
        count, runs = data['total_count'], data['workflow_runs']
        if type(count) is not int or not 0 <= count <= 300 or not isinstance(runs, list) or len(runs) > 100:
            raise Blocked('Run listing exceeds safe correlation bounds')
        if total is not None and count != total:
            raise Blocked('Run listing changed; read-only retry required')
        total = count
        for run in runs:
            rid = _id(run['id'])
            if rid in seen:
                raise Blocked('Run listing repeated an ID')
            seen.add(rid)
            if _qualified(run, receipt):
                found.append(rid)
        if len(seen) >= total:
            break
    if len(seen) != total:
        raise Blocked('Incomplete run listing')
    if len(found) > 1:
        raise Ambiguous('Multiple qualified processing runs; operator inspection required')
    return found[0] if found else None


def _dispatch_pages():
    return _cli(['workflow', 'run', 'pages.yml', '--repo', REPOSITORY, '--ref', 'main'])


def _pages_id(raw):
    # Only an actual official repository run URL is accepted, never guessed IDs.
    text = raw.decode('utf-8')
    matches = re.findall(r'https://github\.com/' + re.escape(REPOSITORY)
                         + r'/actions/runs/([0-9]+)(?=[\s/?#]|$)', text)
    if len(set(matches)) != 1:
        raise Blocked('Pages dispatch outcome uncertain; never automatically retry')
    return matches[0]


def _monitor(path, receipt, *, timeout=5700, poll=30, bridge_wait=120):
    token = _DEADLINE.set(time.monotonic() + min(timeout, 5700))
    try:
        return _monitor_impl(path, receipt, timeout=timeout, poll=poll, bridge_wait=bridge_wait)
    finally:
        _DEADLINE.reset(token)


def _monitor_impl(path, receipt, *, timeout, poll, bridge_wait):
    deadline = time.monotonic() + min(timeout, 5700)
    bridge_deadline = None
    def persist(state, **fields):
        receipt.update(fields, state=state)
        _save(path, receipt)
    while time.monotonic() < deadline:
        if not receipt.get('processing_run_id'):
            try:
                rid = _correlate(receipt)
            except Ambiguous:
                persist('ambiguous')
                raise
            if rid is None:
                persist('correlating')
                time.sleep(min(poll, max(0, deadline - time.monotonic())))
                continue
            persist('monitoring', processing_run_id=rid)
        rid = _id(receipt['processing_run_id'])
        run = _api(f'{PREFIX}/actions/runs/{rid}')
        if _id(run['id']) != rid or not _qualified(run, receipt):
            raise Blocked('Known processing run changed identity')
        if run['status'] == 'completed':
            if run.get('conclusion') != 'success':
                persist('processing_failed', processing_complete=False, downstream_complete=False)
                return receipt
            document = _repository_records()
            expected = _canonical(document, receipt)
            if receipt.get('records_sha256') not in (None, expected):
                raise Blocked('Repository records changed after verification')
            if receipt.get('processing_complete') is not True:
                persist('processing_verified', processing_complete=True, records_sha256=expected)
            try:
                public = _public_records(rid)
                matches = _canonical(public, receipt) == expected
            except (OSError, RuntimeError, ValueError, KeyError, TypeError):
                matches = False
            _remaining()
            if matches:
                persist('completed', processing_complete=True, downstream_complete=True)
                return receipt
            if bridge_deadline is None:
                bridge_deadline = time.monotonic() + bridge_wait
            if time.monotonic() >= bridge_deadline and not receipt.get('pages_dispatch_started_at'):
                persist('pages_dispatch_started', pages_dispatch_started_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat())
                raw = _dispatch_pages()
                pages_id = _pages_id(raw)
                persist('pages_monitoring', pages_run_id=pages_id)
            if receipt.get('pages_run_id'):
                pages = _api(f'{PREFIX}/actions/runs/{_id(receipt["pages_run_id"])}')
                if (_id(pages['id']) != receipt['pages_run_id']
                        or not isinstance(pages.get('repository'), dict)
                        or pages['repository'].get('full_name') != REPOSITORY
                        or pages.get('path') != '.github/workflows/pages.yml'
                        or pages.get('head_branch') != 'main' or pages.get('event') != 'workflow_dispatch'
                        or _timestamp(pages['created_at']) < _timestamp(receipt['pages_dispatch_started_at'])):
                    raise Blocked('Pages run identity mismatch')
                if pages['status'] == 'completed' and pages.get('conclusion') != 'success':
                    raise Blocked('Pages run failed; public verification remains resumable')
        time.sleep(min(poll, max(0, deadline - time.monotonic())))
    raise Blocked('Monitor time budget exhausted; resume reads without republishing')


def run_daily(runtime_dir, workspace, *, expected_runtime_sha256=None,
              activate_window=False, local_day=None, collect_timeout=2700, publish_timeout=600):
    """Collect/publish ONCE from a pinned private snapshot, not mutable main.

    local_day is an offline test seam, not a CLI override. Existing PYTHONPATH
    dependencies are preserved. Never interpret accepted as completed.
    """
    files = _runtime_files(runtime_dir)
    digest = _files_sha256(files)
    if (not isinstance(expected_runtime_sha256, str)
            or not re.fullmatch('[0-9a-f]{64}', expected_runtime_sha256)
            or digest != expected_runtime_sha256):
        raise ValueError('Reviewed runtime SHA256 is required and must match')
    day = local_day if local_day is not None else _operating_day()
    if not isinstance(day, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
        raise ValueError('Invalid local receipt day')
    date.fromisoformat(day)
    workspace = Path(workspace).resolve()
    if any((parent / '.git').exists() for parent in (workspace, *workspace.parents)):
        raise ValueError('Private workspace must be outside every checkout')
    if workspace == Path(runtime_dir).resolve() or workspace.is_relative_to(Path(runtime_dir).resolve()):
        raise ValueError('Private workspace must be outside the runtime')
    workspace.mkdir(parents=True, exist_ok=True)
    with _lock(workspace):
        runs = workspace / 'runs'
        runs.mkdir(exist_ok=True)
        previous = _guard_receipts(runs, day)
        if previous is not None:
            if previous['state'] in _RESUMABLE:
                return _monitor(Path(previous['receipt_file']), previous)
            return dict(previous, noop=True)
        folder = runs / (day + '-' + uuid.uuid4().hex)
        folder.mkdir()
        receipt_path = folder / 'receipt.json'
        snapshot = folder / 'runtime'
        source = folder / 'source.json'
        receipt = {'schema': 1, 'local_day': day, 'state': 'collecting',
                   'runtime_sha256': digest, 'source_file': str(source),
                   'receipt_file': str(receipt_path), 'processing_complete': False,
                   'downstream_complete': False, 'created_at': datetime.now(timezone.utc).isoformat()}
        _save(receipt_path, receipt)
        result = None
        try:
            for name, body in files.items():
                target = snapshot / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(body)
            env = os.environ.copy()
            env['PYTHONPATH'] = str(snapshot) + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
            env['PYTHONDONTWRITEBYTECODE'] = '1'
            command = [sys.executable, '-m', 'scraper.local_edge_collector', '--latest-published',
                       '--lookback-days', '7', '--output', str(source),
                       '--checkpoint-dir', str(folder / 'checkpoints')]
            if activate_window:
                command.append('--activate-window')
            result = subprocess.run(command, cwd=snapshot, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    timeout=collect_timeout, check=False)
            if result.returncode:
                raise RuntimeError('Collector failed')
            # Preserve bytes; publisher independently validates all rows/freshness.
            with source.open('rb') as stream:
                raw = stream.read(128 * 1024 * 1024 + 1)
            if len(raw) > 128 * 1024 * 1024:
                raise ValueError('Source exceeds size limit')
            receipt['source_sha256'] = hashlib.sha256(gzip.compress(raw, mtime=0)).hexdigest()
        except Exception as exc:
            receipt['state'] = 'collection_failed'
            receipt['collection_failed_at'] = datetime.now(timezone.utc).isoformat()
            marker = _collector_diagnostic(result.stderr if result is not None and result.returncode else b'')
            receipt['collection_failure'] = dict(marker, **{
                'returncode': result.returncode if result is not None else None,
                'timeout': isinstance(exc, subprocess.TimeoutExpired),
                'complete_checkpoints': _complete_checkpoints(folder / 'checkpoints')})
            _save(receipt_path, receipt)
            raise RuntimeError('Collection failed before publication; no publication attempted') from None
        # Persist BEFORE invoking any code that could PUT/POST.
        receipt['state'] = 'publish_started'
        receipt['publish_started_at'] = datetime.now(timezone.utc).isoformat()
        _save(receipt_path, receipt)
        try:
            result = subprocess.run([sys.executable, '-c', _PUBLISH_SCRIPT, str(source), str(receipt_path)],
                                    cwd=snapshot, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    timeout=publish_timeout, check=False)
            if result.returncode:
                raise RuntimeError('Publisher failed')
            returned = json.loads(result.stdout)
            if returned != receipt['source_sha256']:
                receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
                receipt['state'] = 'ambiguous'
                _save(receipt_path, receipt)
                raise RuntimeError('Publisher source digest mismatch')
            receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
            if receipt['state'] != 'dispatch_accepted':
                raise RuntimeError('Publisher did not persist dispatch acceptance')
        except Exception:
            # The child owns mutation receipts. Never overwrite a durable accepted
            # or started event after timeout, stdout loss, or parent failure.
            receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
            if receipt['state'] not in _RESUMABLE:
                receipt['state'] = 'ambiguous'
                _save(receipt_path, receipt)
            raise Blocked('Publication outcome ambiguous; inspect exact remote source and run before retrying') from None
        return _monitor(receipt_path, receipt)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Daily local collection with exact processing and public Pages proof')
    parser.add_argument('--runtime-dir', required=True, type=Path)
    parser.add_argument('--runtime-sha256', required=True)
    parser.add_argument('--workspace', required=True, type=Path, help='Private durable directory outside the runtime')
    parser.add_argument('--activate-window', action='store_true', help='Explicitly allow initial Edge activation')
    args = parser.parse_args(argv)
    try:
        result = run_daily(args.runtime_dir, args.workspace,
                           expected_runtime_sha256=args.runtime_sha256, activate_window=args.activate_window)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, RecursionError):
        parser.exit(1, 'Daily handoff stopped. Inspect private receipts/lock and exact remote state; do not blindly retry.\n')
    print(json.dumps({'state': result['state'], 'processing_complete': result['processing_complete'],
                      'downstream_complete': result['downstream_complete'], 'receipt_file': result['receipt_file']}))
    return 0 if result['state'] == 'completed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
