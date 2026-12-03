#!/usr/bin/env python3
"""Deploy the digest-locked Stage 13 metadata-only Velero controller on admin."""
import base64
import hashlib
import ipaddress
import json
import os
import re
import socket
import stat
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import yaml

from retention import ALLOWED_ARCHIVE_NAMESPACES, EXCLUDED_RESOURCES, INCLUDED_RESOURCES


HERE = Path(__file__).resolve().parent
HOME = Path.home()
SECRETS = HOME / ".cnpl-secrets"
TARGET = SECRETS / "stage13-velero-target.json"
CA = HOME / ".cnpl-pki/root/ca.crt"
K = ["kubectl", "--request-timeout=25s"]
FIELD = "cnpl-stage13-velero"
UID = "d0273516-a649-4372-8292-01e7b69f9b79"
REGISTRY = "harbor.k8s.internal.egon.top"
REPO = f"{REGISTRY}/stage13-recovery"


def run(*args, data=None, capture=False, quiet_error=False, env=None):
    return subprocess.run(args, check=True, input=data, text=True, stdout=subprocess.PIPE if capture else None,
                          stderr=subprocess.DEVNULL if quiet_error else None, env=env).stdout


def listed(*args):
    return json.loads(run(*K, *args, "-o", "json", capture=True))


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def secure(path):
    path = Path(path)
    require(path.is_relative_to(SECRETS) and path.resolve() == path and path.is_file(),
            "Invalid private source path")
    status = path.stat()
    require(status.st_uid == os.getuid() and stat.S_IMODE(status.st_mode) == 0o600,
            "Private source must be owned by ops and mode 0600")
    return json.loads(path.read_text())


def docs(name):
    return list(yaml.safe_load_all((HERE / name).read_text()))


def apply(items, dry=False, sensitive=False):
    item = {"apiVersion": "v1", "kind": "List", "items": items}
    extra = ["--dry-run=server"] if dry else []
    run(*K, "apply", "--server-side", f"--field-manager={FIELD}", "-o", "name", *extra, "-f", "-",
        data=json.dumps(item), quiet_error=sensitive)


def resource(kind, name, ns=None, **body):
    versions = {"RoleBinding": "rbac.authorization.k8s.io/v1"}
    metadata = {"name": name, "labels": {"app.kubernetes.io/part-of": "pveprod-stage13"}}
    if ns:
        metadata["namespace"] = ns
    return {"apiVersion": versions.get(kind, "v1"), "kind": kind, "metadata": metadata, **body}


def secret(name, key, value, type_="Opaque"):
    value = base64.b64encode(value).decode()
    return resource("Secret", name, "velero", type=type_, data={key: value})


def target_config():
    if not TARGET.exists():
        fd = os.open(TARGET, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as file:
            file.write((HERE / "target.example.json").read_text())
    config = secure(TARGET)
    endpoint = urlsplit(config["endpoint"])
    require(endpoint.scheme == "https" and not endpoint.username and not endpoint.password and
            endpoint.netloc == endpoint.hostname and not endpoint.path and not endpoint.query and not endpoint.fragment,
            "Target must use HTTPS hostname on 443")
    require(re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", config["bucket"]) and
            re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,20}", config["prefix"]) and
            re.fullmatch(r"[a-z0-9-]{1,24}", config["region"]), "Unexpected bucket, prefix or region")
    addresses = [ipaddress.ip_address(item) for item in config["endpoint_ips"]]
    require(addresses and all(x.version == 4 for x in addresses), "Register one or more target IPv4 addresses")
    if config.get("cilium_node"):
        require(config["cilium_node"] == "storage02" and config["endpoint_ips"] == ["172.22.92.107"] and
                endpoint.hostname == "s3.svc.internal.egon.top", "Unexpected RGW host identity")
    else:
        require(not any(x in ipaddress.ip_network("172.22.92.0/24") for x in addresses),
                "External endpoint must use a separate destination network")
    return config


def artifact_locks():
    path = HERE.parent / "artifacts"
    charts = {fields[0]: fields[1:] for line in (path / "charts.tsv").read_text().splitlines()
              if line and not line.startswith("#") for fields in [line.split("\t")]}
    images = {fields[0]: fields[2] for line in (path / "images.tsv").read_text().splitlines()
              if line and not line.startswith("#") for fields in [line.split("\t")]}
    version, _, sha, digest = charts["velero"]
    require(re.fullmatch(r"\d+\.\d+\.\d+", version) and re.fullmatch(r"[0-9a-f]{64}", sha),
            "Invalid chart lock")
    require(all(re.fullmatch(r"sha256:[0-9a-f]{64}", item) for item in [digest, *images.values()]),
            "Invalid manifest digest lock")
    return version, sha, digest, images


def manifests(config, image_locks):
    values, = docs("values.yaml")
    endpoint = urlsplit(config["endpoint"])
    host_aliases = [{"ip": ip, "hostnames": [endpoint.hostname]} for ip in config["endpoint_ips"]]
    values["image"]["digest"] = image_locks["velero"]
    values["initContainers"][0]["image"] = f"{REPO}/velero-plugin-for-aws@{image_locks['velero-plugin-for-aws']}"
    values["hostAliases"] = host_aliases
    values["configuration"]["backupStorageLocation"] = [{
        "name": "stage13", "provider": "aws", "bucket": config["bucket"], "prefix": config["prefix"],
        "default": True, "credential": {"name": "stage13-velero-s3", "key": "cloud"},
        "caCertRef": {"name": "stage13-velero-ca", "key": "ca.crt"},
        "config": {
            "region": config["region"], "s3Url": config["endpoint"],
            "s3ForcePathStyle": "true", "checksumAlgorithm": "",
        },
    }]
    network, = docs("network.yaml")
    if node := config.get("cilium_node"):
        network["spec"]["egress"][1]["toNodes"] = [{"matchLabels": {"kubernetes.io/hostname": node}}]
    else:
        network["spec"]["egress"][1]["toCIDR"] = [f"{ip}/32" for ip in config["endpoint_ips"]]
    retention = docs("retention.yaml")
    deployment, = [item for item in retention if item["kind"] == "Deployment"]
    template = deployment["spec"]["template"]
    text = (HERE / "retention.py").read_text()
    template["metadata"]["annotations"] = {"recovery.cnpl.egon.top/retention-sha256": hashlib.sha256(text.encode()).hexdigest()}
    spec = template["spec"]
    spec["hostAliases"] = host_aliases
    spec["affinity"] = values["affinity"]
    container, = spec["containers"]
    container["image"] = f"{REPO}/python-cleanup@{image_locks['python-cleanup']}"
    container["env"] = [{"name": "STAGE13_VELERO_TARGET", "value": json.dumps({
        k: config[k] for k in ("endpoint", "prefix", "bucket")
    }, separators=(",", ":"))}]
    retention.append(resource("ConfigMap", "stage13-velero-retention-code", "velero", data={"retention.py": text}))
    return values, network, retention


def controller_secrets(config):
    credentials = secure(config["credentials_file"])
    access = credentials["access_key"]
    key = credentials["secret_key"]
    require(all(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9/+=_-]+", value)
                for value in (access, key)), "Credentials format does not match the S3 shared-file contract")
    robot = secure(SECRETS / "stage13-harbor-robots.json")["read"]
    auth = base64.b64encode(f"{robot['name']}:{robot['secret']}".encode()).decode()
    harbor = json.dumps({"auths": {REGISTRY: {"auth": auth}}}).encode()
    cloud = f"[default]\naws_access_key_id={access}\naws_secret_access_key={key}\n".encode()
    ca = Path(config["ca_file"]).read_bytes()
    return harbor, [secret("stage13-harbor-pull", ".dockerconfigjson", harbor, "kubernetes.io/dockerconfigjson"),
                    secret("stage13-velero-s3", "cloud", cloud), secret("stage13-velero-ca", "ca.crt", ca)]


def current_target_is_compatible(config):
    from boto3 import client
    from botocore.config import Config

    result = run(*K, "-n", "velero", "get", "configmap", "stage13-velero-retention-state", "--ignore-not-found",
                 "-o", "json", capture=True)
    known = json.loads(result).get("data", {}) if result else {}
    if not known:
        return
    credentials = secure(config["credentials_file"])
    s3 = client("s3", endpoint_url=config["endpoint"], region_name=config["region"], verify=config["ca_file"],
                aws_access_key_id=credentials["access_key"], aws_secret_access_key=credentials["secret_key"],
                config=Config(s3={"addressing_style": "path"}, connect_timeout=6, read_timeout=12, proxies={}))
    name = known["backup"]
    key = f"{config['prefix']}/backups/{name}/{name}.tar.gz"
    try:
        with s3.get_object(Bucket=config["bucket"], Key=key)["Body"] as response:
            actual = hashlib.file_digest(response, "sha256").hexdigest()
    except Exception as error:
        raise SystemExit(f"Verified baseline must exist at configured S3 before switching ({type(error).__name__})") from None
    require(actual == known["sha256"], "Latest verified backup differs at the configured S3 destination")
    head = s3.head_object
    require(head(Bucket=config["bucket"], Key=f"{config['prefix']}/backups/{name}/velero-backup.json")
            ["ContentLength"] > 0, "Latest verified backup metadata is missing")


def main():
    os.umask(0o077)
    os.environ["KUBECONFIG"] = str(HOME / ".kube/pveprod-07-04.conf")
    os.environ["PATH"] = str(HOME / ".local/bin") + ":" + os.environ["PATH"]
    require(socket.gethostname().split(".")[0] == "admin" and HOME == Path("/home/ops"),
            "Run from the registered admin VM as ops")
    require(listed("get", "ns", "kube-system")["metadata"]["uid"] == UID, "Unexpected cluster")
    config = target_config()
    version, archive_sha, chart_digest, image_locks = artifact_locks()
    values, network, retention = manifests(config, image_locks)
    harbor, secrets = controller_secrets(config)
    boundaries = docs("boundary.yaml")
    ns = boundaries.pop(0)
    known_ns = run(*K, "get", "namespace", "velero", "--ignore-not-found", "-o", "json", capture=True)
    if known_ns:
        require(json.loads(known_ns)["metadata"].get("labels", {}).get("app.kubernetes.io/part-of") == "pveprod-stage13",
                "Existing Velero namespace does not belong to Stage 13")
    schedule, = docs("schedule.yaml")
    template = schedule["spec"]["template"]
    require(set(template["includedNamespaces"]) == ALLOWED_ARCHIVE_NAMESPACES and
            set(template["includedResources"]) == INCLUDED_RESOURCES and
            set(template["excludedResources"]) == EXCLUDED_RESOURCES,
            "Schedule and retention scope differ")
    bindings = [resource("RoleBinding", "stage13-velero-read", namespace,
                         roleRef={"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole",
                                  "name": "cnpl-stage13-velero-reader"},
                         subjects=[{"kind": "ServiceAccount", "name": "stage13-velero", "namespace": "velero"}])
                for namespace in sorted(ALLOWED_ARCHIVE_NAMESPACES)]
    with TemporaryDirectory(prefix="stage13-velero-chart.") as directory:
        scratch = Path(directory)
        auth = scratch / "registry.json"
        auth.write_bytes(harbor)
        env = {**os.environ, "HELM_REGISTRY_CONFIG": str(auth)}
        run("helm", "pull", f"oci://{REPO}/charts/velero@{chart_digest}", "--ca-file", str(CA),
            "--destination", directory, env=env)
        archive, = scratch.glob("*.tgz")
        require(hashlib.sha256(archive.read_bytes()).hexdigest() == archive_sha, "Chart archive checksum mismatch")
        overlay = scratch / "values.json"
        overlay.write_text(json.dumps(values))
        args = [str(archive), "-f", str(overlay), "-n", "velero"]
        run("helm", "lint", *args, "--kube-version", "1.35.10")
        chart = list(yaml.safe_load_all(run("helm", "template", "velero", *args, capture=True)))
        kinds = {item["kind"] for item in chart if item}
        require(kinds == {"Service", "ServiceAccount", "Deployment", "BackupStorageLocation"}, "Unexpected chart objects")
        controller, = [item for item in chart if item and item["kind"] == "Deployment"]
        spec = controller["spec"]["template"]["spec"]
        for con in spec["containers"] + spec["initContainers"]:
            require(re.fullmatch(re.escape(REPO) + r"/[^:@]+@sha256:[0-9a-f]{64}", con["image"]),
                    "Chart contains an unauthorized image")
        if known_ns:
            current_target_is_compatible(config)
        apply([ns], dry=True)
        apply([ns])
        apply([*boundaries, *bindings, network], dry=True)
        apply([*boundaries, *bindings, network])
        apply(secrets, sensitive=True)
        # CRDs come from the same Harbor-verified chart. Hook images are disabled.
        crds = list(c for c in yaml.safe_load_all(run("helm", "show", "crds", str(archive), capture=True)) if c)
        require(crds and all(c["kind"] == "CustomResourceDefinition" and c["metadata"]["name"].endswith(".velero.io")
                             for c in crds), "Unexpected chart CRD payload")
        apply(crds, dry=True)
        apply(crds)
        run(*K, "wait", "--for=condition=Established", "--timeout=70s",
            *(f"crd/{crd['metadata']['name']}" for crd in crds))
        run(*K, "apply", "--server-side", "--dry-run=server", "--field-manager=helm", "-f", "-",
            data=yaml.safe_dump_all(item for item in chart if item))
        run("helm", "upgrade", "--install", "velero", *args, "--skip-crds", "--rollback-on-failure",
            "--timeout", "4m")
        run(*K, "-n", "velero", "wait", "--timeout=150s",
            "--for=jsonpath={.status.phase}=Available", "backupstoragelocation/stage13")
        current_schedule = run(*K, "-n", "velero", "get", "schedules.velero.io", "cnpl-stage13-daily",
                               "--ignore-not-found", "-o", "json", capture=True)
        # The Schedule controller consumes skipImmediately on first observation.
        if current_schedule:
            schedule["spec"].pop("skipImmediately", None)
        apply([*retention, schedule], dry=True)
        apply([*retention, schedule])
        run(*K, "-n", "velero", "rollout", "status", "deployment/stage13-velero-retention", "--timeout=120s")
        run(*K, "-n", "velero", "get", "pods,backupstoragelocations.velero.io,schedules.velero.io")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(f"Stage 13 Velero command failed (exit {error.returncode})") from None
