#!/usr/bin/env python3
"""Idempotent Nexus Repository 3 configuration via REST API v1."""

from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE_URL = os.environ.get("CNPL_NEXUS_API_URL", "http://127.0.0.1:8081/service/rest/v1").rstrip("/")
DATA_DIR = Path(os.environ.get("CNPL_NEXUS_DATA_DIR", "/srv/nexus/data"))


class ApiClient:
    def __init__(self, username: str | None = None, password: str | None = None) -> None:
        self.username = username
        self.password = password

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.username is not None and self.password is not None:
            token = base64.b64encode(f"{self.username}:{self.password}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {token}"
        if extra:
            headers.update(extra)
        return headers

    def request(
        self,
        method: str,
        path: str,
        body: bytes | dict | list | None = None,
        content_type: str = "application/json",
    ) -> tuple[int, str]:
        url = f"{BASE_URL}/{path.lstrip('/')}"
        data: bytes | None = None
        headers: dict[str, str] = {}
        if body is not None:
            if isinstance(body, (dict, list)):
                data = json.dumps(body).encode("utf-8")
            else:
                data = body
            headers["Content-Type"] = content_type
        req = urllib.request.Request(url, data=data, headers=self._headers(headers), method=method)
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


def wait_writable(anon_client: ApiClient, timeout_s: int = 300) -> None:
    deadline = time.time() + timeout_s
    last_err = ""
    while time.time() < deadline:
        try:
            code, _ = anon_client.request("GET", "status/writable")
            if code == 200:
                return
            last_err = f"HTTP {code}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(3)
    raise RuntimeError(f"Nexus API writable check timed out: {last_err}")


def ensure_admin_password(admin_pw: str) -> tuple[ApiClient, bool]:
    changed = False
    client = ApiClient("admin", admin_pw)
    code, users = client.get_json("security/users?userId=admin")
    if code != 200:
        init_pw_file = DATA_DIR / "admin.password"
        if not init_pw_file.is_file():
            raise RuntimeError(f"Admin authentication failed (HTTP {code}) and {init_pw_file} does not exist")
        init_pw = init_pw_file.read_text(encoding="utf-8").strip()
        if not init_pw:
            raise RuntimeError(f"{init_pw_file} is empty")
        init_client = ApiClient("admin", init_pw)
        ch_code, ch_body = init_client.request(
            "PUT",
            "security/users/admin/change-password",
            body=admin_pw.encode("utf-8"),
            content_type="text/plain",
        )
        if ch_code not in (200, 204):
            raise RuntimeError(f"Failed to change admin password: HTTP {ch_code} {ch_body}")
        changed = True
        code, users = client.get_json("security/users?userId=admin")

    if code != 200 or not isinstance(users, list) or not any(
        u.get("userId") == "admin" and "nx-admin" in (u.get("roles") or []) for u in users
    ):
        raise RuntimeError(f"Failed to verify admin user after auth: HTTP {code}")
    return client, changed


def ensure_eula(client: ApiClient) -> bool:
    code, payload = client.get_json("system/eula")
    if code == 404:
        return False
    if code != 200 or not isinstance(payload, dict):
        raise RuntimeError(f"Failed to query EULA status: HTTP {code}")
    if payload.get("accepted") is True:
        return False
    accepted_payload = {
        "accepted": True,
        "disclaimer": payload["disclaimer"],
    }
    p_code, p_body = client.request("POST", "system/eula", body=accepted_payload)
    if p_code not in (200, 204):
        raise RuntimeError(f"Failed to accept EULA: HTTP {p_code} {p_body}")
    return True


def ensure_anonymous_disabled(client: ApiClient) -> bool:
    code, payload = client.get_json("security/anonymous")
    if code != 200 or not isinstance(payload, dict):
        raise RuntimeError(f"Failed to query anonymous settings: HTTP {code}")
    if not payload.get("enabled"):
        return False
    payload["enabled"] = False
    p_code, p_body = client.request("PUT", "security/anonymous", body=payload)
    if p_code not in (200, 204):
        raise RuntimeError(f"Failed to disable anonymous access: HTTP {p_code} {p_body}")
    return True


def ensure_dependency_realms(client: ApiClient) -> bool:
    code, active = client.get_json("security/realms/active")
    if code != 200 or not isinstance(active, list):
        raise RuntimeError(f"Failed to query active security realms: HTTP {code}")
    required = ["NpmToken", "AnsibleGalaxyToken"]
    missing = [realm for realm in required if realm not in active]
    if not missing:
        return False
    p_code, p_body = client.request("PUT", "security/realms/active", body=active + missing)
    if p_code not in (200, 204):
        raise RuntimeError(f"Failed to enable dependency security realms: HTTP {p_code} {p_body}")
    verify_code, actual = client.get_json("security/realms/active")
    if verify_code != 200 or not isinstance(actual, list) or not set(required).issubset(actual):
        raise RuntimeError(f"Dependency security realms failed read-back: HTTP {verify_code}")
    return True


def canonical_url(val: str) -> str:
    return val.rstrip("/")


def is_subset(expected: object, actual: object) -> bool:
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        for k, v in expected.items():
            if k not in actual:
                return False
            if k == "remoteUrl" and isinstance(v, str) and isinstance(actual[k], str):
                if canonical_url(v) != canonical_url(actual[k]):
                    return False
            elif not is_subset(v, actual[k]):
                return False
        return True
    if isinstance(expected, list):
        return isinstance(actual, list) and expected == actual
    return expected == actual


def merge_configuration(existing: dict, desired: dict) -> dict:
    merged = existing.copy()
    for key, value in desired.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge_configuration(merged[key], value)
        else:
            merged[key] = value
    return merged


def ensure_repo(client: ApiClient, fmt: str, repo_type: str, desired: dict) -> bool:
    name = desired["name"]
    get_path = f"repositories/{fmt}/{repo_type}/{name}"
    create_path = f"repositories/{fmt}/{repo_type}"
    code, existing = client.get_json(get_path)
    if code == 404:
        p_code, p_body = client.request("POST", create_path, body=desired)
        if p_code not in (200, 201, 204):
            raise RuntimeError(f"Failed to create repo {name} ({fmt}/{repo_type}): HTTP {p_code} {p_body}")
    elif code != 200 or not isinstance(existing, dict):
        raise RuntimeError(f"Unexpected response getting repo {name}: HTTP {code}")
    elif not is_subset(desired, existing):
        # Keep unowned timeout, authentication, cleanup and format-specific settings.
        writable = {key: value for key, value in existing.items() if key not in ("url", "format", "type")}
        u_code, u_body = client.request("PUT", get_path, body=merge_configuration(writable, desired))
        if u_code not in (200, 204):
            raise RuntimeError(f"Failed to update repo {name}: HTTP {u_code} {u_body}")
    else:
        return False
    verify_code, actual = client.get_json(get_path)
    if verify_code != 200 or not is_subset(desired, actual):
        raise RuntimeError(f"Repository {name} failed configuration read-back: HTTP {verify_code}")
    return True


def ensure_role(client: ApiClient, role_id: str, description: str, privileges: list[str]) -> bool:
    desired = {
        "id": role_id,
        "name": role_id,
        "description": description,
        "privileges": sorted(privileges),
        "roles": [],
    }
    code, existing = client.get_json(f"security/roles/{role_id}")
    if code == 404:
        p_code, p_body = client.request("POST", "security/roles", body=desired)
        if p_code not in (200, 201, 204):
            raise RuntimeError(f"Failed to create role {role_id}: HTTP {p_code} {p_body}")
        return True
    if code != 200 or not isinstance(existing, dict):
        raise RuntimeError(f"Unexpected response getting role {role_id}: HTTP {code}")
    if sorted(existing.get("privileges") or []) != sorted(privileges) or (existing.get("roles") or []) != []:
        u_code, u_body = client.request("PUT", f"security/roles/{role_id}", body=desired)
        if u_code not in (200, 204):
            raise RuntimeError(f"Failed to update role {role_id}: HTTP {u_code} {u_body}")
        return True
    return False


def ensure_user(client: ApiClient, user_id: str, password: str, role_id: str) -> bool:
    code, users = client.get_json(f"security/users?userId={user_id}")
    if code != 200 or not isinstance(users, list):
        raise RuntimeError(f"Failed to query user {user_id}: HTTP {code}")
    matches = [u for u in users if u.get("userId") == user_id]
    if not matches:
        payload = {
            "userId": user_id,
            "firstName": "CNPL",
            "lastName": user_id,
            "emailAddress": f"{user_id}@internal.egon.top",
            "password": password,
            "status": "active",
            "roles": [role_id],
        }
        p_code, p_body = client.request("POST", "security/users", body=payload)
        if p_code not in (200, 201, 204):
            raise RuntimeError(f"Failed to create user {user_id}: HTTP {p_code} {p_body}")
        return True
    user = matches[0]
    changed = False
    if user.get("roles") != [role_id] or user.get("status") != "active":
        user["roles"] = [role_id]
        user["status"] = "active"
        u_code, u_body = client.request("PUT", f"security/users/{user_id}", body=user)
        if u_code not in (200, 204):
            raise RuntimeError(f"Failed to update user {user_id}: HTTP {u_code} {u_body}")
        changed = True
    # Verify provided password works; update only if authentication fails.
    test_client = ApiClient(user_id, password)
    t_code, _ = test_client.request("GET", "status")
    if t_code == 401:
        c_code, c_body = client.request(
            "PUT",
            f"security/users/{user_id}/change-password",
            body=password.encode("utf-8"),
            content_type="text/plain",
        )
        if c_code not in (200, 204):
            raise RuntimeError(f"Failed to sync password for user {user_id}: HTTP {c_code} {c_body}")
        changed = True
    return changed


def managed_repositories() -> list[tuple[str, str, dict]]:
    """Repository order keeps hosted/proxy members available before their groups."""
    repositories: list[tuple[str, str, dict]] = []

    def proxy(name: str, remote_url: str, metadata_max_age: int = 1440) -> dict:
        return {
            "name": name,
            "online": True,
            "storage": {"blobStoreName": "default", "strictContentTypeValidation": True},
            "proxy": {"remoteUrl": remote_url, "contentMaxAge": 1440, "metadataMaxAge": metadata_max_age},
            "negativeCache": {"enabled": True, "timeToLive": 60},
            "httpClient": {"blocked": False, "autoBlock": True},
        }

    def hosted(name: str, write_policy: str = "ALLOW_ONCE") -> dict:
        return {
            "name": name,
            "online": True,
            "storage": {
                "blobStoreName": "default",
                "strictContentTypeValidation": True,
                "writePolicy": write_policy,
            },
        }

    def group(name: str, members: list[str]) -> dict:
        return {
            "name": name,
            "online": True,
            "storage": {"blobStoreName": "default", "strictContentTypeValidation": True},
            "group": {"memberNames": members},
        }

    yum_proxies = [
        ("rocky-baseos", "https://mirrors.nju.edu.cn/rocky/10/BaseOS/x86_64/os/"),
        ("rocky-appstream", "https://mirrors.nju.edu.cn/rocky/10/AppStream/x86_64/os/"),
        ("rocky-extras", "https://mirrors.nju.edu.cn/rocky/10/extras/x86_64/os/"),
        ("rocky-crb", "https://mirrors.nju.edu.cn/rocky/10/CRB/x86_64/os/"),
        ("epel-10", "https://mirrors.nju.edu.cn/epel/10/Everything/x86_64/"),
        ("docker-ce-stable", "https://mirrors.nju.edu.cn/docker-ce/linux/rhel/10/x86_64/stable/"),
        ("kubernetes-v1.35", "https://mirrors.nju.edu.cn/kubernetes/core:/stable:/v1.35/rpm/"),
        ("ceph-tentacle", "https://mirrors.nju.edu.cn/centos-stream/SIGs/10-stream/storage/x86_64/ceph-tentacle/"),
        ("gitlab-ce", "https://mirrors.nju.edu.cn/gitlab-ce/yum/el10/"),
    ]
    for name, url in yum_proxies:
        repositories.append(("yum", "proxy", proxy(name, url, metadata_max_age=60)))

    rpm_hosted = hosted("cnpl-rpm-hosted")
    rpm_hosted["yum"] = {"repodataDepth": 0, "deployPolicy": "STRICT"}
    repositories.append(("yum", "hosted", rpm_hosted))

    for name, url in [
        ("maven-central", "https://repo.maven.apache.org/maven2/"),
        ("gradle-plugins", "https://plugins.gradle.org/m2/"),
    ]:
        spec = proxy(name, url)
        spec["maven"] = {"versionPolicy": "RELEASE", "layoutPolicy": "STRICT", "contentDisposition": "INLINE"}
        repositories.append(("maven", "proxy", spec))

    for name, policy, write_policy in [
        ("maven-releases", "RELEASE", "ALLOW_ONCE"),
        ("maven-snapshots", "SNAPSHOT", "ALLOW"),
    ]:
        spec = hosted(name, write_policy)
        spec["maven"] = {"versionPolicy": policy, "layoutPolicy": "STRICT", "contentDisposition": "INLINE"}
        repositories.append(("maven", "hosted", spec))

    repositories.append(("maven", "group", group(
        "maven-public", ["maven-releases", "maven-snapshots", "maven-central", "gradle-plugins"]
    )))

    for fmt, prefix, remote_url in [
        ("npm", "npm", "https://registry.npmjs.org"),
        ("pypi", "pypi", "https://pypi.org/"),
        ("go", "golang", "https://proxy.golang.org/"),
        ("rubygems", "rubygems", "https://rubygems.org/"),
        ("ansiblegalaxy", "ansible-galaxy", "https://galaxy.ansible.com/"),
    ]:
        repositories.extend([
            (fmt, "proxy", proxy(f"{prefix}-proxy", remote_url)),
            (fmt, "hosted", hosted(f"{prefix}-hosted")),
            (fmt, "group", group(f"{prefix}-public", [f"{prefix}-hosted", f"{prefix}-proxy"])),
        ])

    # Reuse the default NuGet repository names so existing packages and clients stay attached.
    nuget_proxy = proxy("nuget.org-proxy", "https://api.nuget.org/v3/index.json")
    nuget_proxy["nugetProxy"] = {"nugetVersion": "V3", "queryCacheItemMaxAge": 3600}
    repositories.extend([
        ("nuget", "proxy", nuget_proxy),
        ("nuget", "hosted", hosted("nuget-hosted")),
        ("nuget", "group", group("nuget-group", ["nuget-hosted", "nuget.org-proxy"])),
    ])

    for name, url in [
        ("golang-sumdb", "https://sum.golang.org/"),
        ("gradle-distributions", "https://services.gradle.org/distributions/"),
        ("nodejs-distributions", "https://mirrors.nju.edu.cn/nodejs-release/"),
    ]:
        spec = proxy(name, url)
        # SumDB serves signed text and Gradle/Node provide several archive and checksum formats.
        spec["storage"]["strictContentTypeValidation"] = False
        repositories.append(("raw", "proxy", spec))
    return repositories


def main() -> int:
    admin_pw = os.environ.get("CNPL_NEXUS_ADMIN_PASSWORD", "")
    reader_pw = os.environ.get("CNPL_NEXUS_READER_PASSWORD", "")
    publisher_pw = os.environ.get("CNPL_NEXUS_PUBLISHER_PASSWORD", "")
    if not admin_pw or not reader_pw or not publisher_pw:
        print("ERROR: missing CNPL_NEXUS_*_PASSWORD environment variables", file=sys.stderr)
        return 1

    changed = False
    wait_writable(ApiClient())
    client, pw_changed = ensure_admin_password(admin_pw)
    changed = changed or pw_changed

    if ensure_eula(client):
        changed = True
    if ensure_anonymous_disabled(client):
        changed = True
    if ensure_dependency_realms(client):
        changed = True

    repositories = managed_repositories()
    for fmt, repo_type, desired in repositories:
        if ensure_repo(client, fmt, repo_type, desired):
            changed = True

    reader_privs: list[str] = []
    publisher_privs: list[str] = []
    for fmt, repo_type, desired in repositories:
        privilege_format = "maven2" if fmt == "maven" else fmt
        name = desired["name"]
        for action in ("browse", "read"):
            reader_privs.append(f"nx-repository-view-{privilege_format}-{name}-{action}")
        if repo_type == "hosted":
            for action in ("browse", "read", "add", "edit"):
                publisher_privs.append(f"nx-repository-view-{privilege_format}-{name}-{action}")

    if ensure_role(client, "cnpl-reader", "CNPL read-only dependency and RPM consumer", reader_privs):
        changed = True
    if ensure_role(client, "cnpl-publisher", "CNPL hosted artifact publisher", publisher_privs):
        changed = True

    if ensure_user(client, "cnpl-reader", reader_pw, "cnpl-reader"):
        changed = True
    if ensure_user(client, "cnpl-publisher", publisher_pw, "cnpl-publisher"):
        changed = True

    print(json.dumps({
        "changed": changed,
        "repos_configured": len(repositories),
        "repositories": [desired["name"] for _, _, desired in repositories],
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
