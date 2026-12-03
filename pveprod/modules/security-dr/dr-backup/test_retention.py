"""Exercise the rotation barrier with a memory-only S3 fixture."""
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import backup


OLD = "stage13-dr/20200101T000000Z-000000000000.tar.gz.gpg"


class MemoryS3:
    def __init__(self, corrupt=False):
        self.objects = {OLD: (b"previous-verified-package", {"sha256": "a" * 64})}
        self.deleted = []
        self.corrupt = corrupt

    def get_paginator(self, _name):
        return self

    def paginate(self, **_):
        yield {"Contents": [{"Key": key} for key in self.objects]}

    def upload_file(self, path, _bucket, key, ExtraArgs, **_):
        self.objects[key] = (Path(path).read_bytes(), ExtraArgs["Metadata"])

    def head_object(self, Key, **_):
        content, metadata = self.objects[Key]
        return {"ContentLength": len(content), "Metadata": metadata}

    def download_file(self, _bucket, key, path, **_):
        content = self.objects[key][0]
        if self.corrupt:
            content = bytes([content[0] ^ 1]) + content[1:]
        Path(path).write_bytes(content)

    def delete_object(self, Key, **_):
        self.deleted.append(Key)
        del self.objects[Key]


def fixture_pack(_data, output, _generation):
    output.write_bytes(b"fresh-package")


def fixture_encrypt(_home, _operation, source, target):
    shutil.copyfile(source, target)


class RotationTest(unittest.TestCase):
    def run_backup(self, s3):
        with tempfile.TemporaryDirectory() as work, patch.multiple(
            backup, collect=lambda *_: None, pack=fixture_pack, crypt=fixture_encrypt
        ):
            return backup.backup(s3, "stage13-fixture", Path(work), None, None)

    def test_corrupted_new_download_preserves_existing_object(self):
        s3 = MemoryS3(corrupt=True)
        with self.assertRaisesRegex(RuntimeError, "Downloaded encrypted SHA-256 differs"):
            self.run_backup(s3)
        self.assertEqual(list(s3.objects), [OLD])
        self.assertNotIn(OLD, s3.deleted)
        self.assertEqual(len(s3.deleted), 1)

    def test_deletion_only_after_successful_readback(self):
        s3 = MemoryS3()

        def verify(client, bucket, key, *_):
            self.assertEqual(set(client.objects), {OLD, key})
            self.assertEqual(client.deleted, [])
            return {"key": key}

        with patch.object(backup, "verify_package", verify):
            proof = self.run_backup(s3)
        self.assertEqual(proof["deleted_older"], 1)
        self.assertEqual(s3.deleted, [OLD])
        self.assertEqual(list(s3.objects), [proof["key"]])


if __name__ == "__main__":
    unittest.main()
