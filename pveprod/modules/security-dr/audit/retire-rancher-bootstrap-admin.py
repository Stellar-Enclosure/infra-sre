#!/usr/bin/env python3
"""Remove the redundant Rancher bootstrap admin grant while preserving both users."""

import argparse
import fcntl
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import signal
import socket
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request


HOME = Path("/home/ops")
KUBE = ("kubectl", "--kubeconfig", str(HOME / ".kube/pveprod-07-04.conf"), "--request-timeout=12s")
STATE = HOME / ".local/state/cnpl/pveprod-13-audit"
BOUNDARY = Path(__file__).resolve().parents[2] / "delivery/gitops/data-boundary.py"
SOURCE = "globalrolebinding-f6xdb"
BOOTSTRAP = "user-f8zbc"
USERS = "users.management.cattle.io"
GRANTS = "globalrolebindings.management.cattle.io"
CRBS = "clusterrolebindings.rbac.authorization.k8s.io"
DERIVED = ("globaladmin-user-f8zbc", "cattle-globalrolebinding-globalrolebinding-f6xdb")
RANCHER = "https://rancher.egon.top"
ENDPOINTS = tuple(f"https://{name}.k8s.internal.egon.top{path}" for name, path in (
    ("baseline-prod", "/api/version"), ("baseline-test", "/api/version"),
    ("grafana", "/"), ("prometheus", "/"), ("alertmanager", "/")))


def run(*command, document=None):
    result = subprocess.run(command, input=json.dumps(document) if document else None,
                            text=True, capture_output=True, timeout=28)
    if result.returncode:
        raise RuntimeError(f"{command[0]} exited {result.returncode}")
    return result.stdout


def kube(*args, document=None):
    return run(*KUBE, *args, document=document)


def get(resource, name=None):
    args = (name,) if name else ()
    output = kube("get", resource, *args, "--ignore-not-found", "-o", "json").strip()
    return json.loads(output) if output else None


def authorized(identity):
    result = subprocess.run((*KUBE, "auth", "can-i", f"--as={identity}", "create", CRBS),
                            capture_output=True, text=True, timeout=20)
    answer = result.returncode, result.stdout.strip()
    if answer not in {(0, "yes"), (1, "no")}:
        raise RuntimeError("Administrative authorization review failed")
    return answer == (0, "yes")


def root_login():
    credential = HOME / ".cnpl-secrets/rancher-bootstrap.password"
    cookies = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                         urllib.request.HTTPCookieProcessor(cookies))

    def request(path, payload=None):
        body = json.dumps(payload).encode() if payload is not None else None
        headers = {"Content-Type": "application/json", "Accept": "application/json", "Origin": RANCHER,
                   "Referer": RANCHER + "/dashboard/auth/login"}
        with opener.open(urllib.request.Request(RANCHER + path, body, headers), timeout=15) as response:
            obj = json.load(response) if path.startswith("/k8s/") else None
            return response.status, obj

    with os.fdopen(os.open(credential, os.O_RDONLY | os.O_NOFOLLOW)) as protected:
        properties = os.fstat(protected.fileno())
        if (not stat.S_ISREG(properties.st_mode) or stat.S_IMODE(properties.st_mode) != 0o600
                or properties.st_uid != os.getuid()):
            raise RuntimeError("Rancher root credential must be an ops-owned mode-0600 file")
        login, _ = request("/v1-public/login", {"type": "localProvider", "username": "root",
                          "password": protected.read().removesuffix("\n"), "responseType": "cookie",
                          "description": "Stage 13 administrative continuity check"})
    try:
        if login != 200 or not any(cookie.name == "R_SESS" and cookie.secure for cookie in cookies):
            raise RuntimeError("Strict TLS Rancher root cookie login failed")
        status, binding = request("/k8s/clusters/local/apis/rbac.authorization.k8s.io/v1/"
                                  "clusterrolebindings/globaladmin-root")
        if status != 200 or binding["roleRef"]["name"] != "cluster-admin" or not any(
            subject["kind"] == "User" and subject["name"] == "root" for subject in binding["subjects"]
        ):
            raise RuntimeError("Rancher root authenticated admin read-back failed")
    finally:
        status, _ = request("/v1/logout", {})
        if status != 200:
            raise RuntimeError("Rancher root session cleanup failed")


def platform():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for url in ENDPOINTS:
        with opener.open(url, timeout=12) as response:
            if response.status != 200:
                raise RuntimeError(f"Platform endpoint failed: {url}")
    if kube("get", "--raw=/readyz").strip() != "ok":
        raise RuntimeError("API VIP readiness failed")
    output = run("env", f"KUBECONFIG={KUBE[2]}", "python3", "-B", str(BOUNDARY))
    return hashlib.sha256(output.encode()).hexdigest()


def validate(source):
    if (not source or source.get("globalRoleName") != "admin" or source.get("userName") != BOOTSTRAP
            or source.get("groupPrincipalName") or source["metadata"].get("deletionTimestamp")
            or source["metadata"].get("labels", {}).get("authz.management.cattle.io/bootstrapping") != "admin-user"):
        raise RuntimeError("Bootstrap grant identity differs from the approved scope")
    if [item["metadata"]["name"] for item in get("clusters.management.cattle.io")["items"]] != ["local"]:
        raise RuntimeError("Rancher cluster membership changed")
    boot_users = [item["metadata"]["name"] for item in get(GRANTS)["items"] if item.get("userName") == BOOTSTRAP]
    if boot_users != [SOURCE]:
        raise RuntimeError("Unexpected additional bootstrap grants")
    for binding_name in DERIVED:
        binding = get(CRBS, binding_name)
        if binding is None or [(subject["kind"], subject["name"]) for subject in binding["subjects"]] != [
            ("User", BOOTSTRAP)
        ]:
            raise RuntimeError("Generated Rancher binding identity changed")
    if not authorized("root") or not authorized(BOOTSTRAP):
        raise RuntimeError("Expected root and bootstrap pre-change authorization differs")


def wait_for_transition(removed):
    deadline = time.monotonic() + 100
    while time.monotonic() < deadline:
        resources = [get(GRANTS, SOURCE), *(get(CRBS, name) for name in DERIVED)]
        expected = not removed
        if all(bool(resource) == expected for resource in resources) and authorized(BOOTSTRAP) == expected:
            return
        time.sleep(3)
    raise RuntimeError("Timed out waiting for all Rancher bindings and authorization to converge")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="remove only the approved bootstrap GlobalRoleBinding")
    args = parser.parse_args()
    os.umask(0o077)
    if socket.gethostname().split(".")[0] != "admin" or Path.home() != HOME or kube(
        "get", "ns", "kube-system", "-o", "jsonpath={.metadata.uid}"
    ) != "d0273516-a649-4372-8292-01e7b69f9b79":
        raise RuntimeError("Run only on the registered admin")
    if not (STATE / "wave1-before/summary.json").is_file():
        raise RuntimeError("Capture the Stage 13 RBAC baseline before removing the grant")
    with (STATE / "rancher.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        bootstrap_user = get(USERS, BOOTSTRAP)
        if not bootstrap_user or bootstrap_user["username"] != "admin":
            raise RuntimeError("Bootstrap account identity differs from the approved scope")
        root_login()
        data_before = platform()
        if data_before != "b74eaa843d4ed1f2b068378011fff8e6a3ac3100bf4412de967c4bf1e0c5925c":
            raise RuntimeError("Stage 10 baseline differs from handoff")
        source = get(GRANTS, SOURCE)
        if source is None:
            wait_for_transition(removed=True)
            if not authorized("root"):
                raise RuntimeError("Root administrative authorization is missing")
            print("Bootstrap grant already absent, root authenticated and authorized, platform healthy")
            print(f"Baseline, observability and API HTTPS passed; Stage 10 SHA-256 {data_before}")
            return
        validate(source)
        if not args.apply:
            print("Preview passed: bootstrap identity, root login, protected endpoints and Stage 10")
            return
        delete_path = f"/apis/management.cattle.io/v3/globalrolebindings/{SOURCE}"
        meta = source["metadata"]
        delete = {"apiVersion": "v1", "kind": "DeleteOptions",
                  "preconditions": {"uid": meta["uid"], "resourceVersion": meta["resourceVersion"]}}
        # Rancher restores userPrincipalName and controller metadata from the single userName.
        restore = {"apiVersion": source["apiVersion"], "kind": source["kind"],
                   "metadata": {"name": SOURCE, "labels": meta["labels"]},
                   "userName": BOOTSTRAP, "globalRoleName": "admin"}
        snapshot = STATE / f"{SOURCE}-{meta['uid']}-restore.json"
        with snapshot.open("x") as evidence:
            json.dump(restore, evidence, indent=2)
            evidence.write("\n")
        try:
            kube("delete", "--raw", delete_path, "-f", "-", document=delete)
            wait_for_transition(removed=True)
            root_login()
            if get(USERS, BOOTSTRAP) != bootstrap_user or not authorized("root") or platform() != data_before:
                raise RuntimeError("User, platform, or Stage 10 regression after removing grant")
        except (Exception, KeyboardInterrupt):
            current = get(GRANTS, SOURCE)
            if current and not current["metadata"].get("deletionTimestamp"):
                print("Source grant still present, no rollback creation needed", file=sys.stderr)
                raise
            if current:
                kube("wait", "--for=delete", f"{GRANTS}/{SOURCE}", "--timeout=90s")
            kube("create", "-f", "-", document=restore)
            wait_for_transition(removed=False)
            root_login()
            print("Rancher bootstrap admin grant restored after failed post-check", file=sys.stderr)
            raise
        print("Bootstrap source and both derived bindings removed; root authorized; bootstrap user unchanged")
        print(f"Baseline, observability and API HTTPS passed; Stage 10 SHA-256 {data_before}")
        print(f"Rollback manifest {snapshot} (0600)")


if __name__ == "__main__":
    def interrupted(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    try:
        main()
    except urllib.error.HTTPError as error:
        sys.exit(f"Strict TLS platform request returned HTTP {error.code}")
    except (KeyError, OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
