#!/usr/bin/env python3
"""Reconcile and verify Stage 12's two RGW buckets from admin."""

import argparse
import base64
import fcntl
import json
import os
from pathlib import Path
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
ENDPOINT = "https://s3.svc.internal.egon.top"
NAMESPACE = "observability"
CLUSTER_UID = "d0273516-a649-4372-8292-01e7b69f9b79"
RBD_POOL = "k8s-rbd"
RGW_POOL = "default.rgw.buckets.data"
BUCKETS = {"cnpl-12-loki": 12 * GIB, "cnpl-12-tempo": 8 * GIB}
EXISTING_BUCKETS = {"business-files", "cnpl-10-pg-test", "cnpl-10-pg-platform", "cnpl-10-pg-app"}
CA = Path.home() / ".cnpl-pki/root/ca.crt"
SECRETS = Path.home() / ".cnpl-secrets/stage12-rgw"
KUBECONFIG = Path.home() / ".kube/pveprod-07-04.conf"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def execute(*args, data=None, allow_not_found=False):
    result = subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=35)
    if result.returncode != 0:
        if allow_not_found and b"could not fetch user info: no user info saved" in result.stderr:
            return None
        raise RuntimeError(f"{args[2] if args[:2] == ('sudo', '-n') else args[0]} operation failed ({result.returncode})")
    return result.stdout


def ceph(*args):
    return json.loads(execute("sudo", "-n", "ceph", *args, "--format=json"))


def rgw(*args, allow_not_found=False):
    result = execute("sudo", "-n", "radosgw-admin", *args, "--format=json", allow_not_found=allow_not_found)
    return json.loads(result) if result and result.strip() else None


def kube(*args, data=None):
    return execute("kubectl", "--kubeconfig", str(KUBECONFIG), *args, data=data)


def bucket_stats(name):
    return rgw("bucket", "stats", "--bucket", name)


def capacity_gate():
    status = ceph("status")
    require(status["fsid"] == FSID and status["health"]["status"] == "HEALTH_OK", "Ceph identity or health changed")
    osdmap = ceph("osd", "dump")
    pools = {pool["pool_name"]: pool for pool in osdmap["pools"]}
    require(all(pools[name]["size"] == 3 and pools[name]["crush_rule"] == 0 for name in (RBD_POOL, RGW_POOL)),
            "RBD and RGW pool placement needs a new capacity assessment")
    osds = [node for node in ceph("osd", "df", "tree")["nodes"] if node["type"] == "osd"]
    require({node["id"] for node in osds} == {0, 1, 2} and all(node["status"] == "up" for node in osds),
            "OSD membership changed")
    images = json.loads(execute("sudo", "-n", "rbd", "ls", "-l", "-p", RBD_POOL, "--format=json"))
    trash = json.loads(execute("sudo", "-n", "rbd", "trash", "ls", "-p", RBD_POOL, "--format=json"))
    require(not trash and all("snapshot" not in image for image in images),
            "RBD trash or snapshot reservations require a new capacity assessment")
    bound_images = {
        item["spec"]["csi"]["volumeAttributes"].get("imageName")
        for item in json.loads(kube("get", "pv", "-o", "json"))["items"]
        if item["spec"].get("claimRef", {}).get("namespace") == NAMESPACE
        and item["spec"].get("csi", {}).get("volumeAttributes", {}).get("pool") == RBD_POOL
    }
    planned_rbd = sum(image["size"] for image in images) + max(
        0, 16 * GIB - sum(image["size"] for image in images if image["image"] in bound_images)
    )
    existing_quota = 0
    for name in set(rgw("bucket", "list")) - BUCKETS.keys():
        quota = bucket_stats(name)["bucket_quota"]
        require(quota["enabled"] and quota["max_size"] >= 0, f"Unbounded existing RGW bucket {name}")
        existing_quota += quota["max_size"]
    require(not ceph("fs", "subvolume", "ls", "cnpl-cephfs"), "CephFS reservations require a new capacity assessment")
    for entry in ceph("fs", "subvolumegroup", "ls", "cnpl-cephfs"):
        require(not ceph("fs", "subvolume", "ls", "cnpl-cephfs", "--group_name", entry["name"]),
                "CephFS reservations require a new capacity assessment")
    pool_usage = {pool["name"]: pool["stats"]["bytes_used"] for pool in ceph("df")["pools"]}
    # Each logical byte uses one copy on each of the three storage hosts.
    shared_copy_base = (pool_usage[RBD_POOL] + pool_usage[RGW_POOL]) / 3
    overhead = max(0, max(node["kb_used"] * 1024 for node in osds) - shared_copy_base)
    projected = planned_rbd + existing_quota + sum(BUCKETS.values()) + 6 * GIB + overhead
    ceiling = min(node["kb"] for node in osds) * 1024 * osdmap["nearfull_ratio"]
    print(f"Ceph projection with recovery reserve {projected / GIB:.2f} GiB/OSD, nearfull {ceiling / GIB:.2f} GiB/OSD")
    require(projected < ceiling, "Projected RBD and RGW commitments reach the per-OSD nearfull ceiling")


def private_dir(path, create=False):
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700 and info.st_uid == os.getuid(),
            "Unexpected secret directory ownership or mode")


def identity(name, max_buckets, directory):
    path = directory / f"{name}.json"
    user = rgw("user", "info", "--uid", name, allow_not_found=True)
    if user is None:
        require(not path.exists() and not path.is_symlink(), f"Credentials already exist for missing identity {name}")
        user = rgw("user", "create", "--uid", name, "--display-name", name, f"--max-buckets={max_buckets}")
    require(user["user_id"] == name and user["max_buckets"] == max_buckets
            and not any(user.get(key) for key in ("admin", "system", "suspended", "caps", "subusers", "swift_keys")),
            f"Unexpected privilege or state for RGW identity {name}")
    keys = user["keys"]
    require(len(keys) == 1 and keys[0]["user"] == name, f"Unexpected key count for RGW identity {name}")
    credentials = {key: keys[0][key] for key in ("access_key", "secret_key")}
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        with tempfile.NamedTemporaryFile(mode="w", dir=directory) as output:
            json.dump(credentials, output)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
            os.link(output.name, path)
    else:
        with os.fdopen(fd) as input_file:
            info = os.fstat(input_file.fileno())
            require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600 and info.st_uid == os.getuid(),
                    f"Unexpected credential file ownership or mode for {name}")
            require(json.load(input_file) == credentials, f"Saved credentials differ for {name}")
    return credentials


def client(credentials=None):
    config = {"s3": {"addressing_style": "path"}, "connect_timeout": 4, "read_timeout": 12,
              "retries": {"total_max_attempts": 1}, "proxies": {}}
    if credentials is None:
        config["signature_version"] = UNSIGNED
        keys = {}
    else:
        keys = {"aws_access_key_id": credentials["access_key"], "aws_secret_access_key": credentials["secret_key"]}
    return boto3.client("s3", endpoint_url=ENDPOINT, region_name="us-east-1", verify=str(CA), config=Config(**config), **keys)


def policy(name):
    arn = f"arn:aws:s3:::{name}"
    principal = {"AWS": f"arn:aws:iam:::user/{name}"}
    object_actions = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload",
                      "s3:ListMultipartUploadParts"]
    if name == "cnpl-12-tempo":
        object_actions += ["s3:GetObjectTagging", "s3:PutObjectTagging"]
    return {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": principal, "Action": ["s3:ListBucket", "s3:GetBucketLocation"], "Resource": arn},
        {"Effect": "Allow", "Principal": principal, "Action": object_actions, "Resource": f"{arn}/*"},
    ]}


def configure(name, size, owner):
    owner_name = f"{name}-owner"
    if name not in set(rgw("bucket", "list")):
        owner.create_bucket(Bucket=name)
    info = bucket_stats(name)
    require(info["owner"] == owner_name and info["placement_rule"] == "default-placement",
            f"Unexpected bucket owner or placement for {name}")
    require("Status" not in owner.get_bucket_versioning(Bucket=name), f"Unexpected versioning for {name}")
    expected = policy(name)
    try:
        current = json.loads(owner.get_bucket_policy(Bucket=name)["Policy"])
    except ClientError as error:
        if error.response["Error"]["Code"] != "NoSuchBucketPolicy":
            raise
        current = None
    if current != expected:
        owner.put_bucket_policy(Bucket=name, Policy=json.dumps(expected))
    quota = info["bucket_quota"]
    args = ("--quota-scope=bucket", "--bucket", name)
    if quota["max_size"] != size or quota["check_on_raw"] or quota["max_objects"] != -1:
        rgw("quota", "set", *args, f"--max-size={size}", "--max-objects=-1")
    if not quota["enabled"]:
        rgw("quota", "enable", *args)
    quota = bucket_stats(name)["bucket_quota"]
    require(quota["enabled"] and quota["max_size"] == size and not quota["check_on_raw"],
            f"Bucket quota differs for {name}")


def denied(operation):
    try:
        operation()
    except ClientError as error:
        require(error.response["ResponseMetadata"]["HTTPStatusCode"] == 403, "Expected S3 HTTP 403")
    else:
        raise RuntimeError("S3 request unexpectedly passed")


def exercise(name, app, owner):
    key = f".cnpl-stage12-probe/{uuid4().hex}"
    body = b"stage12 RGW write and readback\n"
    app.put_object(Bucket=name, Key=key, Body=body)
    try:
        response = app.get_object(Bucket=name, Key=key)
        with response["Body"] as content:
            require(content.read() == body, f"RGW readback differs for {name}")
        found = app.list_objects_v2(Bucket=name, Prefix=key).get("Contents", [])
        require([item["Key"] for item in found] == [key], f"RGW list did not return probe for {name}")
        denied(lambda: client().get_object(Bucket=name, Key=key))
        denied(lambda: app.get_bucket_policy(Bucket=name))
        for other in sorted((BUCKETS.keys() - {name}) | EXISTING_BUCKETS):
            denied(lambda: app.list_objects_v2(Bucket=other, MaxKeys=1))
        app.delete_object(Bucket=name, Key=key)
        require(not app.list_objects_v2(Bucket=name, Prefix=key).get("Contents"), f"RGW cleanup failed for {name}")
    finally:
        owner.delete_object(Bucket=name, Key=key)
    print(f"{name}: Put/Get/List/Delete OK, denied anonymous/policy/cross-bucket access (403)")


def apply_secret(name, credentials):
    document = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
                "metadata": {"name": f"{name}-rgw", "namespace": NAMESPACE},
                "data": {"AWS_ACCESS_KEY_ID": base64.b64encode(credentials["access_key"].encode()).decode(),
                         "AWS_SECRET_ACCESS_KEY": base64.b64encode(credentials["secret_key"].encode()).decode()}}
    kube("apply", "--server-side", "--field-manager=cnpl-stage12-rgw", "-f", "-", data=json.dumps(document).encode())
    print(f"{NAMESPACE}/{name}-rgw: runtime credential injected")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("preflight", "reconcile"))
    parser.add_argument("--apply-secrets", action="store_true", help="Inject only the two runtime credentials into Kubernetes")
    args = parser.parse_args()
    require(os.uname().nodename.split(".")[0] == "admin" and Path.home() == Path("/home/ops"),
            "Run from the ops account on admin")
    require(kube("get", "ns", "kube-system", "-o", "jsonpath={.metadata.uid}").decode() == CLUSTER_UID,
            "Unexpected Kubernetes cluster UID")
    require(CA.is_file(), "Internal CA missing")
    os.umask(0o077)
    if args.mode == "preflight":
        capacity_gate()
        return
    private_dir(SECRETS.parent)
    private_dir(SECRETS, create=True)
    management = SECRETS / "owners"
    private_dir(management, create=True)
    with (SECRETS / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        capacity_gate()
        material = {}
        for name, size in BUCKETS.items():
            owner = client(identity(f"{name}-owner", 1, management))
            credentials = identity(name, -1, SECRETS)
            configure(name, size, owner)
            material[name] = (credentials, owner)
        for name, (credentials, owner) in material.items():
            exercise(name, client(credentials), owner)
        if args.apply_secrets:
            for name, (credentials, _) in material.items():
                apply_secret(name, credentials)


if __name__ == "__main__":
    try:
        main()
    except ClientError as error:
        print(f"RGW {error.operation_name} failed, HTTP {error.response['ResponseMetadata']['HTTPStatusCode']}",
              file=sys.stderr)
        sys.exit(1)
    except RuntimeError as error:
        print(error, file=sys.stderr)
        sys.exit(1)
    except (OSError, ValueError, KeyError, BotoCoreError, subprocess.TimeoutExpired) as error:
        print(f"Stage 12 RGW operation failed: {type(error).__name__}", file=sys.stderr)
        sys.exit(1)
