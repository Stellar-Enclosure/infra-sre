#!/usr/bin/env python3
"""Idempotent Harbor v2.0 projects and robot accounts configuration."""

from __future__ import annotations

import base64
import fcntl
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE_URL = os.environ.get("CNPL_HARBOR_API_URL", "https://harbor.k8s.internal.egon.top/api/v2.0").rstrip("/")
ROBOT_FILE = Path(os.environ.get("CNPL_HARBOR_ROBOT_FILE", "/etc/cnpl-harbor/robots.json"))
UPSTREAMS = (
    ("proxy-dockerhub", "docker-hub", "https://hub.docker.com"),
    ("proxy-k8s", "docker-registry", "https://registry.k8s.io"),
    ("proxy-quay", "docker-registry", "https://quay.io"),
    ("proxy-ghcr", "github-ghcr", "https://ghcr.io"),
    ("proxy-gcr", "docker-registry", "https://gcr.io"),
    ("proxy-mcr", "docker-registry", "https://mcr.microsoft.com"),
    ("proxy-ecr", "docker-registry", "https://public.ecr.aws"),
)


class HarborClient:
    def __init__(self, username: str, password: str) -> None:
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        self.auth = f"Basic {token}"

    def request(self, method: str, path: str, body: dict | list | None = None) -> tuple[int, str]:
        url = f"{BASE_URL}/{path.lstrip('/')}"
        headers = {"Accept": "application/json", "Authorization": self.auth}
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", errors="replace")

    def get_json(self, path: str) -> tuple[int, dict | list | None]:
        code, raw = self.request("GET", path)
        if not raw.strip():
            return code, None
        try:
            return code, json.loads(raw)
        except json.JSONDecodeError:
            return code, None


def wait_healthy(client: HarborClient, timeout_s: int = 300) -> None:
    deadline = time.time() + timeout_s
    last_err = ""
    while time.time() < deadline:
        try:
            code, payload = client.get_json("health")
            if code == 200 and isinstance(payload, dict) and payload.get("status") == "healthy":
                comps = payload.get("components") or []
                if comps and all(c.get("status") == "healthy" for c in comps):
                    return
                last_err = f"components={comps}"
            else:
                last_err = f"HTTP {code}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(5)
    raise RuntimeError(f"Harbor health check timed out: {last_err}")


def ensure_project(client: HarborClient, name: str, public: bool, registry_id: int = 0) -> bool:
    code, items = client.get_json(f"projects?name={name}")
    if code != 200 or not isinstance(items, list):
        raise RuntimeError(f"Failed to query project {name}: HTTP {code}")
    matches = [p for p in items if p.get("name") == name]
    want_public = "true" if public else "false"
    if not matches:
        payload = {"project_name": name, "metadata": {"public": want_public}}
        if registry_id:
            payload["registry_id"] = registry_id
        p_code, p_body = client.request("POST", "projects", payload)
        if p_code not in (200, 201):
            raise RuntimeError(f"Failed to create project {name}: HTTP {p_code} {p_body}")
        return True
    actual_public = (matches[0].get("metadata") or {}).get("public")
    if str(actual_public).lower() != want_public:
        raise RuntimeError(f"Project {name} public mismatch: actual={actual_public}, expected={want_public}")
    if (matches[0].get("registry_id") or 0) != registry_id:
        raise RuntimeError(f"Project {name} references a different upstream registry")
    return False


def ensure_proxy_cache(client: HarborClient) -> bool:
    changed = False
    for name, provider, url in UPSTREAMS:
        code, items = client.get_json(f"registries?q=name%3D{name}")
        if code != 200 or not isinstance(items, list):
            raise RuntimeError(f"Failed to query registry {name}: HTTP {code}")
        registry = next((item for item in items if item["name"] == name), None)
        if registry is None:
            code, body = client.request("POST", "registries", {
                "name": name,
                "description": f"CNPL public upstream {url}",
                "type": provider,
                "url": url,
                "insecure": False,
            })
            if code != 201:
                raise RuntimeError(f"Failed to create registry {name}: HTTP {code} {body}")
            code, items = client.get_json(f"registries?q=name%3D{name}")
            if code != 200 or not isinstance(items, list):
                raise RuntimeError(f"Failed to read created registry {name}: HTTP {code}")
            registry = next((item for item in items if item["name"] == name), None)
            if registry is None:
                raise RuntimeError(f"Missing created upstream registry: {name}")
            changed = True
        if (registry["type"] != provider or registry["url"].rstrip("/") != url
                or registry.get("insecure") or (registry.get("credential") or {}).get("access_key")):
            raise RuntimeError(f"Registry {name} differs from the declared anonymous HTTPS upstream")
        if ensure_project(client, name, public=True, registry_id=registry["id"]):
            changed = True
    return changed


def ensure_robot(
    client: HarborClient,
    saved: dict,
    key: str,
    project: str,
    actions: list[str],
) -> bool:
    access_list = [{"resource": "repository", "action": a} for a in sorted(actions)]
    if key in saved and isinstance(saved[key], dict) and saved[key].get("id"):
        rid = saved[key]["id"]
        code, robot = client.get_json(f"robots/{rid}")
        if code == 200 and isinstance(robot, dict):
            if robot.get("disable"):
                raise RuntimeError(f"Robot {key} (id={rid}) is disabled")
            return False

    # Check if robot already exists remotely without local secret
    code, robots = client.get_json("robots?page_size=100")
    if code != 200 or not isinstance(robots, list):
        raise RuntimeError(f"Failed to list robots: HTTP {code}")
    if any((r.get("name") or "").endswith(key) for r in robots):
        raise RuntimeError(f"Robot ending with '{key}' already exists in Harbor but local secret is missing")

    payload = {
        "name": key,
        "description": f"CNPL {project} {key}",
        "duration": 365,
        "level": "project",
        "permissions": [
            {
                "kind": "project",
                "namespace": project,
                "access": access_list,
            }
        ],
    }
    p_code, p_body = client.request("POST", "robots", payload)
    if p_code not in (200, 201):
        raise RuntimeError(f"Failed to create robot {key}: HTTP {p_code} {p_body}")
    created = json.loads(p_body)
    if not created.get("id") or not created.get("name") or not created.get("secret"):
        raise RuntimeError(f"Harbor robot creation response missing fields for {key}")
    saved[key] = created
    return True


def main() -> int:
    admin_pw = os.environ.get("CNPL_HARBOR_ADMIN_PASSWORD", "")
    if not admin_pw:
        print("ERROR: CNPL_HARBOR_ADMIN_PASSWORD is empty", file=sys.stderr)
        return 1

    client = HarborClient("admin", admin_pw)
    wait_healthy(client)

    proxy_only = os.environ.get("CNPL_HARBOR_PROXY_ONLY") == "1"
    charts_only = os.environ.get("CNPL_HARBOR_CHARTS_ONLY") == "1"
    if proxy_only:
        projects = []
    elif charts_only:
        projects = [("charts", False)]
    else:
        projects = [("bootstrap", True), ("business", False)]

    robot_specs = [
        (f"{project}-{identity}", project, actions)
        for project, _ in projects
        for identity, actions in [("publisher", ["pull", "push"]), ("reader", ["pull"])]
    ]
    os.umask(0o077)
    ROBOT_FILE.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(ROBOT_FILE.parent, 0o700)
    with ROBOT_FILE.with_suffix(".lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        changed = False
        for proj, pub in projects:
            if ensure_project(client, proj, pub):
                changed = True
        if not charts_only and ensure_proxy_cache(client):
            changed = True
        saved = json.loads(ROBOT_FILE.read_text(encoding="utf-8")) if ROBOT_FILE.is_file() else {}
        for key, project, actions in robot_specs:
            if ensure_robot(client, saved, key, project, actions):
                tmp = ROBOT_FILE.with_suffix(".tmp")
                tmp.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")
                os.chmod(tmp, 0o600)
                tmp.replace(ROBOT_FILE)
                changed = True

    print(json.dumps({"changed": changed, "projects": [p[0] for p in projects], "robots": [r[0] for r in robot_specs]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
