#!/usr/bin/env python3
"""Run Day-2 unit tests and four original suites without SDK/network access."""
import argparse
import os
from pathlib import Path
import runpy
import subprocess
import sys
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXISTING = (
    'modules/observability/cluster-alloy/test_collection.py',
    'modules/observability/lgt-edge/test-check-dashboards.py',
    'modules/observability/self-heal/test-webhook.py',
    'modules/security-dr/dr-backup/test_retention.py',
)


def retention_sdk_imports():
    """Only import placeholders; the original test uses MemoryS3, never an SDK client."""
    def forbidden_client(*args, **kwargs):
        raise AssertionError('The offline retention fixture must never create an SDK client')

    class Config:
        def __init__(self, **kwargs):
            self.options = kwargs

    class ClientError(Exception):
        def __init__(self, response, operation):
            self.response = response
            super().__init__('offline SDK fixture error')

    modules = {name: types.ModuleType(name) for name in (
        'boto3', 'boto3.s3', 'boto3.s3.transfer', 'botocore', 'botocore.config', 'botocore.exceptions')}
    modules['boto3'].client = forbidden_client
    modules['boto3.s3.transfer'].TransferConfig = Config
    modules['botocore.config'].Config = Config
    modules['botocore.exceptions'].ClientError = ClientError
    sys.modules.update(modules)
    print('Retention fixture: SDK imports substituted; original backup/retention algorithm unchanged.', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--existing', choices=EXISTING, help=argparse.SUPPRESS)
    args = parser.parse_args()
    from offline_guard import install
    install()
    if args.existing:
        target = ROOT / args.existing
        if args.existing.endswith('test_retention.py'):
            retention_sdk_imports()
        sys.path.insert(0, str(target.parent))
        sys.argv = [str(target)]
        runpy.run_path(str(target), run_name='__main__')
        return 0
    sys.path.insert(0, str(ROOT))
    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.discover(str(ROOT / 'tests'), pattern='test_*.py'))
    success = result.wasSuccessful()
    for relative in EXISTING:
        print(f'\nOriginal offline suite: {relative}', flush=True)
        completed = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--existing', relative],
                                   cwd=ROOT, env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1',
                                                  'AWS_EC2_METADATA_DISABLED': 'true'}, check=False)
        success = success and completed.returncode == 0
    return 0 if success else 1


if __name__ == '__main__':
    raise SystemExit(main())
