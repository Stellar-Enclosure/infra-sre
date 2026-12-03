"""Shared material and target checks for the PVE 07-04 Helm entry points."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import pwd
import re
import socket
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

import yaml

DIRECTORY = Path(__file__).resolve().parent
DEFAULT_LOCK = DIRECTORY / "release-set.json"
DEFAULT_STATE = Path.home() / ".local/state/cnpl/pveprod-07-04"
DEFAULT_ROBOTS = Path.home() / ".cnpl-secrets/harbor-robots.json"
HELM = Path.home() / ".local/bin/helm"
HARBOR = "harbor.k8s.internal.egon.top"
BOOTSTRAP = f"{HARBOR}/bootstrap"
OCI = f"oci://{HARBOR}/charts"
API = "https://api.k8s.internal.egon.top:6443"
VIP = "172.22.92.100"
VERSION = "v1.35.10"
NAMESPACES = {"cilium": "kube-system", "headlamp": "headlamp", "rancher": "cattle-system"}
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
PACKAGE_DIGEST = re.compile(r"(?m)^Digest:\s+(sha256:[0-9a-f]{64})\s*$")
IMAGE = re.compile(r"[a-z0-9.-]+(?::[0-9]+)?/[a-z0-9._/-]+:[A-Za-z0-9_.-]+\Z")


def assert_admin():
    if (pwd.getpwuid(os.getuid()).pw_name != "ops" or Path.home() != Path("/home/ops")
            or socket.gethostname().split(".")[0] != "admin"):
        raise ValueError("Run writes as ops on the registered admin VM")


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(*argv, env=None, data=None, check=True):
    return subprocess.run(
        [str(arg) for arg in argv], input=data, env=env, capture_output=True, check=check
    )


def read_json(path):
    with path.open(encoding="utf-8") as source:
        return json.load(source)


def private_dir(path):
    path = path.resolve()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise ValueError(f"Directory must be owned by the operator with mode 0700: {path}")
    return path


def private_file(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise ValueError(f"Expected an operator-owned private regular file: {path}")
    return path


def write_json(path, value):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def state_lock(path):
    with (path / ".lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as failure:
            raise ValueError(f"Another 07-04 material or Helm operation owns {path}") from failure
        yield


def helm_environment(registry_config=None):
    clean = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("HELM_KUBE", "KUBECTL_")) and key not in {
            "KUBECONFIG", "HELM_NAMESPACE", "HELM_DRIVER", "HELM_DRIVER_SQL_CONNECTION_STRING",
            "HELM_REGISTRY_CONFIG", "HELM_NO_PLUGINS", "HELM_DEBUG",
        }
    }
    bypass = ",".join(filter(None, [clean.get("NO_PROXY") or clean.get("no_proxy"), HARBOR,
                                   "api.k8s.internal.egon.top", VIP]))
    clean.update(NO_PROXY=bypass, no_proxy=bypass, HELM_NO_PLUGINS="1")
    if registry_config:
        clean["HELM_REGISTRY_CONFIG"] = str(registry_config)
    return clean


def package_metadata(helm, package):
    return yaml.safe_load(run(helm, "show", "chart", package).stdout)


def check_package(helm, package, release, chart):
    if sha256(package) != chart["sha256"]:
        raise ValueError(f"{release} Chart archive checksum mismatch: {package}")
    meta = package_metadata(helm, package)
    actual = (meta["name"], str(meta["version"]), str(meta["appVersion"]))
    expected = (release, chart["version"], chart["app_version"])
    if actual != expected:
        raise ValueError(f"{release} Chart metadata mismatch: {actual} versus {expected}")
    if meta.get("dependencies"):
        raise ValueError(f"{release} has new Chart dependencies; review and register their packages")


def image_repository(image):
    return image.rsplit(":", 1)[0]


def immutable(image):
    return f'{image_repository(image["destination"])}@{image["digest"]}'


def validate_image(image):
    if not IMAGE.fullmatch(image["source"]) or not IMAGE.fullmatch(image["destination"]):
        raise ValueError("Material image reference must include an explicit registry and tag")
    if not image["destination"].startswith(BOOTSTRAP + "/") or not DIGEST.fullmatch(image["digest"]):
        raise ValueError("Material image must target the PVE Harbor bootstrap project with an immutable digest")


def validate_lock(lock):
    if lock["kubernetes_version"] != VERSION or lock["bootstrap_repository"] != BOOTSTRAP:
        raise ValueError("Material set does not match the 07-04 Kubernetes baseline")
    if set(lock["charts"]) != set(NAMESPACES):
        raise ValueError("Material set must define the three 07-04 Helm releases")
    for release, chart in lock["charts"].items():
        if chart["namespace"] != NAMESPACES[release]:
            raise ValueError(f"Wrong namespace for {release}")
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", chart["version"]):
            raise ValueError(f"Expected a stable release version for {release}")
        if not chart["url"].startswith("https://") or not re.fullmatch(r"[0-9a-f]{64}", chart["sha256"]):
            raise ValueError(f"Expected HTTPS and SHA256 for {release} Chart")
    images = (lock["kubeadm_images"] + [lock["kube_vip_image"]]
              + [image for chart in lock["charts"].values() for image in chart["images"]])
    for image in images:
        validate_image(image)
    if len({image["destination"] for image in images}) != len(images):
        raise ValueError("Two material entries target the same image tag")


def manifest_documents(manifest):
    for obj in yaml.safe_load_all(manifest):
        if isinstance(obj, dict):
            yield obj


def workload_images(obj):
    if isinstance(obj, list):
        for member in obj:
            yield from workload_images(member)
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in {"containers", "initContainers", "ephemeralContainers"} and isinstance(value, list):
                yield from (container["image"] for container in value if isinstance(container, dict) and "image" in container)
            else:
                yield from workload_images(value)


def render(helm, release, package, values, chart, *, upgrade=False):
    args = [
        helm, "template", release, package, "--namespace", chart["namespace"],
        "--kube-version", VERSION, "--values", values, "--include-crds",
    ]
    if upgrade:
        args.append("--is-upgrade")
    manifest = run(*args, env=helm_environment()).stdout
    documents = list(manifest_documents(manifest))
    allowed = {f'{image["destination"]}@{image["digest"]}' for image in chart["images"]}
    expected = {obj["kind"] for obj in documents}
    images = {image for obj in documents for image in workload_images(obj)}
    if not images or not images <= allowed:
        raise ValueError(f"{release} render has workloads missing from immutable Harbor material: {sorted(images - allowed)}")
    if expected & {"Ingress", "Gateway", "HTTPRoute"}:
        raise ValueError(f"{release} render creates an external route owned by the exposure stage")
    for obj in documents:
        if obj["kind"] == "Service" and obj["spec"].get("type", "ClusterIP") in {"NodePort", "LoadBalancer"}:
            raise ValueError(f'{release} renders an exposed Service {obj["metadata"]["name"]}')
    return manifest


def robot_credentials(path, account):
    entry = read_json(private_file(path))[account]
    if not entry.get("name") or not entry.get("secret"):
        raise ValueError(f"Missing credential fields for {account}")
    return entry["name"], (entry["secret"] + "\n").encode()


def helm_login(helm, config, robots, account):
    user, password = robot_credentials(robots, account)
    env = helm_environment(config)
    run(helm, "registry", "login", HARBOR, "--username", user, "--password-stdin", env=env, data=password)
    return env


def not_found(output):
    return bool(re.search(r"(?i)manifest unknown|manifest_unknown|name unknown|404|not found", output))


def pull_chart(helm, release, chart, directory, env, allow_missing=False):
    response = run(helm, "pull", f"{OCI}/{release}", "--version", chart["version"],
                   "--destination", directory, env=env, check=False)
    output = (response.stdout + response.stderr).decode(errors="replace")
    if response.returncode and allow_missing and not_found(output):
        return None
    if response.returncode:
        raise ValueError(f"Helm pull failed for {release}: {output.strip()}")
    matches = PACKAGE_DIGEST.findall(output)
    if len(matches) != 1:
        raise ValueError(f"Helm pull did not report one OCI manifest digest for {release}")
    package = directory / f'{release}-{chart["version"]}.tgz'
    check_package(helm, package, release, chart)
    return package, matches[0]


def image_digest(reference, allow_missing=False, env=None):
    result = run("skopeo", "inspect", "--no-creds", "--raw", f"docker://{reference}", env=env, check=False)
    if result.returncode:
        message = result.stderr.decode(errors="replace").strip()
        if allow_missing and not_found(message):
            return None
        raise ValueError(f"Cannot inspect image {reference}: {message}")
    return "sha256:" + hashlib.sha256(result.stdout).hexdigest()
