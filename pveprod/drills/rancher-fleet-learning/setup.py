#!/usr/bin/env python3
"""Prepare only the scoped 07-04 Rancher/Fleet learning resources."""

import argparse
import base64
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "modules/kubernetes/control-plane/checks"))
from cluster import ANSIBLE, authorization, fetch, identity, kube, require  # noqa: E402

LABEL = "app.kubernetes.io/part-of"
OWNER = "cnpl-0704-learning"
PROJECT = "p-cnpl-0704-learn"
NAMESPACES = ("rancher-learn-helm", "rancher-learn-fleet")
FLEET_NS = "cattle-fleet-system"
ACCOUNT = "cnpl-0704-fleet"
MGMT = "management.cattle.io/v3"
RBAC = "rbac.authorization.k8s.io/v1"
WRITES = ("get", "list", "watch", "create", "update", "patch", "delete")


def apply(kind, name, api="v1", namespace=None, **attributes):
    metadata = {"name": name, "labels": {LABEL: OWNER}, **attributes.pop("metadata", {})}
    resource = kind.lower() + ("." + api.split("/")[0] if "/" in api else "")
    arguments = ["-n", namespace] if namespace else []
    if namespace:
        metadata["namespace"] = namespace
    existing = kube("get", *arguments, resource, name, "--ignore-not-found", "-o", "json")
    if existing:
        labels = json.loads(existing)["metadata"].get("labels", {})
        require(labels.get(LABEL) == OWNER, f"发现其他所有者的对象，停止: {namespace or '-'} {kind}/{name}")
    doc = {"apiVersion": api, "kind": kind, "metadata": metadata, **attributes}
    print(kube("apply", "--server-side", "--field-manager=cnpl-0704-learning",
               "-f", "-", data=json.dumps(doc)))


def prepare():
    local = fetch("clusters.management.cattle.io", "local")
    require(local["metadata"]["name"] == "local", "Rancher local 集群未建立")
    apply("Project", PROJECT, MGMT, "local", spec={"clusterName": "local", "displayName": "rancher-learn"})
    apply("ServiceAccount", ACCOUNT, namespace=FLEET_NS, automountServiceAccountToken=False)
    for namespace in NAMESPACES:
        apply("Namespace", namespace, metadata={
            "annotations": {"field.cattle.io/projectId": f"local:{PROJECT}"},
            "labels": {LABEL: OWNER, "pod-security.kubernetes.io/enforce": "restricted",
                       "pod-security.kubernetes.io/enforce-version": "v1.35"},
        })
        apply("ResourceQuota", "cnpl-learning", namespace=namespace, spec={
            "hard": {"pods": "4", "services": "3", "requests.cpu": "500m", "limits.cpu": "1",
                     "requests.memory": "256Mi", "limits.memory": "512Mi",
                     "services.nodeports": "0", "services.loadbalancers": "0"},
        })
        apply("Role", "cnpl-learning-release", RBAC, namespace, rules=[
            {"apiGroups": [""], "resources": ["secrets", "services"], "verbs": WRITES},
            {"apiGroups": [""], "resources": ["pods", "pods/log", "events"], "verbs": ["get", "list", "watch"]},
            {"apiGroups": ["apps"], "resources": ["deployments"], "verbs": WRITES},
            {"apiGroups": ["apps"], "resources": ["replicasets"], "verbs": ["get", "list", "watch"]},
        ])
    bind(NAMESPACES[1], {"kind": "ServiceAccount", "namespace": FLEET_NS, "name": ACCOUNT})
    verify_user(f"system:serviceaccount:{FLEET_NS}:{ACCOUNT}", NAMESPACES[1], NAMESPACES[0])


def bind(namespace, subject):
    apply("RoleBinding", "cnpl-learning-release", RBAC, namespace, subjects=[subject],
          roleRef={"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": "cnpl-learning-release"})


def verify_user(user, target, sibling):
    authorization(user, "create", "deployments.apps", True, "-n", target)
    authorization(user, "create", "secrets", True, "-n", target)
    authorization(user, "create", "deployments.apps", False, "-n", sibling)
    authorization(user, "create", "deployments.apps", False, "-n", "default")
    authorization(user, "list", "secrets", False, "-n", "kube-system")
    authorization(user, "create", "namespaces", False)
    print(f"{user}: {target} release 写权限与越界拒绝通过")


def configure_fleet(repo, commit, secret):
    parsed = urlsplit(repo)
    require(parsed.scheme == "https" and parsed.netloc in (
        "gitlab.svc.internal.egon.top", "gitlab.egon.top",
    ) and re.fullmatch(r"/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+\.git", parsed.path)
            and not parsed.query and not parsed.fragment,
            "Fleet 学习源须为登记 GitLab 的独立 HTTPS 仓库 .git 地址")
    require(re.fullmatch(r"[a-f0-9]{40}", commit), "请传入已审阅的 40 位 Git commit SHA")
    require(re.fullmatch(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?", secret), "Git Secret 名称不合法")
    credential = fetch("-n", "fleet-local", "secret", secret)
    require(credential["type"] == "kubernetes.io/basic-auth" and
            {"username", "password"} <= set(credential.get("data", {})),
            "Fleet Git 凭据须为已有的 basic-auth 只读 Secret")
    root_ca = ANSIBLE / "files/pki/cnpl-lab-root-ca.crt"
    apply("GitRepo", "cnpl-0704-learning", "fleet.cattle.io/v1alpha1", "fleet-local", spec={
        "repo": repo, "revision": commit, "paths": ["07-04"], "targetNamespace": NAMESPACES[1],
        "serviceAccount": ACCOUNT, "clientSecretName": secret,
        "caBundle": base64.b64encode(root_ca.read_bytes()).decode("ascii"), "deleteNamespace": False,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="phase", required=True)
    modes.add_parser("prepare")
    learner = modes.add_parser("bind-learner")
    learner.add_argument("user", help="Rancher 使用者 ID，例如 u-abc123")
    fleet = modes.add_parser("fleet")
    fleet.add_argument("repo")
    fleet.add_argument("commit")
    fleet.add_argument("--secret", required=True)
    args = parser.parse_args()
    identity()
    if args.phase == "prepare":
        prepare()
    elif args.phase == "bind-learner":
        require(re.fullmatch(r"u-[a-z0-9-]+", args.user), "必须使用 Rancher 学习者 ID (u-...)")
        fetch("users.management.cattle.io", args.user)
        bind(NAMESPACES[0], {"kind": "User", "apiGroup": "rbac.authorization.k8s.io", "name": args.user})
        verify_user(args.user, NAMESPACES[0], NAMESPACES[1])
    else:
        verify_user(f"system:serviceaccount:{FLEET_NS}:{ACCOUNT}", NAMESPACES[1], NAMESPACES[0])
        configure_fleet(args.repo, args.commit, args.secret)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError) as exc:
        sys.exit(str(exc))
