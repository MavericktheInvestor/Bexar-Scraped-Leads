"""One-time combined inventory. No tracing, outreach or CRM writes.

Raw inputs are memory-only in hosted runs. Only count/digest summaries may be
published. All cell writes are literal strings, including formula-looking text.
"""
import copy
import hashlib
import json
import re
from datetime import date, timedelta
from typing import Any

try:
    from . import completed_trace_sheet_sync as legacy
except ImportError:
    import completed_trace_sheet_sync as legacy

API = 'https://services.leadconnectorhq.com'
LOCATION = 'NW8GqAR007aPiHZtIsaD'
SHEET_ID = legacy.SHEET_ID
TARGET = 'MASTER LIST'
TAG = 'dealmachine-taxdelinquent-absentee'
HOLD_IDS = {'eS6K887CHBBSDoQ1Bx1l', 'eAbCx0FbrMqwTr33uQHa', 'mBstISo7vaQPkfDzpR30'}
HOLD_REASON = 'Existing no-call / disputed identity hold; not cleared'
IMPORTED = 'Imported provider pre-attached phone; completion date unverified'
HISTORICAL = 'Historical source marked Done; provenance unverified'
HEADERS = ['First name', 'Last name', 'Property address', 'Property city', 'Property state',
           'Property ZIP', 'Mailing fields', 'Phone 1', 'Phone 2', 'Phone 3', 'Emails',
           'Sources', 'Trace status', 'Trace date', 'Document IDs (literal)', 'Filing date',
           'Seller score', 'CRM IDs', 'DND/settings', 'Tags', 'Contact status', 'Hold reason',
           'Conversation summary', 'CRM dates', 'Notes', 'Overflow / source evidence']


class MasterError(ValueError):
    """Only constant, non-PII messages may be exposed."""


def compact(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False)


def text(value):
    if value is None:
        return ''
    return value if isinstance(value, str) else (str(value) if type(value) in (int, float) else compact(value))


def field_values(contact, fields):
    metadata = {f['id']: f for f in fields}
    if len(metadata) != len(fields):
        raise MasterError('Duplicate custom field metadata')
    result = {}
    for item in contact.get('customFields', []):
        f = metadata.get(item.get('id'), {})
        for key in (f.get('name', ''), f.get('fieldKey', '').removeprefix('contact.')):
            key = re.sub(r'[^a-z0-9]', '', key.casefold())
            if key:
                value = item.get('value', item.get('fieldValue', ''))
                if key in result and result[key] != value:
                    raise MasterError('Ambiguous custom field aliases')
                result[key] = value
    return result


def pick(values, *names):
    for name in names:
        key = re.sub(r'[^a-z0-9]', '', name.casefold())
        if key in values and values[key] not in ('', None):
            return text(values[key])
    return ''


def filing_day(value):
    from datetime import datetime
    if isinstance(value, str) and re.fullmatch(r'[0-9]{5}(?:\.0+)?', value):
        value = float(value)
    if type(value) in (int, float):
        try:
            return (date(1899, 12, 30) + timedelta(days=value)).toordinal()
        except (OverflowError, ValueError):
            return 0
    for fmt in ('%Y-%m-%d', '%m/%d/%Y', '%Y-%m-%dT%H:%M:%S.%fZ', '%Y-%m-%dT%H:%M:%SZ'):
        try:
            return datetime.strptime(str(value), fmt).date().toordinal()
        except ValueError:
            pass
    return 0


def row_identity(row):
    owner = tuple(legacy.normalized(row[k]) for k in ('First name', 'Last name', 'Property address'))
    phones = {legacy.phone(row[k]) for k in ('Phone 1', 'Phone 2', 'Phone 3')} - {None}
    return {owner + (p,) for p in phones} if all(owner) else set()


def build_records(contacts, history, live, fields, participating_ids=None):
    result, ids, participants = [], set(), set()
    for c in contacts:
        if not c.get('id') or c['id'] in ids or c.get('locationId') != LOCATION:
            raise MasterError('Invalid contact identity, duplicate or location')
        ids.add(c['id'])
        values = field_values(c, fields)
        phones = [text(c.get('phone')), pick(values, 'Phone 2', 'phone2'), pick(values, 'Phone 3', 'phone3')]
        if TAG not in c.get('tags', []) or not any(legacy.phone(p) for p in phones):
            continue
        document = next((values[k] for k in ('documentnumber', 'docnum', 'documentid') if values.get(k) not in ('', None)), '')
        row: dict[str, Any] = {key: '' for key in HEADERS}
        row['_literal_document'] = isinstance(document, str) and legacy.identity_valid(document)
        row.update({'First name': text(c.get('firstName')), 'Last name': text(c.get('lastName')),
                    'Property address': pick(values, 'Property Address') or text(c.get('address1')),
                    'Property city': pick(values, 'Property City') or text(c.get('city')),
                    'Property state': pick(values, 'Property State') or text(c.get('state')),
                    'Property ZIP': pick(values, 'Property Zip') or text(c.get('postalCode')),
                    'Mailing fields': compact({k: v for k, v in values.items() if 'mail' in k}),
                    'Phone 1': phones[0], 'Phone 2': phones[1], 'Phone 3': phones[2],
                    'Emails': compact([c.get('email', ''), *c.get('additionalEmails', [])]),
                    'Sources': 'DealMachine / Jarvis', 'Trace status': IMPORTED,
                    'Document IDs (literal)': pick(values, 'Document Number', 'doc_num', 'Document ID'),
                    'Filing date': pick(values, 'Date Filed', 'Filed', 'Filing Date', 'file_date'),
                    'Seller score': pick(values, 'Seller Score'),
                    'CRM IDs': text(c.get('id')), 'DND/settings': compact({k: c[k] for k in ('dnd', 'dndSettings') if k in c}),
                    'Tags': compact(c.get('tags', [])), 'Contact status': pick(values, 'Contact Status', 'Status') or text(c.get('type')),
                    'Hold reason': HOLD_REASON if c.get('id') in HOLD_IDS else pick(values, 'Hold Reason'),
                    'Conversation summary': pick(values, 'Conversation Summary', 'Call Summary', 'AI Conversation Summary'),
                    'CRM dates': compact({k: c[k] for k in ('dateAdded', 'dateUpdated') if k in c}),
                    'Notes': compact(c.get('notes', []))})
        evidence = {k: v for k, v in c.items() if k not in {
            'firstName', 'lastName', 'phone', 'email', 'additionalEmails', 'id', 'tags',
            'dnd', 'dndSettings', 'dateAdded', 'dateUpdated', 'notes', 'type'}}
        row['Overflow / source evidence'] = compact({'crm': evidence})
        flags = compact({'tags': c.get('tags', []), 'dnd': c.get('dnd'), 'settings': c.get('dndSettings'),
                         'summary': row['Conversation summary'], 'notes': c.get('notes', [])}).casefold()
        if (c.get('dnd') or any(legacy.normalized(t) in {'dnc', 'hold', 'do-not-call', 'wrong-recipient'} for t in c.get('tags', []))
                or legacy.normalized(row['Contact status']) in {'hold', 'skipped', 'dnc', 'do not contact', 'do not call'}
                or any(s in flags for s in ('no-call', 'no call', 'wrong-number', 'wrong number',
                'wrong recipient', 'wrong intended recipient', 'do not call', 'do not contact', 'opt out', 'opt-out', 'future calls'))):
            row['Hold reason'] = row['Hold reason'] or 'DND / no-call / wrong-recipient evidence; not cleared'
        if any(isinstance(v, dict) and v.get('status') == 'active' for v in (c.get('dndSettings') or {}).values()):
            row['Hold reason'] = row['Hold reason'] or 'Active channel DND; not cleared'
        result.append(row)
        participants.add(c['id'])
    imported_count = len(result)
    selected, held = legacy.select_completed([live] + history, live_queue=True)
    historical = []
    for doc, h in selected.items():
        row: dict[str, Any] = {key: '' for key in HEADERS}
        row.update({'First name': text(h.get('first')), 'Last name': text(h.get('last')),
                    'Property address': text(h.get('prop_address')), 'Phone 1': text(h.get('Phone 1')),
                    'Phone 2': text(h.get('Phone 2')), 'Sources': 'Historical scraper export',
                    'Trace status': HISTORICAL, 'Trace date': text(h.get('Skip Trace Date')) + ' (source-reported)',
                    'Document IDs (literal)': doc, 'Filing date': text(h.get('file_date', h.get('filed', ''))),
                    'Seller score': text(h.get('score', '')), 'Notes': text(h.get('notes', '')),
                    'Overflow / source evidence': compact({'historical': h})})
        for target, key in [('Property city', 'prop_city'), ('Property state', 'prop_state'), ('Property ZIP', 'prop_zip')]:
            row[target] = text(h.get(key))
        row['Mailing fields'] = compact({k: v for k, v in h.items() if k.startswith('mail_')})
        hold_matches = []
        for c in contacts:
            if c['id'] not in HOLD_IDS:
                continue
            values = field_values(c, fields)
            evidence_row = {'First name': text(c.get('firstName')), 'Last name': text(c.get('lastName')),
                'Property address': pick(values, 'Property Address') or text(c.get('address1')),
                'Phone 1': text(c.get('phone')), 'Phone 2': pick(values, 'Phone 2'), 'Phone 3': pick(values, 'Phone 3')}
            document = next((values[k] for k in ('documentnumber', 'docnum', 'documentid') if values.get(k) not in ('', None)), '')
            if ((isinstance(document, str) and document == doc)
                    or row_identity(row) & row_identity(evidence_row)
                    or h.get('contact_id', h.get('Contact ID')) == c['id']):
                hold_matches.append(c)
        if hold_matches:
            participants.update(c['id'] for c in hold_matches)
            row['Hold reason'] = HOLD_REASON
            row['CRM IDs'] = hold_matches[0]['id'] if len(hold_matches) == 1 else compact([c['id'] for c in hold_matches])
            row['Overflow / source evidence'] = compact({'historical': h, 'existing_hold_evidence': hold_matches})
        historical.append(row)
    # Build the complete bipartite match graph before merging: never consume a
    # candidate early and accidentally turn a many-to-one ambiguity into unique.
    edges = []
    for h in historical:
        doc = h['Document IDs (literal)']
        by_doc = {i for i, c in enumerate(result) if c.get('_literal_document') and doc and c['Document IDs (literal)'] == doc}
        by_identity = {i for i, c in enumerate(result) if row_identity(h) & row_identity(c)}
        edges.append(by_doc | by_identity)
    degree = {}
    for edge in edges:
        for i in edge:
            degree[i] = degree.get(i, 0) + 1
    merged = ambiguous = 0
    for h, edge in zip(historical, edges):
        if len(edge) == 1 and degree[next(iter(edge))] == 1:
            c = result[next(iter(edge))]
            evidence = json.loads(c['Overflow / source evidence'])
            evidence.update(json.loads(h['Overflow / source evidence']))
            c['Overflow / source evidence'] = compact(evidence)
            conflicts = []
            for k in HEADERS:
                if k in ('Overflow / source evidence', 'Sources', 'Trace status', 'Trace date'):
                    continue
                if not c[k] or c[k] in ('[]', '{}'):
                    c[k] = h[k]
                elif h[k] and h[k] not in ('[]', '{}') and c[k] != h[k]:
                    conflicts.append(k)
            c['Sources'] += ' + ' + h['Sources']
            c['Trace status'] += ' + ' + h['Trace status']
            c['Trace date'] = h['Trace date']
            if conflicts:
                c['Hold reason'] = (c['Hold reason'] + '; ' if c['Hold reason'] else '') + 'Alternate source values preserved; review conflicts'
            merged += 1
        else:
            if edge:
                ambiguous += 1
                h['Hold reason'] = (h['Hold reason'] + '; ' if h['Hold reason'] else '') + 'Ambiguous cross-source identity; rows retained'
                for i in edge:
                    result[i]['Hold reason'] = (result[i]['Hold reason'] + '; ' if result[i]['Hold reason'] else '') + 'Ambiguous cross-source identity; rows retained'
            result.append(h)
    result.sort(key=lambda row: (-filing_day(row['Filing date']), row['Document IDs (literal)'], row['CRM IDs']))
    matrix = [HEADERS[:]] + [[row[k] for k in HEADERS] for row in result]
    if any(len(v.encode('utf-16-le')) // 2 > 50000 for row in matrix for v in row):
        raise MasterError('Cell exceeds Sheets limit; no truncation permitted')
    if participating_ids is not None:
        participating_ids.update(participants)
    return matrix, dict(dealmachine_rows=imported_count, historical_selected=len(selected),
                        historical_holds=held, merged_rows=merged, ambiguous_rows=ambiguous,
                        output_rows=len(result), held_rows=sum(bool(r['Hold reason']) for r in result))


def typed(value):
    if isinstance(value, dict):
        return ('dict', tuple(sorted((k, typed(v)) for k, v in value.items())))
    if isinstance(value, list):
        return ('list', tuple(typed(v) for v in value))
    return ('number' if type(value) in (int, float) else type(value).__name__, value)


def snapshot_equal(a, b):
    return (typed(a['meta']) == typed(b['meta']) and typed(a['notes']) == typed(b['notes'])
            and a['rows'].keys() == b['rows'].keys()
            and all(legacy.canonical(a['rows'][t]) == legacy.canonical(b['rows'][t]) for t in a['rows']))


def digest(value):
    return hashlib.sha256(compact(value).encode()).hexdigest()


def existing_target(snapshot, matrix):
    tabs = [s['properties'] for s in snapshot['meta']['sheets'] if s['properties']['title'] == TARGET]
    if not tabs:
        return None
    if len(tabs) != 1 or legacy.canonical(snapshot['rows'][TARGET]) != legacy.canonical(matrix) or snapshot['notes'][TARGET]:
        raise MasterError('Existing MASTER LIST differs; manual content will not be overwritten')
    return tabs[0]['sheetId']


def verify_created(before, after, matrix, gid):
    # Strip only the new tab. Everything else, including nested property types,
    # full FORMULA matrices and native note coordinates, must match exactly.
    reduced = copy.deepcopy(after)
    tabs = reduced['meta']['sheets']
    found = [s for s in tabs if s['properties']['title'] == TARGET]
    if len(found) != 1:
        raise MasterError('New tab missing or duplicated during readback')
    prop = found[0]['properties']
    grid = prop.get('gridProperties', {})
    if prop['sheetId'] != gid or grid.get('rowCount') != len(matrix) or grid.get('columnCount') != len(HEADERS) or grid.get('frozenRowCount') != 1:
        raise MasterError('New tab metadata readback failed')
    existing_target(after, matrix)
    tabs.remove(found[0])
    reduced['rows'].pop(TARGET)
    reduced['notes'].pop(TARGET)
    if not snapshot_equal(before, reduced):
        raise MasterError('Untouched tab metadata, values or native notes changed')


def synchronize(transport, matrix, mode='audit', before=None):
    if mode not in ('audit', 'apply'):
        raise MasterError('Invalid mode')
    if not matrix or matrix[0] != HEADERS or any(len(r) != len(HEADERS) or any(not isinstance(v, str) for v in r) for r in matrix):
        raise MasterError('Invalid output matrix')
    before = transport.read() if before is None else before
    if before['meta'].get('spreadsheetId') != SHEET_ID or before['meta']['properties']['title'] != 'Bexar County Lead Pull':
        raise MasterError('Spreadsheet identity mismatch')
    gid = existing_target(before, matrix)
    present = gid is not None
    if not present:
        used = {s['properties']['sheetId'] for s in before['meta']['sheets']}
        gid = next(i for i in range(1000000001, 1000100000) if i not in used)
    report = dict(mode=mode, spreadsheet_id=SHEET_ID, tab_title=TARGET, tab_gid=gid,
                  rows=len(matrix) - 1, columns=len(HEADERS), matrix_sha256=digest(matrix),
                  before_sha256=digest(before), planned_rows=0 if present else len(matrix) - 1,
                  written_rows=0, verified=False)
    if not snapshot_equal(before, transport.read()):
        raise MasterError('Snapshot changed before write; rerun audit')
    if mode == 'audit':
        report.update(verified=True, status='audit_only')
        return report
    if not present:
        try:
            transport.create(gid, matrix)
        except Exception:
            # Never replay an ambiguous POST. Read the exact destination once,
            # but fail closed even if the mutation appears complete.
            try:
                verify_created(before, transport.read(), matrix, gid)
            except Exception:
                pass
            raise MasterError('Ambiguous create transport failure; readback attempted; audit before any retry') from None
    after = transport.read()
    if present:
        if not snapshot_equal(before, after):
            raise MasterError('Existing tab or untouched snapshot changed')
    else:
        verify_created(before, after, matrix, gid)
    # Actual fresh read and no-change replan, not just the prior response.
    rerun = transport.read()
    if not snapshot_equal(after, rerun) or existing_target(rerun, matrix) != gid:
        raise MasterError('Immediate no-op verification failed')
    report.update(status='verified', verified=True, written_rows=0 if present else len(matrix) - 1,
                  after_sha256=digest(after), immediate_rerun_writes=0)
    return report


class GoogleTransport:
    def __init__(self, service):
        self.service = service

    def read(self):
        meta = self.service.get(spreadsheetId=SHEET_ID, includeGridData=False).execute(num_retries=2)
        native = self.service.get(spreadsheetId=SHEET_ID, includeGridData=True,
            fields='sheets(properties(sheetId),data(startRow,startColumn,rowData(values(note))))').execute(num_retries=2)
        rows, notes = {}, {}
        by_id = {s['properties']['sheetId']: s['properties']['title'] for s in meta['sheets']}
        for title in by_id.values():
            quoted = "'" + title.replace("'", "''") + "'"
            rows[title] = self.service.values().get(spreadsheetId=SHEET_ID, range=quoted,
                valueRenderOption='FORMULA', dateTimeRenderOption='SERIAL_NUMBER').execute(num_retries=2).get('values', [])
            notes[title] = {}
        for sheet in native.get('sheets', []):
            title = by_id[sheet['properties']['sheetId']]
            for block in sheet.get('data', []):
                for ri, row in enumerate(block.get('rowData', []), block.get('startRow', 0)):
                    for ci, cell in enumerate(row.get('values', []), block.get('startColumn', 0)):
                        if cell.get('note'):
                            notes[title][f'{ri}:{ci}'] = cell['note']
        return dict(meta=meta, rows=rows, notes=notes)

    def create(self, gid, matrix):
        requests = [dict(addSheet=dict(properties=dict(sheetId=gid, title=TARGET,
            gridProperties=dict(rowCount=len(matrix), columnCount=len(HEADERS), frozenRowCount=1)))),
            dict(updateCells=dict(start=dict(sheetId=gid, rowIndex=0, columnIndex=0),
                rows=[dict(values=[dict(userEnteredValue=dict(stringValue=v)) for v in row]) for row in matrix],
                fields='userEnteredValue'))]
        # No retry of the POST: a timeout can follow an already committed batch.
        self.service.batchUpdate(spreadsheetId=SHEET_ID, body=dict(requests=requests)).execute(num_retries=0)


def validate_cursor(url):
    from urllib.parse import urlsplit, parse_qs
    parts = urlsplit(url)
    query = parse_qs(parts.query, keep_blank_values=True)
    if (parts.scheme != 'https' or parts.netloc != 'services.leadconnectorhq.com' or parts.path != '/contacts/'
            or parts.fragment or query.get('locationId') != [LOCATION] or query.get('limit') != ['100']
            or not set(query).issubset({'locationId', 'limit', 'startAfter', 'startAfterId'})):
        raise MasterError('Untrusted contact pagination cursor')


def fetch_contacts(get):
    url = API + '/contacts/?locationId=' + LOCATION + '&limit=100'
    seen, ids, contacts, total = set(), set(), [], None
    while url:
        validate_cursor(url)
        if url in seen or len(seen) >= 200:
            raise MasterError('Repeated or excessive pagination cursor')
        seen.add(url)
        body = get(url)
        batch, meta = body.get('contacts'), body.get('meta', {})
        count = meta.get('total')
        if type(count) is not int or count < 0 or (total is not None and count != total) or not isinstance(batch, list):
            raise MasterError('Invalid or changing contact total')
        total = count
        for c in batch:
            if not isinstance(c, dict) or not c.get('id') or c['id'] in ids or c.get('locationId') != LOCATION:
                raise MasterError('Duplicate or invalid paginated contact')
            ids.add(c['id'])
            contacts.append(c)
        url = meta.get('nextPageUrl')
        if url and (not batch or not isinstance(url, str)):
            raise MasterError('Invalid empty contact page')
    if len(contacts) != total:
        raise MasterError('Contact pagination incomplete')
    return contacts, dict(contacts=len(contacts), pages=len(seen))


def parse_rich(rows):
    # Use the existing strict schema/identity adapter, but retain every source
    # column. The old writer intentionally discarded non-contact columns.
    parsed = legacy.parse_rows(rows)
    raw = [r for r in rows[1:] if any(v != '' for v in r)]
    result = []
    for base, cells in zip(parsed, raw):
        rich = dict(zip(rows[0], cells))
        rich.update(base)
        result.append(rich)
    return result


def load_history(repo):
    import subprocess
    import csv
    import io
    from pathlib import Path
    def git(*args):
        try:
            return subprocess.check_output(['git', '-C', str(repo), *args], stderr=subprocess.PIPE).decode('utf-8-sig')
        except (subprocess.CalledProcessError, UnicodeError):
            raise MasterError('Historical Git read failed') from None
    if git('rev-parse', '--is-shallow-repository').strip() != 'false':
        raise MasterError('Full nonshallow history is required')
    revisions = git('log', '--all', '--date-order', '--format=%H', '--', 'data/skip_traced.csv').splitlines()
    if not revisions:
        raise MasterError('No historical source revisions')
    def parse(content):
        legacy.parse_csv(content)  # strict CSV width/schema checks, including pre-result snapshots
        return parse_rich([r for r in csv.reader(io.StringIO(content.lstrip('\ufeff')), strict=True) if r])
    snapshots = [parse(git('show', sha + ':data/skip_traced.csv')) for sha in revisions]
    current = parse((Path(repo) / 'data/skip_traced.csv').read_text(encoding='utf-8-sig'))
    return [current] + snapshots, dict(revisions_enumerated=len(revisions), revisions_parsed=len(revisions),
                                     historical_rows=sum(map(len, snapshots)), current_rows=len(current))


class CRMClient:
    """GET allowlist only; redirects are blocked before credentials can follow."""
    def __init__(self, env, opener=None, sleep=None, clock=None):
        import time
        import urllib.request
        from threading import Lock
        if env.get('GHL_LOCATION_ID') != LOCATION or not env.get('GHL_API_KEY'):
            raise MasterError('Missing CRM credentials or wrong location')
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                raise MasterError('CRM redirect refused')
        self.opener = opener or urllib.request.build_opener(NoRedirect())
        self.sleep = sleep or time.sleep
        self.clock = clock or time.monotonic
        self._request_lock = Lock()
        self._next_request = self.clock()
        self.key = env['GHL_API_KEY']

    def _open(self, request):
        from math import isfinite
        from urllib.error import HTTPError
        # Hold through dispatch/429 handling so a worker cannot overtake either
        # a paced request or a newly received server cooldown.
        with self._request_lock:
            while (delay := self._next_request - self.clock()) > 0:
                self.sleep(delay)
            self._next_request = self.clock() + 0.125
            try:
                return self.opener.open(request, timeout=45)
            except HTTPError as exc:
                if exc.code == 429:
                    try:
                        delay = float(exc.headers.get('Retry-After', ''))
                        if not isfinite(delay) or delay < 0:
                            delay = 11.0
                    except (TypeError, ValueError, AttributeError):
                        delay = 11.0
                    self._next_request = max(self._next_request, self.clock() + delay)
                raise

    def get(self, url):
        from urllib.parse import urlsplit
        from urllib.request import Request
        from urllib.error import HTTPError, URLError
        parts = urlsplit(url)
        if parts.scheme != 'https' or parts.netloc != 'services.leadconnectorhq.com' or parts.fragment:
            raise MasterError('CRM origin not allowed')
        if parts.path == '/contacts/':
            validate_cursor(url)
        elif not (parts.path == '/locations/' + LOCATION + '/customFields'
                  or re.fullmatch(r'/contacts/[A-Za-z0-9]{1,64}/notes', parts.path)) or parts.query:
            raise MasterError('CRM read path not allowed')
        request = Request(url, method='GET', headers={'Authorization': 'Bearer ' + self.key,
                          'Version': '2021-07-28', 'Accept': 'application/json',
                          'User-Agent': 'HermesCRMIntegration/1.0'})
        for attempt in range(3):
            try:
                with self._open(request) as response:
                    body = json.loads(response.read())
                if not isinstance(body, dict):
                    raise MasterError('Invalid CRM response object')
                return body
            except HTTPError as exc:
                retry = exc.code in (429, 500, 502, 503, 504)
                exc.close()
                if not retry or attempt == 2:
                    status = str(exc.code) if exc.code in (401, 403, 404, 429, 500, 502, 503, 504) else 'other'
                    stage = ('contacts' if parts.path == '/contacts/' else
                             'notes' if parts.path.endswith('/notes') else 'metadata')
                    raise MasterError(f'CRM HTTP read failed (status={status}; stage={stage})') from None
                if exc.code == 429:
                    continue  # The next dispatch observes the shared cooldown.
            except (URLError, TimeoutError, OSError):
                if attempt == 2:
                    raise MasterError('CRM network read failed') from None
            self.sleep(attempt + 1)
        raise MasterError('CRM retry budget exhausted')


def build_transport(info, mode):
    from google.oauth2 import service_account
    from googleapiclient import discovery
    scope = 'https://www.googleapis.com/auth/spreadsheets' + ('.readonly' if mode == 'audit' else '')
    credentials = service_account.Credentials.from_service_account_info(info, scopes=[scope])
    service = discovery.build('sheets', 'v4', credentials=credentials, cache_discovery=False).spreadsheets()
    return GoogleTransport(service)


def main(argv=None, environ=None, transport_factory: Any=build_transport, client_factory: Any=CRMClient, log=print):
    import argparse
    import os
    import logging
    from pathlib import Path
    from concurrent.futures import ThreadPoolExecutor
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('audit', 'apply'), default='audit')
    parser.add_argument('--repo', default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument('--summary', default='combined-master-audit.json')
    parser.add_argument('--expected-imported', type=int, default=6457)
    parser.add_argument('--expected-historical', type=int, default=7)
    args = parser.parse_args(argv)
    env = os.environ if environ is None else environ
    # Google libraries may otherwise log response details; only our sanitized
    # report is emitted, including on exceptions. No raw files or tracebacks.
    logging.getLogger('googleapiclient').setLevel(logging.CRITICAL)
    logging.getLogger('google.auth').setLevel(logging.CRITICAL)
    report: dict[str, Any] = dict(status='failed', mode=args.mode, spreadsheet_id=SHEET_ID, tab_title=TARGET, verified=False)
    code = 1
    try:
        client = client_factory(env)
        if env.get('MASTER_LIST_FIELD_MAP'):
            try:
                schema = json.loads(env['MASTER_LIST_FIELD_MAP'])
            except (ValueError, TypeError):
                raise MasterError('Invalid MASTER_LIST_FIELD_MAP') from None
            if (not isinstance(schema, dict) or schema.get('locationId') != LOCATION
                    or not isinstance(schema.get('fields'), list) or not schema['fields']):
                raise MasterError('Invalid MASTER_LIST_FIELD_MAP')
            fields = schema['fields']
            ids = set()
            for field in fields:
                if (not isinstance(field, dict)
                        or any(not isinstance(field.get(key), str) or not field[key].strip()
                               for key in ('id', 'name', 'fieldKey'))
                        or field['id'] in ids):
                    raise MasterError('Invalid MASTER_LIST_FIELD_MAP')
                ids.add(field['id'])
            metadata_source = 'MASTER_LIST_FIELD_MAP'
        else:
            fields = client.get(API + '/locations/' + LOCATION + '/customFields').get('customFields')
            metadata_source = 'live_customFields'
        if not isinstance(fields, list):
            raise MasterError('Custom field metadata missing')
        report.update(metadata_source=metadata_source,
                      metadata_sha256=digest({'locationId': LOCATION, 'fields': fields}))
        contacts, contact_stats = fetch_contacts(client.get)
        report.update(contact_stats)
        history, history_stats = load_history(args.repo)
        report['history'] = history_stats
        info = json.loads(env.get('GOOGLE_CREDENTIALS', ''))
        if not isinstance(info, dict):
            raise MasterError('Invalid service account configuration')
        transport = transport_factory(info, args.mode)
        before = transport.read()
        if legacy.QUEUE not in before['rows']:
            raise MasterError('Live source queue missing')
        live = parse_rich(before['rows'][legacy.QUEUE])
        # Use the final source snapshot to determine every participating CRM ID.
        qualifying = set()
        build_records(contacts, history, live, fields, participating_ids=qualifying)
        def notes(c):
            if not re.fullmatch(r'[A-Za-z0-9]{1,64}', c['id']):
                raise MasterError('Invalid contact note identifier')
            response = client.get(API + '/contacts/' + c['id'] + '/notes')
            if not isinstance(response.get('notes'), list):
                raise MasterError('Contact notes response incomplete')
            c['notes'] = response['notes']
        note_targets = [c for c in contacts if c['id'] in qualifying]
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(notes, note_targets))
        report['notes_contacts'] = len(note_targets)
        matrix, stats = build_records(contacts, history, live, fields)
        report.update(stats)
        if stats['dealmachine_rows'] != args.expected_imported or stats['historical_selected'] != args.expected_historical:
            raise MasterError('Source count differs from approved two-source inventory; review audit')
        report.update(synchronize(transport, matrix, args.mode, before=before))
        code = 0
    except Exception as exc:
        report.update(status='failed', verified=False, error_type=type(exc).__name__)
        # Even exception class messages from an injected/third-party adapter are
        # never logged. Constant errors from our own class are safe.
        if type(exc) is MasterError:
            report['error'] = str(exc)
    try:
        destination = Path(args.summary)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(compact(report) + '\n', encoding='utf-8')
    except Exception:
        log('Sanitized report write failed; no success claimed.')
        return 1
    log(compact(report))
    return code


if __name__ == '__main__':
    raise SystemExit(main())