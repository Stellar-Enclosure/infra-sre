#!/usr/bin/env python3
"""Export the Stage 13 read-only Kubernetes RBAC and control-plane baseline."""

import argparse
import base64
import datetime as dt
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from collections import Counter


HOME = Path("/home/ops")
KUBE = ("kubectl", "--kubeconfig", str(HOME / ".kube/pveprod-07-04.conf"), "--request-timeout=20s")
CLUSTER_UID = "d0273516-a649-4372-8292-01e7b69f9b79"
API = "https://172.22.92.100:6443"
READ = {"get", "list", "watch"}
WRITE = {"create", "update", "patch", "delete", "deletecollection"}
REVIEW = (
    ("GET", "/readyz", 200),
    ("GET", "/version", 200),
    ("GET", "/api/v1/namespaces/kube-public/configmaps/cluster-info", 200),
    ("GET", "/apis/management.cattle.io/v3/settings/first-login", 200),
    ("GET", "/api/v1/nodes", 403),
    ("GET", "/api/v1/secrets", 403),
    ("GET", "/api/v1/namespaces/baseline-prod/pods", 403),
    ("GET", "/api/v1/namespaces/baseline-prod/serviceaccounts", 403),
    ("GET", "/api/v1/namespaces/data-prod/persistentvolumeclaims", 403),
    ("GET", "/apis/management.cattle.io/v3/users", 403),
    ("GET", "/apis/management.cattle.io/v3/settings", 403),
    ("GET", "/apis/rbac.authorization.k8s.io/v1/clusterrolebindings", 403),
    ("GET", "/apis/apiextensions.k8s.io/v1/customresourcedefinitions", 403),
    ("POST", "/api/v1/namespaces/baseline-prod/pods?dryRun=All", 403),
    ("POST", "/api/v1/namespaces/baseline-prod/serviceaccounts/default/token?dryRun=All", 403),
    ("POST", "/apis/rbac.authorization.k8s.io/v1/clusterrolebindings?dryRun=All", 403),
)


def run(*command):
    completed = subprocess.run(command, capture_output=True, check=True, text=True, timeout=35)
    return completed.stdout


def kube(*args):
    return run(*KUBE, *args)


def items(*args):
    return json.loads(kube("get", *args, "-o", "json"))["items"]


def subject_display(subject):
    identity = subject["name"]
    if "namespace" in subject:
        identity = f"{subject['namespace']}/{identity}"
    return f"{subject['kind']}:{identity}"


def flags(rule):
    groups = set(rule.get("apiGroups", []))
    resources = set(rule.get("resources", []))
    verbs = set(rule.get("verbs", []))
    routes = rule.get("nonResourceURLs", [])
    reads = bool(verbs & READ or "*" in verbs)
    writes = bool(verbs & WRITE or "*" in verbs)
    if "*" in verbs and "*" in groups and "*" in resources and not rule.get("resourceNames"):
        yield "all-api"
    if "*" in verbs or "*" in groups or any("*" in name for name in resources | set(routes)):
        yield "wildcard"
    if verbs & {"impersonate", "bind", "escalate", "approve", "sign"}:
        yield "identity-escalation"
    if reads and "secrets" in resources or writes and "serviceaccounts/token" in resources:
        yield "credential-access"
    if writes and (groups & {"rbac.authorization.k8s.io", "admissionregistration.k8s.io"}
                   or resources & {"certificatesigningrequests/approval", "namespaces", "nodes"}):
        yield "security-boundary-write"
    if resources & {"nodes/proxy", "pods/exec", "pods/attach", "pods/ephemeralcontainers"}:
        yield "runtime-access"
    if writes and resources & {"pods", "deployments", "statefulsets", "daemonsets", "jobs",
                               "cronjobs", "replicasets", "rollouts", "replicationcontrollers"}:
        yield "workload-write"


def binding_rows(roles, bindings):
    index = {(role["kind"], role["metadata"].get("namespace", ""), role["metadata"]["name"]): role
             for role in roles}
    rows = []
    for binding in bindings:
        meta = binding["metadata"]
        role = binding["roleRef"]
        namespace = meta.get("namespace", "")
        grant = index.get((role["kind"], namespace if role["kind"] == "Role" else "", role["name"]))
        rules = (grant.get("rules") or []) if grant else []
        risk = {flag for rule in rules for flag in flags(rule)}
        if grant and grant.get("aggregationRule"):
            risk.add("aggregated")
        if grant is None:
            risk.add("unresolved-role-reference")
        rows.append((binding["kind"], namespace or "-", meta["name"], f"{role['kind']}:{role['name']}",
                     ",".join(sorted(subject_display(subject) for subject in (binding.get("subjects") or []))) or "-",
                     ",".join(sorted(risk)) or "-"))
    return sorted(rows)


def anonymous():
    ca_data = kube("config", "view", "--raw", "--minify",
                   "-o", "jsonpath={.clusters[0].cluster.certificate-authority-data}")
    if not ca_data:
        raise ValueError("Registered kubeconfig lacks embedded trust")
    context = ssl.create_default_context(cadata=base64.b64decode(ca_data).decode())
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                         urllib.request.HTTPSHandler(context=context))
    rows = []
    for method, endpoint, expected in REVIEW:
        data = b"{}" if method == "POST" else None
        request = urllib.request.Request(API + endpoint, data, {"Content-Type": "application/json"}, method=method)
        try:
            with opener.open(request, timeout=15) as response:
                status = response.status
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
        rows.append((method, endpoint, str(expected), str(status)))
    return rows


def control_plane():
    output = []
    for number in (1, 2, 3):
        node = f"cp{number:02}"
        certs = run("ssh", "-n", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-i",
                    str(HOME / ".ssh/cnpl_pve9_deploy"), f"ops@172.22.92.{100 + number}",
                    "sudo", "-n", "kubeadm", "certs", "check-expiration")
        etcd = ("-n", "kube-system", "exec", f"etcd-{node}", "--", "etcdctl",
                "--endpoints=https://127.0.0.1:2379", "--cacert=/etc/kubernetes/pki/etcd/ca.crt",
                "--cert=/etc/kubernetes/pki/etcd/healthcheck-client.crt",
                "--key=/etc/kubernetes/pki/etcd/healthcheck-client.key", "endpoint")
        health = kube(*etcd, "health", "-w", "json")
        status = kube(*etcd, "status", "-w", "json")
        output.extend((f"[{node} kubeadm certs check-expiration]", certs.strip(),
                       f"[{node} etcd health]", health.strip(), f"[{node} etcd status]", status.strip()))
        if not all(item["health"] for item in json.loads(health)):
            raise ValueError(f"{node} etcd endpoint is unhealthy")
    ready = kube(f"--server={API}", "get", "--raw=/readyz?verbose")
    if "readyz check passed" not in ready:
        raise ValueError("API VIP readiness failed")
    output.extend(("[API VIP /readyz?verbose]", ready.strip()))
    return "\n".join(output) + "\n"


def tsv(output_file, header, rows):
    data = "\n".join("\t".join(row) for row in (header, *rows)) + "\n"
    output_file.write_text(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path, help="new directory to create for this audit")
    parser.add_argument("--rbac-only", action="store_true", help="refresh RBAC and anonymous API checks only")
    args = parser.parse_args()
    os.umask(0o077)
    if (socket.gethostname().split(".")[0] != "admin" or Path.home() != HOME
            or kube("get", "ns", "kube-system", "-o", "jsonpath={.metadata.uid}") != CLUSTER_UID):
        raise ValueError("Run from the registered admin VM and 07-04 Kubernetes identity")
    roles = items("clusterroles,roles", "-A")
    bindings = items("clusterrolebindings,rolebindings", "-A")
    rows = binding_rows(roles, bindings)
    anon = anonymous()
    controls = None if args.rbac_only else control_plane()
    args.output_dir.mkdir(mode=0o700)
    header = ("kind", "namespace", "binding", "role", "subjects", "riskIndicators")
    tsv(args.output_dir / "cluster-role-bindings.tsv", header, [row for row in rows
                                                               if row[0] == "ClusterRoleBinding"])
    tsv(args.output_dir / "role-bindings-high-risk.tsv", header, [row for row in rows
                                                                if row[0] == "RoleBinding" and row[-1] != "-"])
    tsv(args.output_dir / "anonymous-api.tsv", ("method", "path", "expected", "actual"), anon)
    if controls:
        (args.output_dir / "control-plane.txt").write_text(controls)
    results = {
        "timestampUTC": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "clusterUID": CLUSTER_UID,
        "roleCount": dict(Counter(role["kind"] for role in roles)),
        "bindingCount": dict(Counter(row[0] for row in rows)),
        "clusterAdminBindings": [row[2] for row in rows if row[3] == "ClusterRole:cluster-admin"],
        "anonymousExpectedResults": sum(row[2] == row[3] for row in anon),
        "anonymousResults": len(anon),
    }
    text = json.dumps(results, indent=2) + "\n"
    (args.output_dir / "summary.json").write_text(text)
    print(text, end="")
    return 0 if results["anonymousExpectedResults"] == len(anon) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as error:
        sys.exit(f"Read-only subprocess {error.cmd[0]} failed with exit code {error.returncode}")
    except (KeyError, ValueError, OSError, subprocess.TimeoutExpired) as error:
        sys.exit(f"Audit failed: {error}")
