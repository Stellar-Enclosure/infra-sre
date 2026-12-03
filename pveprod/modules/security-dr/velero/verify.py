#!/usr/bin/env python3
"""Verify the current Stage 13 Velero backup scope and its independent S3 readback."""

import argparse
import fcntl
import json
import os
import secrets
import subprocess
import time
from datetime import datetime, timezone

import boto3
from botocore.config import Config

from deploy import HOME, K, TARGET, UID, listed, require, run, secure
from retention import (
    ALLOWED_ARCHIVE_NAMESPACES, COMPLETED, MAX_COMPRESSED, SCHEDULE, SCHEDULE_LABEL, STATE, TERMINAL,
    registered_scope, verify_archive,
)


NS = "velero"


def s3_target():
    config = secure(TARGET)
    credential = secure(config["credentials_file"])
    s3 = boto3.client("s3", endpoint_url=config["endpoint"], region_name=config["region"], verify=config["ca_file"],
                      aws_access_key_id=credential["access_key"], aws_secret_access_key=credential["secret_key"],
                      config=Config(s3={"addressing_style": "path"}, connect_timeout=5, read_timeout=20, proxies={}))
    return s3, config["bucket"], config["prefix"]


def keys(s3, bucket, prefix):
    return [entry["Key"] for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
            for entry in page.get("Contents", [])]


def list_backup_names():
    items = listed("-n", NS, "get", "backups.velero.io", "-l", f"{SCHEDULE_LABEL}={SCHEDULE}")["items"]
    return {item["metadata"]["name"] for item in items}


def read_back(backup, s3, bucket, prefix):
    name = backup["metadata"]["name"]
    status = backup.get("status", {})
    require(registered_scope(backup) == ALLOWED_ARCHIVE_NAMESPACES, "Backup is outside the current scope")
    require(status.get("phase") == COMPLETED and status.get("errors", 0) == 0 and status.get("completionTimestamp"),
            f"{name} has not completed successfully")
    key = f"{prefix}/backups/{name}/{name}.tar.gz"
    with s3.get_object(Bucket=bucket, Key=key)["Body"] as response:
        content = response.read(MAX_COMPRESSED + 1)
    require(0 < len(content) <= MAX_COMPRESSED, "Compressed backup is empty or too large")
    count, digest = verify_archive(content)
    progress = status.get("progress", {})
    require(progress.get("itemsBackedUp") == count == progress.get("totalItems"),
            "Archive resource count differs from the completed Backup status")
    return count, digest


def verify(backup, s3, bucket, prefix, recorded=None):
    count, digest = read_back(backup, s3, bucket, prefix)
    name = backup["metadata"]["name"]
    if recorded and recorded.get("backup") == name:
        require(recorded["backupUid"] == backup["metadata"]["uid"] and
                recorded["sha256"] == digest and int(recorded["objects"]) == count,
                "Recorded generation disagrees with independent S3 readback")
    print(f"{name}: phase Completed, resources={count}, sha256={digest}", flush=True)


def backup(schedule, s3, bucket, prefix):
    suffix = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(3)
    name = SCHEDULE + "-verify-" + suffix
    obj = {"apiVersion": "velero.io/v1", "kind": "Backup",
           "metadata": {"name": name, "namespace": NS, "labels": {SCHEDULE_LABEL: SCHEDULE}},
           "spec": schedule["spec"]["template"]}
    require(registered_scope(obj) == ALLOWED_ARCHIVE_NAMESPACES, "Schedule and current backup scope differ")
    run(*K, "create", "--dry-run=server", "-o", "name", "-f", "-", data=json.dumps(obj))
    run(*K, "create", "-o", "name", "-f", "-", data=json.dumps(obj))
    for _ in range(100):
        item = listed("-n", NS, "get", "backups.velero.io", name)
        phase = item.get("status", {}).get("phase")
        if phase == COMPLETED:
            break
        if phase in TERMINAL:
            raise SystemExit(f"Backup {name} ended {phase}; the previous generation remains protected")
        time.sleep(3)
    else:
        raise SystemExit("Backup timed out")

    for _ in range(100):
        recorded = listed("-n", NS, "get", "cm", STATE).get("data", {})
        if recorded.get("backup") == name:
            verify(item, s3, bucket, prefix, recorded)
            return name
        time.sleep(3)
    raise SystemExit(f"Retention did not verify {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--read-back", metavar="BACKUP", help="Independently verify an existing current-scope backup")
    modes.add_argument("--backup-only", action="store_true", help="Create and verify one current-scope generation")
    args = parser.parse_args()
    os.umask(0o077)
    os.environ["KUBECONFIG"] = str(HOME / ".kube/pveprod-07-04.conf")
    require(listed("get", "ns", "kube-system")["metadata"]["uid"] == UID, "Unexpected cluster")
    s3, bucket, prefix = s3_target()
    if args.read_back:
        item = listed("-n", NS, "get", "backups.velero.io", args.read_back)
        recorded = listed("-n", NS, "get", "cm", STATE).get("data", {})
        verify(item, s3, bucket, prefix, recorded)
        return

    sa = "system:serviceaccount:velero:stage13-velero"
    for verb, resource_kind, namespace in [("create", "deployment", "observability"),
                                            ("get", "secrets", "observability"),
                                            ("delete", "persistentvolumeclaims", "data-prod")]:
        process = subprocess.run([*K, "auth", "can-i", "--quiet", f"--as={sa}", "-n", namespace, verb, resource_kind],
                                 text=True, capture_output=True, check=False)
        require(process.returncode == 1, f"Velero RBAC unexpectedly permits {verb} {resource_kind} in {namespace}")
    lock = HOME / ".local/state/cnpl/pveprod-13-velero-verify.lock"
    with lock.open("a") as file:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        schedule = listed("-n", NS, "get", "schedules.velero.io", SCHEDULE)
        old = backup(schedule, s3, bucket, prefix)
        if args.backup_only:
            return
        require(keys(s3, bucket, f"{prefix}/backups/{old}/"), "First generation did not persist in RGW")
        new = backup(schedule, s3, bucket, prefix)
        for _ in range(100):
            remaining = keys(s3, bucket, f"{prefix}/backups/")
            names = {key.split("/")[2] for key in remaining}
            if names == {new} and list_backup_names() == {new}:
                print(f"Retention complete: RGW contains exactly one backup prefix ({len(remaining)} objects), "
                      f"retired old prefix {old}", flush=True)
                return
            time.sleep(3)
        raise SystemExit("Old Backup or S3 objects not fully retired")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(f"Velero acceptance command failed (exit {error.returncode})") from None
    except Exception as error:
        raise SystemExit(f"Velero acceptance failed ({type(error).__name__})") from None
