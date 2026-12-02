"""AST main integration; synthetic source only, no network or external writes."""
import ast
import asyncio
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_scraper_pagination import MainHarness, load_function

NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
ROOT = Path(__file__).parents[1]


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 2, 12, tzinfo=timezone.utc)


def source_manifest(lookback=90):
    end = datetime(2026, 11, 25).date()
    start = end - timedelta(days=lookback)
    windows = []
    cursor = start
    while cursor <= end:
        last = min(cursor + timedelta(days=6), end)
        windows.append(dict(start_date=cursor.isoformat(), end_date=last.isoformat(),
                            source_total=int(last == end), pages=1, source_complete=True))
        cursor = last + timedelta(days=1)
    return dict(source_schema=1, collection_method='windows-signed-in-uia',
                source_complete=True, start_date=start.isoformat(), end_date=end.isoformat(),
                captured_at=NOW.isoformat(), source_total=1, windows=windows,
                records=[dict(source_record_id='123', doc_num='00000000123',
                              raw_type='NOTICE OF FORECLOSURE', filed=end.isoformat(),
                              owner='Synthetic Fixture', grantee='', legal='', prop_address='',
                              book='', lot='', block='')])


class PinnedBoundsIntegrationTests(unittest.TestCase):
    def setUp(self):
        from scraper import local_source_bounds as bounds
        from scraper import local_source_handoff as handoff
        self.bounds = bounds
        self.handoff = handoff
        self.harness = MainHarness()
        self.harness.namespace['date_range_iso'] = lambda: ('2026-09-03', '2026-12-02')
        tree = ast.parse((ROOT / 'scraper/fetch.py').read_text(encoding='utf-8'))
        names = {'CLERK_BASE', 'DOC_TYPE_MAP', 'TARGET_TYPES', 'TYPE_ALIAS'}
        nodes = [node for node in tree.body if
                 (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in node.targets))
                 or (isinstance(node, ast.FunctionDef) and node.name in {'normalise_type', 'blank_rec'})]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'normalization', 'exec'), self.harness.namespace)
        self.proxy = Mock(side_effect=AssertionError('Proxy must not run in local mode'))
        self.parcel = Mock(return_value=type('Parcel', (), {'lookup': lambda *_: {}})())
        self.harness.namespace.update(find_working_proxy=self.proxy, ParcelLookup=self.parcel)

    def run_local(self, data=None, end='2026-11-25', lookback='90', bad_hash=False):
        body = gzip.compress(json.dumps(source_manifest() if data is None else data).encode(), mtime=0)
        real_load = self.handoff.load_local_source
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'NOTLIVE.json.gz'
            path.write_bytes(body)
            env = dict(LOCAL_COUNTY_SOURCE=str(path),
                       LOCAL_SOURCE_SHA256='0' * 64 if bad_hash else hashlib.sha256(body).hexdigest())
            if end is not None:
                env['LOCAL_SOURCE_END_DATE'] = end
            if lookback is not None:
                env['LOOKBACK_DAYS'] = lookback
            with patch.dict('os.environ', env, clear=True), \
                    patch.object(self.bounds, 'datetime', Clock), \
                    patch.object(self.handoff, 'load_local_source', side_effect=lambda *args: real_load(*args, now_utc=NOW)) as loader, \
                    redirect_stdout(output):
                self.loader = loader
                asyncio.run(load_function('main', self.harness.namespace)())
        self.proxy.assert_not_called()
        self.assertEqual(self.harness.calls, [])
        return output.getvalue(), loader.call_args.args

    def assert_no_side_effects(self):
        self.assertEqual(self.harness.writes, [])
        self.assertEqual(self.harness.exports, [])
        self.assertEqual(self.harness.calls, [])
        self.proxy.assert_not_called()
        self.parcel.assert_not_called()

    def test_pin_loads_truthful_bounds_and_prints_and_exports_same_window(self):
        output, args = self.run_local()
        self.assertEqual(args[2:], ('2026-08-27', '2026-11-25'))
        self.assertIn('Window: 2026-08-27 → 2026-11-25', output)
        self.assertNotIn('Window: 2026-09-03 → 2026-12-02', output)
        payload = json.loads(self.harness.writes[0])
        self.assertEqual(payload['data_range'], '2026-08-27 to 2026-11-25')
        self.assertEqual(payload['records'][0]['raw_type'], 'NOTICE OF FORECLOSURE')
        self.assertEqual(payload['records'][0]['doc_type'], 'NOFC')
        self.assertEqual(self.harness.exports, ['csv', 'sheets'])

    def test_invalid_pins_fail_before_source_loading_or_any_side_effect(self):
        for end in ('2026-12-03', '2026-10-31', '20261125', '2026-11-25 ', '2026-02-30'):
            with self.subTest(end=end), patch.object(self.handoff, 'load_local_source') as loader:
                with self.assertRaises(ValueError):
                    self.run_local(end=end)
                loader.assert_not_called()
                self.assert_no_side_effects()

    def test_invalid_lookback_fails_before_any_side_effect(self):
        for lookback in ('0', '91', 'true', '1.5', ''):
            with self.subTest(lookback=lookback), self.assertRaises(ValueError):
                self.run_local(lookback=lookback)
            self.loader.assert_not_called()
            self.assert_no_side_effects()

    def test_pin_without_lookback_env_defaults_to_seven(self):
        _, args = self.run_local(data=source_manifest(7), lookback=None)
        self.assertEqual(args[2:], ('2026-11-18', '2026-11-25'))

    def test_available_index_lag_does_not_extend_capture_ttl(self):
        data = source_manifest()
        data['captured_at'] = '2026-11-24T12:00:00+00:00'
        with self.assertRaisesRegex(ValueError, 'stale'):
            self.run_local(data=data)
        self.assert_no_side_effects()

    def test_hash_and_window_completeness_still_fail_closed_with_pin(self):
        with self.assertRaises(ValueError):
            self.run_local(bad_hash=True)
        self.assert_no_side_effects()
        data = source_manifest()
        data['windows'][-1]['source_complete'] = False
        with self.assertRaises(ValueError):
            self.run_local(data=data)
        self.assert_no_side_effects()

    def test_without_pin_fails_before_load_enrichment_exports_or_sheets(self):
        self.harness.namespace['date_range_iso'] = lambda: ('2026-08-27', '2026-11-25')
        for end, lookback in (('', '90'), ('', '0'), (None, '90'), (None, '0')):
            with self.subTest(end=end, lookback=lookback):
                with self.assertRaises(ValueError):
                    self.run_local(end=end, lookback=lookback)
                self.loader.assert_not_called()
                self.assert_no_side_effects()

    def test_availability_expiring_during_load_prevents_data_use(self):
        resolve = self.bounds.resolve_local_source_bounds
        before = datetime(2026, 12, 2, 23, 59, 59, tzinfo=timezone.utc)
        after = before + timedelta(seconds=2)
        clocks = iter((before, after))
        def advancing_bounds(end, lookback):
            with patch.object(self.bounds, 'datetime', datetime):
                return resolve(end, lookback, now_utc=next(clocks))
        data = source_manifest()
        start, end = resolve('2026-11-01', 90, now_utc=before)
        data.update(start_date=start, end_date=end)
        cursor = datetime.fromisoformat(start).date()
        last_day = datetime.fromisoformat(end).date()
        data['windows'] = []
        while cursor <= last_day:
            last = min(cursor + timedelta(days=6), last_day)
            data['windows'].append(dict(start_date=cursor.isoformat(), end_date=last.isoformat(),
                                       source_total=int(last == last_day), pages=1, source_complete=True))
            cursor = last + timedelta(days=1)
        data['records'][0]['filed'] = end
        with patch.object(self.bounds, 'resolve_local_source_bounds', side_effect=advancing_bounds):
            with self.assertRaises(ValueError):
                self.run_local(data=data, end=end)
        self.loader.assert_called_once()
        self.assert_no_side_effects()

    def test_county_mode_ignores_pin(self):
        harness = MainHarness(result=[dict(doc_num='123', doc_type='NOFC', owner='Synthetic Fixture',
                                          filed='2026-01-02', is_motivated=True)])
        with patch.dict('os.environ', {'LOCAL_SOURCE_END_DATE': 'invalid'}, clear=True), \
                patch.object(self.bounds, 'resolve_local_source_bounds', side_effect=AssertionError('County must ignore pin')):
            harness.run()
        self.assertEqual(harness.exports, ['csv', 'sheets'])
        self.assertEqual(json.loads(harness.writes[0])['data_range'], '2026-01-01 to 2026-01-07')


class WorkflowBoundsTests(unittest.TestCase):
    def test_dispatch_has_optional_string_pin_and_local_only_environment(self):
        text = (ROOT / '.github/workflows/main.yml').read_text()
        self.assertRegex(text, r'local_source_end_date:\n\s+description: [^\n]+\n\s+type: string\n\s+required: false')
        self.assertIn("LOCAL_SOURCE_END_DATE: ${{ github.event.inputs.source_mode == 'local' && github.event.inputs.local_source_end_date || '' }}", text)


if __name__ == '__main__':
    unittest.main()
