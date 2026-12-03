"""Fail-closed local source handoff; fixtures contain no real personal data."""
import copy
import gzip
import hashlib
import importlib
import json
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

NOW = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)


def manifest():
    return dict(source_schema=1, collection_method='windows-signed-in-uia',
                source_complete=True, start_date='2026-11-18', end_date='2026-11-24',
                captured_at='2026-11-24T12:00:00+00:00', source_total=1,
                windows=[dict(start_date='2026-11-18', end_date='2026-11-24',
                              source_total=1, pages=1, source_complete=True)],
                records=[dict(source_record_id='123', doc_num='00000000123',
                              raw_type='SUBSTITUTE TRUSTEE', filed='2026-11-19',
                              owner='Fixture', grantee='', legal='', prop_address='',
                              book='', lot='', block='')])


class HandoffTests(unittest.TestCase):
    def load(self, data=None, digest=None, zipped=True, **kwargs):
        module = importlib.import_module('scraper.local_source_handoff')
        body = json.dumps(data if data is not None else manifest()).encode()
        body = gzip.compress(body, mtime=0) if zipped else body
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ('source.json.gz' if zipped else 'source.json')
            path.write_bytes(body)
            return module.load_local_source(path, digest or hashlib.sha256(body).hexdigest(),
                                            '2026-11-18', '2026-11-24', now_utc=NOW, **kwargs)

    def test_browser_method_enum_accepts_guest_agnostic_and_legacy_only(self):
        for method in ('windows-browser-uia', 'windows-signed-in-uia'):
            with self.subTest(method=method):
                data = manifest()
                data['collection_method'] = method
                try:
                    records = self.load(data)
                except ValueError:
                    self.fail('Allowlisted browser UIA method must validate without claiming signed-in status')
                self.assertEqual(records, data['records'])
        for method in ('windows-guest-uia', 'windows-browser-uia ', 'cookies', None):
            with self.subTest(method=method), self.assertRaises(ValueError):
                data = manifest()
                data['collection_method'] = method
                self.load(data)

    def test_valid_compressed_and_plain_preserve_literal_fields(self):
        for zipped in (True, False):
            with self.subTest(zipped=zipped):
                self.assertEqual(self.load(zipped=zipped), manifest()['records'])

    def test_rejects_invalid_manifest_without_returning_partial_rows(self):
        mutations = [
            lambda m: m.update(source_schema=True),
            lambda m: m.update(source_complete=False),
            lambda m: m.update(collection_method='cookies'),
            lambda m: m.update(start_date='2026-11-19'),
            lambda m: m.update(end_date='2026-11-25'),
            lambda m: m.update(captured_at='2026-11-24T12:06:00Z'),
            lambda m: m.update(captured_at='2026-11-23T11:59:59Z'),
            lambda m: m.update(captured_at='2026-11-24T12:00:00'),
            lambda m: m.update(captured_at='2026-11-24T13:00:00+01:00'),
            lambda m: m.update(source_total=2),
            lambda m: m.update(source_total=True),
            lambda m: m['windows'][0].update(pages=0),
            lambda m: m['windows'][0].update(source_total=2),
            lambda m: m['windows'][0].update(start_date='2026-11-19'),
            lambda m: m['windows'][0].update(source_complete=False),
            lambda m: m['records'][0].update(doc_num=' 00000000123'),
            lambda m: m['records'][0].update(doc_num='００００００００１２３'),
            lambda m: m['records'][0].update(source_record_id='12x'),
            lambda m: m['records'][0].update(filed='2026-11-25'),
            lambda m: m['records'][0].update(owner=None),
            lambda m: m['records'][0].update(raw_type=''),
            lambda m: m['records'][0].update(secret='not allowed'),
            lambda m: m.update(records=m['records'] * 2, source_total=2),
        ]
        for mutate in mutations:
            m = manifest()
            mutate(m)
            with self.subTest(m=m.keys()), self.assertRaises(ValueError):
                self.load(m)

    def test_window_totals_and_pages_are_physically_possible_for_supported_ui(self):
        """NOT LIVE: generated identities test metadata, not live county data."""
        cases = [(0, 1, True), (0, 2, False), (1, 2, False), (25, 1, True),
                 (26, 2, True), (51, 1, False), (51, 2, True), (51, 3, True),
                 (51, 4, False), (9999, 200, True), (10000, 200, False)]
        for total, pages, valid in cases:
            with self.subTest(total=total, pages=pages):
                data = manifest()
                sample = data['records'][0]
                data['records'] = [dict(sample, source_record_id=str(i), doc_num=f'{i:011d}')
                                   for i in range(total)]
                data['source_total'] = data['windows'][0]['source_total'] = total
                data['windows'][0]['pages'] = pages
                if valid:
                    self.assertEqual(len(self.load(data)), total)
                else:
                    with self.assertRaisesRegex(ValueError, 'window.*(?:limit|pagination)'):
                        self.load(data)

    def test_windows_counts_and_identity_checks_independent_of_total_count(self):
        original = manifest()
        original['records'].append(dict(original['records'][0], source_record_id='124', doc_num='00000000124'))
        original['source_total'] = 2
        original['windows'] = [
            dict(start_date='2026-11-18', end_date='2026-11-20', source_total=2, pages=1, source_complete=True),
            dict(start_date='2026-11-21', end_date='2026-11-24', source_total=0, pages=1, source_complete=True)]
        self.assertEqual(self.load(original), original['records'])
        mutations = [
            lambda m: m['windows'][0].update(source_total=1) or m['windows'][1].update(source_total=1),
            lambda m: m['windows'][1].update(start_date='2026-11-22'),
            lambda m: m['windows'][1].update(start_date='2026-11-20'),
            lambda m: m['records'][1].update(source_record_id='123'),
            lambda m: m['records'][1].update(doc_num='00000000123'),
            lambda m: m['records'][1].update(filed='2026-11-19T00:00:00Z'),
        ]
        for index, mutate in enumerate(mutations):
            data = copy.deepcopy(original)
            mutate(data)
            with self.subTest(case=index), self.assertRaises(ValueError):
                self.load(data)
        data = manifest()
        data['windows'][0]['start_date'] = data['start_date'] = '2026-11-17'
        # Exact expected bounds stay fixed, so exercise oversize with matching expected bounds directly.
        from scraper.local_source_handoff import load_local_source
        body = json.dumps(data).encode()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'source.json'
            path.write_bytes(body)
            with self.assertRaises(ValueError):
                load_local_source(path, hashlib.sha256(body).hexdigest(), '2026-11-17', '2026-11-24', now_utc=NOW)

    def test_rejects_urls_and_invalid_expected_dates_without_fetching(self):
        from scraper.local_source_handoff import load_local_source
        for start, end in [('2026-11-18T00:00:00Z', '2026-11-24'), ('2026-11-25', '2026-11-24')]:
            with self.assertRaises(ValueError):
                load_local_source('https://example.invalid/source', '0' * 64, start, end, now_utc=NOW)
        with self.assertRaises(ValueError):
            load_local_source('file:///source.json', '0' * 64, '2026-11-18', '2026-11-24', now_utc=NOW)

    def test_hash_is_literal_lowercase_64_hex(self):
        for digest in ['0' * 64, 'A' * 64, ' ' + '0' * 64, 'file:///source', '']:
            with self.subTest(digest=digest), self.assertRaises(ValueError):
                self.load(digest=digest if digest else 'invalid')

    def test_default_clock_rechecks_capture_after_decode_and_structural_validation(self):
        from datetime import timedelta
        from unittest.mock import patch
        from scraper import local_source_handoff as h
        for phase in ('decode', 'structure'):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as tmp:
                data = manifest()
                data['captured_at'] = (NOW - timedelta(seconds=86399)).isoformat()
                body = json.dumps(data).encode()
                path = Path(tmp) / 'NOTLIVE.json'
                path.write_bytes(body)
                class AdvancingClock(datetime):
                    current = NOW
                    @classmethod
                    def now(cls, tz=None):
                        return cls.fromtimestamp(cls.current.timestamp(), timezone.utc)
                original = h._decode_source if phase == 'decode' else h._keys
                def advance(*args):
                    result = original(*args)
                    if phase == 'decode' or 'source_record_id' in args[1]:
                        AdvancingClock.current = NOW + timedelta(seconds=2)
                    return result
                target = '_decode_source' if phase == 'decode' else '_keys'
                with patch.object(h, 'datetime', AdvancingClock), patch.object(h, target, side_effect=advance):
                    with self.assertRaisesRegex(ValueError, 'stale'):
                        h.load_local_source(path, hashlib.sha256(body).hexdigest(),
                                            '2026-11-18', '2026-11-24')

    def test_explicit_clock_stays_frozen_even_when_decode_advances_real_clock(self):
        from datetime import timedelta
        from unittest.mock import patch
        from scraper import local_source_handoff as h
        data = manifest()
        data['captured_at'] = (NOW - timedelta(seconds=86399)).isoformat()
        with patch.object(h, '_utcnow', return_value=NOW + timedelta(seconds=2)) as clock:
            self.assertEqual(self.load(data), data['records'])
            clock.assert_not_called()

    def test_resource_caps_before_parsing(self):
        from unittest.mock import patch
        from scraper import local_source_handoff as h
        for constant in ['MAX_COMPRESSED', 'MAX_DECOMPRESSED', 'MAX_RECORDS']:
            with patch.object(h, constant, 0), self.subTest(constant=constant), self.assertRaises(ValueError):
                self.load()


class MainLocalTests(unittest.TestCase):
    def run_source(self, data, bad_hash=False):
        from unittest.mock import Mock, patch
        from test_scraper_pagination import MainHarness
        from scraper import local_source_handoff as h
        import ast
        harness = MainHarness()
        harness.namespace['date_range_iso'] = lambda: ('2026-11-18', '2026-11-24')
        # Load only pure normalization functions/constants, not import-time I/O.
        tree = ast.parse((Path(__file__).parents[1] / 'scraper/fetch.py').read_text(encoding='utf-8'))
        names = {'CLERK_BASE', 'DOC_TYPE_MAP', 'TARGET_TYPES', 'TYPE_ALIAS'}
        nodes = [n for n in tree.body if
                 (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in n.targets))
                 or (isinstance(n, ast.FunctionDef) and n.name in {'normalise_type', 'blank_rec'})]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'normalization', 'exec'), harness.namespace)
        proxy = Mock(side_effect=AssertionError('proxy must not run'))
        harness.namespace['find_working_proxy'] = proxy
        body = gzip.compress(json.dumps(data).encode(), mtime=0)
        real_load = h.load_local_source
        def load(*args):
            return real_load(*args, now_utc=NOW)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'source.json.gz'
            path.write_bytes(body)
            with patch.dict('os.environ', {'LOCAL_COUNTY_SOURCE': str(path),
                           'LOCAL_SOURCE_END_DATE': '2026-11-24', 'LOOKBACK_DAYS': '6',
                           'LOCAL_SOURCE_SHA256': '0' * 64 if bad_hash else hashlib.sha256(body).hexdigest()}), \
                    patch.object(h, 'load_local_source', side_effect=load):
                try:
                    harness.run()
                except ValueError:
                    self.assertEqual(harness.writes, [])
                    self.assertEqual(harness.exports, [])
                    self.assertEqual(harness.calls, [])
                    proxy.assert_not_called()
                    raise
        proxy.assert_not_called()
        self.assertEqual(harness.calls, [])
        return harness

    def test_local_valid_uses_existing_pipeline_and_clerk_landing_uri(self):
        data = manifest()
        data['records'][0]['raw_type'] = 'NOTICE OF FORECLOSURE'
        harness = self.run_source(data)
        record = json.loads(harness.writes[0])['records'][0]
        self.assertEqual(record['doc_num'], '00000000123')
        self.assertEqual(record['filed'], '2026-11-19')
        self.assertEqual(record['doc_type'], 'NOFC')
        self.assertEqual(record.get('raw_type'), 'NOTICE OF FORECLOSURE')
        self.assertEqual(record['clerk_url'], 'https://bexar.tx.publicsearch.us')
        self.assertEqual(harness.exports, ['csv', 'sheets'])

    def test_late_invalid_row_never_exports_or_uses_proxy_browser(self):
        data = manifest()
        data['records'].append(dict(data['records'][0], source_record_id='124', doc_num='not-valid'))
        data['source_total'] = data['windows'][0]['source_total'] = 2
        with self.assertRaises(ValueError):
            self.run_source(data)

    def test_wrong_hash_never_exports(self):
        with self.assertRaises(ValueError):
            self.run_source(manifest(), bad_hash=True)

    def test_impossible_window_metadata_never_reaches_any_export(self):
        """NOT LIVE: all records are valid; pagination alone must reject source."""
        data = manifest()
        data['windows'][0]['pages'] = 2
        with self.assertRaisesRegex(ValueError, 'pagination'):
            self.run_source(data)


class WorkflowLocalTests(unittest.TestCase):
    def test_local_workflow_is_explicit_fixed_path_and_skips_browser(self):
        text = (Path(__file__).parents[1] / '.github/workflows/main.yml').read_text()
        self.assertIn('source_mode:', text)
        self.assertIn("default: 'county'", text)
        self.assertIn('local_source_sha256:', text)
        self.assertIn("github.event.inputs.source_mode != 'local'", text)
        self.assertIn("github.event.inputs.source_mode == 'local' && 'data/local_county_source.json.gz' || ''", text)
        self.assertIn('LOCAL_SOURCE_SHA256:', text)
        self.assertIn('cron: "0 12 * * *"', text)


def readback_fixture(body, blob=False):
    """Synthetic GitHub JSON; never transport gzip as subprocess stdout."""
    import base64
    sha = hashlib.sha1(b'blob ' + str(len(body)).encode('ascii') + b'\0' + body).hexdigest()
    result = dict(sha=sha, size=len(body))
    if blob:
        result.update(encoding='base64', content=base64.encodebytes(body).decode('ascii'))
    return json.dumps(result).encode()


def synthetic_published_manifest(lookback_days) -> dict:
    """NOT LIVE: empty complete windows, pinned to the synthetic validation clock."""
    from datetime import timedelta
    end = NOW.date()
    start = end - timedelta(days=lookback_days)
    data = manifest()
    data.update(start_date=start.isoformat(), end_date=end.isoformat(),
                source_total=0, records=[], windows=[])
    cursor = start
    while cursor <= end:
        last = min(cursor + timedelta(days=6), end)
        data['windows'].append(dict(start_date=cursor.isoformat(), end_date=last.isoformat(),
                                   source_total=0, pages=1, source_complete=True))
        cursor = last + timedelta(days=1)
    return data


class PublisherTests(unittest.TestCase):
    def test_dispatch_details_require_exact_positive_id_and_allowlisted_urls(self):
        from scraper import local_source_handoff as h
        good = dict(workflow_run_id=123,
            run_url=f'https://api.github.com/repos/{h.REPOSITORY}/actions/runs/123',
            html_url=f'https://github.com/{h.REPOSITORY}/actions/runs/123')
        h._validate_dispatch_response(good)
        invalid = [None, {}, [], dict(good, extra=1)]
        invalid += [dict(good, workflow_run_id=x) for x in (True, 0, -1, '123', 123.0)]
        invalid += [dict(good, **{field: value}) for field in ('run_url', 'html_url')
                    for value in ('https://evil.invalid/123', None, good[field] + '?other=1',
                                  good[field].replace('/123', '/124'))]
        for response in invalid:
            with self.subTest(response=response), self.assertRaises(ValueError):
                h._validate_dispatch_response(response)

    def test_progress_persists_actual_commit_blob_and_dispatch_boundaries(self):
        import base64
        from unittest.mock import patch
        from scraper import local_source_handoff as h
        events, uploaded, methods = [], [], []
        def gh(args, payload=None, allow_missing=False):
            if '--method' in args:
                method = args[args.index('--method') + 1]
                methods.append(method)
                if method == 'PUT':
                    uploaded.append(base64.b64decode(payload['content']))
                    return json.dumps({'commit': {'sha': 'a' * 40}}).encode()
                self.assertEqual(events[-1]['state'], 'dispatch_started')
                self.assertIs(payload['return_run_details'], True)
                self.assertIn('X-GitHub-Api-Version: 2022-11-28', args)
                return json.dumps(dict(workflow_run_id=12345,
                    run_url=f'https://api.github.com/repos/{h.REPOSITORY}/actions/runs/12345',
                    html_url=f'https://github.com/{h.REPOSITORY}/actions/runs/12345')).encode()
            if uploaded:
                return readback_fixture(uploaded[0], '/git/blobs/' in args[-1])
            return None if allow_missing else b''
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'NOTLIVE.json'
            path.write_text(json.dumps(synthetic_published_manifest(7)))
            with patch.object(h, '_utcnow', return_value=NOW), patch.object(h, '_gh', side_effect=gh):
                digest = h.publish_source(path, progress=events.append)
        self.assertEqual([e['state'] for e in events], ['uploaded', 'source_verified', 'dispatch_started', 'dispatch_accepted'])
        self.assertEqual(events[0]['source_commit'], 'a' * 40)
        self.assertEqual(events[1]['source_blob_sha'], json.loads(readback_fixture(uploaded[0]))['sha'])
        self.assertEqual(events[2]['dispatch_started_at'], NOW.isoformat())
        self.assertEqual(events[3]['dispatch_response']['workflow_run_id'], 12345)
        self.assertEqual(digest, hashlib.sha256(uploaded[0]).hexdigest())
        self.assertEqual(methods, ['PUT', 'POST'])

    def test_progress_write_failure_stops_before_dispatch(self):
        import base64
        from unittest.mock import patch
        from scraper import local_source_handoff as h
        methods, uploaded = [], []
        def gh(args, payload=None, allow_missing=False):
            if '--method' in args:
                method = args[args.index('--method') + 1]
                methods.append(method)
                uploaded.append(base64.b64decode(payload['content']))
                return json.dumps({'commit': {'sha': 'a' * 40}}).encode()
            return None if allow_missing else b''
        def broken(event):
            raise OSError('receipt unavailable')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'NOTLIVE.json'
            path.write_text(json.dumps(synthetic_published_manifest(7)))
            with patch.object(h, '_utcnow', return_value=NOW), patch.object(h, '_gh', side_effect=gh):
                with self.assertRaises(OSError):
                    h.publish_source(path, progress=broken)
        self.assertEqual(methods, ['PUT'])

    def test_manifest_lookback_drives_bounds_and_dispatch_for_seven_and_ninety_days(self):
        """NOT LIVE: all GitHub boundaries use synthetic JSON/base64 responses."""
        import base64
        from unittest.mock import patch
        from scraper import local_source_handoff as h, local_source_bounds as bounds
        for lookback in (7, 90):
            with self.subTest(lookback=lookback), tempfile.TemporaryDirectory() as tmp:
                data = synthetic_published_manifest(lookback)
                path = Path(tmp) / 'NOTLIVE.json'
                raw = json.dumps(data).encode('utf-8')
                path.write_bytes(raw)
                uploaded = []
                def gh(args, payload=None, allow_missing=False):
                    if '--method' in args and args[args.index('--method') + 1] == 'PUT':
                        uploaded.append(base64.b64decode(payload['content']))
                    if uploaded and '--method' not in args:
                        return readback_fixture(uploaded[0], '/git/blobs/' in args[-1])
                    return None if allow_missing else b'{}'
                with patch.object(h, '_utcnow', return_value=NOW), \
                        patch.object(h, '_gh', side_effect=gh) as external, \
                        patch.object(bounds, 'resolve_local_source_bounds', wraps=bounds.resolve_local_source_bounds) as resolve:
                    digest = h.publish_source(path)
                self.assertEqual(gzip.decompress(uploaded[0]), raw)
                self.assertEqual(digest, hashlib.sha256(uploaded[0]).hexdigest())
                self.assertEqual(external.call_args.args[1], {'ref': 'main', 'inputs': {
                    'source_mode': 'local', 'local_source_sha256': digest,
                    'lookback_days': str(lookback), 'local_source_end_date': data['end_date']}})
                self.assertEqual(len(resolve.call_args_list), 3)
                for check in resolve.call_args_list:
                    self.assertEqual(check.args, (data['end_date'], lookback))

    def test_published_index_end_is_pinned_independently_of_fresh_capture_date(self):
        """NOT LIVE: Nov 25 index captured Dec 2; no browser or remote writes."""
        import base64
        from datetime import timedelta
        from unittest.mock import Mock, patch
        from scraper import local_source_handoff as h
        now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
        for end_iso, valid in (('2026-11-25', True), ('2026-12-03', False), ('2026-10-31', False)):
            with self.subTest(end=end_iso), tempfile.TemporaryDirectory() as tmp:
                end = datetime.fromisoformat(end_iso).date()
                start = end - timedelta(days=90)
                data = manifest()
                data.update(start_date=start.isoformat(), end_date=end_iso, captured_at=now.isoformat(),
                            source_total=0, records=[], windows=[], collection_method='windows-browser-uia')
                cursor = start
                while cursor <= end:
                    last = min(cursor + timedelta(days=6), end)
                    data['windows'].append(dict(start_date=cursor.isoformat(), end_date=last.isoformat(),
                                               source_total=0, pages=1, source_complete=True))
                    cursor = last + timedelta(days=1)
                path = Path(tmp) / 'NOTLIVE.json'
                path.write_text(json.dumps(data))
                uploaded = []
                def gh(args, payload=None, allow_missing=False):
                    if '--method' in args and args[args.index('--method') + 1] == 'PUT':
                        uploaded.append(base64.b64decode(payload['content']))
                    self.assertNotIn('Accept: application/vnd.github.raw+json', args)
                    if uploaded and '--method' not in args:
                        return readback_fixture(uploaded[0], '/git/blobs/' in args[-1])
                    return None if allow_missing else b'{}'
                with patch.object(h, '_utcnow', return_value=now), patch.object(h, '_gh', side_effect=gh) as external:
                    if valid:
                        try:
                            digest = h.publish_source(path)
                        except ValueError:
                            self.fail('Fresh capture of the available Nov 25 index must not require a Dec 2 index')
                        dispatch = external.call_args.args
                        self.assertEqual(dispatch[1]['inputs'], dict(source_mode='local',
                            local_source_sha256=digest, lookback_days='90', local_source_end_date=end_iso))
                        self.assertEqual(json.loads(gzip.decompress(uploaded[0])), data)
                    else:
                        with self.assertRaises(ValueError):
                            h.publish_source(path)
                        external.assert_not_called()

    def test_publisher_pins_verified_bytes_and_dispatches_fixed_inputs(self):
        import base64
        from unittest.mock import patch
        from scraper import local_source_handoff as h
        data = manifest()
        data['start_date'] = '2026-08-26'
        data['windows'] = []
        cursor = datetime(2026, 8, 26).date()
        end = NOW.date()
        from datetime import timedelta
        while cursor <= end:
            last = min(cursor + timedelta(days=6), end)
            data['windows'].append(dict(start_date=cursor.isoformat(), end_date=last.isoformat(),
                                       source_total=int(cursor <= datetime(2026,11,19).date() <= last),
                                       pages=1, source_complete=True))
            cursor = last + timedelta(days=1)
        calls = []
        uploaded = []
        def gh(args, payload=None, allow_missing=False):
            calls.append((args, payload))
            if args[0] == 'auth':
                return b''
            if '--method' in args:
                if args[args.index('--method') + 1] == 'PUT':
                    uploaded.append(base64.b64decode(payload['content']))
                return b'{}'
            self.assertNotIn('Accept: application/vnd.github.raw+json', args)
            if uploaded:
                body = uploaded[-1]
                sha = hashlib.sha1(b'blob ' + str(len(body)).encode('ascii') + b'\0' + body).hexdigest()
                if f'repos/{h.REPOSITORY}/git/blobs/{sha}' in args:
                    return json.dumps(dict(sha=sha, size=len(body), encoding='base64',
                                           content=base64.encodebytes(body).decode('ascii'))).encode()
                self.assertEqual(args, ['api', '--hostname', 'github.com',
                                       f'repos/{h.REPOSITORY}/contents/{h.SOURCE_PATH}?ref=main'])
                return json.dumps(dict(sha=sha, size=len(body))).encode()
            return b'{"sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'complete.json'
            path.write_text(json.dumps(data))
            with patch.object(h, '_gh', side_effect=gh), patch.object(h, '_utcnow', return_value=NOW):
                digest = h.publish_source(path)
                self.assertEqual(digest, hashlib.sha256(uploaded[0]).hexdigest())
                self.assertEqual(uploaded[0][4:8], b'\x00\x00\x00\x00')
                self.assertEqual(json.loads(gzip.decompress(uploaded[0])), data)
                dispatch = calls[-1]
                self.assertIn('repos/MavericktheInvestor/Bexar-Scraped-Leads/actions/workflows/main.yml/dispatches', dispatch[0])
                self.assertEqual(dispatch[1], {'ref':'main', 'inputs': {
                    'source_mode':'local', 'local_source_sha256':digest, 'lookback_days':'90',
                    'local_source_end_date':'2026-11-24'}})
                self.assertEqual(calls[2][1]['sha'], 'a' * 40)
                self.assertEqual(len(calls), 6)
                self.assertIn(f'repos/{h.REPOSITORY}/contents/{h.SOURCE_PATH}?ref=main', calls[3][0])
                self.assertTrue(calls[4][0][-1].startswith(f'repos/{h.REPOSITORY}/git/blobs/'))
                # A second attempted publication must stop at a decoded-byte mismatch.
                calls.clear()
                def corrupt_readback(args, payload=None, allow_missing=False):
                    result = gh(args, payload, allow_missing)
                    if '/git/blobs/' in args[-1]:
                        blob = json.loads(result)
                        body = b'x' * blob['size']
                        blob['content'] = base64.b64encode(body).decode('ascii')
                        return json.dumps(blob).encode()
                    return result
                with patch.object(h, '_gh', side_effect=corrupt_readback), self.assertRaisesRegex(RuntimeError, 'verification failed'):
                    h.publish_source(path)
                self.assertFalse(any('--method' in args and args[args.index('--method')+1] == 'POST' for args, _ in calls))

    def assert_readback_failure(self, phase, transform):
        """Exercise publication with fixture-only subprocess responses."""
        import base64
        from datetime import timedelta
        from unittest.mock import patch
        from scraper import local_source_handoff as h
        data = manifest()
        data.update(start_date='2026-08-26', source_total=0, records=[], windows=[])
        cursor = datetime(2026, 8, 26).date()
        while cursor <= NOW.date():
            last = min(cursor + timedelta(days=6), NOW.date())
            data['windows'].append(dict(start_date=cursor.isoformat(), end_date=last.isoformat(),
                                       source_total=0, pages=1, source_complete=True))
            cursor = last + timedelta(days=1)
        calls, uploaded = [], []
        def gh(args, payload=None, allow_missing=False):
            calls.append(args)
            self.assertNotIn('Accept: application/vnd.github.raw+json', args)
            if args[0] == 'auth':
                return b''
            if allow_missing:
                return None
            if '--method' in args:
                self.assertEqual(args[args.index('--method') + 1], 'PUT', 'Invalid readback reached dispatch')
                uploaded.append(base64.b64decode(payload['content']))
                if phase == 'put':
                    return transform(b'{}')
                return b'{}'
            blob = '/git/blobs/' in args[-1]
            response = readback_fixture(uploaded[0], blob)
            return transform(response) if phase == ('blob' if blob else 'metadata') else response
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'NOTLIVE.json'
            path.write_text(json.dumps(data))
            with patch.object(h, '_utcnow', return_value=NOW), patch.object(h, '_gh', side_effect=gh):
                with self.assertRaises(RuntimeError):
                    h.publish_source(path)
        methods = [args[args.index('--method') + 1] for args in calls if '--method' in args]
        self.assertEqual(methods, ['PUT'])
        if phase in ('metadata', 'put'):
            self.assertFalse(any('/git/blobs/' in args[-1] for args in calls))

    def test_publisher_invalid_metadata_or_blob_json_never_dispatches(self):
        for phase in ('metadata', 'blob'):
            for response in (None, b'', b'not JSON', b'\xff', b'null', b'[]', b'{}',
                             b'{"sha":"a","sha":"b"}', b'{"size":NaN}', b'[' * 1100):
                with self.subTest(phase=phase, response=response[:30] if response else response):
                    self.assert_readback_failure(phase, lambda _, response=response: response)

    def test_publisher_invalid_metadata_fields_never_dispatches(self):
        from scraper import local_source_handoff as h
        bad_fields = [('sha', value) for value in (None, 123, 'a' * 39, 'A' * 40,
                      'ａ' * 40, '../elsewhere', 'https://example.invalid/blob', 'a' * 40 + '\n')]
        bad_fields += [('size', value) for value in (None, True, '1', 1.0, -1, 0, 1, h.MAX_COMPRESSED + 1)]
        for key, value in bad_fields:
            with self.subTest(key=key, value=value):
                self.assert_readback_failure('metadata', lambda raw, key=key, value=value:
                    json.dumps(dict(json.loads(raw), **{key: value})).encode())
        for key in ('sha', 'size'):
            def missing(raw, key=key):
                obj = json.loads(raw)
                del obj[key]
                return json.dumps(obj).encode()
            with self.subTest(missing=key):
                self.assert_readback_failure('metadata', missing)

    def test_publisher_invalid_blob_fields_or_base64_never_dispatches(self):
        import base64
        from scraper import local_source_handoff as h
        cases = [('sha', 'b' * 40), ('size', True), ('size', '1'), ('size', 1),
                 ('size', h.MAX_COMPRESSED + 1), ('encoding', None), ('encoding', 'utf-8'),
                 ('encoding', 'BASE64'), ('content', None), ('content', 123)]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                self.assert_readback_failure('blob', lambda raw, key=key, value=value:
                    json.dumps(dict(json.loads(raw), **{key: value})).encode())
        for key in ('sha', 'size', 'encoding', 'content'):
            def missing(raw, key=key):
                obj = json.loads(raw)
                del obj[key]
                return json.dumps(obj).encode()
            with self.subTest(missing=key):
                self.assert_readback_failure('blob', missing)
        transforms = {
            'invalid character': lambda content: '!' + content[1:],
            'space': lambda content: ' ' + content[1:],
            'tab': lambda content: '\t' + content[1:],
            'CR': lambda content: '\r' + content[1:],
            'non ASCII': lambda content: 'é' + content[1:],
            'truncated': lambda content: content[:-1],
            'excess padding': lambda content: content + '====',
            'excess wrapping': lambda content: '\n' * (2 * len(content) + 1),
            'oversize encoded': lambda content: content * 3,
            'hash mismatch': lambda content: base64.b64encode(b'x' * len(base64.b64decode(content))).decode('ascii'),
        }
        for name, transform in transforms.items():
            def corrupt(raw, transform=transform):
                obj = json.loads(raw)
                obj['content'] = transform(obj['content'].replace('\n', ''))
                return json.dumps(obj).encode()
            with self.subTest(case=name):
                self.assert_readback_failure('blob', corrupt)

    def test_put_or_json_transport_failures_never_dispatch(self):
        def fail(_):
            raise RuntimeError('GitHub CLI request failed; no dispatch performed')
        for phase in ('put', 'metadata', 'blob'):
            with self.subTest(phase=phase):
                self.assert_readback_failure(phase, fail)

    def test_publisher_strict_decode_and_full_validation_precede_any_external_call(self):
        """NOT LIVE: malformed JSON and late invalid rows cannot reach publication."""
        from datetime import timedelta
        from unittest.mock import patch
        from scraper import local_source_handoff as h
        now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
        data = manifest()
        data.update(start_date='2026-08-27', end_date='2026-11-25', captured_at=now.isoformat(), windows=[])
        data['records'].append(dict(data['records'][0], source_record_id='124', doc_num='00000000124'))
        data['source_total'] = 2
        cursor, end = datetime(2026, 8, 27).date(), datetime(2026, 11, 25).date()
        while cursor <= end:
            last = min(cursor + timedelta(days=6), end)
            data['windows'].append(dict(start_date=cursor.isoformat(), end_date=last.isoformat(),
                source_total=2 * int(cursor <= datetime(2026, 11, 19).date() <= last), pages=1, source_complete=True))
            cursor = last + timedelta(days=1)
        raw = json.dumps(data)
        bodies = [raw.replace('"end_date": "2026-11-25"',
                              '"end_date": "2026-11-25", "end_date": "2026-11-25"', 1),
                  raw.replace('"owner": "Fixture"', '"owner": "Fixture", "owner": "Fixture"'),
                  raw.replace('"owner": "Fixture"', '"owner": NaN'),
                  raw.replace('"doc_num": "00000000124"', '"doc_num": "NOT LIVE invalid"'),
                  raw.replace(now.isoformat(), (now - timedelta(hours=24, seconds=1)).isoformat())]
        for index, body in enumerate(bodies):
            with self.subTest(case=index), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'NOTLIVE.json'
                path.write_text(body)
                with patch.object(h, '_utcnow', return_value=now), patch.object(h, '_gh') as gh:
                    with self.assertRaises(ValueError):
                        h.publish_source(path)
                    gh.assert_not_called()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'NOTLIVE.json'
            path.write_text(raw)
            for limit in ('MAX_DECOMPRESSED', 'MAX_COMPRESSED'):
                with patch.object(h, limit, 1), patch.object(h, '_utcnow', return_value=now), \
                        patch.object(h, '_gh') as gh, self.assertRaises(ValueError):
                    h.publish_source(path)
                gh.assert_not_called()

    def test_publisher_rechecks_clock_after_read_before_any_external_calls(self):
        """NOT LIVE: empty synthetic source expires during local staging."""
        from datetime import timedelta
        from unittest.mock import patch
        from scraper import local_source_handoff as h
        data = manifest()
        data.update(start_date='2026-08-26', source_total=0, records=[], windows=[],
                    captured_at=(NOW - timedelta(hours=24) + timedelta(minutes=1)).isoformat())
        cursor = datetime(2026, 8, 26).date()
        while cursor <= NOW.date():
            last = min(cursor + timedelta(days=6), NOW.date())
            data['windows'].append(dict(start_date=cursor.isoformat(), end_date=last.isoformat(),
                                        source_total=0, pages=1, source_complete=True))
            cursor = last + timedelta(days=1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'NOTLIVE.json'
            path.write_text(json.dumps(data))
            with patch.object(h, '_utcnow', side_effect=[NOW, NOW + timedelta(minutes=2)]), \
                    patch.object(h, '_gh', side_effect=AssertionError('Expired source reached external boundary')) as gh:
                with self.assertRaisesRegex(ValueError, 'stale'):
                    h.publish_source(path)
                gh.assert_not_called()

    def test_gh_subprocess_uses_stdin_no_shell_and_sanitizes_failures(self):
        from unittest.mock import patch
        import subprocess
        from scraper import local_source_handoff as h
        with patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, b'ok', b'')) as run:
            self.assertEqual(h._gh(['api', 'fixed'], {'content':'fixture'}), b'ok')
            args, kwargs = run.call_args
            import os
            expected_executable = 'C:/Program Files/GitHub CLI/gh.exe' if os.name == 'nt' else 'gh'
            self.assertEqual(args[0], [expected_executable, 'api', 'fixed'])
            self.assertEqual(json.loads(kwargs['input']), {'content':'fixture'})
            self.assertNotIn('shell', kwargs)
        for stderr, missing in [(b'not found (HTTP 404)', True), (b'sensitive diagnostic', False)]:
            with patch('subprocess.run', return_value=subprocess.CompletedProcess([], 1, b'', stderr)):
                if missing:
                    self.assertIsNone(h._gh(['api', 'fixed'], allow_missing=True))
                else:
                    with self.assertRaisesRegex(RuntimeError, '^GitHub CLI request failed; no dispatch performed$'):
                        h._gh(['api', 'fixed'], allow_missing=True)

    def test_availability_rollover_blocks_put_after_decode_or_metadata_lookup(self):
        import base64
        from datetime import timedelta
        from unittest.mock import patch
        from scraper import local_source_handoff as h
        before = datetime(2026, 12, 2, 23, 59, 59, tzinfo=timezone.utc)
        after = before + timedelta(seconds=2)
        end = datetime(2026, 11, 1).date()
        start = end - timedelta(days=90)
        data = manifest()
        data.update(start_date=start.isoformat(), end_date=end.isoformat(),
                    captured_at=before.isoformat(), source_total=0, records=[], windows=[])
        cursor = start
        while cursor <= end:
            last = min(cursor + timedelta(days=6), end)
            data['windows'].append(dict(start_date=cursor.isoformat(), end_date=last.isoformat(),
                                       source_total=0, pages=1, source_complete=True))
            cursor = last + timedelta(days=1)
        for phase in ('decode', 'pre_put', 'readback'):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'NOTLIVE.json'
                path.write_text(json.dumps(data))
                current = [before]
                uploaded = []
                decode = h._decode_source
                def advancing_decode(raw):
                    result = decode(raw)
                    if phase == 'decode':
                        current[0] = after
                    return result
                def gh(args, payload=None, allow_missing=False):
                    if allow_missing and phase == 'pre_put':
                        current[0] = after
                    if '--method' in args and args[args.index('--method') + 1] == 'PUT':
                        uploaded.append(base64.b64decode(payload['content']))
                    self.assertNotIn('Accept: application/vnd.github.raw+json', args)
                    if uploaded and '--method' not in args:
                        if phase == 'readback':
                            current[0] = after
                        return readback_fixture(uploaded[0], '/git/blobs/' in args[-1])
                    return None if allow_missing else b'{}'
                with patch.object(h, '_utcnow', side_effect=lambda: current[0]), \
                        patch.object(h, '_decode_source', side_effect=advancing_decode), \
                        patch.object(h, '_gh', side_effect=gh) as external:
                    with self.assertRaisesRegex(ValueError, 'bounds'):
                        h.publish_source(path)
                    methods = [call.args[0][call.args[0].index('--method') + 1]
                               for call in external.call_args_list if '--method' in call.args[0]]
                    self.assertNotIn('POST', methods)
                    if phase != 'readback':
                        self.assertNotIn('PUT', methods)
                        self.assertEqual(uploaded, [])
                    else:
                        self.assertEqual(methods, ['PUT'])

    def test_publisher_rejects_repo_before_any_gh_calls(self):
        from unittest.mock import patch
        from scraper import local_source_handoff as h
        with patch.object(h, '_gh') as gh, self.assertRaises(ValueError):
            h.publish_source('missing.json', repo='someone/other')
        gh.assert_not_called()

    def test_publisher_invalid_bounds_never_reach_any_gh_call(self):
        """NOT LIVE: zero-day diagnostics cannot publish; dates are never normalized."""
        from unittest.mock import patch
        from scraper import local_source_handoff as h
        cases = [synthetic_published_manifest(days) for days in (0, 91, -1)]
        for field in ('start_date', 'end_date'):
            for invalid in (None, 20261124, '20261124', '2026-11-31', '2026-11-24\n',
                            ' 2026-11-24', '２０２６-１１-２４', '2026-11-24T00:00:00Z'):
                data = synthetic_published_manifest(7)
                data[field] = invalid
                cases.append(data)
            data = synthetic_published_manifest(7)
            del data[field]
            cases.append(data)
        for start, end in (('2026-11-18', '2026-11-25'),  # Future end at NOW.
                           ('2026-10-16', '2026-10-23')):  # More than 31 days unavailable.
            data = synthetic_published_manifest(7)
            data.update(start_date=start, end_date=end)
            cases.append(data)
        for index, data in enumerate(cases):
            with self.subTest(case=index), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'NOTLIVE.json'
                path.write_text(json.dumps(data), encoding='utf-8')
                with patch.object(h, '_gh') as gh, patch.object(h, '_utcnow', return_value=NOW):
                    with self.assertRaises(ValueError):
                        h.publish_source(path)
                    gh.assert_not_called()

    def test_seven_day_source_full_validation_precedes_any_gh_call(self):
        """NOT LIVE: synthetic rows must pass unchanged schema and literal checks."""
        from unittest.mock import patch
        from scraper import local_source_handoff as h
        data = synthetic_published_manifest(7)
        data.update(source_total=1, records=manifest()['records'])
        data['windows'][0]['source_total'] = 1
        mutations = [lambda m: m.update(source_schema=True),
                     lambda m: m.update(source_complete=False),
                     lambda m: m.update(captured_at='2026-11-23T11:59:59Z'),
                     lambda m: m['windows'].pop(),
                     lambda m: m['windows'][0].update(source_complete=False),
                     lambda m: m['windows'][0].update(pages=2),
                     lambda m: m['records'][0].update(filed='2026-11-25'),
                     lambda m: m['records'][0].update(doc_num='００００００００１２３'),
                     lambda m: m['records'][0].update(source_record_id='１２３'),
                     lambda m: m['records'][0].update(prop_address=None),
                     lambda m: m['records'][0].update(unexpected='NOT LIVE')]
        for index, mutate in enumerate(mutations):
            invalid = copy.deepcopy(data)
            mutate(invalid)
            with self.subTest(case=index), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'NOTLIVE.json'
                path.write_text(json.dumps(invalid), encoding='utf-8')
                with patch.object(h, '_gh') as gh, patch.object(h, '_utcnow', return_value=NOW):
                    with self.assertRaises(ValueError):
                        h.publish_source(path)
                    gh.assert_not_called()


if __name__ == '__main__':
    unittest.main()
