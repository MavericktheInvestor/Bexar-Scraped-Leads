import unittest
from scraper import local_edge_collector as native


class Nodes:
    def __init__(self, nodes):
        self.nodes = nodes
        self.Length = len(nodes)

    def GetElement(self, index):
        return self.nodes[index]


class Node:
    def __init__(self, name='', role=50029, children=()):
        self.CachedName = name
        self.CachedControlType = role
        self.children = list(children)

    def GetCachedChildren(self):
        return Nodes(self.children) if self.children else None


class NativeCacheTests(unittest.TestCase):
    def test_terminal_failure_marker_is_controlled_and_never_contains_exception_text(self):
        import contextlib
        import io
        import json
        from unittest.mock import patch
        self.assertTrue(hasattr(native, '_collect_main'))
        for error, category, retryable in (
                (native.ReadinessError('search_not_ready'), 'search_not_ready', True),
                (native.BrowserStateError('Access denied SECRET PERSON https://private.invalid'), 'unknown', False),
                (ValueError('SECRET ROW'), 'unknown', False)):
            err = io.StringIO()
            with patch.object(native, '_collect_main', side_effect=error), contextlib.redirect_stderr(err):
                self.assertEqual(native.main(), 1)
            marker = json.loads(err.getvalue().removeprefix('COUNTY_COLLECTOR_FAILURE '))
            self.assertEqual(marker, dict(version=1, category=category, stage='startup', retryable=retryable))
            self.assertNotIn('SECRET', err.getvalue())

    def test_terminal_marker_tracks_each_real_collection_stage_without_raw_errors(self):
        import contextlib
        import io
        import json
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone
        from unittest.mock import Mock, patch
        from scraper import local_county_source
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
        for stage in ('startup', 'certification', 'search', 'pagination', 'finalization'):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as tmp:
                browser = Mock(hwnd=123)
                browser.latest_published_date.return_value = '2026-11-30'
                error = ValueError('SECRET ROW https://private.invalid')
                if stage == 'certification':
                    browser.latest_published_date.side_effect = error
                if stage == 'search':
                    browser.search.side_effect = error
                def collect(browser, start, end):
                    if stage == 'pagination':
                        raise error
                    return dict(start_date=start, end_date=end, source_total=0, pages=1,
                                source_complete=True, records=[])
                out, err = io.StringIO(), io.StringIO()
                with patch.object(native.sys, 'argv', ['collector', '--latest-published', '--output', str(Path(tmp) / 'source.json')]), \
                        patch.object(native, 'datetime', Clock), \
                        patch.object(native, 'open_signed_in_edge', side_effect=error if stage == 'startup' else None, return_value=browser), \
                        patch.object(local_county_source, 'collect_window', side_effect=collect), \
                        patch.object(native, '_source_loader', side_effect=error), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(native.main(), 1)
                marker = json.loads(err.getvalue().removeprefix('COUNTY_COLLECTOR_FAILURE '))
                self.assertEqual(marker, dict(version=1, category='unknown', stage=stage, retryable=False))
                self.assertNotIn('SECRET', err.getvalue())
                self.assertFalse((Path(tmp) / 'source.json').exists())

    def test_search_readiness_timeout_requires_owned_normal_route_and_checks_denial(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        for owned, url, text, retryable in (
                (True, native.EdgeCountyBrowser.SEARCH_LOCATIONS[0], '', True),
                (False, native.EdgeCountyBrowser.SEARCH_LOCATIONS[0], '', False),
                (True, 'https://bexar.tx.publicsearch.us/other', '', False),
                (True, native.EdgeCountyBrowser.SEARCH_LOCATIONS[0], 'Access denied', False)):
            with self.subTest(owned=owned, url=url, text=text):
                browser = native.EdgeCountyBrowser.__new__(native.EdgeCountyBrowser)
                browser.owned_window = owned
                browser._root = Mock(return_value=(object(), url))
                browser._find = Mock(return_value=None)
                browser._all = Mock(return_value=[SimpleNamespace(CurrentName=text)])
                with patch.object(native.time, 'monotonic', side_effect=[0, 0, 31]), patch.object(native.time, 'sleep'):
                    with self.assertRaises(native.BrowserStateError) as failure:
                        browser._wait_document(browser.SEARCH_TITLE)
                self.assertEqual(isinstance(failure.exception, native.ReadinessError), retryable)

    def test_wait_document_can_observe_authenticated_results_before_quick_search_arrives(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        browser = native.EdgeCountyBrowser.__new__(native.EdgeCountyBrowser)
        browser.owned_window = True
        root, doc = object(), object()
        browser._root = Mock(side_effect=[(root, 'https://bexar.tx.publicsearch.us/results'),
                                         (root, browser.SEARCH_LOCATIONS[0])])
        browser._all = Mock(return_value=[])
        browser._find = Mock(side_effect=[None, doc, doc])
        browser._auth = Mock()
        with patch.object(native.time, 'monotonic', side_effect=[0, 0, 1]), patch.object(native.time, 'sleep'):
            self.assertIs(browser._wait_document(browser.SEARCH_TITLE), doc)
        self.assertEqual(browser._auth.call_count, 2)

    def test_search_readiness_without_any_verified_root_is_not_retryable(self):
        from unittest.mock import Mock, patch
        browser = native.EdgeCountyBrowser.__new__(native.EdgeCountyBrowser)
        browser.owned_window = True
        browser._root = Mock()
        with patch.object(native.time, 'monotonic', side_effect=[0, 31]):
            with self.assertRaises(native.BrowserStateError) as failure:
                browser._wait_document(browser.SEARCH_TITLE)
        self.assertNotIsInstance(failure.exception, native.ReadinessError)
        browser._root.assert_not_called()

    def test_date_readback_timeout_is_retryable_only_after_owned_normal_read(self):
        from unittest.mock import Mock, patch
        for owned, readable in ((True, True), (False, True), (True, False)):
            with self.subTest(owned=owned, readable=readable):
                browser = native.EdgeCountyBrowser.__new__(native.EdgeCountyBrowser)
                browser.owned_window = owned
                class COMFailure(Exception):
                    pass
                browser.com_errors = (COMFailure,)
                browser._read_search_values = Mock(return_value=(object(), {'Ending Recorded Date': '11/24/2026'}))
                if not readable:
                    browser._read_search_values.side_effect = COMFailure()
                with patch.object(native.time, 'monotonic', side_effect=[0, 0, 6]), patch.object(native.time, 'sleep'):
                    with self.assertRaises(native.BrowserStateError) as failure:
                        browser._wait_search_values({'Ending Recorded Date': '11/25/2026'})
                self.assertEqual(isinstance(failure.exception, native.ReadinessError), owned and readable)

    def test_normal_public_guest_or_signed_in_header_is_allowed_without_login(self):
        """NOT LIVE: ordinary guest header is not a login-required message."""
        from types import SimpleNamespace
        from unittest.mock import Mock
        for header in ('Sign In', 'Sign Out'):
            browser = native.EdgeCountyBrowser.__new__(native.EdgeCountyBrowser)
            browser._find = Mock(side_effect=lambda doc, name, role: object() if name == header else None)
            browser._all = Mock(return_value=[SimpleNamespace(CurrentName=header)])
            browser._invoke = Mock()
            try:
                browser._auth(object())
            except native.BrowserStateError:
                self.fail('Normal public Sign In or Sign Out header must be allowed without login')
            browser._invoke.assert_not_called()

    def test_missing_header_or_explicit_access_denial_stops_before_search_input(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        for header, text in ((None, ''), ('Sign In', 'Sign in to view results'),
                             ('Sign Out', 'Sign in to access records'), ('Sign In', 'Sign in to search'),
                             ('Sign In', 'You must be signed in'), ('Sign In', 'Login required'),
                             ('Sign In', 'Performing security verification'), ('Sign In', 'Access denied')):
            with self.subTest(header=header, text=text):
                browser = native.EdgeCountyBrowser.__new__(native.EdgeCountyBrowser)
                doc = object()
                browser._root = Mock(return_value=(object(), 'https://bexar.tx.publicsearch.us/results'))
                browser._find = Mock(side_effect=lambda parent, name, role:
                    doc if name == browser.RESULTS_TITLE or name == header else None)
                browser._all = Mock(return_value=[SimpleNamespace(CurrentName=text)])
                browser._invoke, browser._wait_document = Mock(), Mock()
                with self.assertRaises(native.BrowserStateError):
                    browser.search('2026-11-25', '2026-11-25')
                browser._invoke.assert_not_called()
                browser._wait_document.assert_not_called()

    def test_cached_table_preserves_full_row_order_and_text(self):
        self.assertTrue(hasattr(native, 'cached_table_rows'))
        header = [f'Header {i}' for i in range(15)]
        first = [f'First full cell {i}' for i in range(15)]
        second = [f'Second full cell {i}' for i in range(15)]
        table = Node(role=50026, children=[Node(role=50026, children=[
            Node(children=[Node(value) for value in row]) for row in (header, first, second)])])
        self.assertEqual(native.cached_table_rows(table), [header, first, second])

    def test_transient_accessibility_error_after_navigation_is_read_again_without_another_click(self):
        from unittest.mock import Mock, patch
        class TransientReadError(Exception):
            pass
        browser = native.EdgeCountyBrowser.__new__(native.EdgeCountyBrowser)
        browser.com_errors = (TransientReadError,)
        browser._root = Mock(return_value=(object(), 'https://bexar.tx.publicsearch.us/results'))
        expected = {'texts': ['51-100 of 809 results for'], 'rows': [['ready']]}
        browser.snapshot = Mock(side_effect=[TransientReadError(), expected])
        browser._invoke = Mock()
        with patch.object(native.time, 'sleep'):
            try:
                actual = browser._wait_snapshot(previous_first=1)
            except TransientReadError:
                self.fail('A transient UIA refresh must retry the read, not fail or click again')
        self.assertEqual(actual, expected)
        self.assertEqual(browser.snapshot.call_count, 2)
        browser._invoke.assert_not_called()

    def test_transient_root_read_after_next_retries_reads_without_reinvoking_navigation(self):
        """NOT LIVE: transient COM failure occurs in the outer root read."""
        from unittest.mock import Mock, patch
        class FakeCOMReadError(Exception):
            pass
        browser = native.EdgeCountyBrowser.__new__(native.EdgeCountyBrowser)
        browser.com_errors = (FakeCOMReadError,)
        root = (object(), 'https://bexar.tx.publicsearch.us/results')
        browser._root = Mock(side_effect=[root, FakeCOMReadError(), root])
        previous = {'texts': ['1-50 of 101 results'], 'rows': [['NOT LIVE previous']]}
        advanced = {'texts': ['51-100 of 101 results'], 'rows': [['NOT LIVE advanced']]}
        browser.snapshot = Mock(side_effect=[previous, advanced])
        browser._find, browser._auth, browser._invoke = Mock(), Mock(), Mock()
        with patch.object(native.time, 'sleep'):
            try:
                browser.next_page()
            except FakeCOMReadError:
                self.fail('Transient _root read after Next must retry reads, never navigate again')
        self.assertEqual(browser.snapshot.call_count, 2)
        browser._invoke.assert_called_once_with(browser._find.return_value, 'next page')
        self.assertEqual(browser._root.call_count, 3)

    def test_wait_snapshot_aborts_safety_and_programming_errors_without_retry(self):
        from unittest.mock import Mock, patch
        for error in (native.BrowserStateError('County tab changed'),
                      native.BrowserStateError('County verification blocks collection'), TypeError('NOT LIVE bug')):
            for location in ('_root', 'snapshot'):
                with self.subTest(error=type(error).__name__, location=location):
                    browser = native.EdgeCountyBrowser.__new__(native.EdgeCountyBrowser)
                    browser.com_errors = ()
                    browser._root, browser.snapshot, browser._invoke = Mock(), Mock(), Mock()
                    getattr(browser, location).side_effect = error
                    with patch.object(native.time, 'sleep') as sleep, \
                            patch.object(native.time, 'monotonic', side_effect=[0, 0, 31]), self.assertRaises(type(error)):
                        browser._wait_snapshot()
                    getattr(browser, location).assert_called_once()
                    sleep.assert_not_called()
                    browser._invoke.assert_not_called()

    def test_transient_root_read_retry_is_deadline_bounded(self):
        from unittest.mock import Mock, patch
        class FakeCOMReadError(Exception):
            pass
        browser = native.EdgeCountyBrowser.__new__(native.EdgeCountyBrowser)
        browser.com_errors = (FakeCOMReadError,)
        browser._root = Mock(side_effect=FakeCOMReadError())
        browser.snapshot, browser._invoke = Mock(), Mock()
        with patch.object(native.time, 'monotonic', side_effect=[0, 0, 1]), patch.object(native.time, 'sleep'):
            with self.assertRaisesRegex(native.BrowserStateError, 'did not finish'):
                browser._wait_snapshot(timeout=1)
        browser._root.assert_called_once()
        browser.snapshot.assert_not_called()
        browser._invoke.assert_not_called()

    def test_browser_date_readback_accepts_equivalent_calendar_format_not_changed_dates(self):
        self.assertTrue(hasattr(native, 'search_input_matches'))
        self.assertTrue(native.search_input_matches('Ending Recorded Date', '9/1/2026', '09/01/2026'))
        self.assertTrue(native.search_input_matches('Starting Recorded Date', '08/26/2026', '08/26/2026'))
        for actual in ('9/2/2026', '09/31/2026', ' 9/1/2026', '9/1/2026extra'):
            self.assertFalse(native.search_input_matches('Ending Recorded Date', actual, '09/01/2026'))
        self.assertFalse(native.search_input_matches('Search Term', 'anything', ''))

    def test_new_collection_window_must_be_new_and_unambiguous(self):
        self.assertTrue(hasattr(native, 'new_county_window'))
        before = {11, 12}
        candidates = {11: 'County old - Edge', 13: 'Official Record Search - Bexar County, Texas County Clerk - Edge'}
        self.assertEqual(native.new_county_window(before, candidates), 13)
        self.assertIsNone(native.new_county_window(before, {11: candidates[11]}))
        self.assertIsNone(native.new_county_window(before, {13: 'Other page - Edge'}))
        with self.assertRaises(native.BrowserStateError):
            native.new_county_window(before, {13: candidates[13], 14: candidates[13]})

    def test_owned_window_activation_restores_focus_without_overriding_user_switch(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        self.assertTrue(hasattr(native, 'temporary_window_activation'))
        for user_switched in (False, True):
            state = SimpleNamespace(foreground=10)
            user32 = SimpleNamespace(GetForegroundWindow=lambda: state.foreground,
                                     IsWindow=lambda _: True,
                                     SetForegroundWindow=Mock(side_effect=lambda h: setattr(state, 'foreground', h)))
            element = SimpleNamespace(SetFocus=lambda: setattr(state, 'foreground', 20))
            ui = SimpleNamespace(ElementFromHandle=lambda _: element)
            with native.temporary_window_activation(ui, 20, user32):
                self.assertEqual(state.foreground, 20)
                if user_switched:
                    state.foreground = 30
            self.assertEqual(state.foreground, 30 if user_switched else 10)
            self.assertEqual(user32.SetForegroundWindow.call_count, 0 if user_switched else 1)

    def test_date_inputs_wait_for_page_update_without_retyping_or_submitting(self):
        from unittest.mock import Mock, patch
        self.assertTrue(hasattr(native.EdgeCountyBrowser, '_wait_search_values'))
        browser = native.EdgeCountyBrowser.__new__(native.EdgeCountyBrowser)
        browser.com_errors = ()
        doc = object()
        wanted = {'Search Term': '', 'Starting Recorded Date': '09/02/2026', 'Ending Recorded Date': '09/08/2026'}
        old = {**wanted, 'Ending Recorded Date': '9/1/2026'}
        updated = {**wanted, 'Ending Recorded Date': '9/8/2026'}
        browser._read_search_values = Mock(side_effect=[(doc, old), (doc, updated)])
        browser._invoke = Mock()
        with patch.object(native.time, 'sleep'):
            self.assertIs(browser._wait_search_values(wanted), doc)
        self.assertEqual(browser._read_search_values.call_count, 2)
        browser._invoke.assert_not_called()

    def test_one_document_cache_contains_consistent_counter_rows_and_navigation(self):
        self.assertTrue(hasattr(native, 'cached_document_data'))
        counter = Node('1-1 of 1 results for', role=50020)
        table = Node('Search results table for Land Records', role=50026,
                     children=[Node(children=[Node(str(i)) for i in range(15)])])
        next_button = Node('next page', role=50000)
        next_button.CachedIsEnabled = False
        unrelated = Node('Complete Order', role=50000)
        unrelated.CachedIsEnabled = True
        doc = Node(role=50030, children=[counter, table, next_button, unrelated])
        data = native.cached_document_data(doc)
        self.assertEqual(data['texts'], ['1-1 of 1 results for'])
        self.assertEqual(data['rows'], [[str(i) for i in range(15)]])
        self.assertEqual(data['controls'], [{'type': 50000, 'name': 'next page', 'enabled': False}])

    def test_date_entry_order_respects_current_start_constraint(self):
        from datetime import date
        self.assertTrue(hasattr(native, 'date_entry_order'))
        start_first = ('Starting Recorded Date', 'Ending Recorded Date')
        end_first = tuple(reversed(start_first))
        self.assertEqual(native.date_entry_order('8/26/2026', date(2026, 9, 22)), end_first)
        self.assertEqual(native.date_entry_order('9/16/2026', date(2026, 9, 8)), start_first)
        self.assertEqual(native.date_entry_order('', date(2026, 9, 8)), end_first)
        with self.assertRaises(native.BrowserStateError):
            native.date_entry_order('not-a-date', date(2026, 9, 8))

    def test_verified_window_checkpoint_reloads_and_detects_modified_bytes(self):
        import tempfile
        from pathlib import Path
        from test_local_source_handoff import manifest, NOW
        self.assertTrue(hasattr(native, 'save_window_checkpoint'))
        source = manifest()
        window = {**source['windows'][0], 'records': source['records']}
        with tempfile.TemporaryDirectory() as directory:
            path = native.save_window_checkpoint(Path(directory), window, now_utc=NOW)
            self.assertEqual(native.load_window_checkpoint(Path(directory), window['start_date'], window['end_date'], now_utc=NOW), window)
            path.write_bytes(path.read_bytes().replace(b'Fixture', b'Changed'))
            with self.assertRaises(ValueError):
                native.load_window_checkpoint(Path(directory), window['start_date'], window['end_date'], now_utc=NOW)
            self.assertIsNone(native.load_window_checkpoint(Path(directory), '2026-11-01', '2026-11-07', now_utc=NOW))

    def test_cached_leaf_or_unrelated_controls_do_not_make_rows(self):
        self.assertTrue(hasattr(native, 'cached_table_rows'))
        self.assertEqual(native.cached_table_rows(Node(role=50026)), [])
        self.assertEqual(native.cached_table_rows(Node(role=50000, children=[Node(str(i)) for i in range(15)])), [])


class LoadingReadinessTests(unittest.TestCase):
    """NOT LIVE: real snapshot/wait logic over synthetic native UIA documents."""

    def browser(self, documents, root_texts=(), with_header=True):
        from types import SimpleNamespace
        from unittest.mock import Mock
        browser = native.EdgeCountyBrowser.__new__(native.EdgeCountyBrowser)
        browser.com_errors = ()
        root = object()
        browser._root = Mock(return_value=(root, 'https://bexar.tx.publicsearch.us/results'))
        browser.ui = Mock()
        browser.types = SimpleNamespace(IUIAutomationInvokePattern=object())
        next_button = Mock(CurrentIsEnabled=True)
        available = iter(documents)
        def find(parent, name, role):
            if name == browser.RESULTS_TITLE:
                return next(available)
            if name == 'Sign In' and with_header:
                return object()
            if name == 'next page':
                return next_button
            return None
        browser._find = Mock(side_effect=find)
        browser._all = Mock(side_effect=lambda parent, role:
            [SimpleNamespace(CurrentName=t) for t in root_texts] if parent is root else [])
        return browser, next_button.GetCurrentPattern.return_value.QueryInterface.return_value.Invoke

    def document(self, counter):
        from unittest.mock import Mock
        doc = Mock()
        doc.BuildUpdatedCache.return_value = Node(role=50030, children=[
            Node(counter, role=50020), Node('Search results table for Land Records', role=50026,
                children=[Node(children=[Node(f'NOT LIVE {i}') for i in range(12)])])])
        return doc

    def test_actual_snapshot_pending_document_then_ready_is_read_again_without_input(self):
        from unittest.mock import patch
        ready = self.document('1-50 of 798 results for "11/25/2026-11/25/2026"')
        browser, invoke = self.browser([None, ready])
        with patch.object(native.time, 'sleep') as sleep:
            try:
                page = browser._wait_snapshot()
            except native.BrowserStateError:
                self.fail('Validated /results with pending expected document must retry the read')
        self.assertTrue(page['rows'])
        self.assertEqual(page['texts'], ['1-50 of 798 results for "11/25/2026-11/25/2026"'])
        sleep.assert_called_once_with(0.5)
        invoke.assert_not_called()
        ready.BuildUpdatedCache.assert_called_once()

    def test_pagination_pending_document_keeps_exactly_one_native_invoke(self):
        from unittest.mock import patch
        old = self.document('1-50 of 798 results for NOT LIVE')
        advanced = self.document('51-100 of 798 results for NOT LIVE')
        browser, invoke = self.browser([old, old, None, advanced])
        with patch.object(native.time, 'sleep'):
            try:
                browser.next_page()
            except native.BrowserStateError:
                self.fail('Pending document after Next must retry reads without another Invoke')
        invoke.assert_called_once_with()
        old.BuildUpdatedCache.assert_called_once()
        advanced.BuildUpdatedCache.assert_called_once()

    def test_stably_missing_expected_document_times_out_without_input(self):
        from unittest.mock import patch
        browser, invoke = self.browser([None, None])
        with patch.object(native.time, 'monotonic', side_effect=[0, 0, 0.5, 1]), \
                patch.object(native.time, 'sleep') as sleep:
            with self.assertRaisesRegex(native.BrowserStateError, 'did not finish'):
                browser._wait_snapshot(timeout=1)
        self.assertEqual(browser._find.call_count, 2)
        self.assertEqual(sleep.call_count, 2)
        invoke.assert_not_called()

    def test_missing_document_checks_visible_security_or_login_denial_before_pending(self):
        from unittest.mock import patch
        for text in ('Performing security verification', 'Sign in to view records', 'Access denied'):
            with self.subTest(text=text):
                browser, invoke = self.browser([None], root_texts=[text])
                with patch.object(native.time, 'sleep') as sleep:
                    with self.assertRaisesRegex(native.BrowserStateError, 'blocks collection'):
                        browser._wait_snapshot()
                sleep.assert_not_called()
                invoke.assert_not_called()

    def test_completed_document_missing_public_header_is_not_pending_or_retried(self):
        from unittest.mock import patch
        doc = self.document('1-50 of 798 results for NOT LIVE')
        browser, invoke = self.browser([doc], with_header=False)
        with patch.object(native.time, 'sleep') as sleep:
            with self.assertRaisesRegex(native.BrowserStateError, 'header is unavailable'):
                browser._wait_snapshot()
        sleep.assert_not_called()
        doc.BuildUpdatedCache.assert_not_called()
        invoke.assert_not_called()


class SearchTransitionTests(unittest.TestCase):
    """NOT LIVE: exercise real search, Invoke, auth, snapshot and polling over fake UIA."""

    browser = LoadingReadinessTests.browser
    document = LoadingReadinessTests.document

    def search_browser(self, states, texts=(), header=True, initial_state='quick'):
        from types import SimpleNamespace
        from unittest.mock import Mock
        browser = native.EdgeCountyBrowser.__new__(native.EdgeCountyBrowser)
        browser.com_errors = ()
        browser.ui = Mock()
        browser.types = SimpleNamespace(IUIAutomationInvokePattern=object(), IUIAutomationValuePattern=object())
        root, search = object(), object()
        ready = self.document('1-50 of 798 results for NOT LIVE')
        state = {'submitted': False, 'current': initial_state, 'reads': 0}
        remaining = iter(states)
        values = {'Search Term': '', 'Starting Recorded Date': '', 'Ending Recorded Date': ''}
        def location():
            if state['submitted']:
                state['reads'] += 1
                state['current'] = next(remaining, state['current'])
            current = state['current']
            if isinstance(current, Exception):
                raise current
            url = ('https://bexar.tx.publicsearch.us/' if current == 'quick' else
                   'https://bexar.tx.publicsearch.us' if current == 'quick_no_slash' else
                   'https://bexar.tx.publicsearch.us/results' if current in ('pending', 'ready') else current)
            return root, url
        invoke = Mock(side_effect=lambda: state.update(submitted=True))
        button = Mock(CurrentIsEnabled=True)
        button.GetCurrentPattern.return_value.QueryInterface.return_value.Invoke = invoke
        def find(parent, name, role):
            if name == browser.SEARCH_TITLE:
                return search if state['current'] in ('quick', 'quick_no_slash') else None
            if name == browser.RESULTS_TITLE:
                return ready if state['current'] == 'ready' else None
            if name == 'Sign In':
                return object() if not state['submitted'] or header else None
            if name == 'Search':
                return button
            if name in values:
                element = Mock()
                pattern = element.GetCurrentPattern.return_value.QueryInterface.return_value
                pattern.CurrentValue = values[name]
                pattern.SetValue.side_effect = lambda value: values.update({name: value})
                return element
            return None
        browser._root = Mock(side_effect=location)
        browser._find = Mock(side_effect=find)
        browser._all = Mock(side_effect=lambda parent, role: [SimpleNamespace(CurrentName=t)
            for t in texts] if state['submitted'] else [])
        return browser, invoke, state

    def test_search_invokes_once_then_unchanged_quick_pending_document_and_ready(self):
        from unittest.mock import patch
        browser, invoke, state = self.search_browser(['quick', 'quick', 'pending', 'pending', 'ready', 'ready'])
        with patch.object(native.time, 'sleep'):
            browser.search('2026-11-25', '2026-11-25')
        invoke.assert_called_once_with()
        self.assertGreaterEqual(state['reads'], 5)

    def test_search_accepts_live_no_slash_root_with_one_invoke(self):
        """NOT LIVE: reproduce the exact root URL reported by the live Edge probe."""
        from unittest.mock import patch
        browser, invoke, state = self.search_browser(
            ['quick_no_slash', 'pending', 'pending', 'ready', 'ready'], initial_state='quick_no_slash')
        with patch.object(native.time, 'sleep'):
            browser.search('2026-11-25', '2026-11-25')
        invoke.assert_called_once_with()
        self.assertEqual(state['current'], 'ready')
        self.assertEqual(state['reads'], 5)

    def test_search_root_alias_changes_before_results_ready_keep_one_invoke(self):
        from unittest.mock import patch
        for initial, alias in (('quick', 'quick_no_slash'), ('quick_no_slash', 'quick')):
            with self.subTest(initial=initial):
                browser, invoke, state = self.search_browser(
                    [alias, initial, alias, 'pending', 'pending', 'ready', 'ready'], initial_state=initial)
                with patch.object(native.time, 'sleep') as sleep:
                    browser.search('2026-11-25', '2026-11-25')
                invoke.assert_called_once_with()
                self.assertEqual(state['current'], 'ready')
                self.assertEqual(state['reads'], 7)
                self.assertEqual(sleep.call_count, 4)

    def test_search_root_allowlist_rejects_nonliteral_variants_before_invoke(self):
        from unittest.mock import patch
        for url in ('https://bexar.tx.publicsearch.us?', 'https://bexar.tx.publicsearch.us/?q=1',
                    'https://bexar.tx.publicsearch.us#', 'https://bexar.tx.publicsearch.us/#fragment',
                    'https://bexar.tx.publicsearch.us:443/', 'https://bexar.tx.publicsearch.us:444/',
                    'http://bexar.tx.publicsearch.us/', 'https://other.example/',
                    'https://bexar.tx.publicsearch.us/login', 'https://bexar.tx.publicsearch.us//'):
            with self.subTest(url=url):
                browser, invoke, state = self.search_browser([])
                with patch.object(browser, '_root', return_value=(object(), url)), \
                        patch.object(native.time, 'sleep') as sleep:
                    with self.assertRaisesRegex(native.BrowserStateError, 'normal county Quick Search location'):
                        browser.search('2026-11-25', '2026-11-25')
                sleep.assert_not_called()
                invoke.assert_not_called()

    def test_search_quick_transition_has_bounded_timeout(self):
        from unittest.mock import patch
        browser, invoke, state = self.search_browser(['quick'])
        with patch.object(native.time, 'monotonic', side_effect=lambda: state.get('elapsed', 0)), \
                patch.object(native.time, 'sleep', side_effect=lambda _: state.update(elapsed=31)):
            with self.assertRaisesRegex(native.BrowserStateError, 'did not finish'):
                browser.search('2026-11-25', '2026-11-25')
        invoke.assert_called_once_with()
        self.assertGreater(state['reads'], 0)

    def test_search_transition_security_location_or_missing_header_is_immediately_fatal(self):
        from unittest.mock import patch
        cases = [('https://bexar.tx.publicsearch.us/login', (), True),
                 ('https://bexar.tx.publicsearch.us/?unexpected=1', (), True),
                 (native.BrowserStateError('County tab changed'), (), True),
                 (native.BrowserStateError('The selected Edge window is unavailable'), (), True),
                 ('quick', ('Performing security verification',), True),
                 ('quick', ('Login required',), True),
                 ('quick', ('Access denied',), True), ('quick', (), False),
                 ('quick_no_slash', ('Performing security verification',), True),
                 ('quick_no_slash', ('Login required',), True),
                 ('quick_no_slash', ('Access denied',), True), ('quick_no_slash', (), False),
                 ('https://bexar.tx.publicsearch.us#fragment', (), True),
                 ('https://bexar.tx.publicsearch.us:443/', (), True)]
        for location, texts, header in cases:
            with self.subTest(location=location, texts=texts, header=header):
                browser, invoke, state = self.search_browser([location], texts, header)
                with patch.object(native.time, 'sleep') as sleep:
                    with self.assertRaises(native.BrowserStateError):
                        browser.search('2026-11-25', '2026-11-25')
                sleep.assert_not_called()
                invoke.assert_called_once_with()
                self.assertEqual(state['reads'], 1)

    def test_pagination_quick_search_route_is_fatal_not_a_transition(self):
        from unittest.mock import patch
        browser, invoke = self.browser([self.document('1-50 of 798 results for NOT LIVE')] * 2)
        root = browser._root.return_value[0]
        browser._root.side_effect = [(root, 'https://bexar.tx.publicsearch.us/results')] * 2 + [
            (root, 'https://bexar.tx.publicsearch.us/')] * 2
        with patch.object(native.time, 'sleep') as sleep:
            with self.assertRaisesRegex(native.BrowserStateError, 'Expected the bounded'):
                browser.next_page()
        sleep.assert_not_called()
        invoke.assert_called_once_with()


class PublishedDateTests(unittest.TestCase):
    """NOT LIVE: synthetic cached labels; no UI or external access."""

    def test_certified_footer_extracts_one_unique_real_date_without_guessing(self):
        self.assertTrue(hasattr(native, 'certified_date_from_texts'))
        for texts, expected in ((['Sign In', 'Certified through 11/25/2026'], '2026-11-25'),
                                (['Certified through 1/2/2026'] * 2, '2026-01-02'),
                                (['Certified through 02/29/2024'], '2024-02-29')):
            self.assertEqual(native.certified_date_from_texts(texts), expected)
        for texts in ([], ['Sign In'], ['certified through 11/25/2026'],
                      ['Certified through 11/25/2026 extra'], ['prefix Certified through 11/25/2026'],
                      ['Certified through 2/29/2026'], ['Certified through 13/1/2026'],
                      ['Certified through 11/25/2026', 'Certified through 11/24/2026'],
                      ['Certified through 11/25/2026', 'Certified through not-a-date']):
            with self.subTest(texts=texts), self.assertRaises(native.BrowserStateError):
                native.certified_date_from_texts(texts)


    def test_latest_published_reads_quick_search_whole_document_cache(self):
        from unittest.mock import Mock
        self.assertTrue(hasattr(native.EdgeCountyBrowser, 'latest_published_date'))
        for on_results in (False, True):
            with self.subTest(on_results=on_results):
                browser = native.EdgeCountyBrowser.__new__(native.EdgeCountyBrowser)
                root, results, doc = object(), object(), Mock()
                browser._root = Mock(return_value=(root, 'https://bexar.tx.publicsearch.us/'))
                browser._find = Mock(return_value=results if on_results else None)
                browser._wait_document = Mock(return_value=doc)
                browser._auth, browser._invoke = Mock(), Mock()
                browser.ui = Mock()
                doc.BuildUpdatedCache.return_value = Node(role=50030, children=[
                    Node('Sign In', role=50020), Node('Certified through 11/25/2026', role=50020)])
                self.assertEqual(browser.latest_published_date(), '2026-11-25')
                browser._wait_document.assert_called_once_with(browser.SEARCH_TITLE)
                browser._auth.assert_called_with(doc)
                doc.BuildUpdatedCache.assert_called_once_with(browser.ui.CreateCacheRequest.return_value)
                self.assertEqual(browser.ui.CreateCacheRequest.return_value.TreeScope, 7)
                if on_results:
                    browser._invoke.assert_called_once_with(results, 'Edit search criteria', browser.HYPERLINK)
                else:
                    browser._invoke.assert_not_called()

    def test_latest_published_never_infers_today_or_proceeds_through_cached_denial(self):
        from unittest.mock import Mock
        self.assertTrue(hasattr(native.EdgeCountyBrowser, 'latest_published_date'))
        for texts in ([], ['Certified through 11/31/2026'],
                      ['Certified through 11/25/2026', 'Sign in to view records'],
                      ['Certified through 11/25/2026', 'Performing security verification']):
            with self.subTest(texts=texts):
                browser = native.EdgeCountyBrowser.__new__(native.EdgeCountyBrowser)
                browser._root = Mock(return_value=(object(), 'https://bexar.tx.publicsearch.us/'))
                browser._auth = Mock()
                browser._find, browser._invoke = Mock(return_value=None), Mock()
                doc = Mock()
                browser._wait_document, browser.ui = Mock(return_value=doc), Mock()
                doc.BuildUpdatedCache.return_value = Node(role=50030, children=[Node(t, role=50020) for t in texts])
                with self.assertRaises(native.BrowserStateError):
                    browser.latest_published_date()
                browser._invoke.assert_not_called()


class PublishedCLITests(unittest.TestCase):
    """NOT LIVE: real CLI aggregation/validation with synthetic empty windows."""

    def test_latest_mode_pins_all_windows_and_manifest_to_available_index(self):
        import hashlib
        import json
        import tempfile
        from datetime import datetime, timezone
        from pathlib import Path
        from unittest.mock import Mock, patch
        from scraper import local_county_source, local_source_handoff
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
        for options, expected_start in (([], '2026-11-18'), (['--lookback-days', '7'], '2026-11-18'),
                                        (['--lookback-days', '90'], '2026-08-27')):
            with self.subTest(options=options), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / 'NOTLIVE.json'
                browser = Mock(hwnd=123)
                browser.latest_published_date.return_value = '2026-11-25'
                def collect(browser, start, end):
                    return dict(start_date=start, end_date=end, source_total=0, pages=1,
                                source_complete=True, records=[])
                argv = ['collector', '--window-handle', '123', '--latest-published', '--output', str(output), *options]
                with patch.object(native.sys, 'argv', argv), patch.object(native, 'datetime', Clock), \
                        patch.object(native, 'EdgeCountyBrowser', return_value=browser), patch('builtins.print'), \
                        patch.object(local_county_source, 'collect_window', side_effect=collect):
                    try:
                        native._collect_main()
                    except SystemExit:
                        self.fail('Latest-published CLI must resolve certified bounds without explicit start/end')
                browser.latest_published_date.assert_called_once_with()
                body = output.read_bytes()
                data = json.loads(body)
                self.assertEqual((data['start_date'], data['end_date']), (expected_start, '2026-11-25'))
                self.assertEqual(data['captured_at'], Clock.now().isoformat())
                self.assertEqual(data['windows'][0]['start_date'], expected_start)
                self.assertEqual(data['windows'][-1]['end_date'], '2026-11-25')
                self.assertEqual(local_source_handoff.load_local_source(output, hashlib.sha256(body).hexdigest(),
                    expected_start, '2026-11-25', now_utc=Clock.now()), [])
                from datetime import timedelta
                from unittest.mock import call
                cursor, end = datetime.fromisoformat(expected_start).date(), datetime(2026, 11, 25).date()
                expected_searches = []
                while cursor <= end:
                    last = min(cursor + timedelta(days=6), end)
                    expected_searches.append(call(cursor.isoformat(), last.isoformat()))
                    cursor = last + timedelta(days=1)
                self.assertEqual(browser.search.call_args_list, expected_searches)

    def test_explicit_single_date_diagnostic_is_still_collectible(self):
        """NOT LIVE: same-day diagnostics remain local; no publication is requested."""
        import json
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone
        from unittest.mock import Mock, patch
        from scraper import local_county_source
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'NOTLIVE.json'
            browser = Mock(hwnd=123)
            result = dict(start_date='2026-11-25', end_date='2026-11-25', source_total=0,
                          pages=1, source_complete=True, records=[])
            argv = ['collector', '--window-handle', '123', '--start-date', '2026-11-25',
                    '--end-date', '2026-11-25', '--output', str(output)]
            with patch.object(native.sys, 'argv', argv), patch.object(native, 'datetime', Clock), \
                    patch.object(native, 'EdgeCountyBrowser', return_value=browser), patch('builtins.print'), \
                    patch.object(local_county_source, 'collect_window', return_value=result):
                native._collect_main()
            browser.latest_published_date.assert_not_called()
            browser.search.assert_called_once_with('2026-11-25', '2026-11-25')
            data = json.loads(output.read_bytes())
            self.assertEqual((data['start_date'], data['end_date']), ('2026-11-25', '2026-11-25'))
            self.assertEqual(data['source_schema'], 1)

    def test_ambiguous_missing_or_nonliteral_explicit_bounds_fail_before_any_ui(self):
        import io
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        cases = [[], ['--start-date', '2026-11-25'], ['--end-date', '2026-11-25'],
                 ['--latest-published', '--start-date', '2026-11-25'],
                 ['--latest-published', '--end-date', '2026-11-25'],
                 ['--latest-published', '--start-date', '2026-11-24', '--end-date', '2026-11-25'],
                 ['--latest-published', '--lookback-days', '0'], ['--latest-published', '--lookback-days', '91'],
                 ['--start-date', '20261124', '--end-date', '2026-11-25']]
        for options in cases:
            with self.subTest(options=options), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / 'NOTLIVE.json'
                with patch.object(native.sys, 'argv', ['collector', '--output', str(output), *options]), \
                        patch.object(native, 'EdgeCountyBrowser', side_effect=AssertionError('Invalid arguments reached UI')) as existing, \
                        patch.object(native, 'open_signed_in_edge', side_effect=AssertionError('Invalid arguments reached UI')) as launch, patch('sys.stderr', new_callable=io.StringIO):
                    with self.assertRaises((ValueError, SystemExit)):
                        native._collect_main()
                    existing.assert_not_called()
                    launch.assert_not_called()
                self.assertFalse(output.exists())

    def test_nonpositive_window_handle_is_rejected_before_any_browser_interaction(self):
        import io
        from unittest.mock import patch
        for handle in ('0', '-1'):
            with self.subTest(handle=handle), \
                    patch.object(native.sys, 'argv', ['collector', '--window-handle', handle,
                        '--start-date', '2026-11-25', '--end-date', '2026-11-25', '--output', 'NOTLIVE.json']), \
                    patch.object(native, 'EdgeCountyBrowser', side_effect=AssertionError('Reached constructor')) as existing, \
                    patch.object(native, 'open_signed_in_edge', side_effect=AssertionError('Reached launch')) as launch, \
                    patch('sys.stderr', new_callable=io.StringIO):
                with self.assertRaisesRegex(ValueError, 'Invalid collector arguments'):
                    native._collect_main()
                existing.assert_not_called()
                launch.assert_not_called()

    def test_omitted_handle_launches_and_positive_handle_selects_existing(self):
        from unittest.mock import patch
        class SelectedBrowser(Exception):
            pass
        for options, use_existing in (([], False), (['--window-handle', '123'], True)):
            with self.subTest(options=options), \
                    patch.object(native.sys, 'argv', ['collector', *options, '--start-date', '2026-11-25',
                        '--end-date', '2026-11-25', '--output', 'NOTLIVE.json']), \
                    patch.object(native, 'EdgeCountyBrowser', side_effect=SelectedBrowser) as existing, \
                    patch.object(native, 'open_signed_in_edge', side_effect=SelectedBrowser) as launch:
                with self.assertRaises(SelectedBrowser):
                    native._collect_main()
                if use_existing:
                    existing.assert_called_once_with(123)
                    launch.assert_not_called()
                else:
                    launch.assert_called_once_with(False)
                    existing.assert_not_called()

    def test_unknown_future_or_overlagged_published_date_never_searches_or_writes(self):
        import tempfile
        from datetime import datetime, timezone
        from pathlib import Path
        from unittest.mock import Mock, patch
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
        for published in (native.BrowserStateError('Missing certified footer'), '2026-12-03', '2026-10-31'):
            with self.subTest(published=type(published).__name__), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / 'NOTLIVE.json'
                browser = Mock(hwnd=123)
                if isinstance(published, Exception):
                    browser.latest_published_date.side_effect = published
                else:
                    browser.latest_published_date.return_value = published
                with patch.object(native.sys, 'argv', ['collector', '--window-handle', '123', '--latest-published',
                                                       '--output', str(output)]), \
                        patch.object(native, 'datetime', Clock), patch('builtins.print'), \
                        patch.object(native, 'EdgeCountyBrowser', return_value=browser):
                    with self.assertRaises((ValueError, native.BrowserStateError)):
                        native._collect_main()
                browser.search.assert_not_called()
                self.assertFalse(output.exists())


class FocusLifecycleTests(unittest.TestCase):
    """NOT LIVE: mock all Win32, UIA, registry and process boundaries."""

    def run_launch(self, activate=False, discovery_focus=None, wait_focus=(), fail=False):
        import ctypes
        import subprocess
        import sys
        from pathlib import Path
        from types import SimpleNamespace, ModuleType
        from unittest.mock import Mock, MagicMock, patch
        state = SimpleNamespace(foreground=10, launched=False)
        user32 = SimpleNamespace(GetForegroundWindow=Mock(side_effect=lambda: state.foreground),
            IsWindow=Mock(return_value=True),
            SetForegroundWindow=Mock(side_effect=lambda h: setattr(state, 'foreground', h)))
        element = SimpleNamespace(CurrentName='Official Record Search - Bexar County - Edge',
                                  CurrentNativeWindowHandle=20,
                                  SetFocus=Mock(side_effect=lambda: setattr(state, 'foreground', 20)))
        def enumerate_windows(*args):
            if state.launched:
                if discovery_focus is not None:
                    state.foreground = discovery_focus
                return Nodes([element])
            return Nodes([])
        ui = Mock()
        ui.GetRootElement.return_value.FindAll.side_effect = enumerate_windows
        ui.ElementFromHandle.return_value = element
        client = ModuleType('comtypes.client')
        client.GetModule = Mock(return_value=SimpleNamespace(IUIAutomation=object()))
        client.CreateObject = Mock(return_value=ui)
        comtypes = ModuleType('comtypes')
        comtypes.client, comtypes.COMError = client, type('FakeCOMError', (Exception,), {})
        registry = ModuleType('winreg')
        registry.HKEY_CURRENT_USER, registry.HKEY_LOCAL_MACHINE = 1, 2
        registry.OpenKey = MagicMock()
        registry.QueryValueEx = Mock(return_value=('NOTLIVE-msedge.exe', 1))
        browser = Mock(hwnd=20, SEARCH_TITLE='search')
        def wait(title, observe_focus=None):
            if observe_focus:
                observe_focus()
            for foreground in wait_focus:
                state.foreground = foreground
                if observe_focus:
                    observe_focus()
            if fail:
                raise native.BrowserStateError('NOT LIVE: startup failed')
        browser._wait_document.side_effect = wait
        def launch(*args, **kwargs):
            self.assertGreater(user32.GetForegroundWindow.call_count, 0,
                               'Foreground must be captured before Popen')
            state.launched, state.foreground = True, 20
        with patch.dict(sys.modules, {'winreg': registry, 'comtypes': comtypes, 'comtypes.client': client}), \
                patch.object(native.sys, 'platform', 'win32'), patch.object(Path, 'is_file', return_value=True), \
                patch.object(ctypes, 'windll', SimpleNamespace(user32=user32), create=True), \
                patch('threading.Thread'), patch.object(subprocess, 'Popen', side_effect=launch), \
                patch.object(native, 'EdgeCountyBrowser', return_value=browser):
            if fail:
                with self.assertRaisesRegex(native.BrowserStateError, 'startup failed'):
                    native.open_signed_in_edge(activate)
            else:
                self.assertIs(native.open_signed_in_edge(activate), browser)
        return state, user32, element

    def test_launch_autoactivation_restores_prelaunch_foreground_without_flag_or_setfocus(self):
        state, api, element = self.run_launch()
        self.assertEqual(state.foreground, 10)
        element.SetFocus.assert_not_called()
        api.SetForegroundWindow.assert_called_once_with(10)

    def test_explicit_activation_is_skipped_after_user_switch_during_discovery(self):
        for foreground in (30, 10):
            with self.subTest(foreground=foreground):
                state, api, element = self.run_launch(True, discovery_focus=foreground)
                self.assertEqual(state.foreground, foreground)
                element.SetFocus.assert_not_called()
                api.SetForegroundWindow.assert_not_called()

    def test_wait_user_focus_is_not_overridden_and_last_noncollector_is_restored(self):
        for sequence, expected, restores in (((30,), 30, 0), ((30, 20), 30, 1)):
            with self.subTest(sequence=sequence):
                state, api, element = self.run_launch(True, wait_focus=sequence)
                self.assertEqual(state.foreground, expected)
                element.SetFocus.assert_called_once()
                self.assertEqual(api.SetForegroundWindow.call_count, restores)
                if restores:
                    api.SetForegroundWindow.assert_called_with(30)

    def test_startup_failure_restores_only_while_owned_window_is_foreground(self):
        for sequence, expected in (((), 10), ((30,), 30), ((30, 20), 30)):
            with self.subTest(sequence=sequence):
                state, api, element = self.run_launch(False, wait_focus=sequence, fail=True)
                self.assertEqual(state.foreground, expected)
                element.SetFocus.assert_not_called()

    def test_foreground_apis_use_pointer_sized_hwnd_and_bool_signatures(self):
        from ctypes import wintypes
        _, api, _ = self.run_launch()
        self.assertEqual(api.GetForegroundWindow.argtypes, [])
        self.assertIs(api.GetForegroundWindow.restype, wintypes.HWND)
        for function in (api.IsWindow, api.SetForegroundWindow):
            self.assertEqual(function.argtypes, [wintypes.HWND])
            self.assertIs(function.restype, wintypes.BOOL)


class NativeFreshnessTests(unittest.TestCase):
    """NOT LIVE: synthetic empty windows and a controlled UTC clock."""

    def test_resumed_capture_is_preserved_and_expiry_at_finalization_rejects_output(self):
        import hashlib
        import json
        import tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from unittest.mock import Mock, patch
        from scraper import local_county_source, local_source_handoff
        now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
        captured = now - timedelta(hours=24) + timedelta(minutes=1)
        class Clock(datetime):
            current: datetime
            @classmethod
            def now(cls, tz=None):
                return cls.current
        window = dict(start_date='2026-11-25', end_date='2026-12-01',
                      source_total=0, pages=1, source_complete=True, records=[])
        for elapsed, expires in ((0, False), (120, True)):
            with self.subTest(expires=expires), tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                cache, output = directory / 'cache', directory / 'source.json'
                native.save_window_checkpoint(cache, window, now_utc=captured)
                checkpoint = cache / '2026-11-25_2026-12-01.json'
                self.assertEqual(json.loads(checkpoint.read_bytes())['collection_method'], 'windows-browser-uia')
                Clock.current = now
                def collect(browser, start, end):
                    Clock.current = now + timedelta(seconds=elapsed)
                    return dict(start_date=start, end_date=end, source_total=0,
                                pages=1, source_complete=True, records=[])
                argv = ['collector', '--window-handle', '123', '--start-date', '2026-11-25',
                        '--end-date', '2026-12-02', '--checkpoint-dir', str(cache), '--output', str(output)]
                # Freeze the loader's production-clock seam as well as the
                # native clock; otherwise this synthetic capture ages in real time.
                with patch.object(native, 'datetime', Clock), patch.object(native.sys, 'argv', argv), \
                        patch.object(local_source_handoff, '_utcnow', side_effect=lambda: Clock.current), \
                        patch.object(native, 'EdgeCountyBrowser', return_value=Mock(hwnd=123)), \
                        patch.object(local_county_source, 'collect_window', side_effect=collect), patch('builtins.print'):
                    if expires:
                        with self.assertRaisesRegex(ValueError, 'stale'):
                            native._collect_main()
                        self.assertFalse(output.exists())
                    else:
                        native._collect_main()
                        body = output.read_bytes()
                        self.assertEqual(json.loads(body)['captured_at'], captured.isoformat())
                        self.assertEqual(json.loads(body)['collection_method'], 'windows-browser-uia')
                        self.assertEqual(local_source_handoff.load_local_source(output,
                            hashlib.sha256(body).hexdigest(), '2026-11-25', '2026-12-02', now_utc=Clock.current), [])
                cached = native.load_window_checkpoint(cache, window['start_date'], window['end_date'],
                                                       now_utc=now, include_capture_time=True)
                self.assertEqual(cached, (window, captured))
                self.assertEqual(native.load_window_checkpoint(cache, window['start_date'], window['end_date'],
                                                               now_utc=now), window)
                fresh = json.loads((cache / '2026-12-02_2026-12-02.json').read_bytes())
                self.assertEqual(fresh['captured_at'], Clock.current.isoformat())
                self.assertEqual(fresh['collection_method'], 'windows-browser-uia')


if __name__ == '__main__':
    unittest.main()
