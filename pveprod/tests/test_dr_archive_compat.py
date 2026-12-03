import contextlib
import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from run_offline import retention_sdk_imports


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "modules/security-dr/dr-backup"
OLD = ("pveprod/12-observability/artifacts", "pveprod/13-security-and-recovery/artifacts")
NEW = ("pveprod/modules/observability/artifacts", "pveprod/modules/security-dr/artifacts")
REQUIRED = (("charts.tsv", "images.tsv", "packages.tsv"), ("admin-tools.tsv", "charts.tsv", "images.tsv"))
NEW_ADDITIONS = {
    "pveprod/modules/delivery/argocd/materials.lock.json": b"{}\n",
    "pveprod/modules/delivery/argo-rollouts/materials.lock.json": b"{}\n",
    "pveprod/modules/delivery/artifacts/admin-tools.tsv": b"fixture\tvalue\n",
    "pveprod/modules/delivery/artifacts/charts.tsv": b"fixture\tvalue\n",
    "pveprod/modules/delivery/artifacts/images.tsv": b"fixture\tvalue\n",
    "pveprod/modules/observability/foundation/metrics-server.lock.json": b"{}\n",
}
GENERATION = "20261126T020300Z-0123456789ab"


def load_file(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def add_bytes(archive, name, data):
    member = tarfile.TarInfo(name)
    member.size = len(data)
    archive.addfile(member, io.BytesIO(data))


def expected_locks(prefixes):
    locks = {f"{prefix}/{name}": b"fixture\tvalue\n"
             for prefix, files in zip(prefixes, REQUIRED) for name in files}
    if prefixes == NEW:
        locks.update(NEW_ADDITIONS)
    return locks


class MemoryArchive:
    def __init__(self, content):
        self.content = content

    def head_object(self, **_):
        return {"ContentLength": len(self.content), "Metadata": {"sha256": hashlib.sha256(self.content).hexdigest()}}

    def download_file(self, _bucket, _key, path, **_):
        Path(path).write_bytes(self.content)


class ArtifactLocksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "artifact-locks.tar.gz"
        self.locks = load_file(SOURCE / "artifact_locks.py", "test_artifact_locks")

    def fixture(self, members, extra=None):
        with tarfile.open(self.path, "w:gz") as archive:
            for name, data in members.items():
                add_bytes(archive, name, data)
            if extra is not None:
                archive.addfile(extra)

    def test_historical_and_modular_layouts(self):
        for prefixes, layout in ((OLD, "legacy"), (NEW, "modules")):
            with self.subTest(layout=layout):
                self.fixture(expected_locks(prefixes))
                self.assertEqual(self.locks.validate_archive(self.path), layout)

    def test_any_missing_lock_fails_in_either_layout(self):
        for prefixes in (OLD, NEW):
            required = expected_locks(prefixes)
            for missing in required:
                with self.subTest(missing=missing):
                    self.fixture({name: data for name, data in required.items() if name != missing})
                    with self.assertRaisesRegex(RuntimeError, "artifact locks missing") as error:
                        self.locks.validate_archive(self.path)
                    self.assertIn(missing, str(error.exception))

    def test_mixing_layouts_cannot_satisfy_required_artifacts(self):
        for prefixes in ((OLD[0], NEW[1]), (NEW[0], OLD[1])):
            with self.subTest(prefixes=prefixes):
                self.fixture(expected_locks(prefixes))
                with self.assertRaisesRegex(RuntimeError, "one complete layout"):
                    self.locks.validate_archive(self.path)

    def test_empty_archive_and_empty_lock_are_refused(self):
        self.fixture({})
        with self.assertRaisesRegex(RuntimeError, "one complete layout"):
            self.locks.validate_archive(self.path)
        members = expected_locks(NEW)
        members[next(iter(members))] = b""
        self.fixture(members)
        with self.assertRaisesRegex(RuntimeError, "empty or invalid"):
            self.locks.validate_archive(self.path)

    def test_unsafe_paths_and_symlinks_are_refused(self):
        members = expected_locks(OLD)
        for name in ("/pveprod/artifacts/extra.tsv", "pveprod/modules/../artifacts/extra.tsv",
                     "pveprod/modules/security-dr/artifacts/extra.txt"):
            with self.subTest(name=name):
                self.fixture({**members, name: b"bad fixture"})
                with self.assertRaisesRegex(RuntimeError, "Unexpected artifact lock archive path"):
                    self.locks.validate_archive(self.path)

        link = tarfile.TarInfo("pveprod/11-delivery-platform/artifacts/unexpected.tsv")
        link.type = tarfile.SYMTYPE
        link.linkname = "unknown"
        self.fixture(members, link)
        with self.assertRaisesRegex(RuntimeError, "empty or invalid"):
            self.locks.validate_archive(self.path)

    def test_truncated_or_damaged_gzip_and_tar_terminator_are_refused(self):
        self.fixture(expected_locks(NEW))
        good = self.path.read_bytes()
        damaged = good[:-8] + bytes([good[-8] ^ 1]) + good[-7:]
        raw = gzip.decompress(good)
        with tarfile.open(self.path) as archive:
            last = archive.getmembers()[-1]
            data_end = last.offset_data + tarfile.BLOCKSIZE
        for invalid in (good[:-5], damaged, gzip.compress(raw[:data_end]),
                        gzip.compress(raw[:data_end] + b"x" + raw[data_end + 1:])):
            with self.subTest(size=len(invalid)):
                self.path.write_bytes(invalid)
                with self.assertRaises(RuntimeError):
                    self.locks.validate_archive(self.path)

    def test_deploy_uses_collector_and_installs_the_validator_beside_backup(self):
        deploy_source = (SOURCE / "deploy").read_text()
        installer = (SOURCE / "install-admin").read_text()
        self.assertIn('root=$(cd ../../.. && pwd)', deploy_source)
        self.assertIn('python3 -B artifact_locks.py "$root" "$stage/artifact-locks.tar.gz"', deploy_source)
        self.assertIn("for file in artifact_locks.py collect.py backup.py", deploy_source)
        self.assertIn('install_dir=/usr/local/libexec/cnpl-stage13-dr-backup', installer)
        self.assertIn('artifact_locks.py collect.py backup.py publish-metrics.py artifact-locks.tar.gz "$install_dir/"', installer)
        expected = {}
        for item in ROOT.rglob("*"):
            if not item.is_file() or item.is_symlink():
                continue
            if item.name.endswith(".lock.json") or (item.parent.name == "artifacts" and item.suffix == ".tsv"):
                expected[f"pveprod/{item.relative_to(ROOT).as_posix()}"] = item.read_bytes()
        self.locks.write_archive(ROOT, self.path)
        with tarfile.open(self.path) as archive:
            actual = {entry.name: archive.extractfile(entry).read() for entry in archive}
        self.assertEqual(actual, expected)
        self.assertEqual(self.locks.validate_archive(self.path), "modules")

    def test_failed_generation_leaves_no_partial_archive_or_overwrites(self):
        (self.root / "modules").mkdir()
        with self.assertRaises(RuntimeError):
            self.locks.write_archive(self.root, self.path)
        self.assertFalse(self.path.exists())

        self.write_source(expected_locks(NEW))
        self.path.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            self.locks.write_archive(self.root, self.path)
        self.assertEqual(self.path.read_bytes(), b"existing")

    def write_source(self, members):
        for name, content in members.items():
            source = self.root / name.removeprefix("pveprod/")
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(content)

    def test_producer_refuses_each_missing_source_lock_before_opening_archive(self):
        members = expected_locks(NEW)
        self.write_source(members)
        for missing, content in members.items():
            with self.subTest(missing=missing):
                source = self.root / missing.removeprefix("pveprod/")
                source.unlink()
                with patch.object(self.locks.tarfile, "open") as open_archive:
                    with self.assertRaisesRegex(RuntimeError, "Required modules artifact locks missing") as error:
                        self.locks.write_archive(self.root, self.path)
                open_archive.assert_not_called()
                self.assertIn(missing, str(error.exception))
                self.assertFalse(self.path.exists())
                source.write_bytes(content)

    def test_producer_accepts_additional_locks_under_other_modules(self):
        extra = "pveprod/modules/kubernetes/example/additional.lock.json"
        self.write_source({**expected_locks(NEW), extra: b"{\"extra\":true}\n"})
        self.locks.write_archive(self.root, self.path)
        with tarfile.open(self.path) as archive:
            self.assertIn(extra, archive.getnames())
        self.assertEqual(self.locks.validate_archive(self.path), "modules")

    def recovery_fixture(self, backup, locks_members):
        """Build the other minimal DR payloads with synthetic, authenticated member metadata."""
        self.fixture(locks_members)
        status = {"revision": 1, "hash": 2}

        def tar_payload(names, *, mode="w:gz"):
            blob = io.BytesIO()
            with tarfile.open(fileobj=blob, mode=mode) as archive:
                for name in names:
                    add_bytes(archive, name, b"fixture")
            return blob.getvalue()

        def encoded(value):
            return json.dumps(value).encode()

        data = {
            "etcd.db": b"fixture",
            "etcd-status.json": encoded(status),
            "postgres-barman-index.json": encoded({name: {"objects": [{}], "CompletedBackups": [{}], "latestInfo": "fixture"}
                                                  for name in backup.POSTGRES}),
            "rabbitmq-test.json": encoded(dict.fromkeys(("vhosts", "users", "permissions", "queues", "exchanges"), ["fixture"])),
            "gitlab-backup.tar": tar_payload(("backup_information.yml", "db/database.sql.gz", "repositories/project.bundle")),
            "gitlab-config.tar.gz": tar_payload(("etc/gitlab/gitlab.rb", "etc/gitlab/gitlab-secrets.json")),
            "harbor-config.tar.gz": tar_payload(("opt/cnpl-harbor",)),
            "harbor-pg.sql": b"PostgreSQL database cluster dump",
            "dns-zones.tar.gz": tar_payload(("etc/named.conf", "var/named/fixture.zone")),
            "internal-ca.crt": b"fixture",
            "internal-ca-private.tar.gpg": tar_payload(("ca.crt", "ca.key"), mode="w:"),
            "pve-config.tar.gz": tar_payload(("storage.cfg", *(f"nodes/fixture/qemu-server/{n}.conf"
                                                               for n in (*range(911, 916), *range(1001, 1011))))),
            "helm-releases.json": encoded([{"revisions": [{"content": "fixture"}]}]),
            "argocd-declarations.json": encoded({"items": [{"kind": "Application"}, {"kind": "AppProject"}]}),
            "artifact-locks.tar.gz": self.path.read_bytes(),
        }
        data["rabbitmq-prod.json"] = data["rabbitmq-test.json"]
        self.assertEqual(data.keys(), backup.FILES)
        manifest = {name: {"sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}
                    for name, content in data.items()}
        data["manifest.json"] = encoded({"generation": GENERATION, "files": manifest})
        data["manifest.sig"] = b"mocked-signature"
        blob = io.BytesIO()
        with tarfile.open(fileobj=blob, mode="w:gz") as archive:
            for name, content in data.items():
                add_bytes(archive, name, content)
        return status, MemoryArchive(blob.getvalue())

    def test_backup_readback_invokes_the_same_archive_validation_after_manifest(self):
        with patch.dict(sys.modules), patch.object(sys, "path", [str(SOURCE), *sys.path]):
            with contextlib.redirect_stdout(io.StringIO()):
                retention_sdk_imports()
            backup = load_file(SOURCE / "backup.py", "cnpl_dr_backup_fixture")
        key = f"stage13-dr/{GENERATION}.tar.gz.gpg"
        for i, members in enumerate((expected_locks(OLD), expected_locks(NEW), expected_locks((OLD[0], NEW[1])))):
            with self.subTest(layout=i):
                status, s3 = self.recovery_fixture(backup, members)
                with patch.multiple(backup, crypt=lambda _home, _operation, source, target: shutil.copyfile(source, target),
                                    etcd_status=lambda *_: status), patch.object(backup.subprocess, "run") as signature, \
                        patch.object(backup.subprocess, "check_output", return_value=b"fixture public key"):
                    verify = self.root / f"verify-{i}"
                    if i < 2:
                        proof = backup.verify_package(s3, "fixture", key, verify, None, None)
                        self.assertTrue(proof["manifest_ed25519_verified"])
                    else:
                        with self.assertRaisesRegex(RuntimeError, "one complete layout"):
                            backup.verify_package(s3, "fixture", key, verify, None, None)
                    self.assertEqual(signature.call_args.args[0][1:3], ["pkeyutl", "-verify"])
