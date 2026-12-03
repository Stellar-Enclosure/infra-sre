"""Check the audited migration map and unchanged runtime declarations offline."""

from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import stat
import unittest


ROOT = Path(__file__).resolve().parents[1]
STAGE = re.compile(r"^(?:0[1-9]|1[0-3])-")


class MigrationIntegrityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads((ROOT / "docs/step3-file-map.json").read_text())
        cls.files = cls.manifest["files"]

    def test_manifest_accounts_for_all_original_files_once(self):
        self.assertEqual(self.manifest["schemaVersion"], 1)
        self.assertEqual(self.manifest["sourceFileCount"], 668)
        self.assertEqual(self.manifest["historicalFileCount"], 634)
        self.assertEqual(len(self.files), self.manifest["sourceFileCount"])
        self.assertEqual(Counter(item["category"] for item in self.files.values()), {
            "modules": 384, "drills": 10, "records": 44, "retained": 228, "retired-redirect": 2,
        })
        targets = [item["new"] for item in self.files.values() if item["new"] is not None]
        self.assertEqual(len(targets), len(set(targets)))
        self.assertEqual({old: item["canonical"] for old, item in self.files.items() if item["new"] is None}, {
            "13-security-and-recovery/RUNBOOK.md": "RUNBOOK.md",
            "13-security-and-recovery/UPGRADE.md": "UPGRADE.md",
        })

    def test_retired_stage_roots_are_absent_and_every_retained_mode_matches(self):
        self.assertEqual([path.name for path in ROOT.iterdir() if STAGE.match(path.name)], [])
        for old, item in self.files.items():
            target = Path(item["new"] or item["canonical"])
            with self.subTest(source=old, destination=str(target)):
                self.assertFalse(target.is_absolute())
                self.assertNotIn("..", target.parts)
                destination = ROOT / target
                self.assertFalse(destination.is_symlink())
                self.assertTrue(destination.is_file())
                if item["new"] is not None:
                    self.assertEqual(stat.S_IMODE(destination.stat().st_mode), item["mode"])

    def test_locks_and_service_definitions_keep_original_bytes(self):
        artifact_count = 0
        unit_count = 0
        for item in self.files.values():
            if item["new"] is None:
                continue
            target = Path(item["new"])
            if target.suffix in {".service", ".timer"}:
                unit_count += 1
            elif target.name.endswith(".lock.json") or (target.suffix == ".tsv" and "artifacts" in target.parts):
                artifact_count += 1
            else:
                continue
            with self.subTest(source=str(target)):
                self.assertEqual(hashlib.sha256((ROOT / target).read_bytes()).hexdigest(), item["sha256Before"])
        self.assertGreater(artifact_count, 0)
        self.assertGreater(unit_count, 0)

    def test_installers_still_target_the_existing_node_paths(self):
        installers = {
            "delivery/gitops/install-webhook": (
                "webhook-relay.py /opt/cnpl-stage11-webhook/webhook-relay.py",
                "stage11-webhook.service /etc/systemd/system/stage11-webhook.service",
            ),
            "observability/notification/install-watchdog": (
                "tls-targets.json /usr/local/libexec/cnpl-stage12-watchdog/",
                "cnpl-stage12-watchdog.service /etc/systemd/system/",
            ),
            "observability/storage/install-osd-capacity": (
                "osd-capacity-metrics.py /usr/local/libexec/cnpl-stage12-osd-capacity.py",
                "/etc/systemd/system/cnpl-stage12-osd-capacity.service",
                "/etc/systemd/system/cnpl-stage12-osd-capacity.timer",
            ),
            "security-dr/dr-backup/install-admin": (
                "install_dir=/usr/local/libexec/cnpl-stage13-dr-backup",
                "cnpl-stage13-dr-backup.{service,timer} /etc/systemd/system/",
            ),
        }
        for installer, targets in installers.items():
            content = (ROOT / "modules" / installer).read_text()
            for target in targets:
                with self.subTest(installer=installer, target=target):
                    self.assertIn(target, content)

    def test_records_contain_no_executable_production_sources(self):
        for path in sorted((ROOT / "records").rglob("*")):
            if not path.is_file():
                continue
            with self.subTest(record=path.relative_to(ROOT)):
                self.assertEqual(path.stat().st_mode & 0o111, 0)
                with path.open("rb") as source:
                    self.assertNotEqual(source.read(2), b"#!")
