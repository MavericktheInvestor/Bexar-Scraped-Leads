"""Offline dashboard contract tests; all records below are synthetic fixtures.

Uses only Python stdlib plus Node's built-in VM (no browser, network or data files).
"""
import json
from pathlib import Path
import shutil
import subprocess
import unittest


HTML = Path(__file__).resolve().parents[1] / "dashboard" / "index.html"
NODE = shutil.which("node")
HARNESS = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync(process.argv[1], 'utf8');
const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, {
    innerHTML: '', textContent: '', value: id === 'sortSelect' ? 'score' : id === 'scoreSlider' ? '0' : '',
    classList: {toggle(){}, add(){}, remove(){}}, style: {setProperty(){}}, click(){}
  });
  return elements.get(id);
}
let csv = '';
const context = vm.createContext({
  console, window: {addEventListener(){}},
  document: {getElementById: element, createElement: () => element('download')},
  Blob: class {constructor(parts) { csv = parts.join(''); }},
  URL: {createObjectURL(){return 'blob:synthetic';}, revokeObjectURL(){}},
  setTimeout(){}, clearTimeout(){},
  fetch(){throw Error('Network is forbidden in dashboard tests');}
});
vm.runInContext(html.match(/<script>([\s\S]*?)<\/script>/)[1], context);
const run = code => vm.runInContext(code, context);
function ingest(records) { run('ingestData(' + JSON.stringify({records}) + ')'); }
function record(type, extra = {}) {
  return {doc_type: type, owner: 'SYNTHETIC OWNER', score: 80,
          doc_num: 'SYNTHETIC-000001', flags: [], ...extra};
}
function selected(types) { run('activeTypes = new Set(' + JSON.stringify(types) + '); applyFilters()'); }
"""


class DashboardFocusTests(unittest.TestCase):
    def run_js(self, code):
        if NODE is None:
            self.fail("Node is required for the offline dashboard VM tests")
        result = subprocess.run([NODE, "-e", HARNESS + code, str(HTML)],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_nine_focus_filters_in_order_with_zero_counts_and_legacy_opt_in(self):
        out = self.run_js(r"""
        ingest([record('LP'), record('TAXDLQ'), record('JUD')]);
        console.log(JSON.stringify({html: element('typeFilters').innerHTML,
          active: run('[...activeTypes]'), visible: run('filtered.map(r => r.doc_type)'),
          retained: run('allRecords.length')}));
        """)
        import re
        filters = re.findall(r'<input[^>]*data-type="([^"]+)"[^>]*>', out['html'])
        focus = ['AFFH', 'SUBTRST', 'NOFC', 'TAXDEED', 'LNCORPTX', 'LNIRS', 'LNFED', 'PRO', 'LP']
        self.assertEqual(filters[:9], focus)
        self.assertEqual(out['active'], focus)
        for label in ['Affidavit of Heirship', 'Substitute Trustee', 'Notice of Foreclosure',
                      'Tax Deed', 'Corporate Tax Lien', 'IRS Lien', 'Federal Lien', 'Probate', 'Lis Pendens']:
            self.assertIn(label, out['html'])
        self.assertIn('Legacy: TAXDLQ', out['html'])
        self.assertIn('Legacy: Judgment', out['html'])
        self.assertRegex(out['html'], r'Affidavit of Heirship</span>\s*<span class="chip-count">0</span>')
        for tag in re.findall(r'<input[^>]*>', out['html']):
            self.assertEqual(bool(re.search(r'\schecked(?:\s|>)', tag)), not any(f'data-type="{t}"' in tag for t in ['TAXDLQ', 'JUD']))
        self.assertEqual(out['visible'], ['LP'])
        self.assertEqual(out['retained'], 3)

    def test_merged_membership_counts_filters_and_foreclosure_stat(self):
        out = self.run_js(r"""
        const fixture = record('LP', {doc_types: ['NOFC', 'LP', 'NOFC']});
        const before = JSON.stringify(fixture);
        ingest([fixture]);
        selected(['NOFC']);
        console.log(JSON.stringify({counts: run('countsByType'), count: run('filtered.length'),
          fc: element('statFC').textContent, unchanged: before === JSON.stringify(fixture)}));
        """)
        self.assertEqual(out['counts'], {'LP': 1, 'NOFC': 1})
        self.assertEqual(out['count'], 1)
        self.assertEqual(str(out['fc']), '1')
        self.assertTrue(out['unchanged'])

    def test_tax_and_estate_stats_use_distinct_record_membership(self):
        out = self.run_js(r"""
        ingest([record('LP', {doc_types: ['LNIRS', 'LNFED', 'LNIRS']}),
          record('LNCORPTX'), record('TAXDEED'), record('TAXDLQ'),
          record('LP', {doc_types: ['AFFH', 'PRO']}), record('AFFH')]);
        const result = {tax: element('statTax').textContent, estate: element('statPRO').textContent,
          counts: run('countsByType'), selections: {}};
        for (const type of ['LNCORPTX', 'LNIRS', 'LNFED', 'TAXDEED', 'TAXDLQ']) {
          selected([type]); result.selections[type] = run('filtered.length');
        }
        console.log(JSON.stringify(result));
        """)
        self.assertEqual(str(out['tax']), '3')
        self.assertEqual(str(out['estate']), '2')
        self.assertEqual(out['selections'], dict.fromkeys(['LNCORPTX', 'LNIRS', 'LNFED', 'TAXDEED', 'TAXDLQ'], 1))
        self.assertIn('Estate / Probate', HTML.read_text(encoding='utf-8'))

    def test_display_and_csv_preserve_all_merged_types_and_exact_document_number(self):
        out = self.run_js(r"""
        ingest([record('LP', {doc_types: ['NOFC', 'LP', 'LNIRS'], cat_label: 'STALE LABEL',
          doc_num: 'SYNTHETIC-000/EXACT'})]);
        const grid = element('grid').innerHTML;
        run('exportCSV()');
        console.log(JSON.stringify({grid, csv}));
        """)
        import csv
        import io
        rows = list(csv.reader(io.StringIO(out['csv'])))
        self.assertEqual(rows[0], ['First Name','Last Name','Mailing Address','Mailing City','Mailing State','Mailing Zip',
            'Property Address','Property City','Property State','Property Zip','Lead Type','Document Type',
            'Date Filed','Document Number','Amount/Debt Owed','Seller Score','Motivated Seller Flags',
            'Source','Public Records URL'])
        self.assertEqual(rows[1][11], 'LP|NOFC|LNIRS')
        self.assertEqual(rows[1][13], 'SYNTHETIC-000/EXACT')
        for label in ['Lis Pendens', 'Notice of Foreclosure', 'IRS Lien']:
            self.assertIn(label, rows[1][10])
            self.assertIn(label, out['grid'])
        self.assertIn('>NOFC</span>', out['grid'])
        self.assertNotIn('>STALE LABEL<', out['grid'])

    def test_legacy_labels_are_escaped_opt_in_and_not_reclassified(self):
        out = self.run_js(r"""
        const hostile = '\"><img src=x onerror=alert(1)>';
        ingest([record(hostile), record('__proto__'), record('TAXDLQ')]);
        const filters = element('typeFilters').innerHTML;
        selected([hostile]);
        console.log(JSON.stringify({filters, card: run('cardHTML(filtered[0], 0)'),
          visible: run('filtered.length'), tax: element('statTax').textContent,
          counts: run('countsByType')}));
        """)
        self.assertNotIn('<img', out['filters'])
        self.assertIn('&lt;img', out['filters'])
        self.assertIn('toggleType(this.dataset.type,this.checked)', out['filters'])
        self.assertIn('Legacy:', out['card'])
        self.assertNotIn('<img', out['card'])
        self.assertEqual(out['visible'], 1)
        self.assertEqual(str(out['tax']), '0')
        self.assertEqual(out['counts']['__proto__'], 1)

    def test_existing_search_score_sort_flags_and_legacy_export_are_preserved(self):
        out = self.run_js(r"""
        ingest([record('LP', {owner: 'SYNTHETIC Z', score: 45, flags: ['Fixture']}),
          record('NOFC', {owner: 'SYNTHETIC A', score: 90, flags: ['Fixture']}), record('TAXDLQ')]);
        element('searchBox').value = 'synthetic'; element('scoreSlider').value = '70';
        run("toggleFlag('Fixture', true)");
        const high = run('filtered.map(r => r.owner)');
        element('scoreSlider').value = '0'; element('sortSelect').value = 'owner';
        run('applyFilters()');
        const sorted = run('filtered.map(r => r.owner)');
        element('searchBox').value = ''; run("toggleFlag('Fixture', false)");
        selected(['TAXDLQ']); run('exportCSV()');
        console.log(JSON.stringify({high, sorted, csv}));
        """)
        self.assertEqual(out['high'], ['SYNTHETIC A'])
        self.assertEqual(out['sorted'], ['SYNTHETIC A', 'SYNTHETIC Z'])
        self.assertIn('"Legacy: TAXDLQ","TAXDLQ"', out['csv'])


if __name__ == '__main__':
    unittest.main()
