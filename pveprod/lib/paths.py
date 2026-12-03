"""Resolve operator paths without opening credentials or inspecting a cluster."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Mapping


@dataclass(frozen=True)
class PveprodPaths:
    root: Path
    admin_checkout: Path
    secrets_dir: Path
    pki_dir: Path
    kubeconfig: Path

    @property
    def modules(self) -> Path:
        """Locate source modules without changing the admin install paths."""
        return self.root / 'modules'

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, home: Path | None = None):
        env = os.environ if environ is None else environ
        home = Path.home() if home is None else Path(home)

        def path(key, default):
            value = os.fspath(env.get(key, default))
            if not value or '\x00' in value:
                raise ValueError(f'{key} must name a nonempty path')
            if value == '~':
                value = str(home)
            elif value.startswith('~/'):
                value = str(home / value[2:])
            elif value.startswith('~'):
                raise ValueError(f'{key} does not support other users home expansion')
            # abspath is lexical: secret paths are not resolved/read at discovery.
            return Path(os.path.abspath(value))

        return cls(
            root=path('CNPL_PVEPROD_ROOT', Path(__file__).resolve().parents[1]),
            admin_checkout=path('CNPL_ADMIN_CHECKOUT', home / 'cnpl-pveprod'),
            secrets_dir=path('CNPL_SECRETS_DIR', home / '.cnpl-secrets'),
            pki_dir=path('CNPL_PKI_DIR', home / '.cnpl-pki'),
            kubeconfig=path('CNPL_KUBECONFIG', home / '.kube/pveprod-07-04.conf'),
        )
