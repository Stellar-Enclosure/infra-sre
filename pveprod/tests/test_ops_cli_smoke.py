import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / 'tests/cli_probe.py'


class CliSmokeTest(unittest.TestCase):
    def invoke(self, script, arguments):
        with tempfile.TemporaryDirectory() as directory:
            env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1',
                   'CNPL_SECRETS_DIR': str(Path(directory) / 'never-open-secrets'),
                   'CNPL_PKI_DIR': str(Path(directory) / 'never-open-pki')}
            command = ([sys.executable, '-B', str(PROBE)] if script.endswith('.py') else ['bash'])
            return subprocess.run([*command, str(ROOT / 'ops' / script), *arguments],
                                  cwd=directory, env=env, capture_output=True, text=True, timeout=20)

    def test_every_public_tool_help_is_offline_from_an_unrelated_directory(self):
        for path in sorted((ROOT / 'ops').iterdir()):
            if path.suffix not in {'.py', '.sh'}:
                continue
            with self.subTest(tool=path.name):
                result = self.invoke(path.name, ['--help'])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(result.stdout.strip())

    def test_every_public_tool_plan_and_tls_profile_is_offline(self):
        cases = {
            'pg-tunnel.py': [['status', '--dry-run'], ['up', '--dry-run']],
            'harbor-project.py': [['--stage', str(stage), '--dry-run'] for stage in (11, 12, 13)],
            'rotate-tls.py': [[target, '--dry-run'] for target in ('rgw', 'baseline')],
            'retire-baseline.py': [['--dry-run'], []],
            'dr-status.py': [['--dry-run']],
            'expand-osd.sh': [['--from-gib', '120', '--to-gib', '180', '--dry-run', 'expand', '0']],
            'expand-osd-180-to-210.sh': [['--dry-run', 'expand', '0']],
        }
        for script, variants in cases.items():
            for arguments in variants:
                with self.subTest(tool=script, arguments=arguments):
                    result = self.invoke(script, arguments)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(result.stdout.strip())
