import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from lib.secrets import SecretError, locked, read_json, read_text, write_json


class SecretsTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.root.chmod(0o700)
        self.target = self.root / 'robots.json'

    def test_atomic_update_and_private_permissions(self):
        write_json(self.target, {'secret': 'fixture-1'}, root=self.root)
        self.assertEqual(read_json(self.target, root=self.root), {'secret': 'fixture-1'})
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o600)
        with locked(self.root / 'robots.lock', root=self.root):
            write_json(self.target, {'secret': 'fixture-2'}, root=self.root)
        self.assertEqual(read_json(self.target, root=self.root)['secret'], 'fixture-2')
        self.assertEqual(stat.S_IMODE((self.root / 'robots.lock').stat().st_mode), 0o600)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['robots.json', 'robots.lock'])

    def test_unsafe_directory_and_file_modes_are_rejected(self):
        write_json(self.target, {'secret': 'fixture'}, root=self.root)
        for mode in (0o644, 0o400):
            self.target.chmod(mode)
            with self.assertRaises(SecretError):
                read_json(self.target, root=self.root)
        self.target.chmod(0o600)
        self.root.chmod(0o755)
        with self.assertRaises(SecretError):
            read_json(self.target, root=self.root)

    def test_final_and_intermediate_symlinks_are_rejected(self):
        file = self.root / 'real'
        write_json(file, {}, root=self.root)
        self.target.symlink_to(file)
        for operation in (lambda: read_text(self.target, root=self.root),
                          lambda: write_json(self.target, {}, root=self.root)):
            with self.assertRaises(SecretError):
                operation()
        (self.root / 'alias').symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(SecretError):
            read_text(self.root / 'alias/real', root=self.root)

    def test_escape_and_non_regular_file_are_rejected(self):
        with self.assertRaises(SecretError):
            read_text(self.root / '../outside.json', root=self.root)
        directory = self.root / 'not-a-file'
        directory.mkdir(mode=0o700)
        with self.assertRaises(SecretError):
            read_text(directory, root=self.root)

    def test_wrong_owner_and_invalid_json_never_disclose_contents(self):
        write_json(self.target, {'secret': 'PRIVATE_FIXTURE'}, root=self.root)
        with patch('lib.secrets.os.getuid', return_value=os.getuid() + 1), self.assertRaises(SecretError):
            read_json(self.target, root=self.root)
        self.target.write_text('PRIVATE_FIXTURE invalid json')
        with self.assertRaises(SecretError) as caught:
            read_json(self.target, root=self.root)
        self.assertNotIn('PRIVATE_FIXTURE', str(caught.exception))

    def test_failed_replace_preserves_previous_generation(self):
        write_json(self.target, {'secret': 'old'}, root=self.root)
        with patch('lib.secrets.os.replace', side_effect=OSError('PRIVATE_FIXTURE')), self.assertRaises(SecretError) as caught:
            write_json(self.target, {'secret': 'new'}, root=self.root)
        self.assertNotIn('PRIVATE_FIXTURE', str(caught.exception))
        self.assertEqual(read_json(self.target, root=self.root), {'secret': 'old'})
        self.assertEqual(list(self.root.glob('.credential-*')), [])
