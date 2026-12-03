#!/usr/bin/env python3
"""Provision and verify the scoped Rancher root account, receiving the password on stdin."""

import http.cookiejar
import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

KUBECONFIG = Path.home() / ".kube/pveprod-07-04.conf"
OWNER = "cnpl-0704-console"
LABEL = "app.kubernetes.io/managed-by"
HOST = "https://rancher.egon.top"


def kube(*args, document=None):
    result = subprocess.run(
        ["kubectl", f"--kubeconfig={KUBECONFIG}", "--request-timeout=20s", *args],
        input=json.dumps(document) if document is not None else None, text=True, capture_output=True,
    )
    if result.returncode:
        raise ValueError(f"Kubernetes {args[0]} failed for {document['kind'] if document else 'the requested resource'}.")
    return json.loads(result.stdout) if result.stdout.strip() else None


def ensure(resource, doc):
    name = doc["metadata"]["name"]
    current = kube("get", resource, name, "-o", "json", "--ignore-not-found")
    if current is None:
        return kube("create", "-f", "-", "-o", "json", document=doc)
    desired = {k: v for k, v in doc.items() if k not in {"apiVersion", "kind", "metadata"}}
    if current["metadata"].get("labels", {}).get(LABEL) != OWNER or any(
        current.get(key) != value for key, value in desired.items()
    ):
        raise ValueError(f"Existing {resource}/{name} differs from the registered root account.")
    return current


def check_login(password):
    cookies = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(cookies))

    def request(path, *, data=None):
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "Origin": HOST, "Referer": f"{HOST}/dashboard/auth/login"}
        body = json.dumps(data).encode() if data is not None else None
        return opener.open(urllib.request.Request(HOST + path, body, headers), timeout=15)

    with request("/v1-public/login", data={
        "type": "localProvider", "username": "root", "password": password,
        "responseType": "cookie", "description": "07-04 login verification",
    }):
        pass
    if not any(cookie.name == "R_SESS" and cookie.secure for cookie in cookies):
        raise ValueError("Rancher did not establish a secure browser login session.")
    try:
        with request("/v3/clusters/local") as response:
            if json.load(response).get("id") != "local":
                raise ValueError("The Rancher root session could not read the local management cluster.")
    finally:
        with request("/v1/logout", data={}):
            pass


def finish_first_login():
    setting = "settings.management.cattle.io"
    current = kube("get", setting, "first-login", "-o", "json")
    if (current.get("value") or current.get("default")) != "true":
        return
    patch = {"metadata": {"resourceVersion": current["metadata"]["resourceVersion"]}, "value": "false"}
    kube("patch", setting, "first-login", "--type=merge", "-p", json.dumps(patch), "-o", "json")


def main():
    password = sys.stdin.read().removesuffix("\n")
    if not password or "\n" in password or "\r" in password:
        raise ValueError("Supply the one-line root password on stdin.")
    uid = kube("get", "namespace", "kube-system", "-o", "json")["metadata"]["uid"]
    if uid != (KUBECONFIG.parent / "pveprod-07-04.uid").read_text().strip():
        raise ValueError("Unexpected 07-04 cluster UID.")
    root = ensure("users.management.cattle.io", {
        "apiVersion": "management.cattle.io/v3", "kind": "User",
        "metadata": {"name": "root", "labels": {LABEL: OWNER}},
        "username": "root", "displayName": "root", "enabled": True,
    })
    namespace = "cattle-local-user-passwords"
    secret = kube("get", "secret", "-n", namespace, "root", "-o", "json", "--ignore-not-found")
    if secret is None:
        secret = kube("create", "-f", "-", "-o", "json", document={
            "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": "root", "namespace": namespace},
            "stringData": {"password": password},
        })
    if not secret["metadata"].get("annotations", {}).get("cattle.io/password-hash") or not any(
        ref["uid"] == root["metadata"]["uid"] for ref in secret["metadata"].get("ownerReferences", [])
    ):
        raise ValueError("Rancher did not confirm a webhook-hashed password for the root account.")
    ensure("globalrolebindings.management.cattle.io", {
        "apiVersion": "management.cattle.io/v3", "kind": "GlobalRoleBinding",
        "metadata": {"name": "cnpl-0704-root-admin", "labels": {LABEL: OWNER}},
        "globalRoleName": "admin", "userName": "root",
    })
    check_login(password)
    finish_first_login()
    print("Rancher root 登录与 local 集群授权通过。")


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as exc:
        sys.exit(f"Rancher login or session verification returned HTTP {exc.code}.")
    except (ValueError, KeyError, OSError) as exc:
        sys.exit(str(exc))
