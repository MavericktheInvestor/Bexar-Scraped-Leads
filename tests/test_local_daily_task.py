"""Offline task XML/entry tests; never run the collector or scheduler."""
import unittest
from xml.etree import ElementTree as ET
from subprocess import list2cmdline

import hashlib
import importlib.util
import os
from pathlib import Path
import py_compile
import subprocess
import sys
import tempfile
import types
from unittest import mock

from scraper import local_daily_task as task


class TaskXmlTests(unittest.TestCase):
    def options(self):
        return dict(owner_sid='S-1-5-21-123-456-789-1002',
                    pythonw=r'C:\Python & Tools\pythonw.exe',
                    runtime_dir=r'C:\Frozen & Reviewed\runtime',
                    runtime_sha256='a' * 64, workspace=r'C:\Private Data\daily',
                    deps_dir=r'C:\Python Dependencies\site-packages',
                    start_boundary='2026-12-03T12:00:00Z')

    def test_xml_daily_logon_unlock_and_least_privilege(self):
        options = self.options()
        root = ET.fromstring(task.build_task_xml(**options, activate_window=True))
        ns = {'t': 'http://schemas.microsoft.com/windows/2004/02/mit/task'}
        def text(path):
            return root.find('t:' + path.replace('/', '/t:'), ns).text
        self.assertEqual(root.tag, '{' + ns['t'] + '}Task')
        self.assertEqual(root.attrib['version'], '1.4')
        self.assertEqual(task.TASK_NAME, 'Maverick Bexar County Collector')
        for path, expected in {
            'Principals/Principal/UserId': options['owner_sid'],
            'Principals/Principal/LogonType': 'InteractiveToken',
            'Principals/Principal/RunLevel': 'LeastPrivilege',
            'Triggers/CalendarTrigger/StartBoundary': options['start_boundary'],
            'Triggers/CalendarTrigger/ScheduleByDay/DaysInterval': '1',
            'Triggers/LogonTrigger/UserId': options['owner_sid'],
            'Triggers/LogonTrigger/Delay': 'PT2M',
            'Triggers/SessionStateChangeTrigger/UserId': options['owner_sid'],
            'Triggers/SessionStateChangeTrigger/StateChange': 'SessionUnlock',
            'Triggers/SessionStateChangeTrigger/Delay': 'PT1M',
            'Actions/Exec/Command': options['pythonw'],
            'Actions/Exec/WorkingDirectory': options['runtime_dir'],
            'Settings/StartWhenAvailable': 'true',
            'Settings/MultipleInstancesPolicy': 'IgnoreNew',
            'Settings/ExecutionTimeLimit': 'PT3H',
            'Settings/WakeToRun': 'false',
            'Settings/DisallowStartIfOnBatteries': 'false',
            'Settings/StopIfGoingOnBatteries': 'false',
            'Settings/AllowStartOnDemand': 'true',
            'Settings/Enabled': 'true',
        }.items():
            self.assertEqual(text(path), expected, path)
        args = ['-B', r'C:\Frozen & Reviewed\runtime\scraper\local_daily_task.py',
                '--runtime-dir', options['runtime_dir'],
                '--runtime-sha256', options['runtime_sha256'], '--workspace', options['workspace'],
                '--deps-dir', options['deps_dir'], '--activate-window']
        self.assertEqual(text('Actions/Exec/Arguments'), list2cmdline(args))
        restart = root.find('t:Settings/t:RestartOnFailure', ns)
        self.assertIsNotNone(restart, 'Recoverable failures need a bounded native catch-up trigger')
        assert restart is not None
        self.assertEqual(restart.findtext('t:Interval', namespaces=ns), 'PT10M')
        self.assertEqual(restart.findtext('t:Count', namespaces=ns), '2')
        self.assertNotIn('Password', ET.tostring(root, encoding='unicode'))

    def test_xml_rejects_unsafe_inputs_without_filesystem_access(self):
        invalid = {
            'owner_sid': ['Owner', 'S-1-5-18', 'S-1-5-21-1-2-3-4\n', 'S-1-5-999999999999'],
            'pythonw': ['pythonw.exe', r'C:pythonw.exe', r'C:\Python\python.exe',
                        r'C:\bad"name\pythonw.exe'],
            'runtime_dir': ['relative', r'\runtime', r'C:\Runtime\..\Elsewhere'],
            'workspace': [r'C:\Frozen & Reviewed\runtime\data', r'C:\Frozen & Reviewed',
                          r'C:\Python Dependencies\site-packages\data'],
            'deps_dir': ['.', r'C:\Private Data\daily\deps'],
            'runtime_sha256': ['', 'A' * 64, 'a' * 63],
            'start_boundary': ['2026-12-03T12:00:00', '2026-12-03T12:00:00+00:00',
                               '2026-12-03T13:00:00Z', '2026-02-30T12:00:00Z'],
        }
        for key, values in invalid.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    options = self.options()
                    options[key] = value
                    with self.assertRaises(ValueError):
                        task.build_task_xml(**options)

    def test_xml_activation_is_opt_in(self):
        self.assertNotIn('--activate-window', task.build_task_xml(**self.options()))


class DesktopPreflightTests(unittest.TestCase):
    def test_windows_input_desktop_must_be_readable_default_and_handles_are_closed(self):
        for handle, name, readable, ready in (
                (123, 'Default', True, True), (123, 'Winlogon', True, False),
                (123, '', True, False), (123, 'Default', False, False),
                (0, 'Default', True, False)):
            with self.subTest(handle=handle, name=name, readable=readable):
                def read_name(desktop, index, buffer, size, needed):
                    self.assertEqual(desktop, handle)
                    self.assertEqual(index, 2)
                    buffer.value = name
                    return readable
                user32 = types.SimpleNamespace(
                    OpenInputDesktop=mock.Mock(return_value=handle),
                    GetUserObjectInformationW=mock.Mock(side_effect=read_name),
                    CloseDesktop=mock.Mock(return_value=True))
                with mock.patch.object(task, 'os', types.SimpleNamespace(name='nt')), \
                        mock.patch.object(task.ctypes, 'WinDLL', return_value=user32,
                                          create=True):
                    self.assertEqual(task._interactive_desktop_ready(), ready)
                user32.OpenInputDesktop.assert_called_once_with(0, False, 0x0001)
                if handle:
                    user32.CloseDesktop.assert_called_once_with(handle)
                else:
                    user32.GetUserObjectInformationW.assert_not_called()
                    user32.CloseDesktop.assert_not_called()

    def test_api_errors_defer_and_close_open_handle(self):
        user32 = types.SimpleNamespace(
            OpenInputDesktop=mock.Mock(return_value=123),
            GetUserObjectInformationW=mock.Mock(side_effect=OSError('private-error')),
            CloseDesktop=mock.Mock(return_value=True))
        with mock.patch.object(task, 'os', types.SimpleNamespace(name='nt')), \
                mock.patch.object(task.ctypes, 'WinDLL', return_value=user32, create=True):
            self.assertFalse(task._interactive_desktop_ready())
        user32.CloseDesktop.assert_called_once_with(123)

    def test_non_windows_needs_no_user32(self):
        with mock.patch.object(task, 'os', types.SimpleNamespace(name='posix')), \
                mock.patch.object(task.ctypes, 'WinDLL', create=True) as loader:
            self.assertTrue(task._interactive_desktop_ready())
        loader.assert_not_called()


class TaskEntryTests(unittest.TestCase):
    def setUp(self):
        scratch = Path.home() / 'AppData/Local/hermes/cache/scratch'
        scratch.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='daily-task-test-', dir=scratch)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.runtime = self.root / 'synthetic runtime'
        package = self.runtime / 'scraper'
        package.mkdir(parents=True)
        for name in ('local_daily_runner', 'local_daily_task', 'local_edge_collector',
                     'local_source_handoff', 'local_source_bounds'):
            (package / (name + '.py')).write_text('# synthetic offline fixture\n', encoding='utf-8')
        self.digest = self.runtime_digest()
        self.workspace = self.root / 'private workspace'
        self.deps = self.root / 'explicit dependencies'
        self.deps.mkdir()
        self.args = ['--runtime-dir', str(self.runtime), '--runtime-sha256', self.digest,
                     '--workspace', str(self.workspace), '--deps-dir', str(self.deps)]
        self.stub = types.ModuleType('scraper.local_daily_runner')
        self.stub.run_daily = mock.Mock(return_value={
            'state': 'completed', 'receiptFile': str(self.workspace / 'runs' / 'receipt.json')})
        self.addCleanup(mock.patch.stopall)
        self.desktop_ready = mock.patch.object(task, '_interactive_desktop_ready',
                                               return_value=True, create=True).start()
        mock.patch.dict(sys.modules, {'scraper.local_daily_runner': self.stub}).start()

    def runtime_digest(self):
        digest = hashlib.sha256()
        for path in sorted((self.runtime / 'scraper').rglob('*.py')):
            digest.update(path.relative_to(self.runtime).as_posix().encode() + b'\0'
                          + hashlib.sha256(path.read_bytes()).digest())
        return digest.hexdigest()

    def test_inaccessible_desktop_defers_without_runner_or_receipt_then_ready_runs(self):
        self.desktop_ready.return_value = False
        with mock.patch.object(task.importlib, 'import_module') as imported:
            self.assertNotEqual(task.main(self.args), 0)
            imported.assert_not_called()
        self.stub.run_daily.assert_not_called()
        self.assertEqual(list(self.workspace.iterdir()),
                         [self.workspace / 'task-invocations.log'])
        self.assertEqual((self.workspace / 'task-invocations.log').read_text().strip(),
                         '{"state": "waiting_for_desktop"}')
        self.desktop_ready.return_value = True
        self.assertEqual(task.main(self.args), 0)
        self.stub.run_daily.assert_called_once()
        self.assertEqual(len((self.workspace / 'task-invocations.log').read_text().splitlines()), 2)

    def test_entry_rejects_bad_boundaries_and_hash_before_any_write_or_import(self):
        cases = [
            ('--runtime-sha256', '0' * 64), ('--runtime-sha256', 'not-a-hash'),
            ('--runtime-dir', 'relative-runtime'), ('--deps-dir', str(self.root / 'missing')),
            ('--workspace', str(self.runtime / 'output')),
            ('--workspace', str(self.root)), ('--workspace', str(self.deps / 'output')),
            ('--workspace', str(self.workspace / '..' / 'escape')),
            ('--workspace', 'relative-workspace'),
        ]
        for flag, value in cases:
            with self.subTest(flag=flag, value=value):
                args = self.args[:]
                args[args.index(flag) + 1] = value
                with mock.patch.object(task.importlib, 'import_module') as imported:
                    self.assertNotEqual(task.main(args), 0)
                    imported.assert_not_called()
                self.stub.run_daily.assert_not_called()
                self.assertFalse(self.workspace.exists())
                self.assertFalse((self.runtime / 'output').exists())
                self.assertFalse((self.root / 'task-invocations.log').exists())
                self.assertFalse((self.root / 'escape').exists())

    def test_entry_rejects_mutated_runtime_before_import(self):
        (self.runtime / 'scraper' / 'local_daily_runner.py').write_text('raise Exception("secret")\n')
        with mock.patch.object(task.importlib, 'import_module') as imported:
            self.assertNotEqual(task.main(self.args), 0)
            imported.assert_not_called()
        self.assertFalse(self.workspace.exists())

    def test_every_runtime_cache_entry_is_rejected_without_import_or_deletion(self):
        for relative in ('__pycache__', '__PYCACHE__', 'nested/__pycache__',
                         'local_daily_runner.pyc', 'nested/old.pyo', 'nested/OLD.PYC'):
            with self.subTest(relative=relative):
                path = self.runtime / 'scraper' / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.name.lower() == '__pycache__':
                    path.mkdir()
                else:
                    path.write_bytes(b'existing unvalidated bytecode')
                with mock.patch.object(task.importlib, 'import_module') as imported:
                    code = task.main(self.args)
                    self.assertNotEqual(code, 0)
                    imported.assert_not_called()
                self.assertTrue(path.exists(), 'Cache must remain for operator inspection')
                self.assertFalse(self.workspace.exists())
                if path.is_dir():
                    path.rmdir()
                else:
                    self.assertEqual(path.read_bytes(), b'existing unvalidated bytecode')
                    path.unlink()

    def test_clean_source_script_launch_completes_without_creating_package_caches(self):
        package = self.runtime / 'scraper'
        (package / '__init__.py').write_text('', encoding='utf-8')
        entry = package / 'local_daily_task.py'
        entry.write_bytes(Path(task.__file__).read_bytes())
        (package / 'local_daily_runner.py').write_text(
            "def run_daily(*args, **kwargs):\n    return {'state': 'completed'}\n",
            encoding='utf-8')
        args = self.args[:]
        args[args.index('--runtime-sha256') + 1] = self.runtime_digest()
        result = subprocess.run([sys.executable, '-B', str(entry), *args], cwd=self.root,
                                env=dict(os.environ, PYTHONPATH=str(self.runtime)),
                                capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b'')
        self.assertEqual(result.stderr, b'')
        self.assertEqual((self.workspace / 'task-invocations.log').read_text().strip(),
                         '{"state": "completed"}')
        self.assertFalse(any(path.name.lower() == '__pycache__' or
                             path.suffix.lower() in {'.pyc', '.pyo'}
                             for path in package.rglob('*')))

    def test_valid_timestamp_divergent_runner_cache_is_rejected_without_execution(self):
        package = self.runtime / 'scraper'
        (package / '__init__.py').write_text('', encoding='utf-8')
        entry = package / 'local_daily_task.py'
        entry.write_bytes(Path(task.__file__).read_bytes())
        runner = package / 'local_daily_runner.py'
        marker = self.root / 'cached-code-ran'
        good = "def run_daily(*args, **kwargs):\n    return {'state': 'completed'}\n"
        bad = (f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\n"
               + good)
        good = good.ljust(len(bad))
        runner.write_text(bad, encoding='utf-8', newline='\n')
        metadata = runner.stat()
        cache = Path(importlib.util.cache_from_source(str(runner)))
        py_compile.compile(str(runner), cfile=str(cache), doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
        runner.write_text(good, encoding='utf-8', newline='\n')
        os.utime(runner, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
        self.assertEqual(runner.stat().st_size, metadata.st_size)
        self.assertEqual(runner.stat().st_mtime_ns, metadata.st_mtime_ns)
        cache_bytes = cache.read_bytes()
        self.assertEqual(int.from_bytes(cache_bytes[4:8], 'little'), 0)
        self.assertEqual(int.from_bytes(cache_bytes[8:12], 'little'), int(metadata.st_mtime))
        self.assertEqual(int.from_bytes(cache_bytes[12:16], 'little'), metadata.st_size)
        environment = dict(os.environ, PYTHONPATH=str(self.runtime))
        # Prove this is executable, timestamp-valid divergent bytecode even with -B.
        control = subprocess.run([sys.executable, '-B', '-c',
                                  'import scraper.local_daily_runner'], cwd=self.root,
                                 env=environment, capture_output=True, timeout=30)
        self.assertEqual(control.returncode, 0, control.stderr)
        self.assertTrue(marker.exists())
        marker.unlink()
        args = self.args[:]
        args[args.index('--runtime-sha256') + 1] = self.runtime_digest()
        result = subprocess.run([sys.executable, '-B', str(entry), *args], cwd=self.root,
                                env=environment, capture_output=True, timeout=30)
        self.assertFalse(marker.exists(), 'Unvalidated cached runner code executed')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b'')
        self.assertEqual(result.stderr, b'')
        self.assertFalse(self.workspace.exists())
        self.assertEqual(cache.read_bytes(), cache_bytes, 'Reject caches; do not delete them')

    def test_missing_cli_arguments_are_silent_and_do_not_write(self):
        for flag in ('--runtime-dir', '--runtime-sha256', '--workspace', '--deps-dir'):
            args = self.args[:]
            index = args.index(flag)
            del args[index:index + 2]
            self.assertNotEqual(task.main(args), 0)
        self.assertFalse(self.workspace.exists())

    def test_only_completed_including_noop_succeeds_and_status_is_whitelisted(self):
        for state in ('dispatch_accepted', 'accepted', 'monitoring', 'collection_failed',
                      'processing_failed', 'completed', 'credential-value\ncompleted'):
            with self.subTest(state=state):
                self.stub.run_daily.return_value = {
                    'state': state, 'noop': True, 'receipt_file': str(self.root / 'outside-secret.json'),
                    'secret': 'never-log-result-data'}
                self.assertEqual(task.main(self.args), 0 if state == 'completed' else 1)
        log = (self.workspace / 'task-invocations.log').read_text(encoding='utf-8')
        self.assertEqual(len(log.splitlines()), 7)
        self.assertNotIn('credential-value', log)
        self.assertNotIn('outside-secret', log)
        self.assertNotIn('never-log', log)
        self.assertFalse(self.stub.run_daily.call_args.kwargs['activate_window'])

    def test_exception_is_sanitized_and_process_restored(self):
        original = (sys.stdout, sys.stderr, sys.path[:], os.environ.get('PYTHONPATH'))
        self.stub.run_daily.side_effect = RuntimeError('password=never-log-exception')
        self.assertEqual(task.main(self.args), 1)
        log = (self.workspace / 'task-invocations.log').read_text(encoding='utf-8')
        self.assertIn('RuntimeError', log)
        self.assertNotIn('password', log)
        self.assertNotIn('Traceback', log)
        self.assertEqual((sys.stdout, sys.stderr, sys.path, os.environ.get('PYTHONPATH')), original)

    def test_log_open_failure_is_nonzero_not_uncaught(self):
        self.workspace.mkdir()
        (self.workspace / 'task-invocations.log').mkdir()
        self.assertNotEqual(task.main(self.args), 0)
        self.stub.run_daily.assert_not_called()

    def test_log_hardlink_is_rejected_without_touching_target(self):
        self.workspace.mkdir()
        outside = self.root / 'outside-private.txt'
        outside.write_text('unchanged-private-value', encoding='utf-8')
        os.link(outside, self.workspace / 'task-invocations.log')
        self.assertNotEqual(task.main(self.args), 0)
        self.stub.run_daily.assert_not_called()
        self.assertEqual(outside.read_text(encoding='utf-8'), 'unchanged-private-value')

    def test_linked_workspace_is_rejected_without_touching_target(self):
        outside = self.root / 'outside'
        outside.mkdir()
        try:
            self.workspace.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('Symbolic links unavailable to this test user')
        self.assertNotEqual(task.main(self.args), 0)
        self.stub.run_daily.assert_not_called()
        self.assertEqual(list(outside.iterdir()), [])

    def test_linked_log_is_rejected_without_touching_target(self):
        self.workspace.mkdir()
        outside = self.root / 'outside-private.txt'
        outside.write_text('unchanged-private-value', encoding='utf-8')
        try:
            (self.workspace / 'task-invocations.log').symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest('Symbolic links unavailable to this test user')
        self.assertNotEqual(task.main(self.args), 0)
        self.stub.run_daily.assert_not_called()
        self.assertEqual(outside.read_text(encoding='utf-8'), 'unchanged-private-value')

    @unittest.skipIf(os.name == 'nt', 'Windows privacy uses caller-provisioned ACL')
    def test_log_and_new_workspace_are_private_on_posix(self):
        self.assertEqual(task.main(self.args), 0)
        self.assertEqual(self.workspace.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.workspace / 'task-invocations.log').stat().st_mode & 0o777, 0o600)

    def test_bytecode_writes_are_disabled_for_runner_and_children_then_restored(self):
        previous_flag = sys.dont_write_bytecode
        previous_env = os.environ.get('PYTHONDONTWRITEBYTECODE')
        def run(*args, **kwargs):
            self.assertTrue(sys.dont_write_bytecode)
            self.assertEqual(os.environ.get('PYTHONDONTWRITEBYTECODE'), '1')
            return {'state': 'completed'}
        self.stub.run_daily.side_effect = run
        self.assertEqual(task.main(self.args), 0)
        self.assertEqual(sys.dont_write_bytecode, previous_flag)
        self.assertEqual(os.environ.get('PYTHONDONTWRITEBYTECODE'), previous_env)

    def test_entry_runs_completed_with_explicit_dependencies_and_restores_process(self):
        original_stdout, original_stderr = sys.stdout, sys.stderr
        original_path = sys.path[:]
        original_pythonpath = os.environ.get('PYTHONPATH')
        seen = {}
        def run(runtime, workspace, **options):
            seen.update(runtime=runtime, workspace=workspace, **options)
            self.assertEqual(os.environ['PYTHONPATH'], os.pathsep.join((str(self.runtime), str(self.deps))))
            self.assertEqual(sys.path[:2], [str(self.runtime), str(self.deps)])
            self.assertIs(sys.stdout, sys.stderr)
            print('credential-value-never-log')
            print('source-row-never-log', file=sys.stderr)
            return {'state': 'completed', 'receiptFile': str(self.workspace / 'receipt.json'),
                    'source_data': 'owner-data-never-log'}
        self.stub.run_daily.side_effect = run
        self.assertEqual(task.main(self.args + ['--activate-window']), 0)
        self.assertEqual(seen, dict(runtime=self.runtime, workspace=self.workspace,
                                   expected_runtime_sha256=self.digest, activate_window=True))
        log = (self.workspace / 'task-invocations.log').read_text(encoding='utf-8')
        self.assertIn('completed', log)
        self.assertIn('receipt.json', log)
        for secret in ('credential-value', 'source-row', 'owner-data'):
            self.assertNotIn(secret, log)
        self.assertIs(sys.stdout, original_stdout)
        self.assertIs(sys.stderr, original_stderr)
        self.assertEqual(sys.path, original_path)
        self.assertEqual(os.environ.get('PYTHONPATH'), original_pythonpath)


if __name__ == '__main__':
    unittest.main()
