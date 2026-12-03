#!/usr/bin/env python3
"""Install reviewed 07-04 Helm releases or plan and explicitly apply an upgrade."""

from __future__ import annotations

import argparse
import base64
import difflib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

sys.dont_write_bytecode = True
from common import (
    API, DEFAULT_LOCK, DEFAULT_ROBOTS, DEFAULT_STATE, DIRECTORY, HELM, NAMESPACES,
    VERSION, VIP, assert_admin, helm_environment, helm_login, image_digest, immutable, manifest_documents,
    private_dir, private_file, pull_chart, read_json, render, run, sha256, state_lock,
    validate_lock, write_json,
)

CONTEXT = "kubernetes-admin@pveprod-07-04"
KUBECONFIG = Path.home() / ".kube/pveprod-07-04.conf"
UID_FILE = Path.home() / ".kube/pveprod-07-04.uid"
RANCHER_URL = "https://rancher.egon.top"
RANCHER_PASSWORD = Path.home() / ".cnpl-secrets/rancher-bootstrap.password"
RANCHER_CA = DEFAULT_STATE / "panel-tls/rancher-public-ca.crt"
ADDITIONAL_CA = DIRECTORY.parents[3] / "ansible/files/pki/cnpl-lab-root-ca.crt"
NODE_NAMES = ("cp01", "cp02", "cp03", "infra01", "infra02", "storage01", "storage02", "storage03", "worker01", "worker02")
UID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")
ROLLOUTS = {
    "cilium": ("ds/cilium", "deploy/cilium-operator", "deploy/hubble-relay", "deploy/hubble-ui"),
    "headlamp": ("deploy/headlamp",),
    "rancher": ("deploy/rancher",),
}


class Cluster:
    def __init__(self, helm):
        assert_admin()
        private_file(KUBECONFIG)
        expected_uid = private_file(UID_FILE).read_text(encoding="utf-8").strip()
        self.env = helm_environment()
        self.kubectl = ["kubectl", "--kubeconfig", KUBECONFIG, "--context", CONTEXT]
        self.helm = [helm, "--kubeconfig", KUBECONFIG, "--kube-context", CONTEXT]

        config = json.loads(self.kube("config", "view", "--minify", "-o", "json").stdout)
        target = config["clusters"][0]["cluster"]
        if (config["current-context"] != CONTEXT or target.get("server") != API or
                target.get("insecure-skip-tls-verify") or target.get("proxy-url") or
                target.get("tls-server-name") or not target.get("certificate-authority-data")):
            raise ValueError("Kubeconfig context, API address or CA settings do not match 07-04")
        addresses = {entry[4][0] for entry in socket.getaddrinfo("api.k8s.internal.egon.top", 6443, socket.AF_INET)}
        if addresses != {VIP}:
            raise ValueError(f"Unexpected API VIP DNS resolution: {sorted(addresses)}")

        self.uid = self.kube("get", "namespace", "kube-system", "-o", "jsonpath={.metadata.uid}").stdout.decode()
        if not UID.fullmatch(expected_uid) or self.uid != expected_uid:
            raise ValueError("API cluster UID differs from the 07-04 bootstrap handoff")
        version = json.loads(self.kube("version", "-o", "json").stdout)
        for component in ("clientVersion", "serverVersion"):
            if version[component]["gitVersion"] != VERSION:
                raise ValueError(f"{component} differs from the {VERSION} baseline")
        if self.kube("-n", "kube-system", "get", "ds/kube-proxy", "--ignore-not-found", "-o", "name").stdout:
            raise ValueError("Unexpected kube-proxy DaemonSet in the kube-proxy-free cluster")
        self.check_nodes(ready=False)

    def check_nodes(self, ready):
        objects = json.loads(self.kube("get", "nodes", "-o", "json").stdout)["items"]
        nodes = {node["metadata"]["name"]: node for node in objects}
        if set(nodes) != set(NODE_NAMES):
            raise ValueError(f"API target has unexpected nodes: {sorted(nodes)}")
        roles = ("control-plane", "control-plane", "control-plane", "infra", "infra", "storage", "storage", "storage", "worker", "worker")
        for index, (name, role) in enumerate(zip(NODE_NAMES, roles), start=101):
            node = nodes[name]
            ips = {a["address"] for a in node["status"]["addresses"] if a["type"] == "InternalIP"}
            if ips != {f"172.22.92.{index}"} or f"node-role.kubernetes.io/{role}" not in node["metadata"]["labels"]:
                raise ValueError(f"Node {name} identity or role differs from the registered inventory")
            if ready and not any(c["type"] == "Ready" and c["status"] == "True" for c in node["status"]["conditions"]):
                raise ValueError(f"Node {name} is not Ready")

    def kube(self, *args, data=None):
        return run(*self.kubectl, "--request-timeout=30s", *args, env=self.env, data=data)

    def release(self, *args, check=True):
        return run(*self.helm, *args, env=self.env, check=check)

    def info(self, name):
        rows = json.loads(self.release("list", "--namespace", NAMESPACES[name], "--filter",
                                       f"^{name}$", "--output", "json").stdout or b"[]")
        if len(rows) > 1:
            raise ValueError(f"Multiple release rows for {name}")
        return rows[0] if rows else None

    def namespace(self, name):
        current = self.kube("get", "namespace", name, "--ignore-not-found", "-o", "name")
        if not current.stdout:
            self.kube("create", "namespace", name)

    def rollout(self, name):
        namespace = NAMESPACES[name]
        for obj in ROLLOUTS[name]:
            run(*self.kubectl, "-n", namespace, "rollout", "status", obj,
                "--timeout=180s", env=self.env)
        if name == "cilium":
            run(*self.kubectl, "wait", "node", "--all", "--for=condition=Ready",
                "--timeout=240s", env=self.env)
            self.check_nodes(ready=True)


def ensure_ca(cluster, args):
    for secret, key, ca_file in (
        ("tls-ca", "cacerts.pem", args.ca_file),
        ("tls-ca-additional", "ca-additional.pem", ADDITIONAL_CA),
    ):
        ca = ca_file.read_bytes()
        if b"PRIVATE KEY" in ca or b"-----BEGIN CERTIFICATE-----" not in ca:
            raise ValueError(f"Rancher {secret} must contain public PEM certificate(s) only")
        run("openssl", "x509", "-in", ca_file, "-noout", "-checkend", "86400")
        actual = cluster.kube("-n", "cattle-system", "get", "secret", secret,
                              "--ignore-not-found", "-o", "json").stdout
        if not actual:
            cluster.kube("-n", "cattle-system", "create", "secret", "generic", secret,
                         f"--from-file={key}={ca_file}")
        elif base64.b64decode(json.loads(actual).get("data", {}).get(key, "")) != ca:
            raise ValueError(f"Rancher {secret} CA differs; use the dedicated CA rotation procedure")


def ensure_rancher_url(cluster):
    for _ in range(60):
        response = run(*cluster.kubectl, "--request-timeout=5s", "get", "settings.management.cattle.io",
                       "server-url", "-o", "json", env=cluster.env, check=False)
        if response.returncode == 0:
            current = json.loads(response.stdout).get("value") or ""
            if current == RANCHER_URL:
                return
            if current:
                raise ValueError(f"Rancher server-url already has a different value: {current}")
            obj = json.loads(response.stdout)
            patch = {"metadata": {"resourceVersion": obj["metadata"]["resourceVersion"]}, "value": RANCHER_URL}
            cluster.kube("patch", "settings.management.cattle.io", "server-url", "--type=merge",
                         "-p", json.dumps(patch))
            continue
        time.sleep(2)
    raise ValueError("Rancher server-url did not become available or converge")


def live_values(cluster, name):
    response = cluster.release("get", "values", name, "-n", NAMESPACES[name], "-o", "json")
    values = json.loads(response.stdout) or {}
    values.pop("bootstrapPassword", None)
    return values


def stamp(cluster, name, chart, value_path, materials):
    return {
        "cluster_uid": cluster.uid, "release": name, "namespace": chart["namespace"],
        "chart_version": chart["version"], "chart_app_version": chart["app_version"],
        "package_sha256": chart["sha256"], "chart_oci_digest": materials["oci_digest"],
        "values_sha256": sha256(value_path),
    }


def read_record(path):
    return read_json(private_file(path)) if path.exists() else None


def assert_release(cluster, name, chart, values, record):
    info = cluster.info(name)
    if not info or info["status"] != "deployed":
        raise ValueError(f"{name} does not have a deployed Helm revision")
    if info["chart"] != f'{name}-{chart["version"]}' or live_values(cluster, name) != values:
        raise ValueError(f"{name} installed Chart or values differ from the reviewed configuration")
    if record and int(info["revision"]) != record["revision"]:
        raise ValueError(f"{name} Helm revision changed outside the 07-04 entry")
    return int(info["revision"])


def validate_admission(cluster, namespace, manifest, *, require_namespaces=False):
    # Helm owns CRDs, hooks and Namespace creation. Check the ordinary objects
    # in their actual namespaces, including chart-owned namespaces once created.
    selected = [
        obj for obj in manifest_documents(manifest)
        if obj["kind"] != "CustomResourceDefinition" and
        "helm.sh/hook" not in (obj.get("metadata", {}).get("annotations") or {})
    ]
    declared = {obj["metadata"]["name"] for obj in selected if obj["kind"] == "Namespace"}
    grouped = {}
    for obj in selected:
        target = obj.get("metadata", {}).get("namespace") or namespace
        grouped.setdefault(target, []).append(obj)

    for target, objects in grouped.items():
        if target != namespace:
            exists = cluster.kube("get", "namespace", target, "--ignore-not-found", "-o", "name").stdout
            if not exists:
                if target not in declared or require_namespaces:
                    raise ValueError(f"Admission check cannot find namespace {target}")
                print(f"{target}: {len(objects)} objects will get a server dry-run after Helm creates their namespace")
                continue
        payload = yaml.safe_dump_all(objects, sort_keys=False).encode()
        cluster.kube("-n", target, "apply", "--dry-run=server", "--server-side",
                     "--field-manager=helm", "-f", "-", data=payload)


def compare_upgrade(cluster, args, chart_args, package, manifest, values_path, directory):
    name, namespace = args.release, NAMESPACES[args.release]
    for descriptor, arg in (("values-current.yaml", "values"), ("manifest-current.yaml", "manifest")):
        (directory / descriptor).write_bytes(cluster.release("get", arg, name, "-n", namespace).stdout)
    defaults = run(args.helm, "show", "values", package, env=cluster.env).stdout
    current_effective = cluster.release("get", "values", name, "-n", namespace, "--all", "-o", "yaml").stdout
    (directory / "values-current-effective.yaml").write_bytes(current_effective)
    (directory / "defaults-candidate.yaml").write_bytes(defaults)
    (directory / "values-candidate.yaml").write_bytes(values_path.read_bytes())
    (directory / "manifest-candidate.yaml").write_bytes(manifest)
    current = yaml.safe_dump(live_values(cluster, name), sort_keys=True).splitlines(keepends=True)
    candidate = yaml.safe_dump(yaml.safe_load(values_path.read_bytes()), sort_keys=True).splitlines(keepends=True)
    diff = difflib.unified_diff(current, candidate, fromfile="live-user-values", tofile="candidate-user-values")
    (directory / "values.diff").write_text("".join(diff), encoding="utf-8")
    effective = yaml.safe_load(current_effective)
    effective.pop("bootstrapPassword", None)
    candidate_defaults = yaml.safe_load(defaults)
    defaults_diff = difflib.unified_diff(
        yaml.safe_dump(effective, sort_keys=True).splitlines(keepends=True),
        yaml.safe_dump(candidate_defaults, sort_keys=True).splitlines(keepends=True),
        fromfile="live-effective-values", tofile="candidate-chart-defaults",
    )
    (directory / "effective-vs-candidate-defaults.diff").write_text("".join(defaults_diff), encoding="utf-8")
    validation = cluster.release(*chart_args, "--dry-run=server", "--hide-secret")
    # Even with --hide-secret, a chart may emit sensitive template output.
    (directory / "helm-dry-run.txt").write_bytes(validation.stdout + validation.stderr)
    validate_admission(cluster, namespace, manifest)


def password_options(args, directory):
    password = private_file(args.rancher_password_file).read_bytes().rstrip(b"\r\n")
    if b"\n" in password or b"\r" in password or len(password) < 12:
        raise ValueError("Rancher bootstrap password input must have one line with at least 12 bytes")
    path = directory / "rancher-bootstrap.password"
    path.write_bytes(password)
    return ["--set-file", f"bootstrapPassword={path}"]


def failure_evidence(cluster, name, directory):
    namespace = NAMESPACES[name]
    commands = {
        "helm-status.json": [*cluster.helm, "status", name, "-n", namespace, "-o", "json"],
        "helm-history.json": [*cluster.helm, "history", name, "-n", namespace, "-o", "json"],
        "events.txt": [*cluster.kubectl, "--request-timeout=15s", "-n", namespace, "get", "events", "--sort-by=.lastTimestamp"],
        "jobs-pods.txt": [*cluster.kubectl, "--request-timeout=15s", "-n", namespace, "get", "jobs,pods", "-o", "wide"],
    }
    for filename, command in commands.items():
        result = run(*command, env=cluster.env, check=False)
        (directory / filename).write_bytes(result.stdout + result.stderr)
    hooks = cluster.release("get", "hooks", name, "-n", namespace, check=False)
    if not hooks.returncode:
        for obj in manifest_documents(hooks.stdout):
            if obj.get("kind") != "Job":
                continue
            job = obj["metadata"]["name"]
            result = run(*cluster.kubectl, "--request-timeout=15s", "-n", namespace,
                         "logs", f"job/{job}", "--all-containers", "--tail=250", env=cluster.env, check=False)
            (directory / f"job-{job}.log").write_bytes(result.stdout + result.stderr)


def ready_release(cluster, name):
    cluster.rollout(name)
    if name == "headlamp":
        cluster.kube("apply", "--server-side", "--field-manager=cnpl-0704-headlamp",
                     "-f", DIRECTORY / "headlamp-viewer.yaml")
    if name == "rancher":
        ensure_rancher_url(cluster)


def perform(args, state, stage, cluster, chart, package, manifest, values_path, wanted):
    name, namespace = args.release, chart["namespace"]
    values = yaml.safe_load(values_path.read_bytes())
    if "bootstrapPassword" in values:
        raise ValueError("Use --rancher-password-file for the initial Rancher password")
    records = private_dir(state / cluster.uid)
    record_file = records / f"{name}.json"
    previous = read_record(record_file)
    live = cluster.info(name)
    candidate = ["upgrade", "--install", name, package, "-n", namespace, "--values", values_path,
                 "--reset-values", "--wait=watcher", "--wait-for-jobs", "--timeout", "10m"]

    if args.action == "record-recovery":
        prior = previous.get("previous") if previous and previous["status"] == "pending" else None
        if not prior or prior["status"] != "deployed" or prior["spec"] != wanted:
            raise ValueError(f"Select and publish the last deployed {name} material recorded before the failed upgrade")
        revision = assert_release(cluster, name, chart, values, None)
        if revision != args.previous_revision:
            raise ValueError("Supply the restored live Helm revision with --previous-revision")
        ready_release(cluster, name)
        write_json(record_file, {"status": "deployed", "revision": revision, "spec": wanted,
                                 "previous_revision": prior["revision"], "recovery_evidence": previous["evidence"]})
        print(f"{name} recovered configuration recorded at revision {revision}")
        return

    if args.action == "install":
        if previous and previous["spec"] != wanted:
            raise ValueError(f"{name} material or values changed; review an explicit upgrade")
        if live and (previous is None or live["status"] in {"pending-install", "pending-upgrade", "pending-rollback"}):
            raise ValueError(f"{name} is unmanaged or a Helm operation is pending; inspect the live release")
        if live and live["status"] == "deployed":
            revision = assert_release(cluster, name, chart, values, previous if previous["status"] == "deployed" else None)
            ready_release(cluster, name)
            validate_admission(cluster, namespace, manifest, require_namespaces=True)
            write_json(record_file, {"status": "deployed", "revision": revision, "spec": wanted})
            print(f"{name} already deployed at revision {revision}; live checks passed")
            return
        if live and (previous["status"] != "pending" or live["status"] != "failed"):
            raise ValueError(f"{name} is in an unexpected release state: {live['status']}")
    else:
        if not previous or not live or previous["status"] != "deployed" or live["status"] != "deployed":
            raise ValueError(f"{name} needs a recorded, deployed starting revision for an upgrade")
        if not args.previous_revision or int(live["revision"]) != args.previous_revision or previous["revision"] != args.previous_revision:
            raise ValueError(f"Use --previous-revision with the recorded and live revision for {name}")
        if wanted == previous["spec"]:
            raise ValueError(f"{name} matches the recorded material and values")
        if name == "rancher":
            if args.backup_ref is None or not private_file(args.backup_ref).stat().st_size:
                raise ValueError("Provide a protected --backup-ref for the completed Rancher state backup")

    evidence = Path(tempfile.mkdtemp(dir=records, prefix=f"{name}-{args.action}-"))
    try:
        if args.action in {"plan", "upgrade"}:
            plan = {"previous_revision": args.previous_revision, "spec": wanted}
            if name == "rancher":
                plan["backup_ref_sha256"] = sha256(args.backup_ref)
            if args.action == "plan":
                compare_upgrade(cluster, args, candidate, package, manifest, values_path, evidence)
                write_json(evidence / "plan.json", plan)
                print(f"Review values, manifests and server checks in {evidence}; pass --reviewed-plan {evidence / 'plan.json'}")
                return
            if args.reviewed_plan is None or read_record(args.reviewed_plan) != plan:
                raise ValueError("Run plan and pass its unchanged --reviewed-plan")
            compare_upgrade(cluster, args, candidate, package, manifest, values_path, evidence)
        else:
            if name != "cilium":
                cluster.check_nodes(ready=True)
                cluster.rollout("cilium")
            if name == "rancher":
                candidate += password_options(args, stage)
            cluster.namespace(namespace)
            if name == "rancher":
                ensure_ca(cluster, args)
            dry_run = cluster.release(*candidate, "--dry-run=server", "--hide-secret")
            (evidence / "helm-dry-run.txt").write_bytes(dry_run.stdout + dry_run.stderr)
            validate_admission(cluster, namespace, manifest)

        (evidence / "values-review.yaml").write_bytes(values_path.read_bytes())
        source_commit = run("git", "-C", values_path.parent, "rev-parse", "HEAD", check=False)
        if source_commit.returncode == 0:
            (evidence / "checkout-head.txt").write_bytes(source_commit.stdout)
        write_json(record_file, {"status": "pending", "revision": args.previous_revision, "spec": wanted,
                                 "previous": previous, "evidence": str(evidence)})
        result = cluster.release(*candidate)
        (evidence / "helm-operation.txt").write_bytes(result.stdout + result.stderr)
        ready_release(cluster, name)
        validate_admission(cluster, namespace, manifest, require_namespaces=True)
        revision = assert_release(cluster, name, chart, values, None)
        write_json(record_file, {"status": "deployed", "revision": revision, "spec": wanted,
                                 "previous_revision": args.previous_revision, "evidence": str(evidence)})
        print(f"{name} {chart['version']} deployed at revision {revision}. Evidence: {evidence}")
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as failure:
        if isinstance(failure, subprocess.CalledProcessError):
            (evidence / "command-failure.txt").write_bytes((failure.stdout or b"") + (failure.stderr or b""))
        else:
            (evidence / "operation-error.txt").write_text(str(failure) + "\n", encoding="utf-8")
        failure_evidence(cluster, name, evidence)
        raise ValueError(f"{name} {args.action} stopped. Protected evidence: {evidence}") from failure


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "plan", "upgrade", "record-recovery"))
    parser.add_argument("release", choices=tuple(NAMESPACES))
    parser.add_argument("--helm", type=Path, default=HELM)
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--release-set", type=Path, default=DEFAULT_LOCK)
    parser.add_argument("--values-dir", type=Path)
    parser.add_argument("--robots", type=Path, default=DEFAULT_ROBOTS)
    parser.add_argument("--ca-file", type=Path, default=RANCHER_CA)
    parser.add_argument("--rancher-password-file", type=Path, default=RANCHER_PASSWORD)
    parser.add_argument("--previous-revision", type=int)
    parser.add_argument("--reviewed-plan", type=Path)
    parser.add_argument("--backup-ref", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        cluster = Cluster(args.helm)
        state = private_dir(args.state)
        lock = read_json(args.release_set)
        validate_lock(lock)
        chart = lock["charts"][args.release]
        values_dir = args.values_dir or args.release_set.parent / "values"
        values = values_dir / f"{args.release}.yaml"
        with state_lock(state), tempfile.TemporaryDirectory(dir=state, prefix="helm-") as temporary:
            stage = Path(temporary)
            materials = read_json(private_file(state / "materials.json"))
            if materials.get("release_set_sha256") != sha256(args.release_set):
                raise ValueError("Publish and verify the selected release set before using it")
            published = materials["charts"][args.release]
            if (published["version"], published["package_sha256"], published["namespace"]) != (
                chart["version"], chart["sha256"], chart["namespace"]
            ):
                raise ValueError("Chart material record does not match the selected release set")
            env = helm_login(args.helm, stage / "helm-reader.json", args.robots, "charts-reader")
            package, digest = pull_chart(args.helm, args.release, chart, stage, env)
            if digest != published["oci_digest"]:
                raise ValueError(f"{args.release} Harbor OCI digest changed since publication")
            manifest = render(args.helm, args.release, package, values, chart, upgrade=args.action != "install")
            for image in chart["images"]:
                if image_digest(image["destination"], env=cluster.env) != image["digest"]:
                    raise ValueError(f'Harbor image tag differs from the lock: {image["destination"]}')
                if image_digest(immutable(image), env=cluster.env) != image["digest"]:
                    raise ValueError(f'Harbor image digest is unavailable: {immutable(image)}')
            wanted = stamp(cluster, args.release, chart, values, published)
            perform(args, state, stage, cluster, chart, package, manifest, values, wanted)
    except (OSError, ValueError, KeyError, yaml.YAMLError, subprocess.CalledProcessError) as failure:
        if isinstance(failure, subprocess.CalledProcessError):
            print(f"Helm preflight command failed: {failure.cmd[0]} ({failure.returncode})", file=sys.stderr)
        else:
            print(f"Helm operation stopped: {failure}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
