#!/usr/bin/env python3
"""Create or verify the Stage 12 metrics-only Nexus principal through strict TLS."""
import base64
import http.client
import json
import os
import secrets
import socket
import ssl
import stat
import tempfile
from pathlib import Path


host = "nexus.svc.internal.egon.top"
principal = "cnpl-stage12-nexus-metrics"
role = principal
context = ssl.create_default_context()
secure = Path.home() / ".cnpl-secrets"
source = secure / "nexus-admin.password"
destination = secure / "stage12-nexus-metrics.json"


def verify_file(path):
    status = path.lstat()
    if not stat.S_ISREG(status.st_mode) or status.st_uid != os.getuid() or stat.S_IMODE(status.st_mode) != 0o600:
        raise SystemExit("Unexpected controlled Nexus credential metadata")


def request(method, path, username, password, body=None):
    authorization = base64.b64encode(f"{username}:{password}".encode()).decode()
    conn = http.client.HTTPSConnection(host, context=context, timeout=10)
    try:
        conn.request(method, path, json.dumps(body).encode() if body is not None else None,
                     {"Authorization": f"Basic {authorization}", "Content-Type": "application/json"})
        result = conn.getresponse()
        return result.status, result.read(4 * 1024**2)
    finally:
        conn.close()


def main():
    if socket.gethostname().split(".")[0] != "admin" or os.geteuid() == 0:
        raise SystemExit("Run as the administrative operator on admin")
    verify_file(source)
    admin_secret = source.read_text().strip()

    def admin(method, path, expected, body=None):
        status, data = request(method, f"/service/rest/v1/security/{path}", "admin", admin_secret, body)
        if status not in expected:
            raise SystemExit(f"Nexus scoped security API {method} returned HTTP {status}")
        return status, json.loads(data) if data.strip() else None

    _, privilege = admin("GET", "privileges/nx-metrics-all", {200})
    if privilege["name"] != "nx-metrics-all":
        raise SystemExit("Metrics-only Nexus privilege is unavailable")
    desired_role = {"id": role, "name": role, "description": "CNPL stage12 read-only native metrics",
                    "privileges": ["nx-metrics-all"], "roles": []}
    status, current = admin("GET", f"roles/{role}", {200, 404})
    if status == 404:
        admin("POST", "roles", {200, 201, 204}, desired_role)
        _, current = admin("GET", f"roles/{role}", {200})
    if any(current.get(key) != value for key, value in desired_role.items()):
        raise SystemExit("Existing Nexus monitoring role differs from its exact single privilege")
    _, candidates = admin("GET", f"users?userId={principal}", {200})
    existing = next((entry for entry in candidates if entry["userId"] == principal), None)
    if destination.exists() or destination.is_symlink():
        verify_file(destination)
        credential = json.loads(destination.read_text())
        if credential["username"] != principal:
            raise SystemExit("Unexpected local Nexus principal name")
    elif existing:
        raise SystemExit("Recover the protected credential for the existing Nexus metrics identity")
    else:
        credential = {"username": principal, "password": secrets.token_urlsafe(48)}
        with tempfile.NamedTemporaryFile("w", dir=secure, delete=False) as temp:
            staged = Path(temp.name)
            try:
                json.dump(credential, temp)
                temp.flush()
                os.fsync(temp.fileno())
                staged.replace(destination)
            finally:
                staged.unlink(missing_ok=True)
    if existing is None:
        admin("POST", "users", {200, 201, 204}, {"userId": principal, "firstName": "CNPL", "lastName": "Stage12 Metrics",
              "emailAddress": "stage12-metrics@internal.egon.top", "status": "active", "roles": [role],
              "password": credential["password"]})
        _, candidates = admin("GET", f"users?userId={principal}", {200})
        existing = next(entry for entry in candidates if entry["userId"] == principal)
    if existing.get("roles") != [role] or existing.get("status") != "active":
        raise SystemExit("Existing Nexus monitoring principal does not match the exact scoped role")
    path = "/service/rest/metrics/prometheus"
    code, body = request("GET", path, principal, credential["password"])
    if code != 200 or b"# TYPE" not in body:
        raise SystemExit(f"Nexus principal could not read native metrics (HTTP {code})")
    for path in ("/service/rest/v1/security/users", "/repository/maven-public/junit/junit/4.13.2/junit-4.13.2.pom"):
        code, _ = request("GET", path, principal, credential["password"])
        if code not in {401, 403}:
            raise SystemExit(f"Nexus principal unexpectedly accessed a protected resource (HTTP {code})")
    print("Nexus metrics-only identity verified. Metrics HTTP 200, security and artifact access denied.")


if __name__ == "__main__":
    main()
