#!/usr/bin/env python3
"""Configure the Argo shared webhook secret and the GitLab Demo repository push hook."""

import argparse
import json
import os
import secrets
import time

from control import CLUSTER_UID, SOURCE, api, b64, kubectl, read_controlled

FILE = "pveprod11-demo-webhook.token"
URL = "https://admin.mgmt.internal.egon.top:9443/api/webhook"


def token():
    path = SOURCE / FILE
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return read_controlled(FILE).strip()
    with os.fdopen(fd, "w") as file:
        value = secrets.token_hex(32)
        file.write(value)
        return value


def main():
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("action", choices=("secret", "hook"))
    args = arg.parse_args()
    assert kubectl("get", "ns", "kube-system", "-o", "jsonpath={.metadata.uid}") == CLUSTER_UID
    value = token()
    if args.action == "secret":
        before = json.loads(kubectl("-n", "argocd", "get", "secret", "argocd-secret", "-o", "json"))
        if before["data"].get("webhook.gitlab.secret") == b64(value):
            print("The shared GitLab webhook key is already configured")
            return
        payload = {
            "apiVersion": "v1", "kind": "Secret",
            "metadata": {"name": "argocd-secret", "namespace": "argocd"},
            "data": {"webhook.gitlab.secret": b64(value)},
        }
        kubectl("apply", "--server-side", "--field-manager=stage11-demo-webhook",
                "-f", "-", payload=json.dumps(payload))
        kubectl("-n", "argocd", "rollout", "restart", "deployment/argocd-server")
        kubectl("-n", "argocd", "rollout", "status", "deployment/argocd-server", "--timeout=90s")
        print("Argo server reloaded the shared GitLab webhook key")
        return
    auth = json.loads(read_controlled("pveprod11-gitlab.json"))["baseline-gitops"]
    assert auth["id"] == 5
    root = f'/projects/{auth["id"]}/hooks'
    key = auth["operator"]["token"]
    matches = [hook for hook in api("GET", root, key) if hook["url"] == URL]
    assert len(matches) <= 1
    data = {"url": URL, "token": value, "push_events": True, "push_events_branch_filter": "main",
            "enable_ssl_verification": True, "merge_requests_events": False, "tag_push_events": False}
    method, path = ("PUT", f'{root}/{matches[0]["id"]}') if matches else ("POST", root)
    for attempt in range(7):
        try:
            result = api(method, path, key, data)
            break
        except RuntimeError as error:
            if attempt == 6 or not str(error).endswith("HTTP 422"):
                raise
            # Puma may still hold its previous 60-second outbound settings snapshot.
            time.sleep(10)
    assert result["push_events"] and result["enable_ssl_verification"], result["id"]
    print(f'Demo GitOps push webhook {result["id"]} at {URL}')


if __name__ == "__main__":
    main()
