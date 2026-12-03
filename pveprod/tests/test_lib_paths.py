import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lib.paths import PveprodPaths


class PathsTest(unittest.TestCase):
    def test_defaults_match_historical_operator_paths_without_access(self):
        with patch.object(Path, 'open', side_effect=AssertionError('must not read')):
            paths = PveprodPaths.from_env({}, home=Path('/synthetic/operator'))
        self.assertEqual(paths.root, Path(__file__).resolve().parents[1])
        self.assertEqual(paths.modules, paths.root / 'modules')
        self.assertEqual(paths.admin_checkout, Path('/synthetic/operator/cnpl-pveprod'))
        self.assertEqual(paths.secrets_dir, Path('/synthetic/operator/.cnpl-secrets'))
        self.assertEqual(paths.pki_dir, Path('/synthetic/operator/.cnpl-pki'))
        self.assertEqual(paths.kubeconfig, Path('/synthetic/operator/.kube/pveprod-07-04.conf'))

    def test_all_overrides_and_explicit_home_expansion(self):
        names = ('PVEPROD_ROOT', 'ADMIN_CHECKOUT', 'SECRETS_DIR', 'PKI_DIR', 'KUBECONFIG')
        env = {'CNPL_' + key: '~/fixture/' + key.lower() for key in names}
        paths = PveprodPaths.from_env(env, home=Path('/isolated'))
        self.assertEqual(tuple(vars(paths).values()), tuple(Path('/isolated/fixture') / key.lower() for key in names))
        self.assertEqual(paths.modules, Path('/isolated/fixture/pveprod_root/modules'))

    def test_discovery_is_independent_of_working_directory(self):
        before = os.getcwd()
        try:
            with tempfile.TemporaryDirectory() as directory:
                os.chdir(directory)
                self.assertEqual(PveprodPaths.from_env({}).root, Path(__file__).resolve().parents[1])
        finally:
            os.chdir(before)

    def test_empty_and_other_user_paths_are_rejected(self):
        for value in ('', '~someone/private'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                PveprodPaths.from_env({'CNPL_SECRETS_DIR': value})
