"""Collect public county results through a normal local Edge window.

Uses native Windows accessibility. Never reads login cookies/passwords, launches
an automated browser, completes an order, or interacts with verification pages.
The caller must leave the selected county tab open throughout collection.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlparse


def certified_date_from_texts(texts):
    """Return the unique exact certified-through footer as an ISO date; never guess."""
    dates = set()
    for text in texts:
        if not isinstance(text, str):
            raise BrowserStateError('Invalid county certified-through text')
        if not text.startswith('Certified through'):
            continue
        match = re.fullmatch(r'Certified through ([0-9]{1,2}/[0-9]{1,2}/[0-9]{4})', text)
        if not match:
            raise BrowserStateError('Invalid county certified-through date')
        try:
            dates.add(datetime.strptime(match.group(1), '%m/%d/%Y').date().isoformat())
        except ValueError:
            raise BrowserStateError('Invalid county certified-through date') from None
    if len(dates) != 1:
        raise BrowserStateError('Missing or conflicting county certified-through dates')
    return dates.pop()


def _check_public_access(texts):
    denied = (r'(?:sign\s*in|log\s*in)\s+(?:to\s+(?:view|access|search)|(?:is\s+)?required)'
              r'|must\s+be\s+signed\s+in|performing security verification'
              r'|verify you are (?:a human|not a bot)|access denied')
    if any(re.search(denied, text, re.I) for text in texts):
        raise BrowserStateError('County access or verification blocks collection; no login or bypass attempted')


def search_input_matches(name, actual, expected):
    if name == 'Search Term':
        return actual == expected
    if not isinstance(actual, str) or not re.fullmatch(r'[0-9]{1,2}/[0-9]{1,2}/[0-9]{4}', actual):
        return False
    try:
        return datetime.strptime(actual, '%m/%d/%Y').date() == datetime.strptime(expected, '%m/%d/%Y').date()
    except ValueError:
        return False


def date_entry_order(current_start, new_end):
    start_first = ('Starting Recorded Date', 'Ending Recorded Date')
    if current_start:
        if not re.fullmatch(r'[0-9]{1,2}/[0-9]{1,2}/[0-9]{4}', current_start):
            raise BrowserStateError('Current date input is invalid')
        try:
            old_start = datetime.strptime(current_start, '%m/%d/%Y').date()
        except ValueError:
            raise BrowserStateError('Current date input is invalid') from None
        if new_end < old_start:
            return start_first
    return tuple(reversed(start_first))


def cached_table_rows(table):
    """Read one complete native accessibility cache without per-cell RPCs."""
    rows = []
    pending = [table]
    while pending:
        element = pending.pop()
        array = element.GetCachedChildren()
        children = [array.GetElement(i) for i in range(array.Length)] if array else []
        pending.extend(reversed(children))
        if element.CachedControlType == 50029:
            cells = [child for child in children if child.CachedControlType == 50029]
            if len(cells) >= 12:
                rows.append([cell.CachedName for cell in cells])
    return rows


def cached_document_data(document):
    nodes, pending = [], [document]
    while pending:
        node = pending.pop()
        nodes.append(node)
        array = node.GetCachedChildren()
        if array:
            pending.extend(reversed([array.GetElement(i) for i in range(array.Length)]))
    tables = [n for n in nodes if n.CachedControlType == 50026 and n.CachedName == 'Search results table for Land Records']
    if len(tables) > 1:
        raise BrowserStateError('Ambiguous county results table')
    return {
        'texts': [n.CachedName for n in nodes if n.CachedControlType == 50020],
        'rows': cached_table_rows(tables[0]) if tables else [],
        'controls': [{'type': 50000, 'name': n.CachedName, 'enabled': bool(n.CachedIsEnabled)}
                     for n in nodes if n.CachedControlType == 50000 and n.CachedName in ('next page', 'previous page')],
    }


class BrowserStateError(RuntimeError):
    """The selected window is not in a safe, usable county-search state."""


class ReadinessError(BrowserStateError):
    """Controlled readiness exhaustion, not an arbitrary browser exception."""

    def __init__(self, category):
        if category not in ('search_not_ready', 'date_readback_pending'):
            raise ValueError('Unknown readiness category')
        self.category = category
        super().__init__(category)


_STAGE = ContextVar('collector_stage', default='startup')


class ResultsDocumentPending(BrowserStateError):
    """The validated county /results location has not exposed its document yet."""


class EdgeCountyBrowser:
    CHILDREN, DESCENDANTS = 2, 4
    NAME, TYPE = 30005, 30003
    EDIT, BUTTON, HYPERLINK, TEXT = 50004, 50000, 50005, 50020
    GROUP, DATAITEM, DOCUMENT = 50026, 50029, 50030
    RESULTS_TITLE = 'Search Results - Bexar County, Texas County Clerk'
    SEARCH_TITLE = 'Official Record Search - Quick Search - Bexar County, Texas County Clerk'
    SEARCH_LOCATIONS = ('https://bexar.tx.publicsearch.us', 'https://bexar.tx.publicsearch.us/')

    def __init__(self, window_handle: int):
        if sys.platform != 'win32' or window_handle <= 0:
            raise BrowserStateError('A normal Edge window on Windows is required')
        import comtypes.client
        self.client = comtypes.client
        self.com_errors = (comtypes.COMError,)
        self.types = self.client.GetModule('UIAutomationCore.dll')
        self.ui = self.client.CreateObject('{FF48DBA4-60EF-4201-AA87-54103EEF594E}',
                                          interface=self.types.IUIAutomation)
        self.hwnd = window_handle
        self.owned_window = False

    @staticmethod
    def _items(array):
        return [array.GetElement(i) for i in range(array.Length)]

    def _find(self, parent, name, role):
        condition = self.ui.CreateAndCondition(self.ui.CreatePropertyCondition(self.NAME, name),
                                               self.ui.CreatePropertyCondition(self.TYPE, role))
        return parent.FindFirst(self.DESCENDANTS, condition)

    def _all(self, parent, role):
        return self._items(parent.FindAll(self.DESCENDANTS, self.ui.CreatePropertyCondition(self.TYPE, role)))

    def _root(self):
        root = self.ui.ElementFromHandle(self.hwnd)
        if not root or root.CurrentClassName != 'Chrome_WidgetWin_1' or 'Edge' not in root.CurrentName:
            raise BrowserStateError('The selected Edge window is unavailable')
        address = self._find(root, 'Address and search bar', self.EDIT)
        if not address:
            raise BrowserStateError('Edge address bar is unavailable')
        pattern = address.GetCurrentPattern(10002)
        if not pattern:
            raise BrowserStateError('Cannot verify the current browser location')
        url = pattern.QueryInterface(self.types.IUIAutomationValuePattern).CurrentValue
        if not url.startswith(('https://', 'http://')):
            url = 'https://' + url
        parsed = urlparse(url)
        if parsed.scheme != 'https' or parsed.hostname != 'bexar.tx.publicsearch.us' or parsed.port not in (None, 443):
            raise BrowserStateError('County tab changed; collection stopped without further input')
        return root, url

    def _auth(self, doc):
        # A generic Sign In header is ordinary public/guest access, not a denial.
        # Never log in or proceed through an explicit access/verification gate.
        _check_public_access(element.CurrentName for element in self._all(doc, self.TEXT))
        if not any(self._find(doc, name, role) for name in ('Sign Out', 'Sign In')
                   for role in (self.HYPERLINK, self.BUTTON)):
            raise BrowserStateError('Normal public-search header is unavailable; no login attempted')

    def _invoke(self, doc, name, role=BUTTON):
        element = self._find(doc, name, role)
        if not element or not element.CurrentIsEnabled:
            raise BrowserStateError('The required public-search control is unavailable')
        pattern = element.GetCurrentPattern(10000)
        if not pattern:
            raise BrowserStateError('This public-search control does not support native accessibility')
        pattern.QueryInterface(self.types.IUIAutomationInvokePattern).Invoke()

    def _wait_document(self, title, timeout=30, observe_focus=None):
        deadline = time.monotonic() + timeout
        normal_search_root = False
        while time.monotonic() < deadline:
            if observe_focus:
                observe_focus()
            root, location = self._root()
            _check_public_access(element.CurrentName for element in self._all(root, self.TEXT))
            doc = self._find(root, title, self.DOCUMENT)
            normal_search_root = location in self.SEARCH_LOCATIONS
            if not normal_search_root:
                # Editing existing criteria can leave the authenticated results
                # document visible briefly. Wait reads only, not another click.
                results = self._find(root, self.RESULTS_TITLE, self.DOCUMENT)
                if urlparse(location).path != '/results' or not results or doc:
                    raise BrowserStateError('Expected the normal county Quick Search location')
                self._auth(results)
            if doc:
                self._auth(doc)
                if observe_focus:
                    observe_focus()
                return doc
            # Waiting only; no interaction with a login/verification screen.
            time.sleep(0.5)
        if normal_search_root and getattr(self, 'owned_window', False) and title == self.SEARCH_TITLE:
            raise ReadinessError('search_not_ready')
        raise BrowserStateError('County search did not become ready')

    def search(self, start_date: str, end_date: str):
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
        if start > end:
            raise ValueError('Invalid date window')
        root, _ = self._root()
        results = self._find(root, self.RESULTS_TITLE, self.DOCUMENT)
        if results:
            self._auth(results)
            self._invoke(results, 'Edit search criteria', self.HYPERLINK)
        doc = self._wait_document(self.SEARCH_TITLE)
        doc, current = self._read_search_values({'Starting Recorded Date': ''})
        expected = {'Search Term': '', 'Starting Recorded Date': start.strftime('%m/%d/%Y'),
                    'Ending Recorded Date': end.strftime('%m/%d/%Y')}
        # The portal constrains start <= end. Change the safe bound first, then
        # let its controlled component settle before changing the other bound.
        order = ('Search Term',) + date_entry_order(current['Starting Recorded Date'], end)
        for name in order:
            value = expected[name]
            element = self._find(doc, name, self.EDIT)
            if not element:
                raise BrowserStateError('Bounded-search input is unavailable')
            pattern = element.GetCurrentPattern(10002)
            if not pattern:
                raise BrowserStateError('Bounded-search input cannot be set through accessibility')
            pattern.QueryInterface(self.types.IUIAutomationValuePattern).SetValue(value)
            doc = self._wait_search_values({name: value})
        # Controlled date fields settle asynchronously after accessibility input.
        # Wait for a semantic read-back; never type again or submit stale dates.
        doc = self._wait_search_values(expected)
        root, search_location = self._root()
        if search_location not in self.SEARCH_LOCATIONS:
            raise BrowserStateError('Expected the normal county Quick Search location')
        doc = self._find(root, self.SEARCH_TITLE, self.DOCUMENT)
        if not doc:
            raise BrowserStateError('County search changed before submission')
        self._auth(doc)
        self._invoke(doc, 'Search')
        self._wait_snapshot(search_location=search_location)

    def _read_search_values(self, expected):
        root, location = self._root()
        if location not in self.SEARCH_LOCATIONS:
            raise BrowserStateError('Expected the normal county Quick Search location')
        doc = self._find(root, self.SEARCH_TITLE, self.DOCUMENT)
        if not doc:
            raise BrowserStateError('County search changed before date verification')
        self._auth(doc)
        values = {}
        for name in expected:
            element = self._find(doc, name, self.EDIT)
            if not element:
                raise BrowserStateError('A bounded-search input disappeared')
            values[name] = element.GetCurrentPattern(10002).QueryInterface(self.types.IUIAutomationValuePattern).CurrentValue
        return doc, values

    def _wait_search_values(self, expected, timeout=5):
        deadline = time.monotonic() + timeout
        last_read_verified = False
        while time.monotonic() < deadline:
            try:
                doc, values = self._read_search_values(expected)
                last_read_verified = True
                if all(search_input_matches(name, values.get(name), value) for name, value in expected.items()):
                    return doc
            except self.com_errors:
                last_read_verified = False
            time.sleep(0.1)
        if last_read_verified and getattr(self, 'owned_window', False):
            raise ReadinessError('date_readback_pending')
        raise BrowserStateError('Date/search input read-back failed; search not submitted')

    def latest_published_date(self):
        """Read the certified-through date from the normal Quick Search document."""
        root, _ = self._root()
        results = self._find(root, self.RESULTS_TITLE, self.DOCUMENT)
        if results:
            self._auth(results)
            self._invoke(results, 'Edit search criteria', self.HYPERLINK)
        doc = self._wait_document(self.SEARCH_TITLE)
        self._auth(doc)
        return certified_date_from_texts(self._cached_document(doc)['texts'])

    def _cached_document(self, doc):
        cache = self.ui.CreateCacheRequest()
        cache.TreeScope = 7
        for property_id in (self.NAME, self.TYPE, 30010):
            cache.AddProperty(property_id)
        data = cached_document_data(doc.BuildUpdatedCache(cache))
        _check_public_access(data['texts'])
        return data

    def snapshot(self):
        root, url = self._root()
        if urlparse(url).path != '/results':
            raise BrowserStateError('Expected the bounded county results page')
        doc = self._find(root, self.RESULTS_TITLE, self.DOCUMENT)
        if not doc:
            # The URL can advance before the normal results document is exposed.
            # Inspect visible denial evidence first; only this missing-document
            # state is retryable, never a missing header on a completed document.
            _check_public_access(element.CurrentName for element in self._all(root, self.TEXT))
            raise ResultsDocumentPending('County results document is not ready')
        self._auth(doc)
        return {'url': url, **self._cached_document(doc)}

    def _wait_snapshot(self, previous_first=None, timeout=30, *, search_location=None):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                # Retry transient COM reads, but reject a switched tab or a
                # verification page immediately without another input attempt.
                location = self._root()
                if search_location is not None:
                    root, url = location
                    if search_location in self.SEARCH_LOCATIONS and url in self.SEARCH_LOCATIONS:
                        # Only Search may still expose its previously validated
                        # Quick Search root alias. Poll reads, not a second Invoke.
                        _check_public_access(element.CurrentName for element in self._all(root, self.TEXT))
                        doc = self._find(root, self.SEARCH_TITLE, self.DOCUMENT)
                        if doc:
                            self._auth(doc)
                        time.sleep(0.5)
                        continue
                    if urlparse(url).path != '/results':
                        raise BrowserStateError('Expected the bounded county results page')
                    # Once results navigation starts, returning to Quick Search
                    # is unexpected, just as it is during pagination.
                    search_location = None
                page = self.snapshot()
                firsts = {int(m.group(1)) for text in page['texts']
                          if (m := re.match(r'^(\d+)-\d+ of [\d,]+ results', text))}
                if page['rows'] and len(firsts) == 1 and (previous_first is None or next(iter(firsts)) != previous_first):
                    return page
                if not page['rows'] and any(re.fullmatch(r'0 results(?: for.*)?|No results found', t, re.I)
                                            for t in page['texts']):
                    return page
            except (ResultsDocumentPending,) + self.com_errors:
                # A page refresh can invalidate native accessibility objects.
                # Its expected document can also appear after the URL updates.
                # Retry only reads; never issue a second navigation click.
                pass
            time.sleep(0.5)
        raise BrowserStateError('County results did not finish loading or pagination did not advance')

    def next_page(self):
        page = self.snapshot()
        firsts = {int(m.group(1)) for text in page['texts']
                  if (m := re.match(r'^(\d+)-\d+ of [\d,]+ results', text))}
        if len(firsts) != 1:
            raise BrowserStateError('Cannot verify pagination position')
        root, _ = self._root()
        doc = self._find(root, self.RESULTS_TITLE, self.DOCUMENT)
        self._auth(doc)
        self._invoke(doc, 'next page')
        self._wait_snapshot(previous_first=next(iter(firsts)))


@contextmanager
def temporary_window_activation(ui, hwnd, user32):
    """Activate only a newly created owned window; preserve subsequent user focus."""
    previous = user32.GetForegroundWindow()
    try:
        ui.ElementFromHandle(hwnd).SetFocus()
        yield
    finally:
        if previous and user32.GetForegroundWindow() == hwnd and user32.IsWindow(previous):
            user32.SetForegroundWindow(previous)


def new_county_window(before_handles, windows):
    candidates = [hwnd for hwnd, title in windows.items()
                  if hwnd not in before_handles and 'Bexar County' in title and 'Edge' in title]
    if len(candidates) > 1:
        raise BrowserStateError('More than one new county window appeared; no window selected')
    return candidates[0] if candidates else None


class _LaunchFocus:
    """Sample focus through startup without UIA calls on the observer thread.

    Sampling is conservative, not a complete OS event history: switches shorter
    than 50 ms can be missed. Never bypass Windows foreground restrictions.
    """

    def __init__(self, user32):
        import threading
        self.user32, self.hwnd = user32, None
        self.history = []
        self.lock, self.stop = threading.Lock(), threading.Event()
        self.observe()  # Capture before Popen, including Edge autoactivation.
        self.thread = threading.Thread(target=self._sample, daemon=True)

    def observe(self):
        with self.lock:
            foreground = self.user32.GetForegroundWindow()
            if not self.history or foreground != self.history[-1]:
                self.history.append(foreground)

    def _sample(self):
        while not self.stop.wait(0.05):
            self.observe()

    def __enter__(self):
        self.thread.start()
        return self

    def activate_if_unchanged(self, ui):
        self.observe()
        with self.lock:
            changed = any(hwnd != self.hwnd for hwnd in self.history[1:])
        if not changed:
            ui.ElementFromHandle(self.hwnd).SetFocus()
            self.observe()

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join()
        self.observe()
        with self.lock:
            previous = next((h for h in reversed(self.history) if h and h != self.hwnd), None)
        if (self.hwnd and previous and self.user32.IsWindow(previous)
                and self.user32.GetForegroundWindow() == self.hwnd):
            self.user32.SetForegroundWindow(previous)


def _foreground_api():
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    for function in (user32.IsWindow, user32.SetForegroundWindow):
        function.argtypes = [wintypes.HWND]
        function.restype = wintypes.BOOL
    return user32


def open_signed_in_edge(allow_window_activation=False):
    """Open a normal dedicated Edge window using its existing local profile."""
    if sys.platform != 'win32':
        raise BrowserStateError('Local browser collection requires Windows')
    import subprocess
    import winreg
    import comtypes.client
    executable = None
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe') as key:
                candidate = Path(winreg.QueryValueEx(key, '')[0])
                if candidate.is_file():
                    executable = candidate
                    break
        except FileNotFoundError:
            continue
    if executable is None:
        raise BrowserStateError('The installed Edge application could not be discovered')
    types = comtypes.client.GetModule('UIAutomationCore.dll')
    ui = comtypes.client.CreateObject('{FF48DBA4-60EF-4201-AA87-54103EEF594E}', interface=types.IUIAutomation)
    condition = ui.CreatePropertyCondition(30012, 'Chrome_WidgetWin_1')

    def windows():
        result = {}
        array = ui.GetRootElement().FindAll(2, condition)
        for i in range(array.Length):
            try:
                element = array.GetElement(i)
                if 'Edge' in element.CurrentName:
                    result[int(element.CurrentNativeWindowHandle)] = element.CurrentName
            except comtypes.COMError:
                continue
        return result

    before = set(windows())
    # Standard browser launch only: no automation/stealth flags or copied profile.
    with _LaunchFocus(_foreground_api()) as focus:
        subprocess.Popen([str(executable), '--new-window', 'https://bexar.tx.publicsearch.us/'],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        focus.observe()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            focus.observe()
            hwnd = new_county_window(before, windows())
            focus.observe()
            if hwnd:
                focus.hwnd = hwnd
                browser = EdgeCountyBrowser(hwnd)
                browser.owned_window = True
                if allow_window_activation:
                    focus.activate_if_unchanged(ui)
                browser._wait_document(browser.SEARCH_TITLE, observe_focus=focus.observe)
                return browser
            time.sleep(0.5)
        raise BrowserStateError('A county collection window did not become available')


def _source_loader():
    try:
        from scraper.local_source_handoff import load_local_source
    except ModuleNotFoundError:
        from local_source_handoff import load_local_source
    return load_local_source


def save_window_checkpoint(directory, window, now_utc=None):
    import hashlib
    now = now_utc or datetime.now(timezone.utc)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{window['start_date']}_{window['end_date']}.json"
    payload = {'source_schema': 1, 'collection_method': 'windows-browser-uia', 'source_complete': True,
               'start_date': window['start_date'], 'end_date': window['end_date'],
               'captured_at': now.isoformat(), 'source_total': window['source_total'],
               'windows': [{k: v for k, v in window.items() if k != 'records'}], 'records': window['records']}
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    digest = hashlib.sha256(body).hexdigest()
    temporary = path.with_suffix('.partial')
    temporary.write_bytes(body)
    _source_loader()(temporary, digest, window['start_date'], window['end_date'], now_utc=now)
    temporary.replace(path)
    checksum = path.with_suffix('.sha256')
    checksum_tmp = checksum.with_suffix('.sha256.partial')
    checksum_tmp.write_text(digest, encoding='ascii')
    checksum_tmp.replace(checksum)
    return path


def load_window_checkpoint(directory, start_date, end_date, now_utc=None, include_capture_time=False):
    import hashlib
    path = Path(directory) / f'{start_date}_{end_date}.json'
    checksum = path.with_suffix('.sha256')
    if not path.is_file() or not checksum.is_file():
        return None
    digest = checksum.read_text(encoding='ascii')
    records = _source_loader()(path, digest, start_date, end_date, now_utc=now_utc)
    body = path.read_bytes()
    if hashlib.sha256(body).hexdigest() != digest:
        raise ValueError('Checkpoint changed while being read')
    source = json.loads(body)
    window = {**source['windows'][0], 'records': records}
    captured = datetime.fromisoformat(source['captured_at'].replace('Z', '+00:00'))
    return (window, captured) if include_capture_time else window


class _CollectorParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError('Invalid collector arguments')


def _collect_main():
    parser = _CollectorParser(description=__doc__)
    parser.add_argument('--window-handle', type=int, help='Use an existing county window; otherwise open a dedicated normal Edge window')
    parser.add_argument('--activate-window', action='store_true', help='Allow brief activation of a newly created collector window for initial rendering')
    parser.add_argument('--start-date', help='Explicit inclusive start date (strict YYYY-MM-DD); requires --end-date')
    parser.add_argument('--end-date', help='Explicit inclusive available end date (strict YYYY-MM-DD); requires --start-date')
    parser.add_argument('--latest-published', action='store_true',
                        help='Read the county Certified through footer; never assume the current UTC date')
    parser.add_argument('--lookback-days', type=int, default=7,
                        help='Latest-published mode: subtract 1..90 days from available end (default 7, 8 inclusive dates)')
    parser.add_argument('--checkpoint-dir', type=Path, help='Optional working cache of complete, checksum-verified windows; never published as a partial source')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.window_handle is not None and args.window_handle <= 0:
        parser.error('--window-handle must be positive')
    if args.latest_published:
        if args.start_date is not None or args.end_date is not None:
            parser.error('--latest-published cannot be combined with explicit start/end dates')
    elif args.start_date is None or args.end_date is None:
        parser.error('Provide both --start-date and --end-date, or --latest-published')
    if not 1 <= args.lookback_days <= 90:
        parser.error('--lookback-days must be between 1 and 90')
    if not args.latest_published:
        if any(not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value)
               for value in (args.start_date, args.end_date)):
            raise ValueError('Explicit dates must be strict YYYY-MM-DD')
        start, end = date.fromisoformat(args.start_date), date.fromisoformat(args.end_date)
        if start > end or (end - start).days > 90:
            raise ValueError('Expected ordered date bounds with at most a 90-day lookback')
    try:
        from scraper.local_county_source import collect_window
    except ModuleNotFoundError:
        from local_county_source import collect_window
    browser = (EdgeCountyBrowser(args.window_handle) if args.window_handle is not None
               else open_signed_in_edge(args.activate_window))
    if args.latest_published:
        _STAGE.set('certification')
        try:
            from scraper.local_source_bounds import resolve_local_source_bounds
        except ModuleNotFoundError:
            from local_source_bounds import resolve_local_source_bounds
        start_iso, end_iso = resolve_local_source_bounds(browser.latest_published_date(), args.lookback_days,
                                                        now_utc=datetime.now(timezone.utc))
        start, end = date.fromisoformat(start_iso), date.fromisoformat(end_iso)
    start_iso, end_iso = start.isoformat(), end.isoformat()
    print(json.dumps({'collector_window_handle': browser.hwnd}), flush=True)
    windows, capture_times = [], []
    cursor = start
    while cursor <= end:
        window_end = min(cursor + timedelta(days=6), end)
        cached = load_window_checkpoint(args.checkpoint_dir, cursor.isoformat(), window_end.isoformat(),
                                        include_capture_time=True) if args.checkpoint_dir else None
        resumed = cached is not None
        if cached is None:
            _STAGE.set('search')
            browser.search(cursor.isoformat(), window_end.isoformat())
            _STAGE.set('pagination')
            result = collect_window(browser, cursor.isoformat(), window_end.isoformat())
            _STAGE.set('finalization')
            captured = datetime.now(timezone.utc)
            if args.checkpoint_dir:
                save_window_checkpoint(args.checkpoint_dir, result, now_utc=captured)
        else:
            result, captured = cached
        windows.append(result)
        capture_times.append(captured)
        print(json.dumps({'window': f'{cursor}/{window_end}', 'source_total': result['source_total'],
                          'pages': result['pages'], 'complete': result['source_complete'], 'resumed': resumed}), flush=True)
        cursor = window_end + timedelta(days=1)
    _STAGE.set('finalization')
    records = [record for window in windows for record in window['records']]
    if len({r['source_record_id'] for r in records}) != len(records):
        raise BrowserStateError('Duplicate source identities across windows; export refused')
    payload = {'source_schema': 1, 'collection_method': 'windows-browser-uia', 'source_complete': True,
               'start_date': start_iso, 'end_date': end_iso,
               'captured_at': min(capture_times).isoformat(), 'source_total': len(records),
               'windows': [{k: v for k, v in w.items() if k != 'records'} for w in windows], 'records': records}
    # Do not write any accepted output until every requested window is verified.
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(args.output.suffix + '.partial')
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    import hashlib
    digest = hashlib.sha256(temporary.read_bytes()).hexdigest()
    _source_loader()(temporary, digest, start_iso, end_iso, now_utc=datetime.now(timezone.utc))
    temporary.replace(args.output)
    print(json.dumps({'source_complete': True, 'source_total': len(records), 'windows': len(windows)}))


def main():
    token = _STAGE.set('startup')
    try:
        _collect_main()
        return 0
    except Exception as exc:
        category = exc.category if type(exc) is ReadinessError else 'unknown'
        print('COUNTY_COLLECTOR_FAILURE ' + json.dumps(dict(
            version=1, category=category, stage=_STAGE.get(),
            retryable=type(exc) is ReadinessError)), file=sys.stderr, flush=True)
        return 1
    finally:
        _STAGE.reset(token)


if __name__ == '__main__':
    raise SystemExit(main())
