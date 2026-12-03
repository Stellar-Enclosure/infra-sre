#!/usr/bin/env python3
"""Provision Stage 12's private Harbor project and scoped robot accounts."""

import fcntl
import json
import os
import socket
import stat
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlencode

HOME = Path.home()
SECRETS = HOME / ".cnpl-secrets"
ROBOTS = SECRETS / "stage12-harbor-robots.json"
PROJECT = "stage12-observability"
REGISTRY = "harbor.k8s.internal.egon.top"

def check_admin():
    if HOME != Path("/home/ops") or socket.gethostname().split(".")[0] != "admin":
        raise RuntimeError("Run as ops on PVE prod admin")
    if "CNPL_HARBOR_API_URL" in os.environ or set(socket.gethostbyname_ex(REGISTRY)[2]) != {"172.22.92.12"}:
        raise RuntimeError("Harbor endpoint differs from inventory")


def read_secret(path):
    if path.is_symlink() or not path.is_file() or stat.S_IMODE(path.stat().st_mode) != 0o600:
        raise RuntimeError(f"{path.name} must be a regular 0600 file")
    return path.read_text()


def api(client, path, status=200, payload=None):
    code, body = client.request("GET" if payload is None else "POST", path, payload)
    if code != status:
        raise RuntimeError(f"Harbor {path.split('?')[0]} returned HTTP {code}, expected {status}")
    return json.loads(body) if body else None


def save_robots(robots):
    with tempfile.NamedTemporaryFile(mode="w", dir=SECRETS, delete=False) as output:
        json.dump(robots, output)
    os.replace(output.name, ROBOTS)


def ensure_robot(client, robots, name, actions):
    permissions = [{
        "kind": "project",
        "namespace": PROJECT,
        "access": [{"resource": "repository", "action": action} for action in actions],
    }]
    if name not in robots:
        query = urlencode({"q": f"level=project,name=~{name}", "page_size": 100})
        existing = api(client, f"robots?{query}")
        if any(row["name"].endswith(f"${PROJECT}+{name}") for row in existing):
            raise RuntimeError(f"Robot {name} exists without a locally saved credential")
        created = api(client, "robots", 201, {
            "name": name,
            "description": f"CNPL Stage 12 Harbor {name}",
            "duration": 365,
            "level": "project",
            "permissions": permissions,
        })
        robots[name] = {key: created[key] for key in ("id", "name", "secret")}
        save_robots(robots)
    record = robots[name]
    live = api(client, f"robots/{record['id']}")
    grants = {
        (scope["kind"], scope["namespace"], grant["resource"], grant["action"])
        for scope in live["permissions"] for grant in scope["access"]
    }
    if (live["name"] != record["name"] or live["level"] != "project" or live["disable"]
        or grants != {("project", PROJECT, "repository", action) for action in actions}):
        raise RuntimeError(f"Robot {name} differs from its declared permissions")
    print(f"{PROJECT} robot {name} validated ({'/'.join(actions)})")


def main():
    check_admin()
    sys.path.insert(0, str(HOME / "cnpl-pveprod/ansible/roles/harbor_server/files"))
    from configure_harbor import HarborClient, ensure_project, wait_healthy

    os.umask(0o077)
    client = HarborClient("admin", read_secret(SECRETS / "harbor-admin.password").strip())
    wait_healthy(client, timeout_s=45)
    with ROBOTS.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        ensure_project(client, PROJECT, public=False)
        projects = api(client, f"projects?name={PROJECT}")
        project = next(row for row in projects if row["name"] == PROJECT)
        path = f"projects/{project['project_id']}/immutabletagrules"
        rule = {
            "disabled": False,
            "action": "immutable",
            "template": "immutable_template",
            "tag_selectors": [{"kind": "doublestar", "decoration": "matches", "pattern": "**"}],
            "scope_selectors": {
                "repository": [{"kind": "doublestar", "decoration": "repoMatches", "pattern": "**"}],
            },
        }
        if not any(all(row.get(key, False) == value for key, value in rule.items())
                   for row in api(client, path)):
            api(client, path, 201, rule)
        robots = json.loads(read_secret(ROBOTS)) if ROBOTS.exists() else {}
        ensure_robot(client, robots, "import", ("pull", "push"))
        ensure_robot(client, robots, "read", ("pull",))


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
