"""Windowless daily-task entry and pure, non-installing Task Scheduler XML."""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
import hashlib
import importlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import subprocess
import sys
from xml.etree import ElementTree as ET

TASK_NAME = 'Maverick Bexar County Collector'
TASK_NAMESPACE = 'http://schemas.microsoft.com/windows/2004/02/mit/task'


def _windows_path(value):
    """Validate local drive-rooted paths without consulting the host OS/cwd."""
    value = str(value)
    path = PureWindowsPath(value)
    if (not path.is_absolute() or not re.fullmatch('[A-Za-z]:', path.drive)
            or any(ord(char) < 32 or char in '<>"|?*' for char in value)
            or ':' in value[2:] or '..' in path.parts
            or any(part.endswith((' ', '.')) for part in path.parts[1:])
            or any(re.fullmatch(r'(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', part)
                   for part in path.parts[1:])):
        raise ValueError('Absolute local Windows path required')
    return path


def _disjoint_workspace(runtime, workspace, deps):
    for source in (runtime, deps):
        if workspace.is_relative_to(source) or source.is_relative_to(workspace):
            raise ValueError('Workspace must be separate from runtime and dependencies')


def _validate_sha(value):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value):
        raise ValueError('Pinned SHA256 required')


def build_task_xml(*, owner_sid, pythonw, runtime_dir, runtime_sha256,
                   workspace, deps_dir, start_boundary, activate_window=False):
    """Return XML only; callers own registration and exact readback review.

    Paths are local drive-rooted Windows paths even when generated on Linux.
    The supplied start date is scheduled at the operating-day boundary, 12 UTC.
    """
    if (not isinstance(owner_sid, str)
            or not re.fullmatch(r'S-1-(?:[0-9]+-){1,15}[0-9]+', owner_sid)
            or int(owner_sid.split('-')[2]) >= 2 ** 48
            or any(int(part) >= 2 ** 32 for part in owner_sid.split('-')[3:])
            or owner_sid in {'S-1-5-18', 'S-1-5-19', 'S-1-5-20'}):
        raise ValueError('Literal owner SID required')
    executable = _windows_path(pythonw)
    if executable.name.lower() != 'pythonw.exe':
        raise ValueError('Native pythonw.exe required')
    _disjoint_workspace(_windows_path(runtime_dir), _windows_path(workspace), _windows_path(deps_dir))
    _validate_sha(runtime_sha256)
    if not isinstance(activate_window, bool):
        raise ValueError('Activation must be an explicit boolean')
    if (not isinstance(start_boundary, str)
            or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T12:00:00Z', start_boundary)):
        raise ValueError('12:00 UTC ISO boundary with Z required')
    datetime.fromisoformat(start_boundary.replace('Z', '+00:00'))
    ET.register_namespace('', TASK_NAMESPACE)
    def node(parent, name, text=None, **attributes):
        element = ET.SubElement(parent, '{' + TASK_NAMESPACE + '}' + name, attributes)
        element.text = text
        return element
    root = ET.Element('{' + TASK_NAMESPACE + '}Task', {'version': '1.4'})
    registration = node(root, 'RegistrationInfo')
    node(registration, 'URI', '\\' + TASK_NAME)
    triggers = node(root, 'Triggers')
    calendar = node(triggers, 'CalendarTrigger')
    node(calendar, 'StartBoundary', start_boundary)
    node(calendar, 'Enabled', 'true')
    node(node(calendar, 'ScheduleByDay'), 'DaysInterval', '1')
    logon = node(triggers, 'LogonTrigger')
    node(logon, 'Enabled', 'true')
    node(logon, 'Delay', 'PT2M')
    node(logon, 'UserId', owner_sid)
    unlock = node(triggers, 'SessionStateChangeTrigger')
    node(unlock, 'Enabled', 'true')
    node(unlock, 'Delay', 'PT1M')
    node(unlock, 'UserId', owner_sid)
    node(unlock, 'StateChange', 'SessionUnlock')
    principals = node(root, 'Principals')
    principal = node(principals, 'Principal', id='Owner')
    node(principal, 'UserId', owner_sid)
    node(principal, 'LogonType', 'InteractiveToken')
    node(principal, 'RunLevel', 'LeastPrivilege')
    settings = node(root, 'Settings')
    for key, value in (
        ('MultipleInstancesPolicy', 'IgnoreNew'),
        ('DisallowStartIfOnBatteries', 'false'), ('StopIfGoingOnBatteries', 'false'),
        ('StartWhenAvailable', 'true'), ('AllowStartOnDemand', 'true'),
        ('Enabled', 'true'), ('WakeToRun', 'false'), ('ExecutionTimeLimit', 'PT3H'),
    ):
        node(settings, key, value)
    restart = node(settings, 'RestartOnFailure')
    node(restart, 'Interval', 'PT10M')
    node(restart, 'Count', '2')
    execution = node(node(root, 'Actions', Context='Owner'), 'Exec')
    node(execution, 'Command', str(pythonw))
    entry = _windows_path(runtime_dir) / 'scraper' / 'local_daily_task.py'
    args = ['-B', str(entry), '--runtime-dir', str(runtime_dir),
            '--runtime-sha256', runtime_sha256, '--workspace', str(workspace),
            '--deps-dir', str(deps_dir)]
    if activate_window:
        args.append('--activate-window')
    node(execution, 'Arguments', subprocess.list2cmdline(args))
    node(execution, 'WorkingDirectory', str(runtime_dir))
    return ET.tostring(root, encoding='unicode')


def _native_path(value):
    path = Path(value)
    if (not path.is_absolute() or '..' in path.parts
            or any(ord(char) < 32 for char in str(value))):
        raise ValueError('Absolute path without parent traversal required')
    if os.name == 'nt':
        _windows_path(value)
    _reject_links(path)
    return path.resolve()


def _reject_links(path):
    for part in (path, *path.parents):
        try:
            metadata = part.lstat()
        except FileNotFoundError:
            continue
        if part.is_symlink() or getattr(metadata, 'st_file_attributes', 0) & 0x400:
            raise ValueError('Linked or reparse paths are not allowed')


def _validate_runtime(runtime, expected):
    """Use the runner's package digest format before importing executable code."""
    _validate_sha(expected)
    package = runtime / 'scraper'
    required = ('local_daily_runner.py', 'local_daily_task.py', 'local_edge_collector.py',
                'local_source_handoff.py', 'local_source_bounds.py')
    if not package.is_dir() or any(not (package / name).is_file() for name in required):
        raise ValueError('Incomplete runtime')
    digest = hashlib.sha256()
    for path in sorted(package.rglob('*')):
        _reject_links(path)
        if path.name.lower() == '__pycache__' or path.suffix.lower() in {'.pyc', '.pyo'}:
            raise ValueError('Runtime must contain source only; bytecode caches are not allowed')
        if path.suffix == '.py' and path.is_file():
            digest.update(path.relative_to(runtime).as_posix().encode('utf-8') + b'\0'
                          + hashlib.sha256(path.read_bytes()).digest())
    if digest.hexdigest() != expected:
        raise ValueError('Runtime digest mismatch')


class _QuietParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError('Invalid task arguments')


def _open_status_log(workspace):
    """Append to one regular, unlinked log in a caller-provisioned private root."""
    _reject_links(workspace)
    workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = workspace / 'task-invocations.log'
    _reject_links(path)
    try:
        previous = path.lstat()
    except FileNotFoundError:
        previous = None
    if previous and (not stat.S_ISREG(previous.st_mode) or previous.st_nlink != 1):
        raise ValueError('Unsafe status log')
    flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY | getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        opened, current = os.fstat(descriptor), path.lstat()
        _reject_links(path)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)
                or (previous is not None and
                    (opened.st_dev, opened.st_ino) != (previous.st_dev, previous.st_ino))):
            raise ValueError('Status log changed while opening')
        if os.name != 'nt':
            os.fchmod(descriptor, 0o600)
        return os.fdopen(descriptor, 'a', encoding='utf-8', newline='\n')
    except BaseException:
        os.close(descriptor)
        raise


def _safe_status(result, workspace):
    if not isinstance(result, dict):
        raise ValueError('Invalid daily result')
    state = result.get('state')
    known = {'completed', 'dispatch_accepted', 'accepted', 'monitoring',
             'collection_failed', 'processing_failed', 'processing_verified',
             'collecting', 'correlating', 'publish_started', 'pages_monitoring'}
    status = {'state': state if isinstance(state, str) and state in known else 'not_completed'}
    receipt = result.get('receiptFile', result.get('receipt_file'))
    if isinstance(receipt, (str, Path)):
        try:
            path = _native_path(receipt)
            if path != workspace and path.is_relative_to(workspace):
                status['receiptFile'] = str(path)
        except (ValueError, OSError):
            pass
    return status


def _exception_name(error):
    # Never log messages, arbitrary custom class names, reprs or tracebacks.
    name = type(error).__name__
    return name if type(error).__module__ == 'builtins' and name in {
        'OSError', 'PermissionError', 'FileNotFoundError', 'RuntimeError', 'ValueError',
        'TypeError', 'ImportError', 'ModuleNotFoundError', 'SystemExit', 'KeyboardInterrupt',
    } else 'Exception'


def _interactive_desktop_ready():
    """Read input-desktop identity only; never switch, unlock, or activate it."""
    if os.name != 'nt':
        return True
    try:
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        user32.OpenInputDesktop.restype = wintypes.HANDLE
        user32.GetUserObjectInformationW.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD)]
        user32.GetUserObjectInformationW.restype = wintypes.BOOL
        user32.CloseDesktop.argtypes = [wintypes.HANDLE]
        user32.CloseDesktop.restype = wintypes.BOOL
        desktop = user32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
        if not desktop:
            return False
        try:
            name = ctypes.create_unicode_buffer(256)
            needed = wintypes.DWORD()
            return bool(user32.GetUserObjectInformationW(
                desktop, 2, name, ctypes.sizeof(name), ctypes.byref(needed))  # UOI_NAME
                and name.value == 'Default')
        finally:
            user32.CloseDesktop(desktop)
    except OSError:
        return False


def main(argv=None):
    """Run the pinned daily helper. Only verified completion is exit zero.

    Caller provisions the private workspace's Windows ACL before scheduling.
    Untrusted runner output is discarded, not copied into the status-only log.
    """
    parser = _QuietParser(add_help=False, allow_abbrev=False)
    for name in ('runtime-dir', 'runtime-sha256', 'workspace', 'deps-dir'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--activate-window', action='store_true')
    try:
        args = parser.parse_args(argv)
        runtime, workspace, deps = (_native_path(value) for value in
                                    (args.runtime_dir, args.workspace, args.deps_dir))
        _disjoint_workspace(runtime, workspace, deps)
        if not deps.is_dir():
            raise ValueError('Dependency directory is required')
        _validate_runtime(runtime, args.runtime_sha256)
    except (ValueError, OSError):
        return 2
    old_path = sys.path[:]
    old_pythonpath = os.environ.get('PYTHONPATH')
    old_bytecode_env = os.environ.get('PYTHONDONTWRITEBYTECODE')
    old_bytecode_flag = sys.dont_write_bytecode
    try:
        with _open_status_log(workspace) as log:
            with redirect_stdout(log), redirect_stderr(log):
                try:
                    if not _interactive_desktop_ready():
                        log.write(json.dumps({'state': 'waiting_for_desktop'}) + '\n')
                        log.flush()
                        return 1
                    os.environ['PYTHONPATH'] = os.pathsep.join((str(runtime), str(deps)))
                    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
                    sys.dont_write_bytecode = True
                    sys.path[:] = [str(runtime), str(deps)] + [p for p in old_path
                                                             if p not in {str(runtime), str(deps)}]
                    with open(os.devnull, 'w', encoding='utf-8') as quiet:
                        with redirect_stdout(quiet), redirect_stderr(quiet):
                            runner = importlib.import_module('scraper.local_daily_runner')
                            result = runner.run_daily(runtime, workspace,
                                expected_runtime_sha256=args.runtime_sha256,
                                activate_window=args.activate_window)
                    status = _safe_status(result, workspace)
                    code = 0 if status['state'] == 'completed' else 1
                except (Exception, SystemExit, KeyboardInterrupt) as error:
                    status = {'state': 'failed', 'error': _exception_name(error)}
                    code = 1
                log.write(json.dumps(status, sort_keys=True) + '\n')
                log.flush()
                return code
    except (Exception, SystemExit, KeyboardInterrupt):
        # No safe log exists; pythonw has no reliable console to report to.
        return 1
    finally:
        sys.path[:] = old_path
        if old_pythonpath is None:
            os.environ.pop('PYTHONPATH', None)
        else:
            os.environ['PYTHONPATH'] = old_pythonpath
        if old_bytecode_env is None:
            os.environ.pop('PYTHONDONTWRITEBYTECODE', None)
        else:
            os.environ['PYTHONDONTWRITEBYTECODE'] = old_bytecode_env
        sys.dont_write_bytecode = old_bytecode_flag


if __name__ == '__main__':
    raise SystemExit(main())
