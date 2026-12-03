"""Collect registered ProdPVE92 disaster recovery materials without logging contents."""
import base64
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tarfile
from urllib.parse import urlsplit

import boto3
from botocore.config import Config

HOME = Path("/home/ops")
KUBECONFIG = "--kubeconfig=/home/ops/.kube/pveprod-07-04.conf"
KUBE = ["kubectl", KUBECONFIG, "--request-timeout=40s"]
GUEST = ["ssh", "-oBatchMode=yes", "-oIdentitiesOnly=yes", "-oStrictHostKeyChecking=yes",
         "-oConnectTimeout=6", "-i", str(HOME / ".ssh/cnpl_pve9_deploy")]
PRIVATE = HOME / ".cnpl-secrets/stage13-dr-backup"
WORK = HOME / ".local/state/cnpl/pveprod-13-dr-backup"
ETCD_IMAGE = "sha256:5279f56db4f32772bb41e47ca44c553f5c87a08fdf339d74c23a4cdc3c388d6a"
ETCD_SOURCE = """set -euo pipefail
[[ $(hostname -s) == cp01 ]]
id=$(crictl ps --name '^etcd$' -q)
[[ $id =~ ^[0-9a-f]{64}$ ]]
pid=$(crictl inspect "$id" | jq -er '.info.pid|select(.>1)')
"""
POSTGRES = {
    "pg-test": "data-test",
    "pg-platform": "data-prod",
    "pg-app": "data-prod",
}


def capture(args, timeout=90):
    return subprocess.check_output(args, timeout=timeout, stderr=subprocess.DEVNULL)


def to_file(path, args, timeout=90):
    with path.open("xb") as stream:
        try:
            subprocess.run(args, check=True, timeout=timeout, stdout=stream, stderr=subprocess.DEVNULL)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            raise RuntimeError(f"{path.name} collection failed ({type(error).__name__})") from None
    if path.stat().st_size == 0:
        raise RuntimeError("Collected empty file")


def remote(host, script):
    return [*GUEST, f"ops@172.22.92.{host}", "sudo -n /bin/bash -c " + shlex.quote(script)]


def kubernetes(*args):
    return json.loads(capture([*KUBE, *args, "-o", "json"]))


def write_json(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, sort_keys=True, separators=(",", ":"))
        stream.write("\n")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def etcd_utility(path):
    pod = kubernetes("-n", "kube-system", "get", "pod", "etcd-cp01")
    require(pod["spec"]["containers"][0]["image"].endswith("@" + ETCD_IMAGE) and
            pod["status"]["containerStatuses"][0]["imageID"].endswith("@" + ETCD_IMAGE),
            "Unexpected etcd artifact")
    to_file(path, remote(101, ETCD_SOURCE + 'cat "/proc/$pid/root/usr/local/bin/etcdutl"'))
    path.chmod(0o700)


def etcd_snapshot(path):
    to_file(path, remote(101, ETCD_SOURCE + """
umask 077
stage=$(mktemp -d "/proc/$pid/root/tmp/.cnpl-stage13-dr.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
crictl exec "$id" etcdctl --endpoints=https://127.0.0.1:2379 \
  --cacert=/etc/kubernetes/pki/etcd/ca.crt \
  --cert=/etc/kubernetes/pki/etcd/healthcheck-client.crt \
  --key=/etc/kubernetes/pki/etcd/healthcheck-client.key \
  snapshot save "/tmp/${stage##*/}/snapshot.db" >&2
cat "$stage/snapshot.db"
"""), timeout=180)


def etcd_status(tool, path):
    status = json.loads(capture([str(tool), "--write-out=json", "snapshot", "status", str(path)]))
    require(status["revision"] > 0 and status["totalKey"] > 0 and status["totalSize"] > 0,
            "Invalid etcd snapshot status")
    return status


def gitlab_backup(path, generation):
    tag = "cnpl-stage13-" + generation
    require(re.fullmatch(r"cnpl-stage13-[0-9TZ-]+[0-9a-f]{12}", tag), "Unexpected GitLab backup tag")
    to_file(path, remote(13, f"""set -euo pipefail
[[ $(hostname -s) == gitlab ]]
file=/var/opt/gitlab/backups/{tag}_gitlab_backup.tar
[[ ! -e $file ]]
trap 'rm -f -- "$file"' EXIT
gitlab-backup create BACKUP={tag} STRATEGY=copy CRON=1 SKIP=registry,remote >&2
[[ -s $file ]]
cat "$file"
"""), timeout=1200)


def collect_barman(path):
    inventory = {}
    for name, namespace in POSTGRES.items():
        store = kubernetes("-n", namespace, "get", "objectstore.barmancloud.cnpg.io", name + "-backup")
        backups = kubernetes("-n", namespace, "get", "backup.postgresql.cnpg.io")["items"]
        completed = [b for b in backups if b.get("spec", {}).get("cluster", {}).get("name") == name
                     and b.get("status", {}).get("phase") == "completed"]
        require(completed, f"No completed CNPG backup for {name}")
        config = store["spec"]["configuration"]
        endpoint = config["endpointURL"]
        destination = urlsplit(config["destinationPath"])
        require(endpoint == "https://s3.svc.internal.egon.top" and destination.scheme == "s3" and
                destination.netloc == "cnpl-10-" + name, f"Unexpected Barman destination for {name}")
        credentials = kubernetes("-n", namespace, "get", "secret", name + "-restore-s3")["data"]
        ca = HOME / ".cnpl-pki/root/ca.crt"
        s3 = boto3.client("s3", endpoint_url=endpoint, region_name="us-east-1", verify=str(ca),
                          aws_access_key_id=base64.b64decode(credentials["ACCESS_KEY_ID"]).decode(),
                          aws_secret_access_key=base64.b64decode(credentials["ACCESS_SECRET_KEY"]).decode(),
                          config=Config(s3={"addressing_style": "path"}, connect_timeout=6, read_timeout=30,
                                        retries={"mode": "standard", "max_attempts": 2}))
        claimed_prefix = destination.path.lstrip("/")
        pages = s3.get_paginator("list_objects_v2").paginate(Bucket=destination.netloc, Prefix=claimed_prefix)
        objects = [{"key": obj["Key"], "size": obj["Size"], "modified": obj["LastModified"].isoformat()}
                   for page in pages for obj in page.get("Contents", [])]
        info_keys = sorted(o["key"] for o in objects if re.search(r"/base/[^/]+/backup\.info$", o["key"]))
        require(info_keys and any("/wals/" in o["key"] for o in objects), f"Incomplete Barman catalog for {name}")
        stream = s3.get_object(Bucket=destination.netloc, Key=info_keys[-1])["Body"]
        with stream:
            info = stream.read(2 * 1024 * 1024 + 1).decode()
        require(len(info) <= 2 * 1024 * 1024 and "status=DONE" in info, f"Invalid Barman backup.info for {name}")
        inventory[name] = {"ObjectStore": store, "CompletedBackups": completed, "objects": objects,
                           "latestInfoKey": info_keys[-1], "latestInfo": info}
    write_json(path, inventory)


def collect_helm(path):
    helm = [str(HOME / ".local/bin/helm"), KUBECONFIG]
    releases = json.loads(capture([*helm, "list", "-A", "--max", "0", "-o", "json"]))
    require(releases, "No Helm releases")
    ledger = []
    for release in releases:
        target = [release["name"], "-n", release["namespace"]]
        history = json.loads(capture([*helm, "history", *target, "--max", str(release["revision"]), "-o", "json"]))
        require(history, "Empty Helm revision history")
        revisions = []
        for revision in history:
            data = capture([*helm, "get", "all", *target, "--revision", str(revision["revision"])]).decode()
            require(data, "Empty Helm revision export")
            revisions.append({"history": revision, "content": data})
        ledger.append({"release": release, "revisions": revisions})
    write_json(path, ledger)


def collect(stage, tool, generation, encrypt):
    etcd_snapshot(stage / "etcd.db")
    write_json(stage / "etcd-status.json", etcd_status(tool, stage / "etcd.db"))
    collect_barman(stage / "postgres-barman-index.json")
    for name, namespace in {"test": "data-test", "prod": "data-prod"}.items():
        to_file(stage / f"rabbitmq-{name}.json",
                [*KUBE, "-n", namespace, "exec", f"rabbitmq-{name}-server-0", "-c", "rabbitmq",
                 "--", "rabbitmqctl", "--quiet", "export_definitions", "-", "--format", "json"])
    gitlab_backup(stage / "gitlab-backup.tar", generation)
    to_file(stage / "gitlab-config.tar.gz", remote(13, """
set -euo pipefail
[[ $(hostname -s) == gitlab ]]
tar -czf - -C / --exclude=etc/gitlab/config_backup etc/gitlab
"""))
    to_file(stage / "harbor-config.tar.gz", remote(12, """
set -euo pipefail
[[ $(hostname -s) == harbor ]]
tar -czf - -C / opt/cnpl-harbor etc/cnpl-harbor etc/pki/cnpl-harbor etc/nginx/conf.d data/secret data/ca_download
"""))
    to_file(stage / "harbor-pg.sql", remote(12, """
set -euo pipefail
[[ $(hostname -s) == harbor ]]
docker exec harbor-db pg_dumpall -U postgres
"""), timeout=180)
    to_file(stage / "dns-zones.tar.gz", remote(11, """
set -euo pipefail
[[ $(hostname -s) == dns ]]
named-checkconf -z /etc/named.conf >&2
cd /
tar -czf - --exclude=var/named/chroot --exclude=var/named/data --exclude=var/named/dynamic \
  etc/named*.conf etc/named.rfc1912.zones etc/named var/named
"""))
    root = HOME / ".cnpl-pki/root"
    shutil.copyfile(root / "ca.crt", stage / "internal-ca.crt")
    with tarfile.open(stage.parent / "ca-source.tar", "x:") as archive:
        for file in sorted(root.iterdir()):
            if file.name in {"ca.key", "ca.crt", "ca.srl"} and file.is_file() and not file.is_symlink():
                archive.add(file, arcname=file.name)
    try:
        encrypt(stage.parent / "ca-source.tar", stage / "internal-ca-private.tar.gpg")
    finally:
        (stage.parent / "ca-source.tar").unlink()
    to_file(stage / "pve-config.tar.gz",
            ["ssh", "-T", "-n", "-oBatchMode=yes", "-oIdentitiesOnly=yes", "-oStrictHostKeyChecking=yes",
             "-oConnectTimeout=6", f"-oUserKnownHostsFile={PRIVATE / 'pve-known-hosts'}",
             "-i", str(PRIVATE / "pve-export-key"), "root@172.22.92.1"], timeout=180)
    collect_helm(stage / "helm-releases.json")
    write_json(stage / "argocd-declarations.json",
               kubernetes("get", "applications.argoproj.io,appprojects.argoproj.io", "-A"))
    shutil.copyfile(Path(__file__).resolve().with_name("artifact-locks.tar.gz"),
                    stage / "artifact-locks.tar.gz")
