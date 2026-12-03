#!/usr/bin/env python3
"""Keep DNF consumers on the managed source while preserving recovery copies."""
import hashlib
import json
import os
from pathlib import Path

archive = Path(os.environ['CNPL_REPO_ARCHIVE_DIR'])
changed = False
for source in sorted(Path('/etc/yum.repos.d').glob('*.repo')):
    if source.name == 'cnpl-private.repo':
        continue
    content = source.read_bytes()
    digest = hashlib.sha256(content).hexdigest()[:16]
    saved = archive / f'{source.name}.{digest}.disabled'
    if saved.exists():
        if saved.read_bytes() != content:
            raise RuntimeError(f'Archive content mismatch for {source.name}')
        source.unlink()
    else:
        source.rename(saved)
    changed = True
print(json.dumps({'changed': changed}))
