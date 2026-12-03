#!/usr/bin/env python3
"""Prove that the deployed reconciler will not delete after a failed or corrupt generation."""
import gzip
import io
import json
import tarfile
import unittest
from unittest.mock import patch

from retention import (
    ALLOWED_ARCHIVE_NAMESPACES, EXCLUDED_RESOURCES, INCLUDED_RESOURCES, LEGACY_ARCHIVE_NAMESPACES,
    REQUIRED, SCHEDULE_LABEL, SCHEDULE, STATE_API, STORAGE, VELERO_API, Rejected, reconcile,
)


class FailureHoldsOldGeneration(unittest.TestCase):
    def candidate(self, minute, phase, scope=ALLOWED_ARCHIVE_NAMESPACES):
        name = f"{SCHEDULE}-2026112613{minute}00"
        moment = f"2026-11-26T13:{minute}:00Z"
        return {
            "metadata": {"name": name, "creationTimestamp": moment, "uid": minute,
                         "labels": {SCHEDULE_LABEL: SCHEDULE}},
            "spec": {"storageLocation": STORAGE, "includeClusterResources": False, "snapshotVolumes": False,
                     "defaultVolumesToFsBackup": False, "snapshotMoveData": False,
                     "includedResources": sorted(INCLUDED_RESOURCES), "excludedResources": sorted(EXCLUDED_RESOURCES),
                     "includedNamespaces": sorted(scope)},
            "status": {"phase": phase, "completionTimestamp": moment, "errors": 0, "progress": {
                "itemsBackedUp": len(REQUIRED), "totalItems": len(REQUIRED),
            }},
        }

    def archive(self, objects):
        payload = io.BytesIO()
        with tarfile.open(fileobj=payload, mode="w:gz") as output:
            for namespace, kind, name in objects:
                data = json.dumps({"kind": kind, "metadata": {"name": name, "namespace": namespace}}).encode()
                member = tarfile.TarInfo(f"resources/{kind}/{namespace}/{name}.json")
                member.size = len(data)
                output.addfile(member, io.BytesIO(data))
        return payload.getvalue()

    def verify_holds(self, latest_phase, archive):
        first = self.candidate("00", "Completed", LEGACY_ARCHIVE_NAMESPACES)
        latest = self.candidate("01", latest_phase)

        def read_only(path, method="GET", data=None):
            self.assertEqual(method, "GET")
            if path == STATE_API:
                return {"metadata": {"resourceVersion": "1"}, "data": {
                    "backup": first["metadata"]["name"], "backupUid": first["metadata"]["uid"], "timestamp": "1",
                }}
            if path == f"{VELERO_API}/backupstoragelocations/{STORAGE}":
                return {"status": {"phase": "Available"}}
            if path.startswith(f"{VELERO_API}/backups?"):
                return {"items": [first, latest]}
            self.fail("The retention controller made an unexpected API operation")

        with patch("retention.kube", side_effect=read_only), patch("retention.download", return_value=archive):
            with self.assertRaises((Rejected, gzip.BadGzipFile)):
                reconcile({})

    def test_failed(self):
        self.verify_holds("Failed", b"")

    def test_partially_failed(self):
        self.verify_holds("PartiallyFailed", b"")

    def test_corrupt_object_after_completed(self):
        self.verify_holds("Completed", b"this is not a valid gzip archive")

    def test_old_generation_remains_when_current_archive_has_out_of_scope_object(self):
        self.verify_holds("Completed", self.archive(REQUIRED | {("baseline-prod", "Service", "legacy")}))

    def test_old_generation_remains_when_current_archive_misses_required_resource(self):
        self.verify_holds("Completed", self.archive(REQUIRED - {("argocd", "Deployment", "argocd-server")}))

    def test_outside_scope_is_rejected_before_any_download_or_write(self):
        old = self.candidate("00", "Completed", LEGACY_ARCHIVE_NAMESPACES)
        foreign = self.candidate("01", "Completed", ALLOWED_ARCHIVE_NAMESPACES | {"data-prod"})

        def read_only(path, method="GET", data=None):
            self.assertEqual(method, "GET")
            if path == STATE_API:
                return {"metadata": {"resourceVersion": "1"}, "data": {"backup": old["metadata"]["name"]}}
            if path == f"{VELERO_API}/backupstoragelocations/{STORAGE}":
                return {"status": {"phase": "Available"}}
            if path.startswith(f"{VELERO_API}/backups?"):
                return {"items": [old, foreign]}
            self.fail("The retention controller made an unexpected API operation")

        with patch("retention.kube", side_effect=read_only), patch("retention.download") as download:
            with self.assertRaisesRegex(Rejected, "outside the registered retention scope"):
                reconcile({})
        download.assert_not_called()

    def test_current_scope_is_verified_then_legacy_generation_is_retired(self):
        old = self.candidate("00", "Completed", LEGACY_ARCHIVE_NAMESPACES)
        latest = self.candidate("01", "Completed")
        writes = []
        name = latest["metadata"]["name"]

        def api(path, method="GET", data=None):
            if method != "GET":
                writes.append((method, path, data))
                return {}
            if path == STATE_API:
                return {"metadata": {"resourceVersion": "1"}, "data": {"backup": old["metadata"]["name"]}}
            if path == f"{VELERO_API}/backupstoragelocations/{STORAGE}":
                return {"status": {"phase": "Available"}}
            if path.startswith(f"{VELERO_API}/backups?"):
                return {"items": [old, latest]}
            self.assertEqual(path, f"{VELERO_API}/backups/{name}")
            return latest

        with patch("retention.kube", side_effect=api), patch("retention.download", return_value=self.archive(REQUIRED)):
            self.assertTrue(reconcile({}))
        self.assertEqual([entry[:2] for entry in writes], [
            ("PATCH", STATE_API),
            ("POST", f"{VELERO_API}/deletebackuprequests"),
        ])
        self.assertEqual(writes[0][2]["data"]["backupUid"], latest["metadata"]["uid"])
        self.assertEqual(writes[1][2]["spec"]["backupName"], old["metadata"]["name"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
