"""Offline runner tests; no browser, network or real county records."""
import importlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


class RunnerTests(unittest.TestCase):
    def test_missing_runtime_fails_before_creating_workspace(self):
        try:
            runner = importlib.import_module('scraper.local_daily_runner')
        except ModuleNotFoundError:
            self.fail('Daily runner module is missing')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ValueError):
                runner.run_daily(root / 'missing', root / 'private')
            self.assertFalse((root / 'private').exists())

    def test_handoff_uses_one_snapshot_and_preserves_bytes(self):
        runner = importlib.import_module('scraper.local_daily_runner')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = root / 'reviewed'
            package = runtime / 'scraper'
            package.mkdir(parents=True)
            for name in ('local_edge_collector', 'local_source_handoff', 'local_source_bounds', 'local_daily_runner'):
                (package / (name + '.py')).write_text('# reviewed fixture\n')
            calls = []
            raw = b'{"captured_at":"literal-unchanged"}\n'
            import gzip
            import hashlib
            digest = hashlib.sha256(gzip.compress(raw, mtime=0)).hexdigest()
            def execute(args, **kwargs):
                import subprocess
                calls.append((args, kwargs))
                if '-m' in args:
                    Path(args[args.index('--output') + 1]).write_bytes(raw)
                else:
                    path = Path(args[-1])
                    receipt = json.loads(path.read_text())
                    receipt.update(state='dispatch_accepted', source_commit='a' * 40,
                                   source_blob_sha='b' * 40, dispatch_started_at='2026-12-02T12:00:00Z')
                    runner._save(path, receipt)
                return subprocess.CompletedProcess(args, 0, json.dumps(digest).encode(), b'')
            with patch.object(runner.subprocess, 'run', side_effect=execute), \
                 patch.object(runner, '_monitor', side_effect=lambda path, receipt: receipt):
                result = runner.run_daily(runtime, root / 'private',
                    expected_runtime_sha256=runner.runtime_sha256(runtime), local_day='2026-12-02')
            self.assertEqual(result['state'], 'dispatch_accepted')
            self.assertFalse(result['processing_complete'])
            self.assertEqual(result['source_sha256'], digest)
            self.assertEqual(len(calls), 2)
            first, second = calls
            self.assertEqual(first[1]['cwd'], second[1]['cwd'])
            self.assertNotEqual(Path(first[1]['cwd']), runtime)
            self.assertEqual(Path(result['source_file']).read_bytes(), raw)
            self.assertIn('--latest-published', first[0])
            self.assertEqual(first[0][first[0].index('--lookback-days') + 1], '7')
            self.assertNotIn('--activate-window', first[0])
            self.assertNotIn('--window-handle', first[0])
            self.assertIn(str(first[1]['cwd']), first[1]['env']['PYTHONPATH'])
            self.assertIn('_publisher_child', second[0][-3])
            receipt = Path(result['receipt_file'])
            self.assertEqual(json.loads(receipt.read_text())['state'], 'dispatch_accepted')
            self.assertEqual(len(list((root / 'private' / 'runs').iterdir())), 1)


class DurableRunnerTests(unittest.TestCase):
    def setUp(self):
        self.workflow_runner = importlib.import_module('scraper.local_daily_runner')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workflow_runtime = self.root / 'reviewed'
        self.package = self.workflow_runtime / 'scraper'
        self.package.mkdir(parents=True)
        for name in ('local_edge_collector', 'local_source_handoff', 'local_source_bounds', 'local_daily_runner'):
            (self.package / (name + '.py')).write_text('# offline reviewed fixture\n')
        self.workspace = self.root / 'private'
        self.digest = self.workflow_runner.runtime_sha256(self.workflow_runtime)
        from datetime import datetime, timezone
        self.now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
        owner = self
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return owner.now.astimezone(tz)
        clock = patch.object(self.workflow_runner, 'datetime', Clock)
        clock.start()
        self.addCleanup(clock.stop)
        self.calls = []
        self.raw = b'{"offline_fixture":true,"captured_at":"UNCHANGED"}\n'
        monitor = patch.object(self.workflow_runner, '_monitor', side_effect=lambda path, receipt: receipt)
        monitor.start()
        self.addCleanup(monitor.stop)

    def execute(self, args, **kwargs):
        import gzip
        import hashlib
        import subprocess
        self.calls.append((args, kwargs))
        if '-m' in args:
            Path(args[args.index('--output') + 1]).write_bytes(self.raw)
            return subprocess.CompletedProcess(args, 0, b'', b'')
        receipt = json.loads(Path(args[-1]).read_text())
        self.assertEqual(receipt['state'], 'publish_started')
        receipt.update(state='dispatch_accepted', source_commit='a' * 40, source_blob_sha='b' * 40,
                       dispatch_started_at='2026-12-02T12:00:00Z')
        self.workflow_runner._save(Path(args[-1]), receipt)
        return subprocess.CompletedProcess(args, 0,
            json.dumps(hashlib.sha256(gzip.compress(self.raw, mtime=0)).hexdigest()).encode(), b'')

    def workflow_run_daily(self, **kwargs):
        return self.workflow_runner.run_daily(self.workflow_runtime, self.workspace,
            expected_runtime_sha256=self.digest, local_day='2026-12-02', **kwargs)

    def receipts(self):
        return [json.loads(p.read_text()) for p in sorted((self.workspace / 'runs').glob('*/receipt.json'))]

    def seed(self, state, day='2026-12-01', **kwargs):
        folder = self.workspace / 'runs' / ('seed-' + state)
        folder.mkdir(parents=True)
        (folder / 'receipt.json').write_text(json.dumps(dict(state=state, local_day=day, **kwargs)))

    def test_workspace_under_any_checkout_is_rejected(self):
        checkout = self.root / 'other-checkout'
        (checkout / '.git').mkdir(parents=True)
        with patch.object(self.workflow_runner.subprocess, 'run') as child:
            with self.assertRaises(ValueError):
                self.workflow_runner.run_daily(self.workflow_runtime, checkout / 'private',
                    expected_runtime_sha256=self.digest)
        child.assert_not_called()
        self.assertFalse((checkout / 'private').exists())

    def test_accepted_child_timeout_retains_receipt_for_read_only_resume(self):
        import subprocess
        def execute(args, **kwargs):
            result = self.execute(args, **kwargs)
            if '-m' not in args:
                raise subprocess.TimeoutExpired('publisher', 600)
            return result
        with patch.object(self.workflow_runner.subprocess, 'run', side_effect=execute):
            with self.assertRaises(self.workflow_runner.Blocked):
                self.workflow_run_daily()
        self.assertEqual(self.receipts()[0]['state'], 'dispatch_accepted')
        with patch.object(self.workflow_runner.subprocess, 'run') as child:
            self.assertEqual(self.workflow_run_daily()['state'], 'dispatch_accepted')
        child.assert_not_called()

    def test_missing_runtime_runner_is_rejected(self):
        (self.package / 'local_daily_runner.py').unlink(missing_ok=True)
        with self.assertRaises(ValueError):
            self.workflow_runner.runtime_sha256(self.workflow_runtime)

    def test_runtime_changes_rejected_before_workspace_creation(self):
        (self.package / 'local_edge_collector.py').write_text('# unreviewed changed code')
        with patch.object(self.workflow_runner.subprocess, 'run') as child:
            with self.assertRaises(ValueError):
                self.workflow_run_daily()
        child.assert_not_called()
        self.assertFalse(self.workspace.exists())

    def test_live_runtime_mutation_cannot_change_handoff_snapshot(self):
        def execute(args, **kwargs):
            result = self.execute(args, **kwargs)
            if '-m' in args:
                (self.package / 'local_source_handoff.py').write_text('# mutation after snapshot')
            else:
                copied = Path(kwargs['cwd']) / 'scraper' / 'local_source_handoff.py'
                self.assertEqual(copied.read_text(), '# offline reviewed fixture\n')
            return result
        with patch.object(self.workflow_runner.subprocess, 'run', side_effect=execute):
            self.assertEqual(self.workflow_run_daily()['state'], 'dispatch_accepted')

    def test_failed_collector_never_publishes_and_same_day_is_held(self):
        import subprocess
        with patch.object(self.workflow_runner.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, b'', b'SECRET ROW')) as child:
            with self.assertRaisesRegex(RuntimeError, 'before publication'):
                self.workflow_run_daily()
            with self.assertRaises(self.workflow_runner.Blocked):
                self.workflow_run_daily()
            self.assertEqual(child.call_count, 1)
        evidence = self.receipts()[0]['collection_failure']
        self.assertEqual(evidence['returncode'], 1)
        self.assertIs(evidence['timeout'], False)
        self.assertEqual(evidence['category'], 'unknown')
        self.assertIs(evidence['retryable'], False)
        self.assertEqual(evidence['complete_checkpoints'], 0)
        self.assertNotIn('SECRET', json.dumps(self.receipts()))
        self.assertEqual([r['state'] for r in self.receipts()], ['collection_failed'])
        self.assertFalse((self.workspace / 'daily.lock').exists())
        for log in (self.workspace / 'runs').glob('*/status.log'):
            self.assertNotIn('SECRET', log.read_text())

    def test_collection_timeout_never_publishes(self):
        import subprocess
        marker = b'COUNTY_COLLECTOR_FAILURE {"version":1,"category":"search_not_ready","stage":"startup","retryable":true}'
        with patch.object(self.workflow_runner.subprocess, 'run', side_effect=subprocess.TimeoutExpired('collector', 1, stderr=marker)) as child:
            with self.assertRaises(RuntimeError):
                self.workflow_run_daily()
            from datetime import timedelta
            self.now += timedelta(minutes=20)
            with self.assertRaises(self.workflow_runner.Blocked):
                self.workflow_run_daily()
        self.assertEqual(child.call_count, 1)
        self.assertEqual(self.receipts()[0]['state'], 'collection_failed')
        self.assertTrue(self.receipts()[0]['collection_failure']['timeout'])
        self.assertFalse(self.receipts()[0]['collection_failure']['retryable'])
        self.assertIsNone(self.receipts()[0]['collection_failure']['returncode'])

    def test_real_retryable_child_cools_down_then_fresh_success_and_next_day(self):
        # OFFLINE fixtures only: real subprocesses, no browser or remote calls.
        from datetime import timedelta
        repo = Path(__file__).resolve().parents[1]
        (self.package / 'local_daily_runner.py').write_bytes((repo / 'scraper/local_daily_runner.py').read_bytes())
        control = self.root / 'fixture-control'
        control.write_text('fail')
        calls = self.root / 'fixture-collection-calls'
        (self.package / 'local_edge_collector.py').write_text(
            'import sys,json,argparse\nfrom pathlib import Path\n'
            f'control=Path({str(control)!r}); calls=Path({str(calls)!r})\n'
            'with calls.open("a") as f: f.write("collect\\n")\n'
            'if control.read_text()=="fail":\n'
            ' print("SECRET PERSON https://private.invalid",file=sys.stderr)\n'
            ' print(\'COUNTY_COLLECTOR_FAILURE {"version":1,"category":"search_not_ready","stage":"startup","retryable":true}\',file=sys.stderr)\n'
            ' sys.exit(7)\n'
            'p=argparse.ArgumentParser();p.add_argument("--output");a,_=p.parse_known_args()\n'
            'Path(a.output).write_text(\'{"offline_fixture":true}\')\n')
        (self.package / 'local_source_handoff.py').write_text('''
import gzip,hashlib
from pathlib import Path
def publish_source(source, *, progress):
    progress(dict(state='dispatch_accepted',source_commit='a'*40,source_blob_sha='b'*40,
                  dispatch_started_at='2026-12-02T12:00:00Z'))
    return hashlib.sha256(gzip.compress(Path(source).read_bytes(),mtime=0)).hexdigest()
''')
        self.digest = self.workflow_runner.runtime_sha256(self.workflow_runtime)
        with self.assertRaisesRegex(RuntimeError, 'before publication'):
            self.workflow_run_daily()
        failed = next((self.workspace / 'runs').glob('*/receipt.json'))
        preserved = (failed.read_bytes(), failed.stat().st_mtime_ns)
        self.assertEqual(self.receipts()[0]['collection_failure']['returncode'], 7)
        self.assertEqual(self.receipts()[0]['collection_failure']['category'], 'search_not_ready')
        self.assertNotIn('SECRET', failed.read_text())
        self.now += timedelta(seconds=599)
        with self.assertRaisesRegex(self.workflow_runner.Blocked, 'cooldown'):
            self.workflow_run_daily()
        self.assertEqual(calls.read_text().splitlines(), ['collect'])
        self.now += timedelta(seconds=1)
        control.write_text('success')
        def complete(path, receipt):
            receipt.update(state='completed', processing_complete=True, downstream_complete=True)
            self.workflow_runner._save(path, receipt)
            return receipt
        with patch.object(self.workflow_runner, '_monitor', side_effect=complete):
            success = self.workflow_run_daily()
            self.assertEqual(success['state'], 'completed')
            self.assertNotEqual(Path(success['receipt_file']), failed)
            self.assertTrue(self.workflow_run_daily()['noop'])
            self.assertEqual(calls.read_text().splitlines(), ['collect', 'collect'])
            self.now += timedelta(days=1)
            result = self.workflow_runner.run_daily(self.workflow_runtime, self.workspace,
                expected_runtime_sha256=self.digest, local_day='2026-12-03')
            self.assertEqual(result['state'], 'completed')
        self.assertEqual(len(calls.read_text().splitlines()), 3)
        self.assertEqual((failed.read_bytes(), failed.stat().st_mtime_ns), preserved)

    def test_retry_limit_counts_all_same_day_attempts_not_uuid_order(self):
        from datetime import timedelta
        import subprocess
        marker = b'COUNTY_COLLECTOR_FAILURE {"version":1,"category":"date_readback_pending","stage":"search","retryable":true}\n'
        with patch.object(self.workflow_runner.subprocess, 'run', return_value=subprocess.CompletedProcess([], 9, b'', marker)) as child:
            for attempt in range(3):
                with self.assertRaisesRegex(RuntimeError, 'before publication'):
                    self.workflow_run_daily()
                self.now += timedelta(minutes=10)
            with self.assertRaisesRegex(self.workflow_runner.Blocked, 'attempt limit'):
                self.workflow_run_daily()
        self.assertEqual(child.call_count, 3)
        self.assertEqual(len(self.receipts()), 3)

    def test_unknown_legacy_and_security_failures_stay_held(self):
        from datetime import timedelta
        import subprocess
        for stderr in (b'Access denied', b'', b'COUNTY_COLLECTOR_FAILURE {"version":1,"category":"security_denial","stage":"startup","retryable":true}'):
            with self.subTest(stderr=stderr):
                self.workspace = self.root / ('private-' + str(len(list(self.root.iterdir()))))
                with patch.object(self.workflow_runner.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, b'', stderr)) as child:
                    with self.assertRaisesRegex(RuntimeError, 'before publication'):
                        self.workflow_run_daily()
                    self.now += timedelta(minutes=20)
                    with self.assertRaises(self.workflow_runner.Blocked):
                        self.workflow_run_daily()
                self.assertEqual(child.call_count, 1)
        self.workspace = self.root / 'legacy'
        self.seed('collection_failed', day='2026-12-02')
        with patch.object(self.workflow_runner.subprocess, 'run') as child:
            with self.assertRaises(self.workflow_runner.Blocked):
                self.workflow_run_daily()
        child.assert_not_called()

    def test_publication_evidence_on_failed_receipt_always_blocks_recollection(self):
        evidence = dict(version=1, category='search_not_ready', stage='startup', retryable=True,
                        returncode=1, timeout=False, complete_checkpoints=0)
        for field in ('source_sha256', 'publish_started_at', 'dispatch_response', 'source_commit', 'processing_run_id'):
            with self.subTest(field=field):
                self.workspace = self.root / ('mutation-' + field)
                self.seed('collection_failed', day='2026-12-02', collection_failure=evidence,
                          collection_failed_at='2026-12-02T11:00:00Z', **{field: None})
                with patch.object(self.workflow_runner.subprocess, 'run') as child:
                    with self.assertRaises(self.workflow_runner.Blocked):
                        self.workflow_run_daily()
                child.assert_not_called()
        for filename in ('source.json', 'source.json.partial', 'status.log'):
            with self.subTest(filename=filename):
                self.workspace = self.root / ('file-' + filename)
                self.seed('collection_failed', day='2026-12-02', collection_failure=evidence,
                          collection_failed_at='2026-12-02T11:00:00Z')
                folder = next((self.workspace / 'runs').iterdir())
                (folder / filename).write_text('2026-12-02T11:00:00Z publish_started\n')
                with patch.object(self.workflow_runner.subprocess, 'run') as child:
                    with self.assertRaises(self.workflow_runner.Blocked):
                        self.workflow_run_daily()
                child.assert_not_called()

    def test_complete_checkpoint_count_is_retained_without_private_rows(self):
        from scraper import local_edge_collector as native
        import subprocess
        def failure(args, **kwargs):
            directory = Path(args[args.index('--checkpoint-dir') + 1])
            native.save_window_checkpoint(directory, dict(start_date='2026-11-24', end_date='2026-11-30',
                source_total=0, pages=1, source_complete=True, records=[]), now_utc=self.now)
            (directory / '2026-12-01_2026-12-01.json').write_text('SECRET BROKEN ROW')
            return subprocess.CompletedProcess(args, 1, b'', b'SECRET EXCEPTION')
        with patch.object(self.workflow_runner.subprocess, 'run', side_effect=failure):
            with self.assertRaisesRegex(RuntimeError, 'before publication'):
                self.workflow_run_daily()
        self.assertEqual(self.receipts()[0]['collection_failure']['complete_checkpoints'], 1)
        self.assertNotIn('SECRET', json.dumps(self.receipts()))

    def test_cooldown_is_not_bypassed_at_operating_day_boundary(self):
        evidence = dict(version=1, category='search_not_ready', stage='startup', retryable=True,
                        returncode=1, timeout=False, complete_checkpoints=0)
        self.seed('collection_failed', day='2026-12-01', collection_failure=evidence,
                  collection_failed_at='2026-12-02T11:59:00Z')
        with patch.object(self.workflow_runner.subprocess, 'run', side_effect=self.execute) as child:
            with self.assertRaisesRegex(self.workflow_runner.Blocked, 'cooldown'):
                self.workflow_run_daily()
        child.assert_not_called()

    def test_prior_day_unknown_failure_is_not_permission_to_retry(self):
        self.seed('collection_failed', day='2026-12-01')
        with patch.object(self.workflow_runner.subprocess, 'run', side_effect=self.execute) as child:
            with self.assertRaises(self.workflow_runner.Blocked):
                self.workflow_run_daily()
        child.assert_not_called()

    def test_retryable_failure_cannot_override_known_accepted_or_multiple_active_runs(self):
        evidence = dict(version=1, category='search_not_ready', stage='startup', retryable=True,
                        returncode=1, timeout=False, complete_checkpoints=0)
        self.seed('collection_failed', day='2026-12-02', collection_failure=evidence,
                  collection_failed_at='2026-12-02T11:00:00Z')
        identity = dict(source_commit='a' * 40, source_blob_sha='b' * 40, source_sha256='c' * 64,
                        dispatch_started_at='2026-12-02T11:01:00Z')
        self.seed('dispatch_accepted', day='2026-12-02', **identity)
        with patch.object(self.workflow_runner.subprocess, 'run') as child:
            self.assertEqual(self.workflow_run_daily()['state'], 'dispatch_accepted')
            self.seed('monitoring', day='2026-12-02', **identity)
            with self.assertRaises(self.workflow_runner.Blocked):
                self.workflow_run_daily()
        child.assert_not_called()

    def test_completed_receipt_dominates_terminal_failed_receipts_in_any_order(self):
        import itertools
        for states in itertools.permutations(('collection_failed', 'processing_failed', 'completed')):
            with self.subTest(states=states):
                self.workspace = self.root / ('order-' + '-'.join(states))
                for state in states:
                    self.seed(state, day='2026-12-02', **(dict(processing_complete=True, downstream_complete=True) if state == 'completed' else {}))
                with patch.object(self.workflow_runner.subprocess, 'run') as child:
                    self.assertTrue(self.workflow_run_daily()['noop'])
                child.assert_not_called()

    def test_diagnostic_parser_rejects_unsafe_or_ambiguous_markers(self):
        runner = self.workflow_runner
        good = dict(version=1, category='search_not_ready', stage='startup', retryable=True)
        for document in (dict(good, version=True), dict(good, version=2), dict(good, stage='pagination'),
                         dict(good, retryable=1), dict(good, category='SECRET PERSON'),
                         dict(good, error='SECRET'), dict(good, category=['search_not_ready'])):
            with self.subTest(document=document):
                result = runner._collector_diagnostic(runner._FAILURE_PREFIX + json.dumps(document).encode())
                self.assertFalse(result['retryable'])
                self.assertNotIn('SECRET', json.dumps(result))
        raw = runner._FAILURE_PREFIX + json.dumps(good).encode()
        for invalid in (raw + b'\n' + raw, raw + b'x' * 300, b'x' * 65537,
                        runner._FAILURE_PREFIX + b'{"version":1,"version":1,"category":"search_not_ready","stage":"startup","retryable":true}'):
            self.assertFalse(runner._collector_diagnostic(invalid)['retryable'])

    def test_wrong_publisher_hash_is_ambiguous_and_cannot_retry(self):
        import subprocess
        def execute(args, **kwargs):
            result = self.execute(args, **kwargs)
            return result if '-m' in args else subprocess.CompletedProcess(args, 0, json.dumps('0' * 64).encode(), b'')
        with patch.object(self.workflow_runner.subprocess, 'run', side_effect=execute):
            with self.assertRaises(self.workflow_runner.Blocked):
                self.workflow_run_daily()
        self.assertEqual(self.receipts()[0]['state'], 'ambiguous')
        with patch.object(self.workflow_runner.subprocess, 'run') as child:
            with self.assertRaises(self.workflow_runner.Blocked):
                self.workflow_run_daily()
        child.assert_not_called()

    def test_publish_failure_after_possible_mutation_blocks_next_day(self):
        import subprocess
        def execute(args, **kwargs):
            if '-m' not in args:
                raise subprocess.TimeoutExpired('publisher', 600)
            return self.execute(args, **kwargs)
        with patch.object(self.workflow_runner.subprocess, 'run', side_effect=execute):
            with self.assertRaises(self.workflow_runner.Blocked):
                self.workflow_run_daily()
        with patch.object(self.workflow_runner.subprocess, 'run') as child:
            with self.assertRaises(self.workflow_runner.Blocked):
                self.workflow_runner.run_daily(self.workflow_runtime, self.workspace,
                    expected_runtime_sha256=self.digest, local_day='2026-12-03')
        child.assert_not_called()
        self.assertEqual(self.receipts()[0]['state'], 'ambiguous')

    def test_accepted_is_never_complete_and_repeat_does_not_republish(self):
        with patch.object(self.workflow_runner.subprocess, 'run', side_effect=self.execute):
            receipt = self.workflow_run_daily()
        self.assertIs(receipt['processing_complete'], False)
        self.assertIs(receipt['downstream_complete'], False)
        with patch.object(self.workflow_runner.subprocess, 'run') as child:
            self.assertEqual(self.workflow_run_daily()['state'], 'dispatch_accepted')
        child.assert_not_called()
        self.assertEqual(len(self.receipts()), 1)

    def test_previous_crash_after_publish_started_is_blocked(self):
        self.seed('publish_started')
        with patch.object(self.workflow_runner.subprocess, 'run') as child:
            with self.assertRaises(self.workflow_runner.Blocked):
                self.workflow_run_daily()
        child.assert_not_called()

    def test_crash_during_collection_is_fail_closed(self):
        self.seed('collecting')
        with patch.object(self.workflow_runner.subprocess, 'run') as child:
            with self.assertRaises(self.workflow_runner.Blocked):
                self.workflow_run_daily()
        child.assert_not_called()

    def test_lock_prevents_concurrent_processes(self):
        self.workspace.mkdir()
        (self.workspace / 'daily.lock').write_text('previous process')
        with patch.object(self.workflow_runner.subprocess, 'run') as child:
            with self.assertRaises(self.workflow_runner.Blocked):
                self.workflow_run_daily()
        child.assert_not_called()
        self.assertEqual((self.workspace / 'daily.lock').read_text(), 'previous process')

    def test_only_verified_completed_same_day_is_noop(self):
        self.seed('completed', day='2026-12-02', processing_complete=True, downstream_complete=True)
        with patch.object(self.workflow_runner.subprocess, 'run') as child:
            receipt = self.workflow_run_daily()
        child.assert_not_called()
        self.assertTrue(receipt['noop'])

    def test_incomplete_completion_receipt_is_blocked(self):
        self.seed('completed', day='2026-12-02', processing_complete=True, downstream_complete=False)
        with self.assertRaises(self.workflow_runner.Blocked):
            self.workflow_run_daily()

    def test_ambiguity_is_not_hidden_by_another_completed_receipt(self):
        self.seed('completed', day='2026-12-02', processing_complete=True, downstream_complete=True)
        self.seed('publish_started')
        with self.assertRaises(self.workflow_runner.Blocked):
            self.workflow_run_daily()

    def test_activation_opt_in_and_dependency_path_preserved(self):
        with patch.dict('os.environ', {'PYTHONPATH': 'existing-dependency-path'}):
            with patch.object(self.workflow_runner.subprocess, 'run', side_effect=self.execute):
                self.workflow_run_daily(activate_window=True)
        args, options = self.calls[0]
        self.assertIn('--activate-window', args)
        self.assertTrue(options['env']['PYTHONPATH'].endswith('existing-dependency-path'))

    def test_corrupt_receipt_is_fail_closed(self):
        self.seed('collecting')
        next((self.workspace / 'runs').glob('*/receipt.json')).write_text('not JSON')
        with patch.object(self.workflow_runner.subprocess, 'run') as child:
            with self.assertRaises(self.workflow_runner.Blocked):
                self.workflow_run_daily()
        child.assert_not_called()

    def test_workspace_inside_runtime_rejected_without_subprocess(self):
        with patch.object(self.workflow_runner.subprocess, 'run') as child:
            with self.assertRaises(ValueError):
                self.workflow_runner.run_daily(self.workflow_runtime, self.workflow_runtime / 'private', expected_runtime_sha256=self.digest)
        child.assert_not_called()
        self.assertFalse((self.workflow_runtime / 'private').exists())

    def test_unhashable_receipt_state_is_blocked(self):
        self.seed('collecting')
        path = next((self.workspace / 'runs').glob('*/receipt.json'))
        path.write_text(json.dumps({'state': [], 'local_day': '2026-12-01'}))
        with patch.object(self.workflow_runner.subprocess, 'run') as child:
            with self.assertRaises(self.workflow_runner.Blocked):
                self.workflow_run_daily()
        child.assert_not_called()

    def test_real_child_processes_reject_invalid_source_before_network(self):
        # Real subprocess integration, but FAKE collector and invalid fixture;
        # the real strict publisher must reject before any GitHub invocation.
        repo = Path(__file__).resolve().parents[1]
        for name in ('local_source_handoff.py', 'local_source_bounds.py', 'local_daily_runner.py'):
            (self.package / name).write_bytes((repo / 'scraper' / name).read_bytes())
        network_marker = self.root / 'NETWORK_WAS_REACHED'
        with (self.package / 'local_source_handoff.py').open('a') as stream:
            stream.write('\ndef _gh(*args, **kwargs):\n'
                         '    from pathlib import Path\n'
                         f'    Path({str(network_marker)!r}).touch()\n'
                         '    raise AssertionError("NETWORK MUST NOT BE REACHED")\n')
        (self.package / 'local_edge_collector.py').write_text(
            'import argparse\nfrom pathlib import Path\np=argparse.ArgumentParser()\n'
            'p.add_argument("--output")\na,unknown=p.parse_known_args()\n'
            'Path(a.output).write_text("{}")\n')
        self.digest = self.workflow_runner.runtime_sha256(self.workflow_runtime)
        with self.assertRaises(self.workflow_runner.Blocked):
            self.workflow_run_daily()
        receipt = self.receipts()[0]
        self.assertEqual(receipt['state'], 'ambiguous')
        self.assertEqual(Path(receipt['source_file']).read_bytes(), b'{}')
        self.assertFalse(receipt['processing_complete'])
        self.assertFalse(network_marker.exists())

    def test_real_children_persist_actual_offline_dispatch_details(self):
        # Real Python children, synthetic source and an in-process gh substitute.
        from test_local_source_handoff import synthetic_published_manifest
        repo = Path(__file__).resolve().parents[1]
        for name in ('local_source_handoff.py', 'local_source_bounds.py', 'local_daily_runner.py'):
            (self.package / name).write_bytes((repo / 'scraper' / name).read_bytes())
        raw = json.dumps(synthetic_published_manifest(7))
        (self.package / 'local_edge_collector.py').write_text(
            'import argparse\nfrom pathlib import Path\np=argparse.ArgumentParser()\n'
            'p.add_argument("--output")\na,unknown=p.parse_known_args()\n'
            f'Path(a.output).write_text({raw!r})\n')
        with (self.package / 'local_source_handoff.py').open('a') as stream:
            stream.write('''
# OFFLINE TEST SUBSTITUTE: never invoke the real CLI.
import base64
_utcnow = lambda: datetime(2026,11,24,12,tzinfo=timezone.utc)
_offline_uploaded = []
def _gh(args, payload=None, allow_missing=False):
    if allow_missing:
        return None
    if '--method' in args:
        method = args[args.index('--method') + 1]
        if method == 'PUT':
            _offline_uploaded.append(base64.b64decode(payload['content']))
            return json.dumps({'commit': {'sha': 'a' * 40}}).encode()
        assert method == 'POST' and payload['return_run_details'] is True
        assert 'X-GitHub-Api-Version: 2022-11-28' in args
        return json.dumps(dict(workflow_run_id=123,
            run_url=f'https://api.github.com/repos/{REPOSITORY}/actions/runs/123',
            html_url=f'https://github.com/{REPOSITORY}/actions/runs/123')).encode()
    if not _offline_uploaded:
        return b''
    body = _offline_uploaded[0]
    sha = hashlib.sha1(b'blob ' + str(len(body)).encode() + b'\\0' + body).hexdigest()
    obj = dict(sha=sha, size=len(body))
    if '/git/blobs/' in args[-1]:
        obj.update(encoding='base64', content=base64.b64encode(body).decode())
    return json.dumps(obj).encode()
''')
        self.digest = self.workflow_runner.runtime_sha256(self.workflow_runtime)
        result = self.workflow_run_daily()
        self.assertEqual(result['state'], 'dispatch_accepted')
        self.assertEqual(result['dispatch_response']['workflow_run_id'], 123)
        self.assertEqual(result['source_commit'], 'a' * 40)
        self.assertFalse(result['processing_complete'])
        states = (Path(result['receipt_file']).parent / 'status.log').read_text()
        self.assertIn('source_verified', states)
        self.assertIn('dispatch_started', states)
        self.assertNotIn('Fixture', states)

    def test_cli_is_sanitized_on_failure(self):
        import contextlib
        import io
        err = io.StringIO()
        with patch.object(self.workflow_runner, 'run_daily', side_effect=self.workflow_runner.Blocked('SECRET ROW')):
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as stopped:
                self.workflow_runner.main(['--runtime-dir', str(self.workflow_runtime), '--runtime-sha256', self.digest,
                                  '--workspace', str(self.workspace)])
        self.assertEqual(stopped.exception.code, 1)
        self.assertNotIn('SECRET', err.getvalue())


class CompletionTests(unittest.TestCase):
    def setUp(self):
        self.r = importlib.import_module('scraper.local_daily_runner')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'receipt.json'
        self.receipt = dict(state='dispatch_accepted', local_day='2026-12-02',
            source_commit='a' * 40, source_blob_sha='b' * 40, source_sha256='c' * 64,
            dispatch_started_at='2026-12-02T12:00:00+00:00', dispatch_response=None,
            processing_complete=False, downstream_complete=False)
        self.workflow_run = dict(id=123, path='.github/workflows/main.yml', event='workflow_dispatch',
            repository={'full_name': self.r.REPOSITORY},
            head_branch='main', head_sha='a' * 40, created_at='2026-12-02T12:00:01Z',
            status='completed', conclusion='success')
        self.document = dict(processing_run_id='123', source_sha256='c' * 64,
                             scrape_complete=True, total=0, records=[])
        self.r._save(self.path, self.receipt)

    def test_cross_day_accepted_resumes_reads_without_new_child(self):
        runtime = Path(self.temp.name) / 'runtime'
        package = runtime / 'scraper'
        package.mkdir(parents=True)
        for name in ('local_edge_collector', 'local_source_handoff', 'local_source_bounds', 'local_daily_runner'):
            (package / (name + '.py')).write_text('# offline')
        workspace = Path(self.temp.name) / 'private'
        folder = workspace / 'runs' / 'existing'
        folder.mkdir(parents=True)
        self.path = folder / 'receipt.json'
        self.receipt['receipt_file'] = str(self.path)
        self.r._save(self.path, self.receipt)
        with patch.object(self.r.subprocess, 'run') as child, \
             patch.object(self.r, '_monitor', return_value=self.receipt) as monitor:
            result = self.r.run_daily(runtime, workspace,
                expected_runtime_sha256=self.r.runtime_sha256(runtime), local_day='2026-12-03')
        child.assert_not_called()
        monitor.assert_called_once()
        self.assertEqual(result['local_day'], '2026-12-02')

    def test_publisher_child_durably_saves_every_event(self):
        from scraper import local_source_handoff as h
        observed = []
        def publish(source, *, progress):
            for event in [dict(state='uploaded', source_commit='a' * 40),
                          dict(state='source_verified', source_blob_sha='b' * 40),
                          dict(state='dispatch_started', dispatch_started_at='2026-12-02T12:00:00+00:00'),
                          dict(state='dispatch_accepted', dispatch_response=None)]:
                progress(event)
                observed.append(json.loads(self.path.read_text())['state'])
            return 'c' * 64
        self.receipt['state'] = 'publish_started'
        self.r._save(self.path, self.receipt)
        with patch.object(h, 'publish_source', side_effect=publish):
            self.assertEqual(self.r._publisher_child('offline.json', self.path), 'c' * 64)
        self.assertEqual(observed, ['uploaded', 'source_verified', 'dispatch_started', 'dispatch_accepted'])

    def test_operating_day_rolls_at_twelve_utc(self):
        from datetime import datetime, timezone
        self.assertEqual(self.r._operating_day(datetime(2026,12,3,11,59,tzinfo=timezone.utc)), '2026-12-02')
        self.assertEqual(self.r._operating_day(datetime(2026,12,3,12,tzinfo=timezone.utc)), '2026-12-03')

    def test_ambiguous_listing_is_durable_safehold(self):
        other = dict(self.workflow_run, id=124)
        with patch.object(self.r, '_api', return_value={'workflow_runs': [self.workflow_run, other], 'total_count': 2}):
            with self.assertRaises(self.r.Blocked):
                self.r._monitor(self.path, self.receipt)
        self.assertEqual(json.loads(self.path.read_text())['state'], 'ambiguous')

    def test_failed_exact_run_is_terminal_and_same_day_noop(self):
        self.receipt['processing_run_id'] = '123'
        with patch.object(self.r, '_api', return_value=dict(self.workflow_run, conclusion='failure')):
            result = self.r._monitor(self.path, self.receipt)
        self.assertEqual(result['state'], 'processing_failed')
        self.assertFalse(result['processing_complete'])
        runs = self.path.parent / 'runs'
        folder = runs / 'failed'
        folder.mkdir(parents=True)
        (folder / 'receipt.json').write_text(json.dumps(result))
        with self.assertRaises(self.r.Blocked):
            self.r._guard_receipts(runs, '2026-12-02')
        self.assertIsNone(self.r._guard_receipts(runs, '2026-12-03'))

    def test_listing_filters_wrong_event_branch_workflow_time_and_blob(self):
        wrong = [dict(self.workflow_run, id=1, event='push'),
                 dict(self.workflow_run, id=2, head_branch='other'),
                 dict(self.workflow_run, id=3, path='.github/workflows/pages.yml'),
                 dict(self.workflow_run, id=4, created_at='2026-12-01T12:00:00Z'),
                 dict(self.workflow_run, id=5, head_sha='d' * 40)]
        with patch.object(self.r, '_api', return_value={'workflow_runs': wrong + [self.workflow_run], 'total_count': 6}), \
             patch.object(self.r, '_blob', return_value=('e' * 40, b'fixture')):
            self.assertEqual(self.r._correlate(self.receipt), '123')

    def test_advanced_head_requires_exact_verified_source_blob(self):
        advanced = dict(self.workflow_run, head_sha='d' * 40)
        with patch.object(self.r, '_blob', return_value=('b' * 40, b'fixture')) as blob:
            self.assertTrue(self.r._qualified(advanced, self.receipt))
        self.assertEqual(blob.call_args.args, ('data/local_county_source.json.gz', 'd' * 40))

    def test_main_response_id_is_read_and_revalidated(self):
        self.receipt['dispatch_response'] = dict(workflow_run_id=123,
            run_url=f'https://api.github.com/repos/{self.r.REPOSITORY}/actions/runs/123',
            html_url=f'https://github.com/{self.r.REPOSITORY}/actions/runs/123')
        with patch.object(self.r, '_api', return_value=self.workflow_run) as api:
            self.assertEqual(self.r._correlate(self.receipt), '123')
        self.assertTrue(api.call_args.args[0].endswith('/actions/runs/123'))
        with patch.object(self.r, '_api', return_value=dict(self.workflow_run, event='push')):
            with self.assertRaises(self.r.Blocked):
                self.r._correlate(self.receipt)

    def test_provenance_requires_literal_id_digest_complete_count(self):
        self.receipt['processing_run_id'] = '123'
        for fields in ({'processing_run_id': 123}, {'processing_run_id': '124'},
                       {'source_sha256': 'd' * 64}, {'scrape_complete': 1},
                       {'total': True}, {'total': 1}, {'records': None}):
            with self.subTest(fields=fields), self.assertRaises(self.r.Blocked):
                self.r._canonical(dict(self.document, **fields), self.receipt)
        first = self.r._canonical(self.document, self.receipt)
        self.assertEqual(first, self.r._canonical(dict(reversed(list(self.document.items()))), self.receipt))

    def test_same_second_pages_once_with_durable_receipt_and_read_only_resume(self):
        from datetime import datetime, timezone
        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 2, 12, 5, 0, 500000, tzinfo=timezone.utc).astimezone(tz)
        self.receipt['processing_run_id'] = '123'
        now = [0.0]
        pages = dict(id=456, path='.github/workflows/pages.yml', head_branch='main',
                     repository={'full_name': self.r.REPOSITORY},
                     event='workflow_dispatch', created_at='2026-12-02T12:05:00Z',
                     status='completed', conclusion='success')
        def api(endpoint):
            return pages if endpoint.endswith('/456') else self.workflow_run
        def dispatch():
            self.assertEqual(json.loads(self.path.read_text())['state'], 'pages_dispatch_started')
            return b'https://github.com/MavericktheInvestor/Bexar-Scraped-Leads/actions/runs/456\n'
        def public(rid):
            if now[0] >= 150:
                return self.document
            raise OSError('not yet published')
        with patch('time.monotonic', side_effect=lambda: now[0]), \
             patch('time.sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds)), \
             patch.object(self.r, 'datetime', FrozenDateTime), \
             patch.object(self.r, '_api', side_effect=api) as reads, \
             patch.object(self.r, '_repository_records', return_value=self.document), \
             patch.object(self.r, '_public_records', side_effect=public), \
             patch.object(self.r, '_dispatch_pages', side_effect=dispatch) as write:
            with self.assertRaisesRegex(self.r.Blocked, 'Monitor time budget exhausted'):
                self.r._monitor(self.path, self.receipt, timeout=135)
            saved = json.loads(self.path.read_text())
            self.assertEqual(saved['state'], 'pages_monitoring')
            self.assertEqual(saved['pages_dispatch_started_at'], '2026-12-02T12:05:00+00:00')
            self.assertEqual(saved['pages_run_id'], '456')
            self.assertTrue(saved['processing_complete'])
            self.assertFalse(saved['downstream_complete'])
            self.assertEqual(reads.call_args.args[0], f'{self.r.PREFIX}/actions/runs/456')
            write.assert_called_once()
            result = self.r._monitor(self.path, saved, timeout=60, poll=15)
        self.assertEqual(result['state'], 'completed')
        self.assertEqual(result['pages_run_id'], '456')
        self.assertTrue(result['processing_complete'])
        self.assertTrue(result['downstream_complete'])
        self.assertEqual(json.loads(self.path.read_text()), result)
        write.assert_called_once()
        self.assertEqual(now[0], 150)

    def test_unknown_pages_post_resumes_public_reads_never_redispatches(self):
        self.receipt.update(processing_run_id='123', state='pages_dispatch_started',
                            pages_dispatch_started_at='2026-12-02T13:00:00Z')
        now = [0.0]
        with patch('time.monotonic', side_effect=lambda: now[0]), \
             patch('time.sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds)), \
             patch.object(self.r, '_api', return_value=self.workflow_run), \
             patch.object(self.r, '_repository_records', return_value=self.document), \
             patch.object(self.r, '_public_records', side_effect=[OSError('wait'), self.document]), \
             patch.object(self.r, '_dispatch_pages') as write:
            self.assertEqual(self.r._monitor(self.path, self.receipt, bridge_wait=0)['state'], 'completed')
        write.assert_not_called()

    def test_expired_budget_after_public_read_cannot_start_pages_write(self):
        self.receipt['processing_run_id'] = '123'
        now = [0.0]
        def public(rid):
            now[0] = 6000
            raise OSError('late')
        with patch('time.monotonic', side_effect=lambda: now[0]), \
             patch('time.sleep'), patch.object(self.r, '_api', return_value=self.workflow_run), \
             patch.object(self.r, '_repository_records', return_value=self.document), \
             patch.object(self.r, '_public_records', side_effect=public), \
             patch.object(self.r, '_dispatch_pages') as write:
            with self.assertRaises(self.r.Blocked):
                self.r._monitor(self.path, self.receipt, bridge_wait=0)
        write.assert_not_called()
        self.assertNotIn('pages_dispatch_started_at', self.receipt)

    def test_pages_dispatch_receipt_failure_prevents_write(self):
        self.receipt['processing_run_id'] = '123'
        self.receipt['processing_complete'] = True
        self.receipt['records_sha256'] = self.r._canonical(self.document, self.receipt)
        with patch.object(self.r, '_api', return_value=self.workflow_run), \
             patch.object(self.r, '_repository_records', return_value=self.document), \
             patch.object(self.r, '_public_records', side_effect=OSError('wait')), \
             patch.object(self.r, '_save', side_effect=OSError('disk full')), \
             patch.object(self.r, '_dispatch_pages') as write:
            with self.assertRaises(OSError):
                self.r._monitor(self.path, self.receipt, bridge_wait=0)
        write.assert_not_called()

    def test_source_head_blob_uses_source_limit_not_dashboard_limit(self):
        import base64
        import hashlib
        body = b'offline' * 10
        sha = hashlib.sha1(b'blob ' + str(len(body)).encode() + b'\0' + body).hexdigest()
        meta = {'sha': sha, 'size': len(body)}
        blob = dict(meta, encoding='base64', content=base64.b64encode(body).decode())
        with patch.object(self.r, 'MAX_JSON', 32), patch.object(self.r, '_api', side_effect=[meta, blob]):
            self.assertEqual(self.r._blob('data/local_county_source.json.gz', 'd' * 40), (sha, body))

    def test_zero_workflow_id_cannot_be_followed(self):
        with self.assertRaises(self.r.Blocked):
            self.r._id(0)

    def test_immutable_records_blob_checks_metadata_and_git_hash(self):
        import base64
        import hashlib
        body = json.dumps(self.document).encode()
        sha = hashlib.sha1(b'blob ' + str(len(body)).encode() + b'\0' + body).hexdigest()
        meta = {'sha': sha, 'size': len(body)}
        blob = dict(meta, encoding='base64', content=base64.encodebytes(body).decode())
        with patch.object(self.r, '_api', side_effect=[meta, blob]) as api:
            self.assertEqual(self.r._repository_records(), self.document)
        self.assertIn('/contents/dashboard/records.json?ref=main', api.call_args_list[0].args[0])
        self.assertTrue(api.call_args_list[1].args[0].endswith('/git/blobs/' + sha))
        bad = dict(blob, content=base64.b64encode(b'x' * len(body)).decode())
        with patch.object(self.r, '_api', side_effect=[meta, bad]), self.assertRaises(self.r.Blocked):
            self.r._repository_records()

    def test_public_request_is_fixed_no_auth_no_redirect_and_bounded(self):
        from unittest.mock import MagicMock
        import urllib.request
        for scenario in ('valid', 'redirect', 'oversize'):
            with self.subTest(scenario=scenario):
                opener = MagicMock()
                response = opener.open.return_value.__enter__.return_value
                url = 'https://mavericktheinvestor.github.io/Bexar-Scraped-Leads/records.json?daily_run=123'
                response.geturl.return_value = 'https://evil.invalid/' if scenario == 'redirect' else url
                response.status = 200
                response.read.return_value = (b'x' * (self.r.MAX_JSON + 1) if scenario == 'oversize'
                                              else json.dumps(self.document).encode())
                with patch.object(urllib.request, 'build_opener', return_value=opener) as build:
                    if scenario == 'valid':
                        self.assertEqual(self.r._public_records('123'), self.document)
                    else:
                        with self.assertRaises(self.r.Blocked):
                            self.r._public_records('123')
                request = opener.open.call_args.args[0]
                self.assertEqual(request.full_url, url)
                self.assertEqual(dict(request.header_items()), {'Accept': 'application/json'})
                self.assertLessEqual(opener.open.call_args.kwargs['timeout'], 30)
                handler = build.call_args.args[0]()
                self.assertIsNone(handler.redirect_request(None, None, 302, '', {}, 'https://evil.invalid/'))
                if scenario != 'redirect':
                    response.read.assert_called_once_with(self.r.MAX_JSON + 1)

    def test_direct_response_is_strictly_revalidated_before_run_read(self):
        self.receipt['dispatch_response'] = {'workflow_run_id': 123, 'run_url': 'https://evil.invalid/',
            'html_url': f'https://github.com/{self.r.REPOSITORY}/actions/runs/123'}
        with patch.object(self.r, '_api') as api:
            with self.assertRaises((ValueError, self.r.Blocked)):
                self.r._correlate(self.receipt)
        api.assert_not_called()

    def test_run_repository_identity_is_required(self):
        for repository in (None, {}, {'full_name': 'someone/else'}):
            run = dict(self.workflow_run, repository=repository)
            self.assertFalse(self.r._qualified(run, self.receipt))

    def test_exact_run_and_public_provenance_complete_without_pages_write(self):
        reads = []
        def api(endpoint):
            reads.append(endpoint)
            return {'workflow_runs': [self.workflow_run], 'total_count': 1} if '/workflows/' in endpoint else self.workflow_run
        with patch.object(self.r, '_api', side_effect=api), \
             patch.object(self.r, '_repository_records', return_value=self.document), \
             patch.object(self.r, '_public_records', return_value=self.document), \
             patch.object(self.r, '_dispatch_pages') as pages:
            result = self.r._monitor(self.path, self.receipt)
        self.assertEqual(result['state'], 'completed')
        self.assertEqual(result['processing_run_id'], '123')
        self.assertTrue(result['processing_complete'])
        self.assertTrue(result['downstream_complete'])
        pages.assert_not_called()
        self.assertEqual(json.loads(self.path.read_text())['state'], 'completed')

if __name__ == '__main__':
    unittest.main()
