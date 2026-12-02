"""Exercise the real ParcelLookup class without importing fetch.py side effects."""
import ast
from contextlib import redirect_stdout
import io
from pathlib import Path
import re
import types
import unittest

SOURCE = Path(__file__).resolve().parents[1] / 'scraper' / 'fetch.py'


def parcel_class(clock=None):
    node = next(n for n in ast.parse(SOURCE.read_text(encoding='utf-8')).body
                if isinstance(n, ast.ClassDef) and n.name == 'ParcelLookup')
    namespace = {'re': re, 'safe': lambda v: str(v).strip() if v is not None else '',
                 'time': clock or types.SimpleNamespace(sleep=lambda _: None, monotonic=lambda: 0)}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), 'exec'), namespace)
    return namespace['ParcelLookup']


class Response:
    def __init__(self, payload):
        self.payload = payload
        self.status_code = payload.get('_status', 200)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError('HTTP request failed; sensitive URL must not be logged')

    def json(self):
        return self.payload


class Session:
    def __init__(self, payloads):
        self.payloads = iter(payloads)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return Response(next(self.payloads))


class Clock:
    def __init__(self):
        self.now = 0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class TimedSession(Session):
    def __init__(self, payloads, clock, duration=2):
        super().__init__(payloads)
        self.clock = clock
        self.duration = duration
        self.starts = []

    def get(self, url, **kwargs):
        self.starts.append(self.clock.now)
        self.clock.now += self.duration
        return super().get(url, **kwargs)


class ParcelMappingTests(unittest.TestCase):
    def test_budget_expires_during_request_or_last_count_without_partial_matches(self):
        row = {'pacs_prop_id': 100, 'prop_val_yr': 2027,
               'owner_name': 'EXAMPLE LLC', 'situs': '123 SAMPLE ST'}
        for budget, calls in ((1, 1), (5, 3)):
            with self.subTest(budget=budget):
                clock = Clock()
                cls = parcel_class(clock)
                cls.BUDGET_SECONDS = budget
                session = TimedSession([{'count': 1}, {'features': [{'attributes': row}]},
                                        {'count': 1}], clock)
                with redirect_stdout(io.StringIO()):
                    lookup = cls(owners=['EXAMPLE LLC'], session=session)
                self.assertEqual(lookup.status, 'unavailable')
                self.assertEqual(lookup.idx, {})
                self.assertEqual(lookup.lookup('EXAMPLE LLC'), {})
                self.assertEqual(len(session.calls), calls)
                self.assertTrue(all(start < budget for start in session.starts))
                for start, (_, kw) in zip(session.starts, session.calls):
                    self.assertGreater(kw['timeout'], 0)
                    self.assertLessEqual(kw['timeout'], min(45, budget - start))

    def test_expired_budget_starts_no_request(self):
        clock = Clock()
        cls = parcel_class(clock)
        cls.BUDGET_SECONDS = 0
        session = TimedSession([], clock)
        with redirect_stdout(io.StringIO()):
            lookup = cls(owners=['EXAMPLE LLC'], session=session)
        self.assertEqual(lookup.status, 'unavailable')
        self.assertEqual(lookup.idx, {})
        self.assertEqual(session.calls, [])

    def test_later_batch_budget_expiry_clears_earlier_enrichment(self):
        clock = Clock()
        cls = parcel_class(clock)
        cls.BATCH_SIZE = 1
        cls.BUDGET_SECONDS = 7
        row = {'pacs_prop_id': 100, 'prop_val_yr': 2027,
               'owner_name': 'EXAMPLE LLC', 'situs': '123 SAMPLE ST'}
        session = TimedSession([{'count': 1}, {'features': [{'attributes': row}]},
                                {'count': 1}, {'count': 0}], clock)
        log = io.StringIO()
        with redirect_stdout(log):
            lookup = cls(owners=['EXAMPLE LLC', 'OTHER LLC'], session=session)
        self.assertEqual(lookup.status, 'unavailable')
        self.assertEqual(lookup.idx, {})
        self.assertEqual(lookup.lookup('EXAMPLE LLC'), {})
        self.assertEqual(len(session.calls), 4)
        self.assertIn('completed=1', log.getvalue())
        self.assertNotIn('EXAMPLE', log.getvalue())

    def test_retry_sleep_is_capped_and_no_retry_starts_after_expiry(self):
        clock = Clock()
        cls = parcel_class(clock)
        cls.BUDGET_SECONDS = 2.5
        session = TimedSession([{'_status': 503}, {'count': 0}, {'count': 0}], clock)
        with redirect_stdout(io.StringIO()):
            lookup = cls(owners=['EXAMPLE LLC'], session=session)
        self.assertEqual(lookup.status, 'unavailable')
        self.assertEqual(lookup.idx, {})
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(clock.sleeps, [0.5])
        self.assertEqual(clock.now, 2.5)

    def test_final_acceptance_checks_budget_after_indexing(self):
        clock = Clock()
        cls = parcel_class(clock)
        cls.BUDGET_SECONDS = 10
        original_add = cls._add
        def slow_add(lookup, row):
            original_add(lookup, row)
            clock.now = 10
        cls._add = slow_add
        row = {'pacs_prop_id': 100, 'prop_val_yr': 2027,
               'owner_name': 'EXAMPLE LLC', 'situs': '123 SAMPLE ST'}
        session = TimedSession([{'count': 1}, {'features': [{'attributes': row}]},
                                {'count': 1}], clock)
        with redirect_stdout(io.StringIO()):
            lookup = cls(owners=['EXAMPLE LLC'], session=session)
        self.assertEqual(lookup.status, 'unavailable')
        self.assertEqual(lookup.idx, {})
        self.assertEqual(clock.sleeps, [])

    def test_successful_budgeted_lookup_still_enriches_and_logs_aggregates_only(self):
        clock = Clock()
        cls = parcel_class(clock)
        row = {'pacs_prop_id': 100, 'prop_val_yr': 2027,
               'owner_name': 'EXAMPLE LLC', 'situs': '123 SAMPLE ST'}
        session = TimedSession([{'count': 1}, {'features': [{'attributes': row}]},
                                {'count': 1}], clock)
        log = io.StringIO()
        with redirect_stdout(log):
            lookup = cls(owners=['EXAMPLE LLC'], session=session)
        self.assertEqual(cls.BUDGET_SECONDS, 2400)
        self.assertEqual(lookup.status, 'complete')
        self.assertEqual(lookup.lookup('EXAMPLE LLC')['prop_address'], '123 SAMPLE ST')
        for field in ('names=1', 'batches=1', 'completed=1', 'elapsed=', 'status=complete'):
            self.assertIn(field, log.getvalue())
        for private in ('EXAMPLE', '123 SAMPLE', 'https://'):
            self.assertNotIn(private, log.getvalue())

    def test_only_requests_target_owners_from_official_ordered_api(self):
        import inspect
        cls = parcel_class()
        self.assertIn('owners', inspect.signature(cls).parameters,
                      'ParcelLookup must accept targeted owner names, not download the county')
        attrs = {'pacs_prop_id': 100, 'prop_val_yr': 2027,
                 'owner_name': "O'NEIL, JANE", 'situs': '123 SAMPLE ST'}
        session = Session([{'count': 1}, {'features': [{'attributes': attrs}]}, {'count': 1}])
        with redirect_stdout(io.StringIO()):
            lookup = cls(owners=["O'NEIL, JANE"], session=session)
        self.assertEqual(lookup.lookup("O'NEIL, JANE")['prop_address'], '123 SAMPLE ST')
        self.assertTrue(session.calls)
        for url, kwargs in session.calls:
            self.assertEqual(url, 'https://maps.bcad.org/arcgis/rest/services/PAMapSearch/MapServer/9/query')
            self.assertIn("O''NEIL", kwargs['params']['where'])
            self.assertNotEqual(kwargs.get('verify'), False)
        pages = [kwargs['params'] for _, kwargs in session.calls if 'outFields' in kwargs['params']]
        self.assertEqual(pages[0]['orderByFields'], 'pacs_prop_id,prop_val_yr,owner_name')
        self.assertEqual(pages[0]['resultOffset'], 0)


    def test_transient_server_failure_is_retried_but_denial_is_not(self):
        cls = parcel_class()
        session = Session([{'_status': 503}, {'count': 0}, {'count': 0}])
        with redirect_stdout(io.StringIO()):
            lookup = cls(owners=['EXAMPLE LLC'], session=session)
        self.assertEqual(lookup.status, 'complete')
        self.assertEqual(len(session.calls), 3)
        denied = Session([{'_status': 403}])
        with redirect_stdout(io.StringIO()):
            lookup = cls(owners=['EXAMPLE LLC'], session=denied)
        self.assertEqual(lookup.status, 'unavailable')
        self.assertEqual(len(denied.calls), 1)
        self.assertEqual(lookup.idx, {})

    def test_partial_names_and_multiple_properties_are_not_matches(self):
        cls = parcel_class()
        lookup = cls.__new__(cls)
        lookup.idx = {}
        row = {'pacs_prop_id': 100, 'prop_val_yr': 2027,
               'owner_name': 'DOE, JANE', 'situs': '123 SAMPLE ST'}
        self.assertEqual(cls._v('DOE'), [])
        self.assertEqual(cls._v('DOE,'), [])
        lookup._add(row)
        self.assertEqual(lookup.lookup('DOE'), {})
        self.assertEqual(lookup.lookup('JANE'), {})
        self.assertTrue(lookup.lookup('JANE DOE'))
        lookup._add({**row, 'pacs_prop_id': 200, 'situs': '456 OTHER ST'})
        self.assertEqual(lookup.lookup('DOE, JANE'), {})
        self.assertEqual(lookup.lookup('JANE DOE'), {})

    def test_ordered_pagination_is_exhausted_before_matches_are_used(self):
        cls = parcel_class()
        cls.PAGE_SIZE = 1
        row = {'pacs_prop_id': 100, 'prop_val_yr': 2026, 'owner_name': 'DOE, JANE', 'situs': 'OLD ADDRESS'}
        new = {**row, 'prop_val_yr': 2027, 'situs': 'CURRENT ADDRESS'}
        session = Session([{'count': 2}, {'features': [{'attributes': row}]},
                           {'features': [{'attributes': new}]}, {'count': 2}])
        with redirect_stdout(io.StringIO()):
            lookup = cls(owners=['DOE, JANE'], session=session)
        self.assertEqual(lookup.status, 'complete')
        self.assertEqual(lookup.lookup('DOE, JANE')['prop_address'], 'CURRENT ADDRESS')
        self.assertEqual(lookup.lookup('DOE, JANE')['bcad_data_year'], 2027)
        self.assertEqual([kw['params']['resultOffset'] for _, kw in session.calls
                          if 'outFields' in kw['params']], [0, 1])

    def test_incomplete_malformed_repeated_or_changing_results_discard_all_matches(self):
        row = {'pacs_prop_id': 100, 'prop_val_yr': 2027, 'owner_name': 'DOE, JANE', 'situs': '123 SAMPLE ST'}
        feature = {'features': [{'attributes': row}]}
        cases = [
            [{'error': {'code': 400}}],
            [{'count': '1'}],
            [{'count': 2}, feature, {'features': []}],
            [{'count': 2}, feature, feature],
            [{'count': 1}, {'features': [{'attributes': {'owner_name': 'DOE, JANE'}}]}],
            [{'count': 1}, feature, {'count': 2}],
        ]
        for payloads in cases:
            with self.subTest(payloads=payloads):
                cls = parcel_class()
                session = Session(payloads)
                log = io.StringIO()
                with redirect_stdout(log):
                    lookup = cls(owners=['DOE, JANE'], session=session)
                self.assertEqual(lookup.status, 'unavailable')
                self.assertEqual(lookup.idx, {})
                self.assertEqual(lookup.lookup('DOE, JANE'), {})
                self.assertNotIn('DOE', log.getvalue())

    def test_empty_owner_list_does_not_make_network_requests(self):
        cls = parcel_class()
        session = Session([])
        lookup = cls(owners=[], session=session)
        self.assertEqual(session.calls, [])
        self.assertEqual(lookup.status, 'not_requested')

    def test_failed_later_batch_discards_earlier_batch(self):
        cls = parcel_class()
        owners = [f'EXAMPLE LLC {i:02d}' for i in range(cls.BATCH_SIZE + 1)]
        row = {'pacs_prop_id': 100, 'prop_val_yr': 2027, 'owner_name': owners[0], 'situs': '123 SAMPLE ST'}
        session = Session([{'count': 1}, {'features': [{'attributes': row}]},
                           {'count': 1}, {'error': {'code': 500}}])
        with redirect_stdout(io.StringIO()):
            lookup = cls(owners=owners, session=session)
        self.assertEqual(lookup.status, 'unavailable')
        self.assertEqual(lookup.idx, {})

    def test_large_ascii_fixture_uses_fifty_name_batches_without_losing_targets(self):
        clock = Clock()
        cls = parcel_class(clock)
        cls.BUDGET_SECONDS = 100
        owners = [f'LLC OWNER {i:05d}' for i in range(1000)]
        session = TimedSession([{'count': 0}] * 2000, clock)
        with redirect_stdout(io.StringIO()):
            lookup = cls(owners=owners, session=session)
        self.assertEqual(lookup.status, 'complete')
        self.assertLess(clock.now, 100)
        # Pure synthetic fixture: twenty batches, two count validations each.
        self.assertEqual(len(session.calls), 40)
        wheres = [kw['params']['where'] for _, kw in session.calls[::2]]
        names = [n.replace("''", "'") for w in wheres
                 for n in re.findall(r"'((?:[^']|'')*)'", w)]
        self.assertEqual(names, sorted(owners))
        self.assertTrue(all(len(re.findall(r"'((?:[^']|'')*)'", w)) <= 50 for w in wheres))

    def test_unicode_and_quotes_fit_worst_encoded_query_and_keep_all_aliases(self):
        from urllib.parse import urlencode
        cls = parcel_class()
        owners = [f"O'NEIL, {'É' * 70} {i:03d}" for i in range(30)]
        session = Session([{'count': 0}] * 2000)
        with redirect_stdout(io.StringIO()):
            lookup = cls(owners=owners, session=session)
        self.assertEqual(lookup.status, 'complete')
        queried = []
        for _, kw in session.calls[::2]:
            where = kw['params']['where']
            worst = {'f': 'json', 'where': where, 'outFields': cls.FIELDS,
                     'returnGeometry': 'false',
                     'orderByFields': 'pacs_prop_id,prop_val_yr,owner_name',
                     'resultOffset': 50000, 'resultRecordCount': cls.PAGE_SIZE}
            self.assertLessEqual(len(urlencode(worst).encode('ascii')), 1900)
            self.assertLessEqual(len(urlencode(kw['params']).encode('ascii')), 1900)
            queried.extend(n.replace("''", "'") for n in re.findall(r"'((?:[^']|'')*)'", where))
        self.assertEqual(queried, sorted({v for o in owners for v in cls._v(o)}))
        self.assertIn("O''NEIL", session.calls[0][1]['params']['where'])

    def test_unsendable_single_name_fails_closed_without_requests_or_name_log(self):
        cls = parcel_class()
        owner = '𠮷' * 155 + ' LLC'
        session = Session([])
        log = io.StringIO()
        with redirect_stdout(log):
            lookup = cls(owners=[owner], session=session)
        self.assertEqual(lookup.status, 'unavailable')
        self.assertEqual(lookup.idx, {})
        self.assertEqual(session.calls, [])
        self.assertNotIn(owner, log.getvalue())

    def test_maps_official_arcgis_owner_and_address_fields(self):
        cls = parcel_class()
        lookup = cls.__new__(cls)
        lookup.idx = {}
        lookup._add({
            'pacs_prop_id': 100, 'prop_val_yr': 2027, 'owner_name': 'DOE, JANE',
            'situs': '123 SAMPLE ST, SAN ANTONIO, TX 78201',
            'addr_line1': 'PO BOX 7', 'addr_line2': '', 'addr_line3': '',
            'addr_city': 'SAN ANTONIO', 'addr_state': 'TX', 'addr_zip': '78202',
        })
        hit = lookup.lookup('DOE, JANE')
        self.assertEqual(hit['prop_address'], '123 SAMPLE ST, SAN ANTONIO, TX 78201')
        self.assertEqual(hit['mail_address'], 'PO BOX 7')
        self.assertEqual(hit['mail_zip'], '78202')


if __name__ == '__main__':
    unittest.main()
