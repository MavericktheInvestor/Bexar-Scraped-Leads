"""Original focus rules, using real pure functions and offline main fixtures."""
import ast
from contextlib import redirect_stdout
import csv
from datetime import datetime, timedelta
import io
import itertools
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import types
from typing import Any
import unittest
from unittest.mock import MagicMock, patch

from test_scraper_pagination import MainHarness, SOURCE


def rules():
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    names = {'CLERK_BASE', 'DOC_TYPE_MAP', 'TARGET_TYPES', 'TYPE_ALIAS'}
    nodes: list[ast.stmt] = [n for n in tree.body if isinstance(n, ast.FunctionDef) or
             (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in n.targets))]
    namespace: dict[str, Any] = dict(re=re, datetime=datetime, timedelta=timedelta)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), 'exec'), namespace)
    return namespace


class FocusSpecTests(unittest.TestCase):
    def setUp(self):
        self.api = rules()

    def test_exact_nine_canonical_types_in_user_order(self):
        expected = ['AFFH', 'SUBTRST', 'NOFC', 'TAXDEED', 'LNCORPTX', 'LNIRS', 'LNFED', 'PRO', 'LP']
        self.assertEqual(list(self.api['DOC_TYPE_MAP']), expected)
        for code in expected:
            with self.subTest(code=code):
                actual, label, target = self.api['normalise_type'](code)
                self.assertEqual(actual, code)
                self.assertTrue(target)
                self.assertTrue(label)

    def test_exact_aliases_no_generic_or_release_prefix_inference(self):
        positives = {
            ' "affidavit of heirship" ': 'AFFH',
            'APPOINTMENT OF SUBSTITUTE TRUSTEE': 'SUBTRST',
            'SUBSTITUTION OF TRUSTEE': 'SUBTRST',
            'lis pendens': 'LP', 'IRS TAX LIEN': 'LNIRS',
            'FEDERAL TAX LIEN': 'LNFED', 'CORPORATE TAX LIEN': 'LNCORPTX',
            'CORP TAX LIEN': 'LNCORPTX',
            'tax deed': 'TAXDEED', 'notice of foreclosure': 'NOFC', 'probate': 'PRO',
        }
        for raw, expected in positives.items():
            with self.subTest(raw=raw):
                code, _, target = self.api['normalise_type'](raw)
                self.assertEqual(code, expected)
                self.assertTrue(target)
        for raw in ['AFFIDAVIT', 'APPOINTMENT', 'RELEASE', 'RELEASE OF STATE TAX LIEN',
                    'RELEASE LIS PENDENS', 'AFFIDAVIT OF HEIRSHIP RELEASE',
                    'STATE TAX LIEN', 'TAX LIEN', 'NONCORP TAX LIEN',
                    'RELEASE OF CORP TAX LIEN', 'CORP TAX LIEN RELEASE',
                    'DIV', 'JUD', 'CCJ', 'DRJUD',
                    'LN', 'LNMECH', 'LNHOA', 'MEDLN', 'NOC', 'RELLP', 'TAXDLQ']:
            with self.subTest(raw=raw):
                self.assertFalse(self.api['normalise_type'](raw)[2])

    def test_original_single_record_score_golden_table(self):
        score = self.api['score_record']
        for code, flag in [('LP', 'Lis pendens'), ('NOFC', 'Pre-foreclosure'),
                           ('LNIRS', 'Tax lien'), ('LNFED', 'Tax lien'), ('LNCORPTX', 'Tax lien'),
                           ('PRO', 'Probate / estate'), ('AFFH', 'Affidavit of heirship'),
                           ('SUBTRST', 'Substitute trustee'), ('TAXDEED', 'Tax deed')]:
            with self.subTest(code=code):
                self.assertEqual(score(dict(doc_type=code), '2026-01-01'), ([flag], 40))
        for amount, expected in [(0, 30), (10000, 30), (50000, 30),
                                 (50000.01, 40), (100000, 40), (100000.01, 45)]:
            with self.subTest(amount=amount):
                self.assertEqual(score(dict(amount=amount), '2026-01-01')[1], expected)
        self.assertEqual(score(dict(owner='Example LLC'), '2026-01-01'),
                         (['LLC / corp owner'], 40))
        self.assertEqual(score(dict(filed='2026-01-01'), '2026-01-01'),
                         (['New this week'], 45))
        self.assertEqual(score(dict(filed='2025-12-31'), '2026-01-01'), ([], 30))
        self.assertEqual(score(dict(prop_address='123 MAIN ST'), '2026-01-01')[1], 35)
        self.assertEqual(score(dict(doc_type='NOFC', owner='Example LLC', amount=100001,
                                    filed='2026-01-01', prop_address='123 MAIN'), '2026-01-01')[1], 85)

    def test_score_ignores_invalid_amounts_blank_addresses_and_invalid_dates(self):
        score = self.api['score_record']
        for amount in [None, '', 'not known', 'USD nonsense 900000', float('inf'),
                       float('nan'), '-900000', -900000, {}, []]:
            with self.subTest(amount=amount):
                self.assertEqual(score(dict(amount=amount), '2026-01-01'), ([], 30))
        self.assertEqual(score(dict(amount='$100,001.00'), '2026-01-01')[1], 45)
        for address in ['', 'N/A', '-', '   ', ' n/a ', ' - ']:
            with self.subTest(address=address):
                self.assertEqual(score(dict(prop_address=address), '2026-01-01')[1], 30)
        for filed in ['', 'nonsense', '2026-99-99', '2026-01-00']:
            with self.subTest(filed=filed):
                self.assertEqual(score(dict(filed=filed), '2026-01-01'), ([], 30))
        self.assertEqual(score(dict(filed='2026-01-01T01:02:03'), '2026-01-01'),
                         (['New this week'], 45))

    def test_entity_signal_requires_whole_explicit_entity_marker(self):
        for owner in ['LINCOLN JANE', 'TRUST JANE', 'PRINCE DOE', 'SMALLCORPUS DOE',
                      'ACME CORPORATIONALLY', 'UNINCORPORATED OWNER']:
            with self.subTest(owner=owner):
                self.assertEqual(self.api['score_record'](dict(owner=owner), '2026-01-01'), ([], 30))
        for owner in ['EXAMPLE LLC', 'EXAMPLE L.L.C.', 'EXAMPLE INC.', 'EXAMPLE CORP', 'EXAMPLE LTD',
                      'ACME CORPORATION', 'ACME INCORPORATED']:
            with self.subTest(owner=owner):
                self.assertEqual(self.api['score_record'](dict(owner=owner), '2026-01-01'),
                                 (['LLC / corp owner'], 40))

    def test_recency_rejects_future_dates_and_main_uses_actual_utc_week(self):
        self.assertEqual(self.api['score_record'](dict(filed='2026-01-09'), '2026-01-01'), ([], 30))
        self.assertEqual(self.api['score_record'](dict(filed='2026-01-08'), '2026-01-01'),
                         (['New this week'], 45))
        harness = MainHarness(result=[dict(doc_num='001', doc_type='LP', owner='JANE DOE',
                                          filed='2025-12-01', is_motivated=True)])
        harness.namespace['date_range_iso'] = lambda: ('2025-10-01', '2025-12-02')
        boundaries = []
        def scorer(record, cutoff):
            boundaries.append(cutoff)
            return self.api['score_record'](record, cutoff)
        harness.namespace['score_record'] = scorer
        with patch.dict('os.environ', {}, clear=True):
            harness.run()
        self.assertTrue(boundaries)
        self.assertEqual(set(boundaries), {'2025-12-31'})
        self.assertNotIn('New this week', json.loads(harness.writes[0])['records'][0]['flags'])

    def test_owner_combo_is_scored_once_after_merge_in_every_record_order(self):
        source = [dict(doc_num='0001', doc_type='LP', owner='DOE, JANE', filed='2026-01-01',
                       is_motivated=True, amount=0),
                  dict(doc_num='0002', doc_type='NOFC', owner='DOE, JANE', filed='2026-01-02',
                       is_motivated=True, amount=0),
                  dict(doc_num='0003', doc_type='LP', owner='DOE, JANE', filed='2026-01-03',
                       is_motivated=True, amount=0)]
        results = []
        for order in itertools.permutations(source):
            harness = MainHarness(result=[dict(r) for r in order])
            harness.namespace['score_record'] = self.api['score_record']
            with patch.dict('os.environ', {}, clear=True):
                harness.run()
            result = json.loads(harness.writes[0])['records'][0]
            self.assertEqual(result['score'], 85)
            self.assertEqual(set(result['flags']), {'Lis pendens', 'Pre-foreclosure', 'New this week'})
            self.assertEqual(set(result['doc_types']), {'LP', 'NOFC'})
            self.assertIn(result['doc_type'], result['doc_types'])
            self.assertEqual(result['filed'], '2026-01-03')
            self.assertEqual(result['doc_num'], '0001 | 0002 | 0003')
            self.assertEqual(result['owner'], 'DOE, JANE')
            results.append(result)
        self.assertTrue(all(r == results[0] for r in results))

    def test_merge_uses_max_debt_latest_date_and_whole_address_groups(self):
        docs = [dict(doc_type='PRO', doc_num='0003', owner='JANE DOE', amount=60000,
                     filed='2026-01-03', prop_address=' - ', mail_address='PO BOX 7',
                     mail_city='OAKLAND', mail_state='CA', mail_zip='94601'),
                dict(doc_type='LNIRS', doc_num='0002', owner='JANE DOE', amount=100001,
                     filed='2025-12-20', prop_address='', mail_address='N/A'),
                dict(doc_type='AFFH', doc_num='0001', owner='JANE DOE', amount='invalid',
                     filed='2025-12-21', prop_address='123 MAIN', prop_city='AUSTIN',
                     prop_state='TX', prop_zip='78701', mail_address='OTHER MAIL', mail_state='TX')]
        for doc in docs:
            doc['flags'], doc['score'] = self.api['score_record'](doc, '2025-12-31')
        before = json.dumps(docs, sort_keys=True)
        results = []
        for order in itertools.permutations(docs):
            result = self.api['merge_owner_records'](order, '2025-12-31')[0]
            self.assertEqual(result['amount'], 100001)
            self.assertEqual(result['filed'], '2026-01-03')
            self.assertEqual(result['score'], 95)
            self.assertEqual([result.get(f) for f in ('prop_address', 'prop_city', 'prop_state', 'prop_zip')],
                             ['123 MAIN', 'AUSTIN', 'TX', '78701'])
            self.assertEqual([result.get(f) for f in ('mail_address', 'mail_city', 'mail_state', 'mail_zip')],
                             ['PO BOX 7', 'OAKLAND', 'CA', '94601'])
            results.append(result)
        self.assertTrue(all(r == results[0] for r in results))
        self.assertEqual(json.dumps(docs, sort_keys=True), before)

    def test_review_counts_keep_ambiguous_labels_non_target_without_losing_raw_records(self):
        raw_labels = ['AFFIDAVIT', ' "affidavit" ', 'APPOINTMENT', 'DIV', 'LP']
        docs = []
        for index, raw in enumerate(raw_labels):
            code, label, target = self.api['normalise_type'](raw)
            rec = self.api['blank_rec'](code, label)
            rec.update(doc_num=f'0000000000{index}', owner=f'Fixture Owner {index}',
                       raw_type=raw, filed='2026-01-01', is_motivated=target)
            docs.append(rec)
        harness = MainHarness(result=docs)
        harness.namespace['score_record'] = self.api['score_record']
        captured_raw = []
        def capture(records):
            captured_raw.extend(records)
            return []
        with patch.dict('os.environ', {}, clear=True), \
                patch('scraper.subtrst_sheet_sync.capture_subtrst', side_effect=capture):
            harness.run()
        payload = json.loads(harness.writes[0])
        self.assertEqual(payload['classification_review_counts'], {'AFFIDAVIT': 2, 'APPOINTMENT': 1})
        self.assertEqual([r['doc_type'] for r in payload['records']], ['LP'])
        self.assertEqual([r['raw_type'] for r in captured_raw], raw_labels)
        self.assertEqual([r['doc_num'] for r in captured_raw], [r['doc_num'] for r in docs])
        self.assertTrue(all(not r['is_motivated'] for r in captured_raw[:-1]))

    def test_archive_owner_conflict_still_blocks_even_when_new_label_is_ambiguous(self):
        from scraper.subtrst_sheet_sync import SyncError
        for code in ['SUBTRST', 'APPOINTMENT']:
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                previous = dict(doc_num='20260000001', doc_type='SUBTRST', owner='Historical Owner')
                archive = root / 'subtrst_records.json'
                original = json.dumps(dict(scrape_complete=True, total=1, records=[previous])).encode()
                archive.write_bytes(original)
                current = dict(doc_num='20260000001', doc_type=code, raw_type=code,
                               owner='Different Current Owner', filed='2026-01-01',
                               is_motivated=(code == 'SUBTRST'))
                harness = MainHarness(result=[current])
                harness.namespace['DATA_DIR'] = root
                with patch.dict('os.environ', {}, clear=True):
                    with self.assertRaisesRegex(SyncError, 'conflicting owners'):
                        harness.run()
                self.assertEqual(archive.read_bytes(), original)
                self.assertEqual(harness.writes, [])
                self.assertEqual(harness.exports, [])
                self.assertFalse((root / 'records.json').exists())

    def test_csv_and_sheets_export_all_merged_canonical_document_types(self):
        record = dict(doc_num='0001 | 0002', owner='DOE, JANE', doc_type='LP',
                      doc_types=['LP', 'NOFC'], flags=['Lis pendens', 'Pre-foreclosure'], score=70)
        self.api['csv'] = csv
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'leads.csv'
            self.api['export_csv']([record], output)
            with output.open(newline='', encoding='utf-8') as stream:
                row = next(csv.DictReader(stream))
            self.assertEqual(row['Document Type'], 'LP | NOFC')
            self.assertEqual(row['Document Number'], '0001 | 0002')
            self.assertEqual(row['Motivated Seller Flags'], 'Lis pendens | Pre-foreclosure')
        service = MagicMock()
        service.spreadsheets.return_value.values.return_value.get.return_value.execute.return_value = {'values': []}
        sa: Any = types.ModuleType('google.oauth2.service_account')
        sa.Credentials = MagicMock()
        discovery: Any = types.ModuleType('googleapiclient.discovery')
        discovery.build = MagicMock(return_value=service)
        modules = {'google': types.ModuleType('google'), 'google.oauth2': types.ModuleType('google.oauth2'),
                   'google.oauth2.service_account': sa, 'googleapiclient': types.ModuleType('googleapiclient'),
                   'googleapiclient.discovery': discovery}
        self.api.update(os=os, json=json, SHEET_ID='offline-test-only', SHEET_NAME='Sheet1', SHEET_HEADERS=[])
        with patch.dict(sys.modules, modules), patch.dict(os.environ, {'GOOGLE_CREDENTIALS': '{}'}, clear=True), \
                redirect_stdout(io.StringIO()):
            self.api['push_to_sheets']([record])
        rows = service.spreadsheets.return_value.values.return_value.update.call_args.kwargs['body']['values']
        self.assertEqual(rows[1][11], 'LP | NOFC')
        self.assertEqual(rows[1][13], '0001 | 0002')

    def test_sheet_inserts_new_leads_newest_filed_first_without_mutating_scored_input(self):
        records = [dict(doc_num='20260000001', owner='OLDER, ONE', filed='2026-11-18', score=90),
                   dict(doc_num='20260000002', owner='NEWER, TWO', filed='2026-11-25', score=40)]
        original = json.loads(json.dumps(records))
        service = MagicMock()
        values = service.spreadsheets.return_value.values.return_value
        values.get.return_value.execute.return_value = {'values': [['Header']]}
        sa: Any = types.ModuleType('google.oauth2.service_account')
        sa.Credentials = MagicMock()
        discovery: Any = types.ModuleType('googleapiclient.discovery')
        discovery.build = MagicMock(return_value=service)
        modules = {'google': types.ModuleType('google'), 'google.oauth2': types.ModuleType('google.oauth2'),
                   'google.oauth2.service_account': sa, 'googleapiclient': types.ModuleType('googleapiclient'),
                   'googleapiclient.discovery': discovery}
        self.api.update(os=os, json=json, SHEET_ID='offline-test-only', SHEET_NAME='Sheet1', SHEET_HEADERS=[])
        with patch.dict(sys.modules, modules), patch.dict(os.environ, {'GOOGLE_CREDENTIALS': '{}'}, clear=True), \
                redirect_stdout(io.StringIO()):
            self.api['push_to_sheets'](records)
        inserted = values.update.call_args.kwargs['body']['values']
        self.assertEqual(['2026-11-25', '2026-11-18'], [row[12] for row in inserted])
        self.assertEqual(records, original)
        values.update.reset_mock()
        service.spreadsheets.return_value.batchUpdate.reset_mock()
        values.get.return_value.execute.return_value = {'values': [['Header']] + inserted}
        with patch.dict(sys.modules, modules), patch.dict(os.environ, {'GOOGLE_CREDENTIALS': '{}'}, clear=True), \
                redirect_stdout(io.StringIO()):
            self.api['push_to_sheets'](records)
        values.update.assert_not_called()
        service.spreadsheets.return_value.batchUpdate.assert_not_called()

    def test_invalid_iso_suffix_cannot_manufacture_recency_or_hide_valid_latest_date(self):
        for filed in ['2026-01-01 garbage', '2026-01-01T99:00:00', '2026-01-01Tnot-a-date']:
            with self.subTest(filed=filed):
                self.assertEqual(self.api['score_record'](dict(filed=filed), '2026-01-01'), ([], 30))
        docs = [dict(doc_num='1', doc_type='LP', filed='2026-01-01', owner='Jane Doe'),
                dict(doc_num='2', doc_type='LP', filed='2026-01-02 garbage', owner='Jane Doe')]
        result = self.api['merge_owner_records'](docs, '2026-01-01')[0]
        self.assertEqual(result['filed'], '2026-01-01')

    def test_all_nine_survive_owner_merge_with_unique_flags_and_capped_score(self):
        docs = []
        for index, code in enumerate(self.api['DOC_TYPE_MAP']):
            record = self.api['blank_rec'](code)
            record.update(doc_num=f'2026000000{index}', owner='JANE DOE', filed='2026-01-01',
                          amount=100001, is_motivated=True)
            docs.append(record)
        harness = MainHarness(result=docs)
        harness.namespace['score_record'] = self.api['score_record']
        with patch.dict(os.environ, {}, clear=True), patch('scraper.subtrst_sheet_sync.persist_archive') as persist:
            harness.run()
        record = json.loads(harness.writes[0])['records'][0]
        self.assertEqual(set(record['doc_types']), set(self.api['DOC_TYPE_MAP']))
        self.assertEqual(record['score'], 100)
        self.assertEqual(record['flags'].count('Tax lien'), 1)
        self.assertEqual(len(record['flags']), len(set(record['flags'])))
        self.assertEqual(persist.call_args.args[1][0]['doc_type'], 'SUBTRST')
        self.assertNotIn(' | ', persist.call_args.args[1][0]['doc_num'])
        flags, value = self.api['score_record'](dict(doc_types=['LP', 'LP', 'NOFC', 'NOFC']), '2026-01-01')
        self.assertEqual((flags, value), (['Lis pendens', 'Pre-foreclosure'], 70))
        self.assertEqual(self.api['score_record'](dict(doc_types=['LNIRS', 'LNFED', 'LNCORPTX']), '2026-01-01'),
                         (['Tax lien'], 40))

    def test_anonymous_owners_remain_separate(self):
        docs = [dict(doc_num='0001', doc_type='LP', owner=''),
                dict(doc_num='0002', doc_type='NOFC', owner='')]
        records = self.api['merge_owner_records'](docs, '2026-01-01')
        self.assertEqual(len(records), 2)
        self.assertEqual([r['score'] for r in records], [40, 40])


if __name__ == '__main__':
    unittest.main()
