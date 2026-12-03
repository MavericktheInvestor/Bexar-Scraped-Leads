"""Offline provenance/hosting-mode checks for approved local collection."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import yaml
from test_scraper_pagination import MainHarness

ROOT = Path(__file__).resolve().parents[1]


class DailyContractTests(unittest.TestCase):
    def test_local_mode_opt_out_only_skips_legacy_scheduled_collection(self):
        workflow = yaml.load((ROOT / '.github/workflows/main.yml').read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
        self.assertEqual([{'cron': '0 12 * * *'}], workflow['on']['schedule'])
        self.assertEqual("github.event_name != 'schedule' || vars.COUNTY_LOCAL_COLLECTION_ENABLED != 'true'",
                         workflow['jobs']['scrape'].get('if', '').strip())
        run = next(s for s in workflow['jobs']['scrape']['steps'] if s.get('name') == 'Run scraper')
        self.assertEqual("${{ github.event.inputs.lookback_days || '7' }}", run['env']['LOOKBACK_DAYS'])

    def test_local_processing_export_identifies_exact_run_and_source(self):
        raw = dict(doc_num='20260000001', filed='2026-11-25', owner='SAMPLE OWNER',
                   grantee='', legal='', prop_address='', book='', lot='', block='',
                   raw_type='LP', source_record_id='offline-1')
        harness = MainHarness(result=[])
        from test_focus_spec import rules
        pure = rules()
        harness.namespace.update({name: pure[name] for name in ('normalise_type', 'blank_rec', 'CLERK_BASE')})
        env = {'LOCAL_COUNTY_SOURCE': 'offline-only.json', 'LOCAL_SOURCE_END_DATE': '2026-11-25',
               'LOOKBACK_DAYS': '7', 'LOCAL_SOURCE_SHA256': 'a' * 64, 'GITHUB_RUN_ID': '123456789'}
        with patch.dict(os.environ, env, clear=True), \
                patch('scraper.local_source_handoff.load_local_source', return_value=[raw]), \
                patch('scraper.local_source_bounds.resolve_local_source_bounds',
                      return_value=('2026-11-18', '2026-11-25')):
            harness.run()
        payload = json.loads(harness.writes[0])
        self.assertEqual('123456789', payload.get('processing_run_id'))
        self.assertEqual('a' * 64, payload.get('source_sha256'))
        self.assertEqual(1, payload['total'])


if __name__ == '__main__':
    unittest.main()
