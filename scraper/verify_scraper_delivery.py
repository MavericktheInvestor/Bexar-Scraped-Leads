"""Audit a pinned 85-row delivery; optional manual whole-row newest-first repair.

Never imports the collector. Reports aggregates only. No source values, credentials,
notes, or person-derived fingerprints are logged. A concurrent human edit between
last read and batchUpdate cannot be locked out by Sheets; serialize other writers.
"""
import copy
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from collections import Counter
from datetime import date

SPREADSHEET_ID = '1mC-bTqyRB-VHlLdNCzCfkaPRAq0TsLYSc93JhjbiVJk'
EXPECTED_COUNT = 85


class VerificationError(Exception):
    """Fail-closed condition, with a non-sensitive diagnostic code."""


def make_row(r):
    """Exact historical fetch.py writer mapping, including its name convention."""
    full = r.get('owner', '')
    if not full:
        fn, ln = '', ''
    elif ',' in full:
        parts = [x.strip().title() for x in full.split(',', 1)]
        fn, ln = parts[1], parts[0]
    else:
        parts = full.strip().title().split()
        fn, ln = ('', parts[0]) if len(parts) == 1 else (parts[0], ' '.join(parts[1:]))
    return [fn, ln, r.get('mail_address', ''), r.get('mail_city', ''),
            r.get('mail_state', 'TX'), r.get('mail_zip', ''),
            r.get('prop_address', ''), r.get('prop_city', 'San Antonio'),
            r.get('prop_state', 'TX'), r.get('prop_zip', ''),
            r.get('cat_label', ''), ' | '.join(r.get('doc_types') or [r.get('doc_type', '')]),
            r.get('filed', ''), r.get('doc_num', ''), str(r.get('amount', '')),
            str(r.get('score', 0)), ' | '.join(r.get('flags', [])),
            'Bexar County Clerk', r.get('clerk_url', ''), '', '', '']


def validate_records(records):
    if not isinstance(records, list) or len(records) != EXPECTED_COUNT:
        raise VerificationError('expected_source_count')
    ids = [r.get('doc_num') for r in records]
    if any(not isinstance(i, str) or not i or i != i.strip() for i in ids) or len(set(ids)) != len(ids):
        raise VerificationError('invalid_source_identities')
    for r in records:
        value = r.get('filed', '')
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise VerificationError('invalid_source_dates')


def validate_metadata(snapshot):
    m = snapshot['metadata']
    if m.get('spreadsheetId') != SPREADSHEET_ID or m.get('properties', {}).get('title') != 'Bexar County Lead Pull':
        raise VerificationError('wrong_spreadsheet')
    tabs = [s['properties'] for s in m['sheets']]
    target = [s for s in tabs if s.get('sheetId') == 0 and s.get('title') == 'Sheet1']
    if len(target) != 1 or target[0]['gridProperties']['columnCount'] < 22:
        raise VerificationError('wrong_target_tab')
    if set(snapshot['values']) != {s['sheetId'] for s in tabs} or set(snapshot['notes']) != set(snapshot['values']):
        raise VerificationError('incomplete_snapshot')


def plan(records, snapshot):
    report = audit(records, snapshot)
    if report['matched'] != 85 or not report['exact_new_block']:
        raise VerificationError('delivery_not_exact')
    if any(isinstance(cell, str) and cell.startswith('=')
           for rows in snapshot['values'].values() for row in rows for cell in row):
        raise VerificationError('formulas_present')
    predicted = copy.deepcopy(snapshot)
    rows = predicted['values'][0]
    order = [r[13] for r in sorted(rows[1:86], key=lambda r: r[12], reverse=True)]
    requests = []
    for dest, identity in enumerate(order, 1):
        start = next(i for i in range(dest, 86) if rows[i][13] == identity)
        if start == dest:
            continue
        requests.append({'moveDimension': {'source': {'sheetId': 0, 'dimension': 'ROWS',
                         'startIndex': start, 'endIndex': start + 1}, 'destinationIndex': dest}})
        rows.insert(dest, rows.pop(start))
        predicted['notes'][0] = {
            (dest if row == start else row + 1 if dest <= row < start else row, col): note
            for (row, col), note in predicted['notes'][0].items()}
    return requests, predicted


def preservation_state(value):
    """Compare nested snapshots with Sheets numbers, never bool/numeric coercion."""
    if isinstance(value, dict):
        return (dict, frozenset((preservation_state(key), preservation_state(item))
                                for key, item in value.items()))
    if isinstance(value, (list, tuple)):
        return (type(value), tuple(preservation_state(item) for item in value))
    # Same convention as subtrst_sheet_sync: Sheets numbers are doubles.
    return ('number' if type(value) in (int, float) else type(value), value)


def run(records, transport, mode='audit'):
    if mode not in ('audit', 'sort_latest_block'):
        raise VerificationError('invalid_mode')
    before = transport.read()
    report = audit(records, before)
    report.update(mode=mode, moves=0, verified=False)
    if mode == 'audit':
        report['verified'] = report['matched'] == 85 and report['exact_new_block']
        return report
    requests, predicted = plan(records, before)
    # No Google compare-and-swap exists; refuse any detected concurrent change.
    if preservation_state(transport.read()) != preservation_state(before):
        raise VerificationError('snapshot_changed_before_write')
    if requests:
        transport.batch(requests)
    after = transport.read()
    if preservation_state(after) != preservation_state(predicted):
        raise VerificationError('postwrite_preservation_failed')
    rerun_requests, _ = plan(records, after)
    if rerun_requests:
        raise VerificationError('not_idempotent')
    result = audit(records, after)
    result.update(mode=mode, moves=len(requests), idempotent_moves=0, verified=True)
    return result


def load_source(source_commit, records_sha256):
    if not re.fullmatch(r'[0-9a-f]{40}', source_commit) or not re.fullmatch(r'[0-9a-f]{64}', records_sha256):
        raise VerificationError('invalid_source_pin')
    root = Path(__file__).resolve().parents[1]
    def git(*args):
        return subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True).stdout
    if git('rev-parse', '--verify', source_commit + '^{commit}').decode().strip() != source_commit:
        raise VerificationError('source_commit_not_exact')
    raw = git('show', source_commit + ':data/records.json')
    if hashlib.sha256(raw).hexdigest() != records_sha256:
        raise VerificationError('source_digest_mismatch')
    data = json.loads(raw)
    if data.get('scrape_complete') is not True or data.get('total') != 85:
        raise VerificationError('source_not_complete')
    records = data['records']
    validate_records(records)
    return records


def column_name(number):
    result = ''
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(65 + remainder) + result
    return result


def canonical_rows(rows):
    rows = copy.deepcopy(rows)
    for row in rows:
        while row and row[-1] == '':
            row.pop()
    while rows and not rows[-1]:
        rows.pop()
    return rows


class GoogleTransport:
    """Full-grid FORMULA reads and explicit cell-note reads for every tab."""
    def __init__(self, spreadsheets):
        self.api = spreadsheets

    def read(self):
        metadata = self.api.get(spreadsheetId=SPREADSHEET_ID, includeGridData=False,
                                fields='spreadsheetId,properties,sheets(properties)').execute()
        tabs = [s['properties'] for s in metadata['sheets']]
        ranges = []
        for tab in tabs:
            grid = tab.get('gridProperties', {})
            if not grid.get('rowCount') or not grid.get('columnCount'):
                raise VerificationError('unsupported_non_grid_tab')
            title = tab['title'].replace("'", "''")
            ranges.append(f"'{title}'!A1:{column_name(grid['columnCount'])}{grid['rowCount']}")
        response = self.api.values().batchGet(spreadsheetId=SPREADSHEET_ID, ranges=ranges,
                                              valueRenderOption='FORMULA',
                                              dateTimeRenderOption='SERIAL_NUMBER').execute()
        values = response.get('valueRanges', [])
        if len(values) != len(tabs):
            raise VerificationError('incomplete_values_read')
        notes_response = self.api.get(spreadsheetId=SPREADSHEET_ID, ranges=ranges, includeGridData=True,
            fields='sheets(properties(sheetId),data(startRow,startColumn,rowData(values(note))))').execute()
        notes = {}
        for tab in notes_response.get('sheets', []):
            sid = tab['properties']['sheetId']
            notes[sid] = {}
            for block in tab.get('data', []):
                for row, cells in enumerate(block.get('rowData', []), block.get('startRow', 0)):
                    for col, cell in enumerate(cells.get('values', []), block.get('startColumn', 0)):
                        if cell.get('note'):
                            notes[sid][row, col] = cell['note']
        snapshot = {'metadata': metadata,
                    'values': {tab['sheetId']: canonical_rows(value.get('values', []))
                               for tab, value in zip(tabs, values)}, 'notes': notes}
        validate_metadata(snapshot)
        return snapshot

    def batch(self, requests):
        # Only this narrowly bounded operation is ever sent to Google.
        for request in requests:
            if set(request) != {'moveDimension'}:
                raise VerificationError('forbidden_request')
            move = request['moveDimension']
            source = move['source']
            if (source['sheetId'] != 0 or source['dimension'] != 'ROWS'
                    or not 1 <= move['destinationIndex'] < source['startIndex'] < source['endIndex'] <= 86
                    or source['endIndex'] != source['startIndex'] + 1):
                raise VerificationError('out_of_scope_move')
        self.api.batchUpdate(spreadsheetId=SPREADSHEET_ID, body={'requests': requests}).execute()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=['audit', 'sort_latest_block'], default='audit')
    parser.add_argument('--source-commit', required=True, help='Exact reviewed 40-character commit')
    parser.add_argument('--records-sha256', required=True, help='SHA256 of git blob bytes for accepted records.json')
    args = parser.parse_args(argv)
    try:
        records = load_source(args.source_commit, args.records_sha256)
        # Read credentials only inside the explicitly executed hosted command.
        from google.oauth2.service_account import Credentials
        from googleapiclient.discovery import build
        scope = 'spreadsheets.readonly' if args.mode == 'audit' else 'spreadsheets'
        creds = Credentials.from_service_account_info(json.loads(os.environ['GOOGLE_CREDENTIALS']),
                    scopes=['https://www.googleapis.com/auth/' + scope])
        api = build('sheets', 'v4', credentials=creds, cache_discovery=False).spreadsheets()
        report = run(records, GoogleTransport(api), args.mode)
        print(json.dumps(report, sort_keys=True))
        return 0 if report['verified'] else 1
    except VerificationError as error:
        print(json.dumps({'verified': False, 'error': str(error)}))
    except Exception:
        # API exceptions can contain source values or credential details. Never echo them.
        print(json.dumps({'verified': False, 'error': 'verification_failed_no_details_logged'}))
    return 1


def audit(records, snapshot):
    validate_records(records)
    validate_metadata(snapshot)
    rows = snapshot['values'][0]
    expected = {r['doc_num']: make_row(r) for r in records}
    positions = {key: [] for key in expected}
    for index, row in enumerate(rows[1:], 1):
        if len(row) > 13 and isinstance(row[13], str) and row[13] in positions:
            positions[row[13]].append(index)
    missing = sum(not p for p in positions.values())
    matched = sum(len(p) == 1 and (rows[p[0]][:22] + [''] * 22)[:22] == expected[key]
                  for key, p in positions.items())
    conflicts = len(expected) - missing - matched
    top = rows[1:86]
    ids = [r[13] if len(r) > 13 else None for r in top]
    exact = len(ids) == 85 and len(set(ids)) == 85 and set(ids) == set(expected)
    dates = [r[12] for r in top] if exact else []
    descending = bool(exact and all(a >= b for a, b in zip(dates, dates[1:])))
    return {'total_rows': max(0, len(rows) - 1), 'source_count': len(records),
            'source_type_counts': dict(sorted(Counter(r.get('doc_type', '') for r in records).items())),
            'matched': matched, 'missing': missing, 'conflicting': conflicts,
            'exact_new_block': exact, 'descending': descending,
            'latest_dates': sorted(set(r['filed'] for r in records), reverse=True),
            'top_dates': dates[:5] if matched == 85 else []}


if __name__ == '__main__':
    raise SystemExit(main())
