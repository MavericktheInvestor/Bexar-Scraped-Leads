"""Adversarial in-memory transport tests; no external access or source PII."""
import copy
import unittest
from scraper import combined_trace_master as m


class MemoryTransport:
    def __init__(self, drift=None, failure=None):
        self.snapshot = dict(meta={'spreadsheetId': m.SHEET_ID, 'properties': {'title': 'Bexar County Lead Pull'},
            'sheets': [{'properties': {'sheetId': 0, 'title': 'Sheet1', 'hidden': False,
                'gridProperties': {'rowCount': 20, 'columnCount': 5}}}]},
            rows={'Sheet1': [['=FORMULA()', True, 5], ['manual', '', '', '', 'far-right']]},
            notes={'Sheet1': {'1:4': 'preserve native note'}})
        self.reads = self.writes = 0
        self.drift, self.failure = drift, failure

    def read(self):
        self.reads += 1
        if self.drift and self.reads == self.drift[0]:
            self.drift[1](self.snapshot)
        return copy.deepcopy(self.snapshot)

    def create(self, gid, rows):
        self.writes += 1
        self.snapshot['meta']['sheets'].append({'properties': {'sheetId': gid, 'title': m.TARGET,
            'gridProperties': {'rowCount': len(rows), 'columnCount': len(m.HEADERS), 'frozenRowCount': 1}}})
        self.snapshot['rows'][m.TARGET] = copy.deepcopy(rows)
        self.snapshot['notes'][m.TARGET] = {}
        if self.failure == 'partial':
            self.snapshot['rows'][m.TARGET].pop()
        if self.failure:
            raise TimeoutError('DO NOT LOG RAW REQUEST')


class SafetyTests(unittest.TestCase):
    def matrix(self):
        return [m.HEADERS[:], ['=FORMULA-LOOKING-OWNER'] + [''] * (len(m.HEADERS) - 1)]

    def test_type_sensitive_comparison_rejects_boolean_number_drift_before_write(self):
        changes = [lambda s: s['rows']['Sheet1'][0].__setitem__(1, 1),
                   lambda s: s['meta']['sheets'][0]['properties'].__setitem__('hidden', 0),
                   lambda s: s['notes']['Sheet1'].__setitem__('1:4', 'changed')]
        for change in changes:
            with self.subTest(change=changes.index(change)):
                t = MemoryTransport(drift=(2, change))
                with self.assertRaises(m.MasterError): m.synchronize(t, self.matrix(), 'apply')
                self.assertEqual(t.writes, 0)

    def test_postwrite_drift_never_claims_verification(self):
        changes = [lambda s: s['rows']['Sheet1'][0].__setitem__(1, 1),
                   lambda s: s['meta']['sheets'][0]['properties'].__setitem__('hidden', 0),
                   lambda s: s['notes']['Sheet1'].__setitem__('1:4', 'changed')]
        for change in changes:
            t = MemoryTransport(drift=(3, change))
            with self.assertRaises(m.MasterError): m.synchronize(t, self.matrix(), 'apply')
            self.assertEqual(t.writes, 1)

    def test_ambiguous_complete_or_partial_timeout_reads_back_and_never_replays_post(self):
        for failure in ('complete', 'partial'):
            t = MemoryTransport(failure=failure)
            with self.assertRaisesRegex(m.MasterError, 'Ambiguous create transport failure'):
                m.synchronize(t, self.matrix(), 'apply')
            self.assertEqual(t.writes, 1)
            self.assertEqual(t.reads, 3)
            if failure == 'partial':
                with self.assertRaises(m.MasterError): m.synchronize(t, self.matrix(), 'apply')
                self.assertEqual(t.writes, 1)
            else:
                # Operator-triggered fresh run can reconcile a committed timeout;
                # no automatic retry was made by the failed run.
                self.assertEqual(m.synchronize(t, self.matrix(), 'apply')['written_rows'], 0)
                self.assertEqual(t.writes, 1)

    def test_equivalent_sheet_numbers_allowed_but_manual_new_tab_notes_fail_closed(self):
        a = MemoryTransport().read()
        b = copy.deepcopy(a)
        b['rows']['Sheet1'][0][2] = 5.0
        self.assertTrue(m.snapshot_equal(a, b))
        t = MemoryTransport()
        m.synchronize(t, self.matrix(), 'apply')
        t.snapshot['notes'][m.TARGET] = {'1:0': 'manual'}
        with self.assertRaises(m.MasterError): m.synchronize(t, self.matrix(), 'apply')
        self.assertEqual(t.writes, 1)

    def test_live_blank_reset_retains_history_but_owner_collision_holds(self):
        h = dict(doc_num='20260000001', first='TEST', last='OWNER', prop_address='TEST PROPERTY',
            **{'Phone 1': 2105550100, 'Phone 2': '', 'Skip Trace Status': 'Done', 'Skip Trace Date': '2026-01-01'})
        reset = dict(h, **{'Skip Trace Status': '', 'Skip Trace Date': '', 'Phone 1': ''})
        rows, stats = m.build_records([], [[h]], [reset], [])
        self.assertEqual(stats['historical_selected'], 1)
        reset['first'] = 'CHANGED'
        rows, stats = m.build_records([], [[h]], [reset], [])
        self.assertEqual(stats['historical_selected'], 0)
        self.assertEqual(stats['historical_holds']['source_owner_property_collision'], 1)


if __name__ == '__main__':
    unittest.main()
