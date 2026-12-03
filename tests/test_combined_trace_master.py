import copy
import json
import unittest
from scraper import combined_trace_master as m


class RecordsTests(unittest.TestCase):
    def test_imported_phone_is_not_claimed_completed_and_hold_is_retained(self):
        self.assertIsNotNone(m, 'Combined master implementation missing')
        c = dict(id='eS6K887CHBBSDoQ1Bx1l', locationId=m.LOCATION,
                 firstName='=OWNER', lastName='TEST', phone=2105550100,
                 tags=[m.TAG, 'wrong-number'], dnd=True, dndSettings={'SMS': {'status': 'active'}},
                 address1='123 TEST', notes=[{'body': 'No future calls'}], customFields=[])
        rows, stats = m.build_records([c], [], [], [])
        self.assertEqual(stats['dealmachine_rows'], 1)
        record = dict(zip(m.HEADERS, rows[1]))
        self.assertEqual(record['First name'], '=OWNER')
        self.assertEqual(record['Phone 1'], '2105550100')
        self.assertEqual(record['Trace status'], 'Imported provider pre-attached phone; completion date unverified')
        self.assertEqual(record['Trace date'], '')
        self.assertIn('not cleared', record['Hold reason'])
        self.assertEqual(json.loads(record['DND/settings'])['dnd'], True)
        self.assertIn('No future calls', record['Notes'])
        self.assertIn('wrong-number', record['Tags'])
        self.assertEqual(c['phone'], 2105550100)


    def test_null_dnd_settings_preserves_original_evidence(self):
        contact = dict(id='nullDnd', locationId=m.LOCATION, phone=2105550100,
                       tags=[m.TAG], dnd=True, dndSettings=None)
        original = copy.deepcopy(contact)
        matrix, stats = m.build_records([contact], [], [], [])
        row = dict(zip(m.HEADERS, matrix[1]))
        self.assertEqual(stats['dealmachine_rows'], 1)
        self.assertEqual(json.loads(row['DND/settings']), {'dnd': True, 'dndSettings': None})
        self.assertIn('not cleared', row['Hold reason'])
        self.assertEqual(contact, original)

    def test_historical_only_match_to_existing_excluded_contact_is_held_not_dropped(self):
        contact = dict(id='mBstISo7vaQPkfDzpR30', locationId=m.LOCATION, firstName='A', lastName='B',
                       address1='TEST PROPERTY', phone=2105550100, tags=[])
        historical = dict(doc_num='20260000001', first='A', last='B', prop_address='TEST PROPERTY',
            **{'Phone 1': 2105550100, 'Phone 2': '', 'Skip Trace Status': 'Done', 'Skip Trace Date': '2026-01-01'})
        rows, stats = m.build_records([contact], [[historical]], [], [])
        self.assertEqual(stats['dealmachine_rows'], 0)
        self.assertEqual(len(rows), 2)
        self.assertIn('not cleared', rows[1][m.HEADERS.index('Hold reason')])
        self.assertIn(contact['id'], rows[1][m.HEADERS.index('CRM IDs')])

    def test_numeric_crm_document_is_not_promoted_to_literal_match(self):
        fields = [dict(id='doc', name='Document Number')]
        c = dict(id='c', locationId=m.LOCATION, firstName='OTHER', lastName='OWNER',
            phone=2105550100, tags=[m.TAG], customFields=[dict(id='doc', value=20260000001)])
        h = dict(doc_num='20260000001', first='A', last='B', prop_address='TEST PROPERTY',
            **{'Phone 1': 2105550101, 'Phone 2': '', 'Skip Trace Status': 'Done', 'Skip Trace Date': '2026-01-01'})
        rows, stats = m.build_records([c], [[h]], [], fields)
        self.assertEqual(stats['merged_rows'], 0)
        self.assertEqual(len(rows), 3)

    def test_custom_holds_numeric_filing_dates_and_no_truncation(self):
        fields = [dict(id='filing', name='Date Filed'), dict(id='state', name='Contact Status'),
                  dict(id='summary', name='Conversation Summary')]
        c = dict(id='c1', locationId=m.LOCATION, firstName='A', lastName='B', phone=2105550100,
                 tags=[m.TAG, 'dnc'], customFields=[dict(id='filing', value=45000),
                 dict(id='state', value='Hold'), dict(id='summary', value='Wrong intended recipient')])
        matrix, _ = m.build_records([c], [], [], fields)
        row = dict(zip(m.HEADERS, matrix[1]))
        self.assertEqual(row['Contact status'], 'Hold')
        self.assertIn('not cleared', row['Hold reason'])
        self.assertEqual(m.filing_day(row['Filing date']), m.filing_day(45000))
        c['notes'] = [{'body': 'x' * 51000}]
        with self.assertRaises(m.MasterError): m.build_records([c], [], [], fields)

    def test_history_live_precedence_unique_merge_and_ambiguous_collisions(self):
        fields = [dict(id='p2', name='Phone 2', fieldKey='contact.phone_2'),
                  dict(id='doc', name='Document Number', fieldKey='contact.document_number'),
                  dict(id='mail', name='Mailing Address', fieldKey='contact.mailing_address')]
        def contact(id, doc=''):
            return dict(id=id, locationId=m.LOCATION, firstName='A', lastName='B',
                        phone='+1 210-555-0100', address1=('456 TEST' if doc == '20250000002 | 20250000003' else '123 TEST'), tags=[m.TAG],
                        customFields=[dict(id='p2', value=2105550101), dict(id='doc', value=doc),
                                      dict(id='mail', value='PO BOX TEST')])
        def hist(doc, status='Done', filing='2025-01-01'):
            return dict(doc_num=doc, first='A', last='B', prop_address=('456 TEST' if doc == '20250000002 | 20250000003' else '123 TEST'),
                        **{'Phone 1': 2105550100, 'Phone 2': '', 'Skip Trace Status': status,
                           'Skip Trace Date': '2025-01-02', 'file_date': filing})
        a, b = '20250000001', '20250000002 | 20250000003'
        history = [[hist(a), hist(b), hist('20250000004')]]
        live = [hist('20250000004', 'Hold')]
        original = copy.deepcopy(history)
        rows, stats = m.build_records([contact('c1', a), contact('c2', b), contact('c3', b)], history, live, fields)
        self.assertEqual(stats.get('historical_selected'), 2)
        self.assertEqual(stats['merged_rows'], 1)
        self.assertEqual(len(rows), 5)
        records = [dict(zip(m.HEADERS, row)) for row in rows[1:]]
        merged = next(r for r in records if r['CRM IDs'] == 'c1')
        self.assertIn(m.HISTORICAL, merged['Trace status'])
        self.assertIn('source-reported', merged['Trace date'])
        self.assertEqual(merged['Phone 2'], '2105550101')
        self.assertIn('PO BOX TEST', merged['Mailing fields'])
        self.assertEqual(merged['Document IDs (literal)'], a)
        standalone = next(r for r in records if not r['CRM IDs'])
        self.assertEqual(standalone['Document IDs (literal)'], b)
        self.assertIn('Ambiguous', standalone['Hold reason'])
        self.assertEqual(history, original)
        # Phone collision alone, and name alone, never prove a match.
        rows, stats = m.build_records([contact('c1'), contact('c2')], [[hist(a)]], [], fields)
        self.assertEqual(len(rows), 4)
        self.assertEqual(stats['merged_rows'], 0)


class SheetTests(unittest.TestCase):
    def fixture(self):
        return dict(meta={'spreadsheetId': m.SHEET_ID, 'properties': {'title': 'Bexar County Lead Pull'},
                          'sheets': [{'properties': {'sheetId': 0, 'title': 'Sheet1',
                                     'gridProperties': {'rowCount': 100, 'columnCount': 2}}}]},
                    rows={'Sheet1': [['=1+1', True], ['', 'manual']]},
                    notes={'Sheet1': {'1:1': 'native note'}})

    def test_atomic_create_preserves_full_snapshot_and_rerun_is_noop(self):
        self.assertTrue(hasattr(m, 'synchronize'), 'Atomic synchronizer missing')
        class Transport:
            def __init__(self, snapshot):
                self.snapshot, self.writes = copy.deepcopy(snapshot), []
            def read(self):
                return copy.deepcopy(self.snapshot)
            def create(self, gid, rows):
                self.writes.append((gid, copy.deepcopy(rows)))
                self.snapshot['meta']['sheets'].append({'properties': {'sheetId': gid, 'title': m.TARGET,
                    'gridProperties': {'rowCount': len(rows), 'columnCount': len(m.HEADERS), 'frozenRowCount': 1}}})
                self.snapshot['rows'][m.TARGET] = copy.deepcopy(rows)
                self.snapshot['notes'][m.TARGET] = {}
        before = self.fixture()
        matrix = [m.HEADERS[:], ['=x'] + [''] * (len(m.HEADERS) - 1)]
        transport = Transport(before)
        audit = m.synchronize(transport, matrix, 'audit')
        self.assertEqual(audit['planned_rows'], 1)
        self.assertEqual(transport.writes, [])
        result = m.synchronize(transport, matrix, 'apply')
        self.assertTrue(result['verified'])
        self.assertEqual(result['written_rows'], 1)
        self.assertEqual(transport.snapshot['rows']['Sheet1'], before['rows']['Sheet1'])
        self.assertEqual(transport.snapshot['notes']['Sheet1'], before['notes']['Sheet1'])
        self.assertEqual(m.synchronize(transport, matrix, 'apply')['written_rows'], 0)
        self.assertEqual(len(transport.writes), 1)
        transport.snapshot['rows'][m.TARGET][1][0] = 'manual'
        with self.assertRaises(m.MasterError):
            m.synchronize(transport, matrix, 'apply')
        self.assertEqual(len(transport.writes), 1)


class AdapterTests(unittest.TestCase):
    def test_google_adapter_reads_offset_notes_and_only_creates_literal_cells_atomically(self):
        self.assertTrue(hasattr(m, 'GoogleTransport'), 'Google adapter missing')
        calls = []
        class Request:
            def __init__(self, value): self.value = value
            def execute(self, **kwargs): return copy.deepcopy(self.value)
        class Service:
            def get(self, **kw):
                calls.append(('get', kw))
                if kw.get('includeGridData'):
                    return Request({'sheets': [{'properties': {'sheetId': 0}, 'data': [
                        {'startRow': 4, 'startColumn': 2, 'rowData': [{'values': [{}, {'note': 'KEEP'}]}]}]}]})
                return Request(SheetTests().fixture()['meta'])
            def values(self): return Values()
            def batchUpdate(self, **kw):
                calls.append(('batch', kw)); return Request({})
        service = Service()
        # values().get has same method here; use a dedicated values proxy.
        class Values:
            def get(self, **kw):
                calls.append(('values', kw)); return Request({'values': [['=1+1', True]]})
        service.values = lambda: Values()
        t = m.GoogleTransport(service)
        snap = t.read()
        self.assertEqual(snap['notes']['Sheet1'], {'4:3': 'KEEP'})
        self.assertEqual(next(x[1] for x in calls if x[0] == 'values')['valueRenderOption'], 'FORMULA')
        t.create(123, [m.HEADERS, ['=cmd'] + [''] * (len(m.HEADERS)-1)])
        batch = [x[1]['body']['requests'] for x in calls if x[0] == 'batch']
        self.assertEqual(len(batch), 1)
        self.assertEqual([next(iter(r)) for r in batch[0]], ['addSheet', 'updateCells'])
        update = batch[0][1]['updateCells']
        self.assertEqual(update['fields'], 'userEnteredValue')
        self.assertEqual(update['rows'][1]['values'][0], {'userEnteredValue': {'stringValue': '=cmd'}})


class CRMTests(unittest.TestCase):
    def test_cursor_pagination_enforces_origin_location_uniqueness_and_total(self):
        self.assertTrue(hasattr(m, 'fetch_contacts'), 'CRM pagination missing')
        url = m.API + '/contacts/?locationId=' + m.LOCATION + '&limit=100'
        next_url = url + '&startAfterId=c1&startAfter=123'
        def c(id): return dict(id=id, locationId=m.LOCATION)
        responses = {url: {'contacts': [c('c1')], 'meta': {'total': 2, 'nextPageUrl': next_url}},
                     next_url: {'contacts': [c('c2')], 'meta': {'total': 2, 'nextPageUrl': None}}}
        contacts, stats = m.fetch_contacts(lambda u: copy.deepcopy(responses[u]))
        self.assertEqual([x['id'] for x in contacts], ['c1', 'c2'])
        self.assertEqual(stats, {'contacts': 2, 'pages': 2})
        for bad in ('https://evil.invalid/contacts/?locationId=' + m.LOCATION,
                    url.replace(m.LOCATION, 'wrong'), url.replace('/contacts/', '/other/'), url):
            responses[url]['meta']['nextPageUrl'] = bad
            with self.assertRaises(m.MasterError): m.fetch_contacts(lambda u: responses[u])
        responses[url]['meta']['nextPageUrl'] = next_url
        responses[next_url]['contacts'] = [c('c1')]
        with self.assertRaises(m.MasterError): m.fetch_contacts(lambda u: responses[u])
        responses[next_url]['contacts'] = [c('c2')]
        responses[next_url]['meta']['total'] = 3
        with self.assertRaises(m.MasterError): m.fetch_contacts(lambda u: responses[u])


class HistoryTests(unittest.TestCase):
    def test_full_repository_history_preserves_extra_fields_and_coverage(self):
        self.assertTrue(hasattr(m, 'load_history'), 'Rich historical loader missing')
        from pathlib import Path
        repo = Path(__file__).resolve().parents[1]
        history, stats = m.load_history(repo)
        self.assertEqual(stats['revisions_enumerated'], stats['revisions_parsed'])
        self.assertGreaterEqual(stats['revisions_parsed'], 6)
        selected, _ = m.legacy.select_completed(history)
        self.assertEqual(len(selected), 7)
        self.assertTrue(all('filed' in h and 'mail_address' in h and 'score' in h for h in selected.values()))
        matrix, stats = m.build_records([], history, [], [])
        self.assertEqual(stats['historical_selected'], 7)
        dates = [r[m.HEADERS.index('Filing date')] for r in matrix[1:]]
        self.assertEqual([m.filing_day(x) for x in dates], sorted([m.filing_day(x) for x in dates], reverse=True))
        self.assertTrue(all('provenance unverified' in r[m.HEADERS.index('Trace status')] for r in matrix[1:]))


class CRMRateLimitTests(unittest.TestCase):
    class Clock:
        def __init__(self):
            import threading
            self.now = 0.0
            self.sleeps = []
            self.lock = threading.Lock()

        def monotonic(self):
            with self.lock:
                return self.now

        def sleep(self, seconds):
            with self.lock:
                self.sleeps.append(seconds)
                self.now += seconds

    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self): return b'{}'

    def test_four_workers_share_pacing_across_all_read_paths(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from unittest.mock import patch
        clock, starts, barrier = self.Clock(), [], Barrier(4)
        class Opener:
            def open(inner, request, **kwargs):
                starts.append(clock.monotonic())
                self.assertEqual(request.method, 'GET')
                return self.Response()
        urls = [m.API + '/contacts/?locationId=' + m.LOCATION + '&limit=100',
                m.API + '/locations/' + m.LOCATION + '/customFields',
                m.API + '/contacts/test/notes']
        with patch('time.monotonic', clock.monotonic):
            client = m.CRMClient({'GHL_API_KEY': 'NEVERLOG', 'GHL_LOCATION_ID': m.LOCATION},
                                 opener=Opener(), sleep=clock.sleep)
            def worker(_):
                barrier.wait(timeout=5)
                return [client.get(url) for url in urls]
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(worker, range(4)))
        self.assertEqual(results, [[{}, {}, {}]] * 4)
        self.assertEqual(len(starts), 12)
        self.assertEqual(sorted(starts), [i * 0.125 for i in range(12)])

    def test_429_cooldown_is_shared_by_four_workers_and_retries(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier, Event
        from email.message import Message
        from urllib.error import HTTPError
        for header, minimum in [(None, 11), ('PRIVATE', 11), ('-1', 11),
                                ('nan', 11), ('inf', 11), ('12.5', 12.5), ('0', 0.125)]:
            with self.subTest(header=header):
                clock, starts, barrier = self.Clock(), [], Barrier(4)
                other_dispatched = Event()
                case = self
                class RateLimited(HTTPError):
                    def close(inner):
                        # Keep the rate-limited worker out of its retry until a
                        # different worker has dispatched through the cooldown.
                        case.assertTrue(other_dispatched.wait(timeout=5))
                        super().close()
                class Opener:
                    def open(inner, request, **kwargs):
                        starts.append(clock.monotonic())
                        if len(starts) == 1:
                            headers = Message()
                            if header is not None:
                                headers['Retry-After'] = header
                            raise RateLimited(request.full_url, 429, 'PRIVATE', headers, None)
                        other_dispatched.set()
                        return self.Response()
                client = m.CRMClient({'GHL_API_KEY': 'NEVERLOG', 'GHL_LOCATION_ID': m.LOCATION},
                                     opener=Opener(), sleep=clock.sleep, clock=clock.monotonic)
                def worker(_):
                    barrier.wait(timeout=5)
                    return client.get(m.API + '/contacts/test/notes')
                with ThreadPoolExecutor(max_workers=4) as pool:
                    self.assertEqual(list(pool.map(worker, range(4))), [{}] * 4)
                self.assertEqual(len(starts), 5)
                self.assertEqual(starts[0], 0)
                self.assertGreaterEqual(min(starts[1:]), minimum)
                self.assertTrue(all(b - a >= 0.125 for a, b in zip(starts, starts[1:])))

    def test_other_retryable_failures_keep_three_attempt_backoff(self):
        from email.message import Message
        from urllib.error import HTTPError, URLError
        for failure in [500, 502, 503, 504, 'network', 'timeout']:
            with self.subTest(failure=failure):
                clock, starts = self.Clock(), []
                class Opener:
                    def open(inner, request, **kwargs):
                        starts.append(clock.monotonic())
                        if isinstance(failure, int):
                            raise HTTPError(request.full_url, failure, 'PRIVATE', Message(), None)
                        if failure == 'timeout':
                            raise TimeoutError('PRIVATE')
                        raise URLError('PRIVATE')
                client = m.CRMClient({'GHL_API_KEY': 'NEVERLOG', 'GHL_LOCATION_ID': m.LOCATION},
                                     opener=Opener(), sleep=clock.sleep, clock=clock.monotonic)
                with self.assertRaises(m.MasterError) as caught:
                    client.get(m.API + '/contacts/test/notes')
                self.assertEqual(starts, [0, 1, 3])
                self.assertEqual(clock.sleeps, [1, 2])
                self.assertNotIn('PRIVATE', str(caught.exception))
                self.assertNotIn('NEVERLOG', str(caught.exception))

    def test_repeated_429_is_bounded_and_leaves_shared_cooldown(self):
        from email.message import Message
        from urllib.error import HTTPError
        clock, starts = self.Clock(), []
        headers = Message()
        headers['Retry-After'] = '2.5'
        class Opener:
            def open(inner, request, **kwargs):
                starts.append(clock.monotonic())
                if len(starts) <= 3:
                    raise HTTPError(request.full_url, 429, 'PRIVATE', headers, None)
                return self.Response()
        client = m.CRMClient({'GHL_API_KEY': 'NEVERLOG', 'GHL_LOCATION_ID': m.LOCATION},
                             opener=Opener(), sleep=clock.sleep, clock=clock.monotonic)
        with self.assertRaisesRegex(m.MasterError, '^CRM HTTP read failed \\(status=429; stage=notes\\)$'):
            client.get(m.API + '/contacts/test/notes')
        self.assertEqual(starts, [0, 2.5, 5])
        self.assertEqual(client.get(m.API + '/contacts/?locationId=' + m.LOCATION + '&limit=100'), {})
        self.assertEqual(starts, [0, 2.5, 5, 7.5])


class EntrypointTests(unittest.TestCase):
    def test_read_only_client_retries_bounded_and_rejects_redirect_targets(self):
        self.assertTrue(hasattr(m, 'CRMClient'), 'Read-only client missing')
        from urllib.error import HTTPError
        seen = []
        clock = CRMRateLimitTests.Clock()
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self): return b'{"customFields":[]}'
        class Opener:
            def open(self, request, **kw):
                seen.append(request)
                if len(seen) < 3: raise HTTPError(request.full_url, 429, 'PRIVATE', {}, None)
                return Response()
        client = m.CRMClient({'GHL_API_KEY': 'NEVERLOG', 'GHL_LOCATION_ID': m.LOCATION},
                             opener=Opener(), sleep=clock.sleep, clock=clock.monotonic)
        url = m.API + '/locations/' + m.LOCATION + '/customFields'
        self.assertEqual(client.get(url), {'customFields': []})
        self.assertEqual(len(seen), 3)
        self.assertEqual(clock.sleeps, [11, 11])
        self.assertTrue(all(r.method == 'GET' for r in seen))
        self.assertEqual(seen[0].get_header('Version'), '2021-07-28')
        self.assertEqual(seen[0].get_header('User-agent'), 'HermesCRMIntegration/1.0')
        with self.assertRaises(m.MasterError): client.get('https://evil.invalid/contacts/')
        with self.assertRaises(m.MasterError): client.get(m.API + '/contacts/id/delete')

    def test_cli_fetches_notes_for_each_excluded_historical_hold_match(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from tests.test_combined_trace_safety import MemoryTransport
        ids = sorted(m.HOLD_IDS)[:2]
        contacts = [dict(id=id, locationId=m.LOCATION, firstName='TEST', lastName='OWNER',
                         address1='TEST PROPERTY', phone=2105550100, tags=[]) for id in ids]
        historical = dict(doc_num='20260000001', first='TEST', last='OWNER', prop_address='TEST PROPERTY',
            **{'Phone 1': 2105550100, 'Phone 2': '', 'Skip Trace Status': 'Done', 'Skip Trace Date': '2026-01-01'})
        fetched = []
        class Client:
            def __init__(self, env): pass
            def get(self, url):
                if url.endswith('/customFields'): return {'customFields': []}
                if url.endswith('/notes'):
                    id = url.split('/')[-2]
                    fetched.append(id)
                    return {'notes': [{'body': 'PRIVATE note for ' + id}]}
                return {'contacts': copy.deepcopy(contacts), 'meta': {'total': len(contacts)}}
        transport = MemoryTransport()
        transport.snapshot['rows'][m.legacy.QUEUE] = [['doc_num', 'first', 'last', 'prop_address']]
        transport.snapshot['notes'][m.legacy.QUEUE] = {}
        transport.snapshot['meta']['sheets'].append({'properties': {'sheetId': 1, 'title': m.legacy.QUEUE,
            'gridProperties': {'rowCount': 1, 'columnCount': 4}}})
        with tempfile.TemporaryDirectory() as directory, patch.object(m, 'load_history',
                return_value=([[historical]], {'revisions_parsed': 1})):
            path = Path(directory) / 'report.json'
            logs = []
            code = m.main(['--mode', 'apply', '--expected-imported', '0', '--expected-historical', '1',
                           '--summary', str(path)], environ={'GOOGLE_CREDENTIALS': '{}'},
                          transport_factory=lambda info, mode: transport, client_factory=Client, log=logs.append)
            self.assertEqual(code, 0)
            self.assertCountEqual(fetched, ids)
            report = json.loads(path.read_text())
            self.assertEqual(report['notes_contacts'], 2)
            self.assertTrue(report['verified'])
            self.assertNotIn('PRIVATE', path.read_text() + ''.join(logs))
        matrix = transport.snapshot['rows'][m.TARGET]
        self.assertEqual(len(matrix), 2)
        row = dict(zip(m.HEADERS, matrix[1]))
        self.assertCountEqual(json.loads(row['CRM IDs']), ids)
        evidence = json.loads(row['Overflow / source evidence'])['existing_hold_evidence']
        self.assertEqual({c['id']: c['notes'] for c in evidence},
                         {id: [{'body': 'PRIVATE note for ' + id}] for id in ids})
        self.assertIn('not cleared', row['Hold reason'])

    def test_cli_fetches_notes_for_excluded_hold_linked_only_by_live_contact_id(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from tests.test_combined_trace_safety import MemoryTransport
        contact_id = sorted(m.HOLD_IDS)[0]
        contact = dict(id=contact_id, locationId=m.LOCATION, firstName='OTHER', lastName='PERSON',
                       address1='OTHER PROPERTY', phone=2105550199, tags=[])
        historical = dict(doc_num='20260000001', first='TEST', last='OWNER', prop_address='TEST PROPERTY',
            **{'Phone 1': 2105550100, 'Phone 2': '', 'Skip Trace Status': 'Done', 'Skip Trace Date': '2026-01-01'})
        live = dict(historical, contact_id=contact_id)
        fetched = []
        class Client:
            def __init__(self, env): pass
            def get(self, url):
                if url.endswith('/customFields'): return {'customFields': []}
                if url.endswith('/notes'):
                    id = url.split('/')[-2]
                    fetched.append(id)
                    return {'notes': [{'body': 'PRIVATE live-linked hold note'}]}
                return {'contacts': [copy.deepcopy(contact)], 'meta': {'total': 1}}
        transport = MemoryTransport()
        headers = list(live)
        transport.snapshot['rows'][m.legacy.QUEUE] = [headers, [live[k] for k in headers]]
        transport.snapshot['notes'][m.legacy.QUEUE] = {}
        transport.snapshot['meta']['sheets'].append({'properties': {'sheetId': 1, 'title': m.legacy.QUEUE,
            'gridProperties': {'rowCount': 2, 'columnCount': len(headers)}}})
        with tempfile.TemporaryDirectory() as directory, patch.object(m, 'load_history',
                return_value=([[historical]], {'revisions_parsed': 1})):
            path = Path(directory) / 'report.json'
            logs = []
            code = m.main(['--mode', 'apply', '--expected-imported', '0', '--expected-historical', '1',
                           '--summary', str(path)], environ={'GOOGLE_CREDENTIALS': '{}'},
                          transport_factory=lambda info, mode: transport, client_factory=Client, log=logs.append)
            self.assertEqual(code, 0)
            self.assertEqual(fetched, [contact_id])
            report = json.loads(path.read_text())
            self.assertEqual(report['notes_contacts'], 1)
            self.assertTrue(report['verified'])
            self.assertNotIn('PRIVATE', path.read_text() + ''.join(logs))
        matrix = transport.snapshot['rows'][m.TARGET]
        self.assertEqual(len(matrix), 2)
        row = dict(zip(m.HEADERS, matrix[1]))
        self.assertEqual(row['CRM IDs'], contact_id)
        evidence = json.loads(row['Overflow / source evidence'])['existing_hold_evidence']
        self.assertEqual(evidence[0]['id'], contact_id)
        self.assertEqual(evidence[0]['notes'], [{'body': 'PRIVATE live-linked hold note'}])
        self.assertIn('not cleared', row['Hold reason'])

    def test_cli_trusted_field_map_bypasses_unavailable_metadata_for_audit_and_apply(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from tests.test_combined_trace_safety import MemoryTransport
        schema = {'locationId': m.LOCATION, 'fields': [
            {'id': 'PRIVATEfield', 'name': 'PRIVATE field name', 'fieldKey': 'contact.phone_2'}]}
        calls = []
        class Client:
            def __init__(self, env): pass
            def get(self, url):
                calls.append(url)
                if url.endswith('/customFields'):
                    raise m.MasterError('CRM HTTP read failed')
                if url.endswith('/notes'):
                    return {'notes': [{'body': 'PRIVATE live note'}]}
                return {'contacts': [dict(id='testcrm', locationId=m.LOCATION,
                    phone=2105550100, tags=[m.TAG],
                    customFields=[{'id': 'PRIVATEfield', 'value': '2105550101'}])], 'meta': {'total': 1}}
        for mode in ('audit', 'apply'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory, patch.object(
                    m, 'load_history', return_value=([], {'revisions_parsed': 0})):
                transport = MemoryTransport()
                transport.snapshot['rows'][m.legacy.QUEUE] = [['doc_num', 'first', 'last', 'prop_address']]
                transport.snapshot['notes'][m.legacy.QUEUE] = {}
                transport.snapshot['meta']['sheets'].append({'properties': {
                    'sheetId': 1, 'title': m.legacy.QUEUE,
                    'gridProperties': {'rowCount': 1, 'columnCount': 4}}})
                path = Path(directory) / 'report.json'
                logs = []
                code = m.main(['--mode', mode, '--expected-imported', '1', '--expected-historical', '0',
                               '--summary', str(path)], environ={'GOOGLE_CREDENTIALS': '{}',
                               'MASTER_LIST_FIELD_MAP': json.dumps(schema)},
                              transport_factory=lambda info, mode: transport, client_factory=Client, log=logs.append)
                self.assertEqual(code, 0)
                report = json.loads(path.read_text())
                self.assertTrue(report['verified'])
                self.assertEqual(report['metadata_source'], 'MASTER_LIST_FIELD_MAP')
                self.assertEqual(report['metadata_sha256'], m.digest(schema))
                self.assertEqual(report['notes_contacts'], 1)
                self.assertNotIn('PRIVATE', path.read_text() + ''.join(logs))
                self.assertEqual(transport.writes, int(mode == 'apply'))
                if mode == 'apply':
                    self.assertEqual(transport.snapshot['rows'][m.TARGET][1][m.HEADERS.index('Phone 2')],
                                     '2105550101')
        self.assertFalse(any(url.endswith('/customFields') for url in calls))
        self.assertEqual(sum(url.endswith('/notes') for url in calls), 2)
        self.assertEqual(sum('/contacts/?' in url for url in calls), 2)

    def test_cli_invalid_field_maps_fail_closed_before_reads_or_writes(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock, patch
        field = {'id': 'PRIVATEfield', 'name': 'PRIVATE name', 'fieldKey': 'contact.phone_2'}
        invalid = ['PRIVATE malformed JSON', ' ', 'null', '[]', 'false',
                   json.dumps({'fields': [field]}),
                   json.dumps({'locationId': 'PRIVATEwrong', 'fields': [field]}),
                   json.dumps({'locationId': m.LOCATION, 'fields': []}),
                   json.dumps({'locationId': m.LOCATION, 'fields': {}}),
                   json.dumps({'locationId': m.LOCATION, 'fields': [field, field]}),
                   json.dumps({'locationId': m.LOCATION, 'fields': [None]})]
        for key in ('id', 'name', 'fieldKey'):
            invalid.append(json.dumps({'locationId': m.LOCATION,
                                       'fields': [{k: v for k, v in field.items() if k != key}]}))
            for value in ('', ' \t', None, 123, True, [], {}):
                invalid.append(json.dumps({'locationId': m.LOCATION, 'fields': [dict(field, **{key: value})]}))
        for raw in invalid:
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as directory, patch.object(m, 'load_history') as history:
                client, transport_factory, logs = Mock(), Mock(), []
                path = Path(directory) / 'report.json'
                code = m.main(['--mode', 'apply', '--expected-imported', '0', '--expected-historical', '0',
                               '--summary', str(path)], environ={'MASTER_LIST_FIELD_MAP': raw},
                              client_factory=lambda env: client, transport_factory=transport_factory, log=logs.append)
                self.assertEqual(code, 1)
                report = json.loads(path.read_text())
                self.assertFalse(report['verified'])
                self.assertEqual(report.get('error'), 'Invalid MASTER_LIST_FIELD_MAP')
                client.get.assert_not_called()
                history.assert_not_called()
                transport_factory.assert_not_called()
                self.assertNotIn('PRIVATE', path.read_text() + ''.join(logs))

    def test_workflow_binds_optional_field_map_without_automatic_triggers(self):
        from pathlib import Path
        import yaml
        workflow = yaml.load((Path(__file__).resolve().parents[1] /
                              '.github/workflows/combined_trace_master.yml').read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(set(workflow['on']), {'workflow_dispatch'})
        step = next(step for step in workflow['jobs']['combine']['steps']
                    if step.get('run', '').startswith('python scraper/combined_trace_master.py'))
        self.assertEqual(step['env'].get('MASTER_LIST_FIELD_MAP'), '${{ secrets.MASTER_LIST_FIELD_MAP }}')

    def test_cli_reads_notes_and_reports_only_counts_and_digests(self):
        self.assertTrue(hasattr(m, 'main'), 'Runnable entrypoint missing')
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        class Client:
            def __init__(self, env): pass
            def get(self, url):
                if url.endswith('/customFields'): return {'customFields': []}
                if '/notes' in url: return {'notes': [{'body': 'PRIVATE NO CALL'}]}
                return {'contacts': [dict(id='testcrm', locationId=m.LOCATION, firstName='PRIVATE NAME',
                                         phone=2105550100, tags=[m.TAG])], 'meta': {'total': 1}}
        class T:
            def read(self):
                snap = SheetTests().fixture()
                snap['rows'][m.legacy.QUEUE] = [['doc_num', 'first', 'last', 'prop_address']]
                snap['notes'][m.legacy.QUEUE] = {}
                snap['meta']['sheets'].append({'properties': {'sheetId': 1, 'title': m.legacy.QUEUE,
                    'gridProperties': {'rowCount': 1, 'columnCount': 4}}})
                return snap
        with tempfile.TemporaryDirectory() as d, patch.object(m, 'load_history', return_value=([], {'revisions_parsed': 0})):
            path = Path(d)/'report.json'
            logs = []
            args = ['--expected-imported', '1', '--expected-historical', '0', '--summary', str(path)]
            code = m.main(args, environ={'GOOGLE_CREDENTIALS': '{}', 'GHL_LOCATION_ID': m.LOCATION},
                          transport_factory=lambda info, mode: T(), client_factory=Client, log=logs.append)
            self.assertEqual(code, 0)
            report = json.loads(path.read_text())
            self.assertEqual(report['dealmachine_rows'], 1)
            self.assertEqual(report['metadata_source'], 'live_customFields')
            self.assertEqual(report['metadata_sha256'], m.digest({'locationId': m.LOCATION, 'fields': []}))
            self.assertEqual(report['notes_contacts'], 1)
            self.assertTrue(report['verified'])
            self.assertNotIn('PRIVATE', path.read_text() + ''.join(logs))
            class Bad:
                def __init__(self, env): raise RuntimeError('PRIVATE API RESPONSE')
            self.assertEqual(m.main(args, environ={}, client_factory=Bad, log=logs.append), 1)
            self.assertNotIn('PRIVATE', path.read_text() + ''.join(logs))


if __name__ == '__main__':
    unittest.main()
