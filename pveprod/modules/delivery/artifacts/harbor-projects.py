#!/usr/bin/env python3
"""Provision scoped Stage 11 Harbor projects and credentials on admin."""

from __future__ import annotations

import fcntl
import json
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlencode

ADMIN_CHECKOUT = Path.home() / "cnpl-pveprod"
sys.path.insert(0, str(ADMIN_CHECKOUT / "ansible/roles/harbor_server/files"))
from configure_harbor import HarborClient, ensure_project, wait_healthy

SECRETS = Path.home() / ".cnpl-secrets"
ROBOT_FILE = SECRETS / "stage11-harbor-robots.json"
PROJECTS = ("stage11-platform", "stage11-smoke", "baseline-java", "baseline-spa")
ROBOTS = {
    "platform-import": ("stage11-platform", ("pull", "push")),
    "platform-runner": ("stage11-platform", ("pull",)),
    "platform-argocd": ("stage11-platform", ("pull",)),
    "java-runtime": ("baseline-java", ("pull",)),
    "spa-runtime": ("baseline-spa", ("pull",)),
    "java-argocd": ("baseline-java", ("pull",)),
    "spa-argocd": ("baseline-spa", ("pull",)),
}
RELEASE_ROBOTS = {
    "ci-smoke-release": "stage11-smoke",
    "ci-java-release": "baseline-java",
    "ci-spa-release": "baseline-spa",
}


def project_record(client: HarborClient, name: str) -> dict:
    code, projects = client.get_json("projects?" + urlencode({"name": name}))
    if code != 200 or not isinstance(projects, list):
        raise RuntimeError(f"Harbor project lookup for {name} returned HTTP {code}")
    project = next((item for item in projects if item.get("name") == name), None)
    if project is None or project.get("metadata", {}).get("public") != "false" or project.get("registry_id"):
        raise RuntimeError(f"Expected private local Harbor project {name}")
    return project


def repository_access(namespace: str, actions: tuple[str, ...]) -> dict:
    return {
        "kind": "project",
        "namespace": namespace,
        "access": [{"resource": "repository", "action": action} for action in actions],
    }


def ensure_robot(client: HarborClient, saved: dict, name: str, level: str, permissions: list[dict]) -> None:
    if name not in saved:
        query = urlencode({"q": f"level={level},name=~{name}", "page_size": 100})
        code, live = client.get_json(f"robots?{query}")
        if code != 200 or not isinstance(live, list):
            raise RuntimeError(f"Harbor robot lookup for {name} returned HTTP {code}")
        if any(item.get("name", "").endswith((f"+{name}", f"${name}")) for item in live):
            raise RuntimeError(f"Robot {name} exists but its local credential is missing")
        code, raw = client.request("POST", "robots", {
            "name": name,
            "description": f"CNPL Stage 11 {name}",
            "duration": 365,
            "level": level,
            "permissions": permissions,
        })
        if code != 201:
            raise RuntimeError(f"Harbor robot creation for {name} returned HTTP {code}")
        created = json.loads(raw)
        saved[name] = {key: created[key] for key in ("id", "name", "secret", "expires_at")}
        temporary = ROBOT_FILE.with_suffix(".tmp")
        temporary.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")
        temporary.chmod(0o600)
        temporary.replace(ROBOT_FILE)
    record = saved[name]
    code, live = client.get_json(f"robots/{record['id']}")
    if code != 200 or not isinstance(live, dict):
        raise RuntimeError(f"Harbor robot readback for {name} returned HTTP {code}")
    if (live["name"] != record["name"] or live["level"] != level or live["disable"]
            or grants(live["permissions"]) != grants(permissions)):
        raise RuntimeError(f"Robot {name} differs from declared project permissions")
    summary = ", ".join(f"{scope['namespace']} " + "/".join(access["action"] for access in scope["access"])
                        for scope in permissions)
    print(f"Harbor robot {name}: {summary} (id {record['id']})")


def grants(permissions: list[dict]) -> set[tuple[str, str, str, str]]:
    return {
        (scope["kind"], scope["namespace"], access["resource"], access["action"])
        for scope in permissions
        for access in scope["access"]
    }


def ensure_chart_immutability(client: HarborClient, project: dict) -> None:
    path = f"projects/{project['project_id']}/immutabletagrules"
    rule = {
        "disabled": False,
        "action": "immutable",
        "template": "immutable_template",
        "tag_selectors": [{"kind": "doublestar", "decoration": "matches", "pattern": "**"}],
        "scope_selectors": {"repository": [{"kind": "doublestar", "decoration": "repoMatches", "pattern": "charts/**"}]},
    }
    code, existing = client.get_json(path)
    if code != 200 or not isinstance(existing, list):
        raise RuntimeError(f"Harbor immutability lookup returned HTTP {code}")
    if not any(all(entry.get(key, False) == value for key, value in rule.items()) for entry in existing):
        code, _ = client.request("POST", path, rule)
        if code != 201:
            raise RuntimeError(f"Harbor immutability creation returned HTTP {code}")
    print(f"Harbor chart tags immutable: {project['name']}/charts/**")


def ensure_auto_scan(client: HarborClient, project: dict) -> None:
    path = f"projects/{project['project_id']}"
    code, scanner = client.get_json(f"{path}/scanner")
    if code != 200 or not isinstance(scanner, dict) or scanner.get("health") != "healthy":
        raise RuntimeError(f"Expected a healthy scanner for {project['name']}: HTTP {code}")
    if project.get("metadata", {}).get("auto_scan") != "true":
        code, _ = client.request("PUT", path, {"metadata": {"auto_scan": "true"}})
        if code != 200:
            raise RuntimeError(f"Harbor auto-scan update returned HTTP {code}")
    if project_record(client, project["name"])["metadata"].get("auto_scan") != "true":
        raise RuntimeError(f"Harbor auto-scan readback failed for {project['name']}")
    print(f"Harbor auto-scan enabled: {project['name']}, scanner {scanner['name']}")


def main() -> None:
    if socket.gethostname().split(".")[0] != "admin" or Path.home() != Path("/home/ops"):
        raise RuntimeError("Run on PVE prod admin as ops")
    if set(socket.gethostbyname_ex("harbor.k8s.internal.egon.top")[2]) != {"172.22.92.12"}:
        raise RuntimeError("Harbor DNS differs from PVE prod inventory")
    if "CNPL_HARBOR_API_URL" in os.environ:
        raise RuntimeError("Unset CNPL_HARBOR_API_URL for Stage 11")
    os.umask(0o077)
    client = HarborClient("admin", (SECRETS / "harbor-admin.password").read_text().strip())
    wait_healthy(client, timeout_s=45)
    with ROBOT_FILE.with_suffix(".lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for name in PROJECTS:
            ensure_project(client, name, public=False)
        projects = {name: project_record(client, name) for name in PROJECTS}
        saved = json.loads(ROBOT_FILE.read_text()) if ROBOT_FILE.exists() else {}
        for name, namespace in RELEASE_ROBOTS.items():
            ensure_robot(client, saved, name, "system", [
                repository_access(namespace, ("pull", "push")),
                repository_access("stage11-platform", ("pull",)),
            ])
        for name, (namespace, actions) in ROBOTS.items():
            ensure_robot(client, saved, name, "project", [repository_access(namespace, actions)])
        for name in ("stage11-platform", "baseline-java", "baseline-spa"):
            ensure_chart_immutability(client, projects[name])
        for name in ("baseline-java", "baseline-spa"):
            ensure_auto_scan(client, projects[name])


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
