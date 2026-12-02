"""Offline delivery verification; no credentials or network required."""
import copy
import ast
import hashlib
import json
import subprocess
import importlib.util
from pathlib import Path
import unittest

MODULE = Path(__file__).resolve().parents[1] / 'scraper' / 'verify_scraper_delivery.py'


def load_module():
    spec = importlib.util.spec_from_file_location('delivery_verifier', MODULE)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


def fixture(v):
    records = [dict(owner='DOE, JANE', doc_num=f'ID{i} | OTHER{i}',
                    filed=f'2026-11-{18 + i % 8:02}', doc_type='LP', score=30)
               for i in range(85)]
    rows = [['header']] + [v.make_row(r) + ['phone', '', '', 'far note'] for r in records]
    rows += [[], ['unrelated bottom table', '', 'preserve'], [], ['last']]
    metadata = {'spreadsheetId': v.SPREADSHEET_ID, 'properties': {'title': 'Bexar County Lead Pull'},
                'sheets': [{'properties': {'sheetId': i, 'title': name,
                                          'gridProperties': {'rowCount': 200, 'columnCount': 30}}}
                           for i, name in [(0, 'Sheet1'), (42, 'Other')]]}
    return records, {'metadata': metadata, 'values': {0: rows, 42: [['untouched'], [], ['other']]},
                     'notes': {0: {(i, 29): f'note-{i}' for i in range(1, 86)},
                               42: {(2, 29): 'other tab note'}}}


class MutableTransport:
    """Applies actual moveDimension payloads, not canned success responses."""
    def __init__(self, snapshot):
        self.snapshot = copy.deepcopy(snapshot)
        self.batches = []
        self.reads = 0
        self.change_on_read: int | None = None
        self.corrupt_after_write = False

    def read(self):
        self.reads += 1
        if self.reads == self.change_on_read:
            self.snapshot['values'][42][0] = ['changed concurrently']
        return copy.deepcopy(self.snapshot)

    def batch(self, requests):
        self.batches.append(copy.deepcopy(requests))
        for request in requests:
            assert set(request) == {'moveDimension'}
            move = request['moveDimension']
            source = move['source']
            assert source['sheetId'] == 0 and source['dimension'] == 'ROWS'
            start, end, dest = source['startIndex'], source['endIndex'], move['destinationIndex']
            assert 1 <= dest < start < end <= 86 and end == start + 1
            rows = self.snapshot['values'][0]
            rows.insert(dest, rows.pop(start))
            notes = {}
            for (row, col), note in self.snapshot['notes'][0].items():
                newrow = dest if row == start else row + 1 if dest <= row < start else row
                notes[newrow, col] = note
            self.snapshot['notes'][0] = notes
        if self.corrupt_after_write:
            self.snapshot['notes'][42][2, 29] = 'lost note'


class DeliveryTests(unittest.TestCase):
    def test_metadata_accepts_only_verified_spreadsheet_title_and_target(self):
        v = load_module()
        _, snapshot = fixture(v)
        v.validate_metadata(snapshot)
        for field, wrong in [('title', 'BexarCountyLeadPull'), ('title', 'wrong'),
                             ('spreadsheetId', 'wrong'), ('sheetId', 9), ('tab_title', 'Other')]:
            with self.subTest(field=field, wrong=wrong):
                changed = copy.deepcopy(snapshot)
                if field == 'title':
                    changed['metadata']['properties']['title'] = wrong
                elif field == 'spreadsheetId':
                    changed['metadata'][field] = wrong
                else:
                    changed['metadata']['sheets'][0]['properties'][
                        'title' if field == 'tab_title' else field] = wrong
                with self.assertRaises(v.VerificationError):
                    v.validate_metadata(changed)

    def test_audit_matches_literal_ids_and_writer_cells_without_mutation(self):
        self.assertTrue(MODULE.exists(), 'delivery verifier implementation is missing')
        v = load_module()
        records = [dict(owner='DOE, JANE', doc_num=f'ID{i} | OTHER{i}',
                        filed=f'2026-11-{18 + i % 8:02}', doc_type='LP', score=30)
                   for i in range(85)]
        rows = [['header']] + [v.make_row(r) + ['manual phone', '', '', 'far note'] for r in records]
        snap = {'metadata': {'spreadsheetId': v.SPREADSHEET_ID,
                            'properties': {'title': 'Bexar County Lead Pull'},
                            'sheets': [{'properties': {'sheetId': 0, 'title': 'Sheet1',
                                                       'gridProperties': {'rowCount': 200, 'columnCount': 30}}}]},
                'values': {0: rows}, 'notes': {0: {(2, 29): 'private note'}}}
        before = copy.deepcopy(snap)
        report = v.audit(records, snap)
        self.assertEqual(report['matched'], 85)
        self.assertEqual(report['missing'], 0)
        self.assertTrue(report['exact_new_block'])
        self.assertFalse(report['descending'])
        self.assertEqual(snap, before)
        self.assertEqual(v.make_row(records[0])[:2], ['Jane', 'Doe'])
        self.assertEqual(len(v.make_row(records[0])), 22)


    def test_audit_readonly_and_fail_closed_guards(self):
        v = load_module()
        records, snapshot = fixture(v)
        transport = MutableTransport(snapshot)
        self.assertTrue(v.run(records, transport)['verified'])
        self.assertEqual(transport.batches, [])
        for mutation in ('duplicate', 'missing', 'source_cell', 'displaced', 'formula', 'title', 'tab'):
            with self.subTest(mutation=mutation):
                changed = copy.deepcopy(snapshot)
                if mutation == 'duplicate':
                    changed['values'][0].append(copy.deepcopy(changed['values'][0][1]))
                elif mutation == 'missing':
                    changed['values'][0][1][13] = 'different literal identity'
                elif mutation == 'source_cell':
                    changed['values'][0][1][0] = 'wrong'
                elif mutation == 'displaced':
                    changed['values'][0][1], changed['values'][0][86] = changed['values'][0][86], changed['values'][0][1]
                elif mutation == 'formula':
                    changed['values'][42][0].append('=1+1')
                elif mutation == 'title':
                    changed['metadata']['properties']['title'] = 'wrong'
                elif mutation == 'tab':
                    changed['metadata']['sheets'][0]['properties']['sheetId'] = 9
                t = MutableTransport(changed)
                with self.assertRaises(v.VerificationError):
                    v.run(records, t, 'sort_latest_block')
                self.assertEqual(t.batches, [])

    def test_concurrent_edit_aborts_and_postread_detects_lost_notes(self):
        v = load_module()
        records, snapshot = fixture(v)
        t = MutableTransport(snapshot)
        t.change_on_read = 2
        with self.assertRaisesRegex(v.VerificationError, 'snapshot_changed'):
            v.run(records, t, 'sort_latest_block')
        self.assertFalse(t.batches)
        t = MutableTransport(snapshot)
        t.corrupt_after_write = True
        with self.assertRaisesRegex(v.VerificationError, 'preservation_failed'):
            v.run(records, t, 'sort_latest_block')

    def test_preservation_rejects_boolean_numeric_drift_before_and_after_write(self):
        v = load_module()
        paths = [
            ('values', 42, 0, 0),
            ('values', 0, 87, 0),
            ('notes', 42, (2, 29)),
            ('metadata', 'properties', 'nested', 'flag'),
            ('metadata', 'sheets', 1, 'properties', 'gridProperties', 'rowCount'),
        ]
        for read_number, error in [(2, 'snapshot_changed_before_write'),
                                   (3, 'postwrite_preservation_failed')]:
            for original, replacement in [(True, 1), (False, 0), (1, True), (0, False)]:
                for path in paths:
                    with self.subTest(read=read_number, original=original,
                                      replacement=replacement, path=path):
                        records, snapshot = fixture(v)
                        snapshot['metadata']['properties']['nested'] = {'flag': original}
                        parent = snapshot
                        for key in path[:-1]:
                            parent = parent[key]
                        parent[path[-1]] = original

                        class TypeDriftTransport(MutableTransport):
                            def read(self):
                                if self.reads + 1 == read_number:
                                    target = self.snapshot
                                    for key in path[:-1]:
                                        target = target[key]
                                    target[path[-1]] = replacement
                                return super().read()

                        transport = TypeDriftTransport(snapshot)
                        with self.assertRaisesRegex(v.VerificationError, error):
                            v.run(records, transport, 'sort_latest_block')
                        self.assertEqual(len(transport.batches), 0 if read_number == 2 else 1)

    def test_preservation_accepts_sheets_equivalent_int_float_reads(self):
        v = load_module()
        records, snapshot = fixture(v)
        snapshot['values'][42][0] = [1, 0, True, False]

        class NumericTransport(MutableTransport):
            def read(self):
                if self.reads:
                    self.snapshot['values'][42][0] = [1.0, 0.0, True, False]
                    self.snapshot['metadata']['sheets'][1]['properties']['gridProperties']['rowCount'] = 200.0
                return super().read()

        transport = NumericTransport(snapshot)
        self.assertTrue(v.run(records, transport, 'sort_latest_block')['verified'])
        self.assertEqual(len(transport.batches), 1)

    def test_source_pin_rejects_invalid_literals_before_git_or_credentials(self):
        v = load_module()
        for commit, digest in [('117aa93', 'a' * 64), ('a' * 40 + ' ', 'a' * 64), ('a' * 40, 'invalid')]:
            with self.assertRaises(v.VerificationError):
                v.load_source(commit, digest)

    def test_google_adapter_reads_all_widths_notes_formula_and_moves_only(self):
        v = load_module()
        records, snapshot = fixture(v)
        class Result:
            def __init__(self, data): self.data = data
            def execute(self): return copy.deepcopy(self.data)
        class API:
            def __init__(self): self.calls = []
            def get(self, **kwargs):
                self.calls.append(('get', kwargs))
                if kwargs.get('includeGridData'):
                    return Result({'sheets': [
                        {'properties': {'sheetId': 0}, 'data': [{'startRow': 1, 'startColumn': 29,
                          'rowData': [{'values': [{'note': 'right edge'}]}]}]},
                        {'properties': {'sheetId': 42}}]})
                return Result(snapshot['metadata'])
            def values(self): return self
            def batchGet(self, **kwargs):
                self.calls.append(('batchGet', kwargs))
                return Result({'valueRanges': [{'values': snapshot['values'][i]} for i in (0, 42)]})
            def batchUpdate(self, **kwargs):
                self.calls.append(('batchUpdate', kwargs))
                return Result({})
        api = API()
        transport = v.GoogleTransport(api)
        got = transport.read()
        self.assertEqual(got['notes'][0], {(1, 29): 'right edge'})
        self.assertEqual(got['values'], snapshot['values'])
        batchread = next(k for name, k in api.calls if name == 'batchGet')
        self.assertEqual(batchread['valueRenderOption'], 'FORMULA')
        self.assertEqual(batchread['ranges'], ["'Sheet1'!A1:AD200", "'Other'!A1:AD200"])
        requests, _ = v.plan(records, snapshot)
        transport.batch(requests)
        self.assertEqual(api.calls[-1][1]['body'], {'requests': requests})

    def test_manual_workflow_has_required_pins_no_automatic_trigger(self):
        workflow = MODULE.parents[1] / '.github/workflows/verify_scraper_delivery.yml'
        self.assertTrue(workflow.exists(), 'manual hosted workflow missing')
        text = workflow.read_text(encoding='utf-8')
        self.assertIn('workflow_dispatch:', text)
        self.assertNotIn('schedule:', text)
        self.assertNotIn('workflow_run:', text)
        self.assertIn('default: audit', text)
        self.assertIn('fetch-depth: 0', text)
        self.assertIn('source_commit:', text)
        self.assertIn('records_sha256:', text)
        self.assertIn('secrets.GOOGLE_CREDENTIALS', text)

    def test_accepted_pinned_snapshot_exactly_matches_actual_historical_writer(self):
        v = load_module()
        root = MODULE.parents[1]
        commit = '117aa935d3789121ea960d6870a171d2d87ea06b'
        raw = subprocess.run(['git', '-C', str(root), 'show', commit + ':data/records.json'],
                             check=True, capture_output=True).stdout
        digest = hashlib.sha256(raw).hexdigest()
        records = v.load_source(commit, digest)
        with self.assertRaisesRegex(v.VerificationError, 'digest_mismatch'):
            v.load_source(commit, '0' * 64)
        writer = subprocess.run(['git', '-C', str(root), 'show', commit + ':scraper/fetch.py'],
                                check=True, capture_output=True).stdout.decode('utf-8')
        tree = ast.parse(writer)
        split = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'split_name')
        push = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'push_to_sheets')
        make = next(n for n in ast.walk(push) if isinstance(n, ast.FunctionDef) and n.name == 'make_row')
        namespace = {}
        exec(compile(ast.Module(body=[split, make], type_ignores=[]), '<historical-writer>', 'exec'), namespace)
        self.assertEqual(len(records), 85)
        for record in records:
            self.assertEqual(v.make_row(record), namespace['make_row'](record))

    def test_cli_invalid_pin_is_safe_without_credentials(self):
        result = subprocess.run(['python', str(MODULE), '--source-commit', 'bad',
                                 '--records-sha256', 'bad'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)['error'], 'invalid_source_pin')
        self.assertEqual(result.stderr, '')

    def test_audit_checks_each_of_22_source_cells(self):
        v = load_module()
        records, snapshot = fixture(v)
        for column in range(22):
            with self.subTest(column=column):
                altered = copy.deepcopy(snapshot)
                altered['values'][0][1][column] = 'changed'
                report = v.audit(records, altered)
                self.assertEqual(report['matched'], 84)
                self.assertEqual(report['missing'] + report['conflicting'], 1)

    def test_postread_rejects_values_and_grid_dimension_drift(self):
        v = load_module()
        records, snapshot = fixture(v)
        for dimension in ('other_tab', 'bottom_row', 'grid'):
            class CorruptTransport(MutableTransport):
                def batch(self, requests):
                    super().batch(requests)
                    if dimension == 'other_tab':
                        self.snapshot['values'][42][0].append('drift')
                    elif dimension == 'bottom_row':
                        self.snapshot['values'][0][87].append('drift')
                    else:
                        self.snapshot['metadata']['sheets'][0]['properties']['gridProperties']['rowCount'] += 1
            with self.subTest(dimension=dimension), self.assertRaisesRegex(v.VerificationError, 'preservation_failed'):
                v.run(records, CorruptTransport(snapshot), 'sort_latest_block')

    def test_repair_moves_whole_rows_preserves_all_tabs_and_is_idempotent(self):
        v = load_module()
        records, snapshot = fixture(v)
        transport = MutableTransport(snapshot)
        result = v.run(records, transport, mode='sort_latest_block')
        self.assertTrue(result['descending'])
        self.assertTrue(result['verified'])
        self.assertGreater(result['moves'], 0)
        self.assertEqual(result['idempotent_moves'], 0)
        self.assertEqual(len(transport.batches), 1)
        expected = sorted(snapshot['values'][0][1:86], key=lambda r: r[12], reverse=True)
        self.assertEqual(transport.snapshot['values'][0][1:86], expected)
        self.assertEqual(transport.snapshot['values'][0][86:], snapshot['values'][0][86:])
        self.assertEqual(transport.snapshot['values'][42], snapshot['values'][42])
        original = {row[13]: snapshot['notes'][0][i, 29]
                    for i, row in enumerate(snapshot['values'][0][1:86], 1)}
        for i, row in enumerate(expected, 1):
            self.assertEqual(transport.snapshot['notes'][0][i, 29], original[row[13]])
        again = v.run(records, transport, mode='sort_latest_block')
        self.assertEqual(again['moves'], 0)
        self.assertEqual(len(transport.batches), 1)


if __name__ == '__main__':
    unittest.main()
