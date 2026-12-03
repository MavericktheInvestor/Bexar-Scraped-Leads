import unittest
from pathlib import Path
import yaml


class WorkflowTests(unittest.TestCase):
    def test_manual_only_audit_default_no_raw_artifacts_or_remote_write_permissions(self):
        path = Path(__file__).resolve().parents[1] / '.github/workflows/combined_trace_master.yml'
        self.assertTrue(path.exists(), 'One-time workflow missing')
        workflow = yaml.safe_load(path.read_text())
        triggers = workflow.get('on', workflow.get(True))
        self.assertEqual(set(triggers), {'workflow_dispatch'})
        self.assertEqual(triggers['workflow_dispatch']['inputs']['mode']['default'], 'audit')
        self.assertEqual(workflow['permissions'], {'contents': 'read'})
        self.assertFalse(workflow['concurrency']['cancel-in-progress'])
        steps = workflow['jobs']['combine']['steps']
        checkout = next(s for s in steps if s.get('uses', '').startswith('actions/checkout'))
        self.assertEqual(checkout['with']['fetch-depth'], 0)
        self.assertFalse(checkout['with']['persist-credentials'])
        uploads = [s for s in steps if s.get('uses', '').startswith('actions/upload-artifact')]
        self.assertEqual(len(uploads), 1)
        self.assertEqual(uploads[0]['with']['path'], 'combined-master-audit.json')
        runs = '\n'.join(s.get('run', '') for s in steps)
        self.assertNotIn('git push', runs)
        self.assertNotIn('tee ', runs)
        self.assertNotIn('set -x', runs)
        self.assertIn('combined_trace_master.py', runs)


if __name__ == '__main__':
    unittest.main()
