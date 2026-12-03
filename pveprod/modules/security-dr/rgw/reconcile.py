#!/usr/bin/env python3
"""Provision and verify the two Stage 13 RGW buckets from admin."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
from uuid import uuid4

import boto3
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError


GIB = 1024 ** 3
FSID = "15168de2-e8b0-11f1-ad19-bc2411da042e"
CLUSTER_UID = "d0273516-a649-4372-8292-01e7b69f9b79"
S3_HOST = "s3.svc.internal.egon.top"
S3_IP = "172.22.92.107"
CA = Path.home() / ".cnpl-pki/root/ca.crt"
SECRETS = Path.home() / ".cnpl-secrets/stage13-rgw"
KUBECONFIG = Path.home() / ".kube/pveprod-07-04.conf"
RBD_POOL = "k8s-rbd"
RGW_POOL = "default.rgw.buckets.data"
BUCKETS = {"cnpl-13-dr-backup": 10 * GIB, "cnpl-13-velero": 8 * GIB}
PRIOR_BUCKETS = {
    "business-files", "cnpl-10-pg-test", "cnpl-10-pg-platform", "cnpl-10-pg-app",
    "cnpl-12-loki", "cnpl-12-tempo",
}


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def admin(*args, missing_user=False):
    result = subprocess.run(
        ["sudo", "-n", *args, "--format=json"], capture_output=True, timeout=35,
    )
    if result.returncode:
        if missing_user and b"could not fetch user info: no user info saved" in result.stderr:
            return None
        # RGW CLI output may contain credentials.
        raise RuntimeError(f"{args[0]} {' '.join(args[1:3])} failed ({result.returncode})")
    return json.loads(result.stdout) if result.stdout.strip() else None


def bucket_stats(name):
    return admin("radosgw-admin", "bucket", "stats", "--bucket", name)


def capacity_gate(buckets):
    status = admin("ceph", "status")
    require(
        status["fsid"] == FSID and status["health"]["status"] == "HEALTH_OK"
        and status["monmap"]["num_mons"] == 3
        and status["osdmap"]["num_in_osds"] == 3
        and all(pg["state_name"] == "active+clean" for pg in status["pgmap"]["pgs_by_state"]),
        "Ceph identity, quorum or health changed",
    )
    osdmap = admin("ceph", "osd", "dump")
    pools = {pool["pool_name"]: pool for pool in osdmap["pools"]}
    require(
        all(pools[name]["size"] == 3 and pools[name]["crush_rule"] == 0 for name in (RBD_POOL, RGW_POOL)),
        "RBD or RGW placement changed",
    )
    osds = [node for node in admin("ceph", "osd", "df", "tree")["nodes"] if node["type"] == "osd"]
    require({node["id"] for node in osds} == {0, 1, 2} and all(node["status"] == "up" for node in osds),
            "OSD membership or health changed")
    images = admin("rbd", "ls", "-l", "-p", RBD_POOL)
    require(
        not admin("rbd", "trash", "ls", "-p", RBD_POOL) and all("snapshot" not in image for image in images),
        "RBD trash or snapshots need a new capacity assessment",
    )
    quotas = {}
    for name in sorted(buckets):
        quota = bucket_stats(name)["bucket_quota"]
        if name in PRIOR_BUCKETS:
            require(quota["enabled"] and quota["max_size"] >= 0,
                    f"Unbounded existing RGW bucket {name}")
        quotas[name] = max(0, quota["max_size"])
    require(not admin("ceph", "fs", "subvolume", "ls", "cnpl-cephfs"),
            "CephFS reservations need a new capacity assessment")
    for group in admin("ceph", "fs", "subvolumegroup", "ls", "cnpl-cephfs"):
        require(not admin("ceph", "fs", "subvolume", "ls", "cnpl-cephfs", "--group_name", group["name"]),
                "CephFS reservations need a new capacity assessment")

    pool_usage = {pool["name"]: pool["stats"]["bytes_used"] for pool in admin("ceph", "df")["pools"]}
    shared_copy_used = (pool_usage[RBD_POOL] + pool_usage[RGW_POOL]) / 3
    overhead = max(0, max(node["kb_used"] * 1024 for node in osds) - shared_copy_used)
    rbd_committed = sum(image["size"] for image in images)
    rgw_committed = sum(quotas[name] for name in PRIOR_BUCKETS)
    new_rgw_committed = sum(max(quotas.get(name, 0), size) for name, size in BUCKETS.items())
    # Every logical byte puts one copy on each OSD. Retain Stage 10's 6 GiB recovery reserve.
    projected = rbd_committed + rgw_committed + new_rgw_committed + 6 * GIB + overhead
    nearfull = min(node["kb"] for node in osds) * 1024 * osdmap["nearfull_ratio"]
    print(
        f"Ceph per OSD projected={projected / GIB:.2f}GiB nearfull={nearfull / GIB:.2f}GiB "
        f"headroom={(nearfull - projected) / GIB:.2f}GiB including recovery reserve",
        flush=True,
    )
    require(projected < nearfull, "Bucket commitments reach the per-OSD Ceph nearfull ceiling")


def private_dir(path, create=False):
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700 and info.st_uid == os.getuid(),
            "Unexpected credential directory ownership or mode")


def identity(name, max_buckets, directory, apply):
    path = directory / f"{name}.json"
    user = admin("radosgw-admin", "user", "info", "--uid", name, missing_user=True)
    if user is None:
        require(apply and not path.exists() and not path.is_symlink(), f"Missing RGW identity {name}")
        user = admin("radosgw-admin", "user", "create", "--uid", name, "--display-name", name,
                     f"--max-buckets={max_buckets}")
    require(
        user["user_id"] == name and user["max_buckets"] == max_buckets
        and not any(user.get(k) for k in ("admin", "system", "suspended", "caps", "subusers", "swift_keys"))
        and len(user["keys"]) == 1 and user["keys"][0]["user"] == name,
        f"Unexpected RGW identity permissions or key count for {name}",
    )
    credentials = {key: user["keys"][0][key] for key in ("access_key", "secret_key")}
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        require(apply, f"Missing saved credentials for {name}")
        with tempfile.NamedTemporaryFile(mode="w", dir=directory) as output:
            json.dump(credentials, output)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
            os.link(output.name, path)
    else:
        with os.fdopen(fd) as source:
            info = os.fstat(source.fileno())
            require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600 and info.st_uid == os.getuid(),
                    f"Unexpected credential file ownership or mode for {name}")
            require(json.load(source) == credentials, f"Saved credentials differ for {name}")
    return credentials


def s3(credentials=None):
    options = {"s3": {"addressing_style": "path"}, "connect_timeout": 4, "read_timeout": 12,
               "retries": {"total_max_attempts": 1}, "proxies": {}}
    keys = {}
    if credentials is None:
        options["signature_version"] = UNSIGNED
    else:
        keys = {"aws_access_key_id": credentials["access_key"], "aws_secret_access_key": credentials["secret_key"]}
    return boto3.client("s3", endpoint_url=f"https://{S3_HOST}", region_name="us-east-1",
                        verify=str(CA), config=Config(**options), **keys)


def policy(name):
    arn = f"arn:aws:s3:::{name}"
    principal = {"AWS": f"arn:aws:iam:::user/{name}"}
    return {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": principal, "Resource": arn,
         "Action": ["s3:ListBucket", "s3:GetBucketLocation"]},
        {"Effect": "Allow", "Principal": principal, "Resource": f"{arn}/*",
         "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject",
                    "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"]},
    ]}


def absent_or(operation, code):
    try:
        return operation()
    except ClientError as error:
        if error.response["Error"]["Code"] != code:
            raise
        return None


def check_bucket(name, size, owner, bucket_exists, apply):
    if not bucket_exists:
        require(apply, f"Missing bucket {name}")
        owner.create_bucket(Bucket=name)
    info = bucket_stats(name)
    require(info["owner"] == f"{name}-owner" and info["placement_rule"] == "default-placement",
            f"Unexpected owner or placement for {name}")
    require("Status" not in owner.get_bucket_versioning(Bucket=name), f"Unexpected versioning for {name}")
    require(absent_or(lambda: owner.get_bucket_lifecycle_configuration(Bucket=name),
                      "NoSuchLifecycleConfiguration") is None,
            f"Unexpected lifecycle policy for {name}")
    acl = owner.get_bucket_acl(Bucket=name)
    require(len(acl["Grants"]) == 1 and acl["Grants"][0]["Permission"] == "FULL_CONTROL"
            and acl["Grants"][0]["Grantee"].get("ID") == acl["Owner"]["ID"],
            f"Unexpected bucket ACL for {name}")
    expected = policy(name)
    current = absent_or(lambda: owner.get_bucket_policy(Bucket=name), "NoSuchBucketPolicy")
    if not current or json.loads(current["Policy"]) != expected:
        require(apply and current is None, f"Unexpected bucket policy for {name}")
        owner.put_bucket_policy(Bucket=name, Policy=json.dumps(expected))
    quota = info["bucket_quota"]
    options = ("--quota-scope=bucket", "--bucket", name)
    if apply and not quota["enabled"]:
        admin("radosgw-admin", "quota", "set", *options, f"--max-size={size}", "--max-objects=-1")
        admin("radosgw-admin", "quota", "enable", *options)
    quota = bucket_stats(name)["bucket_quota"]
    require(quota["enabled"] and quota["max_size"] == size and quota["max_objects"] == -1
            and not quota["check_on_raw"], f"Unexpected quota for {name}")
    current = owner.get_bucket_policy(Bucket=name)
    require(json.loads(current["Policy"]) == expected, f"Policy readback differs for {name}")
    print(f"{name}: {size // GIB}GiB, private owner ACL, scoped policy, no versioning or lifecycle")


def denied(operation):
    try:
        operation()
    except ClientError as error:
        require(error.response["ResponseMetadata"]["HTTPStatusCode"] == 403, "Expected S3 HTTP 403")
    else:
        raise RuntimeError("S3 request unexpectedly passed")


def exercise(name, app, owner):
    key = f".cnpl-stage13-probe/{uuid4().hex}"
    body = b"stage13 RGW write and readback\n"
    require(app.head_bucket(Bucket=name)["ResponseMetadata"]["HTTPStatusCode"] == 200, "HeadBucket failed")
    app.put_object(Bucket=name, Key=key, Body=body)
    try:
        with app.get_object(Bucket=name, Key=key)["Body"] as source:
            require(source.read() == body, f"Object readback differs for {name}")
        found = app.list_objects_v2(Bucket=name, Prefix=key).get("Contents", [])
        require([item["Key"] for item in found] == [key], f"Object list differs for {name}")
        denied(lambda: s3().get_object(Bucket=name, Key=key))
        denied(lambda: app.get_bucket_policy(Bucket=name))
        denied(lambda: app.get_bucket_lifecycle_configuration(Bucket=name))
        require(not app.list_buckets()["Buckets"], "Runtime identity owns unexpected buckets")
        for other in sorted((BUCKETS.keys() - {name}) | PRIOR_BUCKETS):
            denied(lambda: app.head_bucket(Bucket=other))
            denied(lambda: app.list_objects_v2(Bucket=other, MaxKeys=1))
            print(f"{name} -> {other}: HeadBucket/ListObjects HTTP 403")
        app.delete_object(Bucket=name, Key=key)
        require(not app.list_objects_v2(Bucket=name, Prefix=key).get("Contents"), f"Probe removal failed for {name}")
    finally:
        owner.delete_object(Bucket=name, Key=key)

    multipart_key = key + "-multipart"
    upload = app.create_multipart_upload(Bucket=name, Key=multipart_key)["UploadId"]
    try:
        app.upload_part(Bucket=name, Key=multipart_key, UploadId=upload, PartNumber=1, Body=body)
        parts = app.list_parts(Bucket=name, Key=multipart_key, UploadId=upload)["Parts"]
        require([part["Size"] for part in parts] == [len(body)], "Multipart part readback differs")
        app.abort_multipart_upload(Bucket=name, Key=multipart_key, UploadId=upload)
    finally:
        absent_or(lambda: owner.abort_multipart_upload(Bucket=name, Key=multipart_key, UploadId=upload), "NoSuchUpload")
    require(not owner.list_multipart_uploads(Bucket=name, Prefix=multipart_key).get("Uploads"),
            f"Multipart cleanup failed for {name}")
    print(f"{name}: strict TLS Put/Get/List/Delete and multipart abort verified; anonymous and bucket admin denied")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("preflight", "reconcile", "verify"))
    mode = parser.parse_args().mode
    require(os.uname().nodename.split(".")[0] == "admin" and Path.home() == Path("/home/ops"),
            "Run from the ops account on admin")
    uid = subprocess.run(["kubectl", "--kubeconfig", str(KUBECONFIG), "get", "namespace",
                          "kube-system", "-o", "jsonpath={.metadata.uid}"],
                         capture_output=True, timeout=12, check=True).stdout.decode()
    require(uid == CLUSTER_UID and CA.is_file(), "Unexpected cluster identity or missing internal CA")
    addresses = {record[4][0] for record in socket.getaddrinfo(S3_HOST, 443, socket.AF_INET)}
    require(addresses == {S3_IP}, "Unexpected RGW endpoint")
    os.umask(0o077)
    known_buckets = set(admin("radosgw-admin", "bucket", "list"))
    require(PRIOR_BUCKETS <= known_buckets <= PRIOR_BUCKETS | BUCKETS.keys(), "Unexpected RGW bucket inventory")
    if mode == "preflight":
        capacity_gate(known_buckets)
        return

    apply = mode == "reconcile"
    private_dir(SECRETS.parent)
    private_dir(SECRETS, create=apply)
    owners = SECRETS / "owners"
    private_dir(owners, create=apply)
    with (SECRETS / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        known_buckets = set(admin("radosgw-admin", "bucket", "list"))
        require(PRIOR_BUCKETS <= known_buckets <= PRIOR_BUCKETS | BUCKETS.keys(), "Unexpected RGW bucket inventory")
        capacity_gate(known_buckets)
        applications = {}
        for name, size in BUCKETS.items():
            owner = s3(identity(f"{name}-owner", 1, owners, apply))
            app = s3(identity(name, -1, SECRETS, apply))
            check_bucket(name, size, owner, name in known_buckets, apply)
            applications[name] = (app, owner)
        for name, (app, owner) in applications.items():
            exercise(name, app, owner)


if __name__ == "__main__":
    try:
        main()
    except ClientError as error:
        print(f"RGW {error.operation_name} failed, HTTP {error.response['ResponseMetadata']['HTTPStatusCode']}",
              file=sys.stderr)
        sys.exit(1)
    except RuntimeError as error:
        print(f"Stage 13 RGW: {error}", file=sys.stderr)
        sys.exit(1)
    except (OSError, ValueError, KeyError, BotoCoreError, subprocess.SubprocessError) as error:
        print(f"Stage 13 RGW operation failed: {type(error).__name__}", file=sys.stderr)
        sys.exit(1)
