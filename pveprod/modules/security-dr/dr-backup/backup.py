#!/usr/bin/python3
"""Build, verify and rotate the encrypted Stage 13 recovery package."""
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import subprocess
import tarfile
import tempfile
import time
from urllib.parse import urlsplit

import boto3
from boto3.s3.transfer import TransferConfig
from botocore.config import Config
from botocore.exceptions import ClientError

from artifact_locks import validate_archive
from collect import (HOME, PRIVATE, WORK, POSTGRES, collect, etcd_status,
                     kubernetes, require, write_json)

PREFIX = "stage13-dr/"
PATTERN = re.compile(r"stage13-dr/[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}\.tar\.gz\.gpg\Z")
MAX_BYTES = 5 * 1024**3
TRANSFER = TransferConfig(multipart_threshold=64 * 1024**2, multipart_chunksize=64 * 1024**2,
                          max_concurrency=2)
FILES = {
    "etcd.db", "etcd-status.json", "postgres-barman-index.json", "rabbitmq-test.json",
    "rabbitmq-prod.json", "gitlab-backup.tar", "gitlab-config.tar.gz", "harbor-config.tar.gz",
    "harbor-pg.sql", "dns-zones.tar.gz", "internal-ca.crt", "internal-ca-private.tar.gpg",
    "pve-config.tar.gz", "helm-releases.json", "argocd-declarations.json", "artifact-locks.tar.gz",
}
METRICS = WORK / "metrics.json"
ENVELOPE = {"manifest.json", "manifest.sig"}
SIGNING_TRUST = Path(__file__).resolve().with_name("manifest-signing.pub")


def secure_open(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    stream = os.fdopen(fd, "rb")
    meta = os.fstat(fd)
    if (meta.st_uid, stat.S_IMODE(meta.st_mode)) != (os.getuid(), 0o600) or not stat.S_ISREG(meta.st_mode):
        stream.close()
        raise RuntimeError("Credential file must be a regular ops-owned 0600 file")
    return stream


def aws_s3():
    with secure_open(PRIVATE / "destination.json") as stream:
        destination = json.load(stream)
    endpoint = urlsplit(destination["endpoint"])
    require(endpoint.scheme == "https" and endpoint.hostname and not endpoint.username and
            not endpoint.password and not endpoint.query and not endpoint.fragment and
            endpoint.path in {"", "/"}, "Backup endpoint must be an HTTPS origin")
    bucket = destination["bucket"]
    require(re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket), "Invalid backup bucket")
    require(bucket not in {"cnpl-13-velero", "cnpl-12-loki", "cnpl-12-tempo", "cnpl-10-pg-app",
                           "cnpl-10-pg-platform", "cnpl-10-pg-test", "business-files"},
            "Backup destination is a registered bucket owned by another workload")
    credential_path = Path(destination["credentials_file"])
    require(credential_path.is_absolute() and credential_path.parent.resolve().is_relative_to(HOME / ".cnpl-secrets"),
            "Use a credentials file inside the protected secrets tree")
    with secure_open(credential_path) as stream:
        credentials = json.load(stream)
    ca = destination.get("ca_file") or True
    if isinstance(ca, str):
        require(Path(ca).is_absolute() and Path(ca).is_file(), "Invalid CA file")
    else:
        require(ca is True, "TLS verification must remain enabled")
    return boto3.client("s3", endpoint_url=destination["endpoint"], verify=ca,
                        region_name=destination["region"], aws_access_key_id=credentials["access_key"],
                        aws_secret_access_key=credentials["secret_key"],
                        config=Config(s3={"addressing_style": "path"}, connect_timeout=10, read_timeout=120,
                                      retries={"mode": "standard", "max_attempts": 3})), bucket


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def crypt(home, action, source, target):
    with secure_open(PRIVATE / "passphrase") as key:
        arguments = ["/usr/bin/gpg", "--homedir", str(home), "--batch", "--pinentry-mode", "loopback",
                     "--no-symkey-cache", "--passphrase-fd", str(key.fileno()), "--output", str(target)]
        if action == "encrypt":
            arguments.extend(("--cipher-algo", "AES256", "--s2k-digest-algo", "SHA512",
                              "--compress-algo", "none", "--symmetric"))
        else:
            arguments.append("--decrypt")
        subprocess.run([*arguments, str(source)], check=True, pass_fds=(key.fileno(),),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1200)


def pack(source, output, generation):
    require({p.name for p in source.iterdir()} == FILES, "Missing or extra collection files")
    entries = {p.name: {"sha256": sha(p), "size": p.stat().st_size} for p in sorted(source.iterdir())}
    manifest = source / "manifest.json"
    write_json(manifest, {"generation": generation, "files": entries})
    with secure_open(PRIVATE / "manifest-signing.key") as key:
        subprocess.run(["/usr/bin/openssl", "pkeyutl", "-sign", "-rawin",
                        "-inkey", f"/proc/self/fd/{key.fileno()}", "-in", str(manifest),
                        "-out", str(source / "manifest.sig")], check=True, pass_fds=(key.fileno(),),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    with tarfile.open(output, "x:gz", compresslevel=3) as archive:
        for item in sorted(source.iterdir()):
            archive.add(item, arcname=item.name)


def names(path):
    with tarfile.open(path, "r:*") as archive:
        return {entry.name.removeprefix("./") for entry in archive}


def inspect_contents(extract, utility, key_home):
    read = lambda name: json.loads((extract / name).read_text(encoding="utf-8"))
    status = etcd_status(utility, extract / "etcd.db")
    require(status == read("etcd-status.json"), "etcd recovered status differs from source")
    barman = read("postgres-barman-index.json")
    require(set(barman) == set(POSTGRES) and all(value["objects"] and value["CompletedBackups"] and
            value["latestInfo"] for value in barman.values()), "Incomplete Barman index")
    for tier in ("test", "prod"):
        mq = read(f"rabbitmq-{tier}.json")
        require(all(mq.get(field) for field in ("vhosts", "users", "permissions", "queues", "exchanges")),
                f"Incomplete RabbitMQ {tier} definitions")
    gitlab = names(extract / "gitlab-backup.tar")
    require({"backup_information.yml", "db/database.sql.gz"} <= gitlab and
            any(path.startswith("repositories/") and path.endswith(".bundle") for path in gitlab),
            "GitLab vendor backup lacks database metadata or repository bundles")
    require({"etc/gitlab/gitlab.rb", "etc/gitlab/gitlab-secrets.json"} <= names(extract / "gitlab-config.tar.gz"),
            "Incomplete GitLab configuration")
    require("opt/cnpl-harbor" in names(extract / "harbor-config.tar.gz"), "Incomplete Harbor configuration")
    with (extract / "harbor-pg.sql").open("rb") as stream:
        require(b"PostgreSQL database cluster dump" in stream.read(8192), "Invalid Harbor PostgreSQL dump")
    dns = names(extract / "dns-zones.tar.gz")
    require("etc/named.conf" in dns and any(name.startswith("var/named/") and name.endswith(".zone") for name in dns),
            "Incomplete DNS zones")
    pve = names(extract / "pve-config.tar.gz")
    require("storage.cfg" in pve and all(any(name.endswith(f"/qemu-server/{vmid}.conf") for name in pve)
            for vmid in (*range(911, 916), *range(1001, 1011))), "Incomplete PVE VM inventory")
    ca_plain = extract / "ca-verify.tar"
    crypt(key_home, "decrypt", extract / "internal-ca-private.tar.gpg", ca_plain)
    try:
        with tarfile.open(ca_plain, "r:") as ca:
            certificate = ca.extractfile("ca.crt").read()
            private = ca.extractfile("ca.key").read()
        require(certificate == (extract / "internal-ca.crt").read_bytes() and private, "Incomplete internal CA archive")
        cert_key = subprocess.check_output(["openssl", "x509", "-pubkey", "-noout"], input=certificate)
        private_key = subprocess.check_output(["openssl", "pkey", "-pubout"], input=private, stderr=subprocess.DEVNULL)
        require(cert_key == private_key, "Internal CA public and private keys do not match")
    finally:
        ca_plain.unlink()
    helm = read("helm-releases.json")
    require(helm and all(rel["revisions"] and all(rev["content"] for rev in rel["revisions"]) for rel in helm),
            "Incomplete Helm history")
    argo = read("argocd-declarations.json")["items"]
    require({"Application", "AppProject"} <= {item["kind"] for item in argo}, "Incomplete Argo declarations")
    validate_archive(extract / "artifact-locks.tar.gz")
    return {"etcd_revision": status["revision"], "etcd_hash": status["hash"],
            "helm_releases": len(helm), "helm_revisions": sum(len(r["revisions"]) for r in helm),
            "argo_declarations": len(argo), "payload_files": len(FILES),
            "barman_objects": {name: len(entry["objects"]) for name, entry in barman.items()}}


def verify_package(s3, bucket, key, verify_dir, utility, key_home, expected_sha=None, restore_etcd=False):
    verify_dir.mkdir(mode=0o700)
    head = s3.head_object(Bucket=bucket, Key=key)
    checksum = head["Metadata"].get("sha256", "")
    require(0 < head["ContentLength"] <= MAX_BYTES and re.fullmatch(r"[0-9a-f]{64}", checksum),
            "Object lacks trusted backup metadata")
    require(not expected_sha or checksum == expected_sha, "Remote checksum metadata differs")
    downloaded = verify_dir / "download.gpg"
    s3.download_file(bucket, key, str(downloaded), Config=TRANSFER)
    require(downloaded.stat().st_size == head["ContentLength"] and sha(downloaded) == checksum,
            "Downloaded encrypted SHA-256 differs")
    archive_path = verify_dir / "package.tar.gz"
    crypt(key_home, "decrypt", downloaded, archive_path)
    extract = verify_dir / "extracted"
    extract.mkdir(mode=0o700)
    with tarfile.open(archive_path, "r:gz") as archive:
        entries = {}
        for member in archive:
            require(member.isfile() and member.name in FILES | ENVELOPE and member.name not in entries,
                    "Unexpected archive path, file type or duplicate")
            entries[member.name] = member.size
            with (extract / member.name).open("xb") as output, archive.extractfile(member) as input_file:
                shutil.copyfileobj(input_file, output)
    require(set(entries) == FILES | ENVELOPE, "Recovery files missing")
    subprocess.run(["/usr/bin/openssl", "pkeyutl", "-verify", "-rawin", "-pubin",
                    "-inkey", str(SIGNING_TRUST), "-in", str(extract / "manifest.json"),
                    "-sigfile", str(extract / "manifest.sig")], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    manifest = json.loads((extract / "manifest.json").read_text())
    require(manifest["generation"] == key[len(PREFIX):-len(".tar.gz.gpg")] and set(manifest["files"]) == FILES,
            "Manifest backup generation or entries differ")
    for name, expected in manifest["files"].items():
        require(expected == {"size": entries[name], "sha256": sha(extract / name)},
                "Extracted recovery file does not match authenticated manifest")
    proof = inspect_contents(extract, utility, key_home)
    if restore_etcd:
        subprocess.run([str(utility), "snapshot", "restore", str(extract / "etcd.db"),
                        "--data-dir", str(verify_dir / "offline-etcd")], check=True, timeout=180,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        require((verify_dir / "offline-etcd/member/snap/db").stat().st_size > 0, "Offline etcd restore is empty")
        proof["etcd_offline_restore"] = True
    return {"sha256": checksum, "bytes": head["ContentLength"], "key": key,
            "manifest_ed25519_verified": True, **proof}


def objects(s3, bucket):
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=PREFIX)
    result = [item["Key"] for page in pages for item in page.get("Contents", [])]
    require(all(PATTERN.fullmatch(key) for key in result), "Unexpected object in backup-owned prefix")
    return sorted(result)


def delete_failed_upload(s3, bucket, key, checksum):
    try:
        present = s3.head_object(Bucket=bucket, Key=key)
    except ClientError as error:
        if error.response["Error"]["Code"] in {"404", "NoSuchKey", "NotFound"}:
            return
        raise
    if present["Metadata"].get("sha256") == checksum:
        s3.delete_object(Bucket=bucket, Key=key)


def backup(s3, bucket, work, tool, key_home):
    generation = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(6)
    key = f"{PREFIX}{generation}.tar.gz.gpg"
    previous = objects(s3, bucket)
    require(not previous or previous[-1] < key, "Clock and object order do not permit a safe rotation")
    data = work / "payload"
    data.mkdir(mode=0o700)
    collect(data, tool, generation, lambda src, dst: crypt(key_home, "encrypt", src, dst))
    payload = work / "payload.tar.gz"
    encrypted = work / "payload.gpg"
    pack(data, payload, generation)
    crypt(key_home, "encrypt", payload, encrypted)
    payload.unlink()
    shutil.rmtree(data)
    length = encrypted.stat().st_size
    require(0 < length <= MAX_BYTES, "Package cannot coexist with previous backup under 10 GiB quota")
    checksum = sha(encrypted)
    try:
        s3.upload_file(str(encrypted), bucket, key, ExtraArgs={"Metadata": {"sha256": checksum}}, Config=TRANSFER)
        proof = verify_package(s3, bucket, key, work / "verify", tool, key_home, checksum)
    except Exception:
        if previous:
            delete_failed_upload(s3, bucket, key, checksum)
        raise

    # This write barrier is only reached after a full independent remote readback.
    require(objects(s3, bucket) == sorted([*previous, key]), "Backup set changed concurrently, retaining all copies")
    for old in previous:
        s3.delete_object(Bucket=bucket, Key=old)
    require(objects(s3, bucket) == [key], "Rolling retention could not confirm just the validated backup")
    return {**proof, "deleted_older": len(previous)}


def metrics(data):
    with tempfile.NamedTemporaryFile("w", dir=WORK, delete=False, encoding="utf-8") as out:
        json.dump(data, out)
        name = Path(out.name)
    name.replace(METRICS)


def run(action):
    started = time.time()
    previous = json.loads(METRICS.read_text()) if METRICS.exists() else {}
    try:
        require(socket.gethostname().split(".")[0] == "admin" and HOME == Path.home(), "Run as ops on admin")
        if action == "backup":
            require(kubernetes("get", "ns", "kube-system")["metadata"]["uid"] ==
                    "d0273516-a649-4372-8292-01e7b69f9b79", "Wrong Kubernetes identity")
        s3, bucket = aws_s3()
        with tempfile.TemporaryDirectory(prefix="run.", dir=WORK) as directory:
            work = Path(directory)
            key_home = work / "g"
            key_home.mkdir(mode=0o700)
            tool = Path(__file__).resolve().with_name("etcdutl")
            tool_stat = tool.lstat()
            require(stat.S_ISREG(tool_stat.st_mode) and tool_stat.st_uid == 0 and
                    not tool_stat.st_mode & 0o022, "Untrusted etcdutl")
            try:
                if action == "backup":
                    proof = backup(s3, bucket, work, tool, key_home)
                else:
                    keys = objects(s3, bucket)
                    require(len(keys) == 1, "Expected one remaining managed backup")
                    proof = verify_package(s3, bucket, keys[0], work / "verify", tool, key_home, restore_etcd=True)
            finally:
                subprocess.run(["gpgconf", "--homedir", str(key_home), "--kill", "gpg-agent"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        if action == "backup":
            metrics({"last_success_timestamp_seconds": int(time.time()), "last_run_failed": 0,
                     "duration_seconds": time.time() - started, "size_bytes": proof["bytes"],
                     "last_attempt_timestamp_seconds": int(started)})
        print(json.dumps({"result": "verified", **proof, "duration": round(time.time() - started, 2)}))
    except Exception as error:
        if action == "backup":
            metrics({"last_success_timestamp_seconds": previous.get("last_success_timestamp_seconds", 0),
                     "last_run_failed": 1, "duration_seconds": time.time() - started,
                     "size_bytes": previous.get("size_bytes", 0), "last_attempt_timestamp_seconds": int(started)})
        print(f"Stage 13 {action} failed ({type(error).__name__})", flush=True)
        if type(error) is RuntimeError:
            print(str(error), flush=True)
        elif isinstance(error, subprocess.CalledProcessError):
            print(f"Fixed executable {Path(error.cmd[0]).name} returned {error.returncode}", flush=True)
        raise SystemExit(1) from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("backup", "verify"))
    args = parser.parse_args()
    os.umask(0o077)
    require(WORK.is_dir() and WORK.stat().st_uid == os.getuid() and not WORK.is_symlink() and
            stat.S_IMODE(WORK.stat().st_mode) == 0o700, "Backup runtime directory must be private and owned by ops")
    with (WORK / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(args.action)


if __name__ == "__main__":
    main()
