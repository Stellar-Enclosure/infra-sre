#!/usr/bin/env python3
"""Provision Baseline repository controls and existing data Secret references."""

import argparse
import base64
import json
import os
import ssl
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

GITLAB = "https://gitlab.svc.internal.egon.top"
HARBOR = "harbor.k8s.internal.egon.top"
CLUSTER_UID = "d0273516-a649-4372-8292-01e7b69f9b79"
SOURCE = Path.home() / ".cnpl-secrets"


def read_controlled(name):
    file = SOURCE / name
    stat = file.stat()
    if stat.st_uid != os.getuid() or stat.st_mode & 0o077:
        raise RuntimeError(f"{file} must be private")
    return file.read_text()


def api(method, path, token, payload=None, missing=False):
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(f"{GITLAB}/api/v4{path}", data=data, method=method, headers={
        "PRIVATE-TOKEN": token, "Content-Type": "application/json", "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(request, context=ssl.create_default_context(), timeout=30) as response:
            content = response.read()
            return json.loads(content) if content else None
    except urllib.error.HTTPError as error:
        if missing and error.status == 404:
            return None
        raise RuntimeError(f"GitLab {method} {path}: HTTP {error.code}") from None


def protect(project, gate_push):
    token = project["operator"]["token"]
    root = f'/projects/{project["id"]}/protected_branches'
    current = api("GET", f"{root}/main", token, missing=True)
    push = 0 if gate_push else 40
    if current is None:
        api("POST", root, token, {
            "name": "main", "push_access_level": push, "merge_access_level": 40, "allow_force_push": False,
        })
    else:
        changes = {"allow_force_push": False}
        for kind, access in (("push", push), ("merge", 40)):
            entries = current[f"{kind}_access_levels"]
            if [entry["access_level"] for entry in entries] == [access]:
                continue
            changes[f"allowed_to_{kind}"] = [
                {"id": item["id"], "_destroy": True} for item in entries
            ] + [{"access_level": access}]
        if len(changes) > 1 or current.get("allow_force_push"):
            api("PATCH", f"{root}/main", token, changes)
    protected = api("GET", f"{root}/main", token)
    assert not protected["allow_force_push"]
    assert [entry["access_level"] for entry in protected["push_access_levels"]] == [push]
    assert [entry["access_level"] for entry in protected["merge_access_levels"]] == [40]
    print(f'Project {project["id"]} main protected (push level {push}, merge level 40)')


def set_variables(project, values):
    token = project["operator"]["token"]
    root = f'/projects/{project["id"]}/variables'
    for key, value in values.items():
        payload = {"key": key, "value": value, "masked": True, "protected": True,
                   "raw": True, "environment_scope": "*"}
        exists = api("GET", f"{root}/{key}", token, missing=True)
        item = api("PUT" if exists else "POST", f"{root}/{key}" if exists else root, token, payload)
        assert item["masked"] and item["protected"] and item["raw"], key
        print(f'Project {project["id"]} variable {key} masked and protected')


def kubectl(*args, payload=None):
    return subprocess.run(["kubectl", *args], input=payload, text=True, check=True,
                          stdout=subprocess.PIPE).stdout


def secret(name, namespace, data, secret_type="Opaque", labels=None):
    metadata = {"name": name, "namespace": namespace}
    if labels:
        metadata["labels"] = labels
    obj = {"apiVersion": "v1", "kind": "Secret", "metadata": metadata, "type": secret_type, "data": data}
    kubectl("apply", "--server-side", "--field-manager=stage11-secrets", "-f", "-", payload=json.dumps(obj))
    print(f"Secret {namespace}/{name} rendered through server-side apply")


def b64(value):
    return base64.b64encode(value.encode()).decode()


def stage_secrets(auth, robots):
    if kubectl("get", "ns", "kube-system", "-o", "jsonpath={.metadata.uid}") != CLUSTER_UID:
        raise SystemExit("Wrong cluster")
    for env in ("test", "prod"):
        source = f"data-{env}"
        target = f"baseline-{env}"
        pg = "pg-test" if env == "test" else "pg-app"
        copies = {
            "internal-ca": ("ca.crt",),
            f"{pg}-runtime-auth": ("username", "password"),
            f"{pg}-migrate-auth": ("username", "password"),
            f"redis-{env}-app-auth": ("username", "password"),
            f"rabbitmq-{env}-publisher": ("username", "password"),
            f"rabbitmq-{env}-consumer": ("username", "password"),
        }
        for name, fields in copies.items():
            source_secret = json.loads(kubectl("-n", source, "get", "secret", name, "-o", "json"))
            secret(name, target, {key: source_secret["data"][key] for key in fields})
        entries = {}
        for component in ("java", "spa"):
            robot = robots[f"{component}-runtime"]
            entries[f"{HARBOR}/baseline-{component}"] = {
                "auth": b64(f'{robot["name"]}:{robot["secret"]}'),
            }
        secret("baseline-pull", target, {".dockerconfigjson": b64(json.dumps({"auths": entries}))},
               "kubernetes.io/dockerconfigjson")
    credentials = {
        "type": "git", "project": "baseline", "url": auth["baseline-gitops"]["url"],
        "username": "oauth2", "password": auth["baseline-gitops"]["argo"]["token"],
    }
    secret("git-baseline-gitops", "argocd", {name: b64(value) for name, value in credentials.items()},
           labels={"argocd.argoproj.io/secret-type": "repository"})
    # The control AppProject reads the same repository using the same read-only identity.
    credentials["project"] = "baseline-control"
    secret("git-baseline-control", "argocd", {name: b64(value) for name, value in credentials.items()},
           labels={"argocd.argoproj.io/secret-type": "repository"})


def main_revision(project):
    info = api("GET", f'/projects/{project["id"]}/repository/branches/main',
               project["operator"]["token"], missing=True)
    return info["commit"]["id"] if info else None


def push_repository(project, checkout, branch):
    if project["url"] != f"{GITLAB}/root/baseline-{branch}.git":
        raise RuntimeError("Git project URL mismatch")
    checkout = checkout.resolve()
    operator = project["operator"]["token"]
    with subprocess.Popen([
        "git", "-C", str(checkout), "-c", "credential.helper=",
        "-c", "credential.helper=!f() { printf 'username=oauth2\\npassword=%s\\n' \"$STAGE11_OPERATOR_TOKEN\"; }; f",
        "push", "--porcelain", project["url"], "HEAD:refs/heads/main",
    ], env={**os.environ, "STAGE11_OPERATOR_TOKEN": operator, "GIT_TERMINAL_PROMPT": "0"}) as operation:
        if operation.wait():
            raise RuntimeError(f"Push failed for {project['url']}")
    local_revision = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip()
    if main_revision(project) != local_revision:
        raise RuntimeError(f"GitLab did not return local commit {local_revision}")
    print(f"Project {project['id']} main {local_revision}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("protect", "variables", "secrets", "push"))
    parser.add_argument("--checkout", type=Path)
    parser.add_argument("--component", choices=("java", "spa", "gitops"))
    args = parser.parse_args()
    auth = json.loads(read_controlled("pveprod11-gitlab.json"))
    if args.action == "push":
        if not args.checkout or not args.component:
            parser.error("push requires --checkout and --component")
        push_repository(auth[f"baseline-{args.component}"], args.checkout, args.component)
        return
    if args.action == "protect":
        for name, project in auth.items():
            protect(project, name == "baseline-gitops")
        return
    robots = json.loads(read_controlled("stage11-harbor-robots.json"))
    if args.action == "secrets":
        stage_secrets(auth, robots)
        return
    writers = json.loads(read_controlled("pveprod11-gitops-publish.json"))
    nexus = read_controlled("nexus-reader.password").strip()
    for component in ("java", "spa"):
        robot = robots[f"ci-{component}-release"]
        set_variables(auth[f"baseline-{component}"], {
            "HARBOR_USER": robot["name"], "HARBOR_PASSWORD": robot["secret"],
            "CNPL_NEXUS_PASSWORD": nexus,
            "BASELINE_GITOPS_TOKEN": writers[component]["token"],
        })


if __name__ == "__main__":
    main()
