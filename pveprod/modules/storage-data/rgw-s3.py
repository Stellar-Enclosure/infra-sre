"""Deploy the internal Ceph RGW and exercise the business file bucket."""

import hashlib
import json
import os
from pathlib import Path
import shlex
import socket
import subprocess
import sys
from time import monotonic, sleep
from uuid import uuid4

import boto3
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

HOST = "s3.svc.internal.egon.top"
ADDRESS = "172.22.92.107"
FSID = "15168de2-e8b0-11f1-ad19-bc2411da042e"
SERVICE = "rgw.business-files"
BUCKET = "business-files"
OWNER = "cnpl-0802-files-owner"
APPLICATION = "cnpl-0802-files-app"
CA = Path.home() / ".cnpl-pki/root/ca.crt"
CERT = Path.home() / ".cnpl-pki/issued" / HOST
KEY = Path.home() / ".ssh/cnpl_pve9_deploy"
SECRETS = Path.home() / ".cnpl-secrets/rgw-0802"


def require(condition, explanation):
    if not condition:
        raise ValueError(explanation)


def run(*args, data=None, check=True):
    return subprocess.run([str(arg) for arg in args], input=data, capture_output=True, check=check)


def host(address, *args, data=None, check=True):
    return run("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "IdentitiesOnly=yes",
               "-i", KEY, "ops@" + address, shlex.join(str(arg) for arg in args), data=data, check=check)


def ceph(*args, data=None, admin="ceph", check=True):
    return host("172.22.92.106", "sudo", "-n", admin, *args, data=data, check=check)


def firewall():
    for source in ("172.22.92.15/32", "10.77.21.0/24"):
        rule = (f'rule family="ipv4" source address="{source}" '
                f'destination address="{ADDRESS}/32" port port="443" protocol="tcp" accept')
        for mode in ((), ("--permanent",)):
            cmd = ("sudo", "-n", "firewall-cmd", *mode, "--zone=public")
            query = host(ADDRESS, *cmd, "--query-rich-rule=" + rule, check=False)
            require(query.returncode in (0, 1), "Unable to inspect storage02 firewall")
            if query.returncode == 1:
                host(ADDRESS, *cmd, "--add-rich-rule=" + rule)


def deploy():
    require(ceph("fsid").stdout.decode().strip() == FSID, "Unexpected Ceph cluster")
    require(ceph("health").stdout.startswith(b"HEALTH_OK"), "Ceph is unhealthy before RGW deployment")
    listing = ceph("orch", "ls", "--service_type", "rgw", "--format", "json").stdout.strip()
    existing = [] if listing in (b"", b"No services reported") else json.loads(listing)
    require(all(obj["service_name"] == SERVICE for obj in existing), "Unexpected existing RGW service")
    if not existing:
        listening = host(ADDRESS, "ss", "-H", "-lnt", "sport = :443").stdout.strip()
        require(not listening, "Storage02 TCP 443 is already in use")
    firewall()
    if not (CERT / "server.crt").is_file():
        run(Path(__file__).resolve().parents[2] / "ansible/scripts/manage-pki.sh", "issue", HOST, ADDRESS)
    if not existing:
        certificate = (CERT / "server.key").read_text() + (CERT / "fullchain.crt").read_text()
        spec = {"service_type": "rgw", "service_id": "business-files", "placement": {"hosts": ["storage02"]},
                "networks": ["172.22.92.0/24"], "only_bind_port_on_networks": True,
                "spec": {"ssl": True, "rgw_frontend_port": 443, "rgw_frontend_ssl_certificate": certificate,
                         "rgw_exit_timeout_secs": 5}}
        result = ceph("orch", "apply", "-i", "-", data=json.dumps(spec).encode(), check=False)
        if result.returncode:
            details = result.stderr.decode(errors="replace")
            require("PRIVATE KEY" not in details, "Ceph rejected the RGW service declaration containing TLS material")
            raise ValueError(details.strip() or "Ceph rejected the RGW service declaration")
        print(f"Submitted {SERVICE} to cephadm.", flush=True)


def identity(name, max_buckets):
    path = SECRETS / (name + ".json")
    existing = ceph("user", "info", "--uid=" + name, admin="radosgw-admin", check=False)
    if existing.returncode:
        require(b"not found" in existing.stderr.lower() or b"could not fetch" in existing.stderr.lower()
                or b"no user" in existing.stderr.lower(), f"Unable to inspect RGW identity {name}")
        require(not path.exists(), f"Private credential for missing RGW identity {name} already exists")
        existing = ceph("user", "create", "--uid=" + name, "--display-name=" + name,
                        f"--max-buckets={max_buckets}", admin="radosgw-admin")
    item = json.loads(existing.stdout)
    require(item["user_id"] == name and item["max_buckets"] == max_buckets and not item.get("system")
            and not item.get("caps"), f"Unexpected RGW identity {name}")
    if path.exists():
        require(not path.is_symlink() and path.stat().st_mode & 0o077 == 0, "Unexpected credential file permissions")
        credentials = json.loads(path.read_text())
        require(credentials in item["keys"], f"Saved RGW key does not match {name}")
    else:
        require(len(item["keys"]) == 1, f"Ambiguous key for {name}")
        credentials, = item["keys"]
        with path.open("x") as file:
            json.dump(credentials, file)
            file.write("\n")
    return credentials


def client(credentials=None):
    options = dict(s3={"addressing_style": "path"}, connect_timeout=2, read_timeout=15,
                   retries={"total_max_attempts": 1}, request_checksum_calculation="when_required",
                   response_checksum_validation="when_required")
    if credentials:
        keys = {"aws_access_key_id": credentials["access_key"], "aws_secret_access_key": credentials["secret_key"]}
    else:
        keys = {}
        options["signature_version"] = UNSIGNED
    return boto3.client("s3", endpoint_url=f"https://{HOST}", region_name="us-east-1", verify=str(CA),
                        config=Config(**options), **keys)


def ready():
    deadline = monotonic() + 300
    while monotonic() < deadline:
        probe = run("curl", "--noproxy", "*", "--cacert", CA, "--connect-timeout", "2", "--max-time", "3",
                    "--resolve", f"{HOST}:443:{ADDRESS}", "-sS", "-o", "/dev/null", "-w", "%{http_code}",
                    f"https://{HOST}/", check=False)
        if probe.returncode == 0 and probe.stdout in (b"200", b"403"):
            return round(300 - (deadline - monotonic()), 3)
        sleep(2)
    raise ValueError("RGW HTTPS did not become ready")


def expect_status(operation, status):
    try:
        operation()
    except ClientError as failure:
        require(failure.response["ResponseMetadata"]["HTTPStatusCode"] == status, f"Unexpected S3 result: {failure}")
        return failure.response["Error"]["Code"]
    raise ValueError(f"S3 request unexpectedly succeeded, expected {status}")


def configure_bucket(owner):
    if BUCKET not in {entry["Name"] for entry in owner.list_buckets()["Buckets"]}:
        owner.create_bucket(Bucket=BUCKET)
    owner.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    arn = "arn:aws:s3:::" + BUCKET
    principal = {"AWS": f"arn:aws:iam:::user/{APPLICATION}"}
    policy = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": principal, "Action": ["s3:ListBucket"], "Resource": [arn]},
        {"Effect": "Allow", "Principal": principal, "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject",
             "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"], "Resource": [arn + "/*"]},
        {"Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam:::user/{OWNER}"},
         "Action": ["s3:GetObjectVersion", "s3:DeleteObjectVersion"], "Resource": [arn + "/*"]},
    ]}
    owner.put_bucket_policy(Bucket=BUCKET, Policy=json.dumps(policy))
    quota(BUCKET, "10G")


def quota(bucket, size):
    args = ("--quota-scope=bucket", "--bucket=" + bucket)
    ceph("quota", "set", *args, "--max-size=" + size, admin="radosgw-admin")
    ceph("quota", "enable", *args, admin="radosgw-admin")


def restart():
    running = json.loads(ceph("orch", "ps", "--service_name", SERVICE, "--format", "json").stdout)
    require(len(running) == 1 and running[0]["hostname"] == "storage02", "Unexpected RGW restart target")
    daemon = running[0]["daemon_type"] + "." + running[0]["daemon_id"]
    unit = f"ceph-{FSID}@{daemon}.service"

    def invocation():
        return host(ADDRESS, "sudo", "-n", "systemctl", "show", "-p", "InvocationID", "--value", unit).stdout.strip()

    previous = invocation()
    require(bool(previous), "Could not identify the active RGW service invocation")
    start = monotonic()
    ceph("orch", "daemon", "restart", daemon, "--force")
    while monotonic() - start < 120:
        current = invocation()
        if current and current != previous:
            ready()
            return round(monotonic() - start, 3)
        sleep(2)
    raise ValueError("Cephadm did not restart the expected RGW daemon")


def verify_key_rotation(app):
    args = ("--uid=" + APPLICATION, "--key-type=s3")
    before = json.loads(ceph("user", "info", *args[:1], admin="radosgw-admin").stdout)["keys"]
    require(len(before) == 1, "Application key set has changed. Review before the rotation exercise.")
    after = json.loads(ceph("key", "create", *args, "--gen-access-key", "--gen-secret", admin="radosgw-admin").stdout)["keys"]
    new, = [key for key in after if key["access_key"] != before[0]["access_key"]]
    rotated = client(new)
    try:
        rotated.list_objects_v2(Bucket=BUCKET, MaxKeys=1)
    finally:
        ceph("key", "rm", *args, "--access-key=" + new["access_key"], admin="radosgw-admin")
    denied = expect_status(lambda: rotated.list_objects_v2(Bucket=BUCKET, MaxKeys=1), 403)
    app.list_objects_v2(Bucket=BUCKET, MaxKeys=1)
    return denied


def exercise(owner, app):
    run_id = uuid4().hex[:12]
    prefix = f".cnpl-0802/{run_id}/"
    alternate = f"cnpl-0802-probe-{run_id}"
    key = prefix + "recovery.txt"
    large_key = prefix + "multipart.bin"
    result = {}
    data = ("business-files " + run_id + "\n").encode()
    owner.create_bucket(Bucket=alternate)
    try:
        obj = app.put_object(Bucket=BUCKET, Key=key, Body=data)
        require(app.get_object(Bucket=BUCKET, Key=key)["Body"].read() == data, "S3 readback differs")
        require({entry["Key"] for entry in app.list_objects_v2(Bucket=BUCKET, Prefix=prefix)["Contents"]} == {key},
                "Business identity cannot list the uploaded object")
        result["smallSha256"] = hashlib.sha256(data).hexdigest()
        result["anonymous"] = expect_status(lambda: client().get_object(Bucket=BUCKET, Key=key), 403)
        result["otherBucket"] = expect_status(lambda: app.list_objects_v2(Bucket=alternate), 403)
        result["configuration"] = expect_status(lambda: app.put_bucket_versioning(
            Bucket=BUCKET, VersioningConfiguration={"Status": "Suspended"}), 403)
        result["permanentDeletion"] = expect_status(lambda: app.delete_object(Bucket=BUCKET, Key=key,
                                                                               VersionId=obj["VersionId"]), 403)
        deleted = app.delete_object(Bucket=BUCKET, Key=key)
        require(deleted["DeleteMarker"], "Object delete did not create an S3 delete marker")
        expect_status(lambda: app.get_object(Bucket=BUCKET, Key=key), 404)
        require(owner.get_object(Bucket=BUCKET, Key=key, VersionId=obj["VersionId"])["Body"].read() == data,
                "Retained object version is invalid")
        owner.delete_object(Bucket=BUCKET, Key=key, VersionId=deleted["VersionId"])
        require(app.get_object(Bucket=BUCKET, Key=key)["Body"].read() == data, "Object recovery failed")
        result["restored"] = True

        parts = [b"d" * (5 * 1024**2), b"r" * 1024**2]
        upload = app.create_multipart_upload(Bucket=BUCKET, Key=large_key)["UploadId"]
        sent = []
        start = monotonic()
        try:
            for number, part in enumerate(parts, 1):
                item = app.upload_part(Bucket=BUCKET, Key=large_key, UploadId=upload, PartNumber=number, Body=part)
                sent.append({"PartNumber": number, "ETag": item["ETag"]})
            app.complete_multipart_upload(Bucket=BUCKET, Key=large_key, UploadId=upload, MultipartUpload={"Parts": sent})
        except BaseException:
            app.abort_multipart_upload(Bucket=BUCKET, Key=large_key, UploadId=upload)
            raise
        result["multipartSeconds"] = round(monotonic() - start, 3)
        result["multipartBytes"] = sum(map(len, parts))
        result["multipartSha256"] = hashlib.sha256(b"".join(parts)).hexdigest()
        body = app.get_object(Bucket=BUCKET, Key=large_key)["Body"].read()
        require(hashlib.sha256(body).hexdigest() == result["multipartSha256"], "Multipart readback differs")
        quota(alternate, "1K")
        result["quota"] = expect_status(lambda: owner.put_object(Bucket=alternate, Key="oversize", Body=b"x" * 4096), 403)
        result["revokedTestKey"] = verify_key_rotation(app)

        result["rgwRestartSeconds"] = restart()
        require(app.get_object(Bucket=BUCKET, Key=key)["Body"].read() == data, "Previously uploaded object missing after restart")
    finally:
        versions = owner.list_object_versions(Bucket=BUCKET, Prefix=prefix)
        for version in versions.get("Versions", []) + versions.get("DeleteMarkers", []):
            require(version["Key"].startswith(prefix), "Refusing to clean an unrelated object")
            owner.delete_object(Bucket=BUCKET, Key=version["Key"], VersionId=version["VersionId"])
        owner.delete_object(Bucket=alternate, Key="oversize")
        owner.delete_bucket(Bucket=alternate)
    result["testDataCleaned"] = True
    return result


def smoke(owner, app):
    key = f".cnpl-0802/independence-{uuid4().hex}/probe.txt"
    data = b"S3 business-file probe with the Gateway withdrawn\n"
    version = app.put_object(Bucket=BUCKET, Key=key, Body=data)["VersionId"]
    try:
        actual = app.get_object(Bucket=BUCKET, Key=key)["Body"].read()
        require(actual == data, "Independent S3 readback differs")
    finally:
        owner.delete_object(Bucket=BUCKET, Key=key, VersionId=version)
    return {"s3IndependentReadWrite": True, "sha256": hashlib.sha256(data).hexdigest()}


def main():
    os.umask(0o077)
    require(socket.gethostname().split(".")[0] == "admin" and Path.home() == Path("/home/ops"), "Run on the registered admin VM")
    action = sys.argv[1]
    require(action in ("deploy", "accept", "smoke"), "Expected deploy, accept or smoke")
    if action != "smoke":
        deploy()
    if action == "deploy":
        ready()
        return
    require(socket.gethostbyname(HOST) == ADDRESS, "S3 internal DNS is missing or conflicts")
    SECRETS.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not SECRETS.is_symlink() and SECRETS.stat().st_mode & 0o077 == 0, "Invalid RGW credentials directory")
    owner = client(identity(OWNER, 2))
    app = client(identity(APPLICATION, -1))
    if action == "smoke":
        print(json.dumps(smoke(owner, app)))
        return
    configure_bucket(owner)
    result = {"bucket": BUCKET, "endpoint": f"https://{HOST}", **exercise(owner, app)}
    require(ceph("health").stdout.startswith(b"HEALTH_OK"), "Ceph is unhealthy after acceptance")
    (Path(sys.argv[2]) / "s3-checks.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, BotoCoreError, ClientError, subprocess.CalledProcessError) as error:
        if isinstance(error, subprocess.CalledProcessError):
            sys.exit(error.stderr.decode(errors="replace").strip())
        sys.exit(str(error))
