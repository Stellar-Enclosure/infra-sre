"""Import or inspect moved drill sources without executing any drill action."""
from pathlib import Path
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


class DrillPathTest(unittest.TestCase):
    def test_learning_uses_the_actual_shared_checks_without_running_identity(self):
        before = sys.path[:]
        bytecode = sys.dont_write_bytecode
        try:
            with patch.dict(sys.modules):
                sys.modules.pop('cluster', None)
                fixture = runpy.run_path(str(ROOT / 'drills/rancher-fleet-learning/setup.py'),
                                         run_name='offline_drill_fixture')
                self.assertEqual(fixture['ANSIBLE'], ROOT / 'ansible')
                self.assertEqual(fixture['OWNER'], 'cnpl-0704-learning')
                self.assertTrue((fixture['ANSIBLE'] / 'ansible.cfg').is_file())
        finally:
            sys.path[:] = before
            sys.dont_write_bytecode = bytecode

    def test_s3_drill_reads_both_modules_and_keeps_restore_identity(self):
        source = (ROOT / 'drills/check-s3-independence').read_text()
        for variable in ('gateway', 'rgw'):
            relative = re.search(r'^' + variable + r'="\$source_root/([^"\n]+)"', source, re.M).group(1)
            self.assertTrue((ROOT / relative).is_file())
        self.assertNotIn('$here/', source)
        self.assertIn('trap restore EXIT', source)
        self.assertIn('--unit=cnpl-0801-gateway-restore', source)
        self.assertIn('test "$(hostname -s)" = admin', source)
        self.assertLess(source.index('Missing module input:'), source.index('$(hostname -s)'))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'drills').mkdir()
            (root / 'bin').mkdir()
            script = root / 'drills/check-s3-independence'
            shutil.copyfile(ROOT / 'drills/check-s3-independence', script)
            dirname = root / 'bin/dirname'
            dirname.write_text('#!/bin/sh\nprintf "%s\\n" "' + str(script.parent) + '"\n')
            dirname.chmod(0o700)
            environment = {key: value for key, value in os.environ.items() if key not in {'BASH_ENV', 'ENV'}}
            result = subprocess.run(['/bin/bash', str(script), 'unused-client'],
                                    env={**environment, 'PATH': str(root / 'bin')},
                                    capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 1)
            self.assertIn('Missing module input:', result.stderr)
            self.assertNotIn('command not found', result.stderr)
