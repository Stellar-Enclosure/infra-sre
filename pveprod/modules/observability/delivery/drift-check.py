#!/usr/bin/env python3
"""Exercise Argo CD self-heal by changing one test Demo replica count."""

import json
import os
import subprocess
import time
from pathlib import Path


NAMESPACE = "baseline-test"
APP = "baseline-spa-test"
DEPLOYMENT = "baseline-spa"


def kube(*arguments):
    return subprocess.check_output(["kubectl", "--request-timeout=10s", *arguments], text=True)


def deployment():
    obj = json.loads(kube("-n", NAMESPACE, "get", "deployment", DEPLOYMENT, "-o", "json"))
    tracking = obj["metadata"].get("annotations", {}).get("argocd.argoproj.io/tracking-id", "")
    if not tracking.startswith(APP + ":"):
        raise SystemExit("The Deployment does not belong to the expected Application")
    return obj


def patch(previous, value):
    operations = [{"op": "test", "path": "/spec/replicas", "value": previous},
                  {"op": "replace", "path": "/spec/replicas", "value": value}]
    return kube("-n", NAMESPACE, "patch", "deployment", DEPLOYMENT, "--type=json",
                "-p", json.dumps(operations), "-o", "name")


def main():
    os.environ["KUBECONFIG"] = str(Path.home() / ".kube/pveprod-07-04.conf")
    if os.uname().nodename.split(".")[0] != "admin":
        raise SystemExit("Run on the registered admin VM")
    if kube("get", "ns", "kube-system", "-o", "jsonpath={.metadata.uid}") != "d0273516-a649-4372-8292-01e7b69f9b79":
        raise SystemExit("Unexpected cluster")
    app = json.loads(kube("-n", "argocd", "get", "applications.argoproj.io", APP, "-o", "json"))
    if (app["spec"]["syncPolicy"]["automated"].get("selfHeal") is not True
            or app["spec"]["destination"]["namespace"] != NAMESPACE
            or app["status"]["sync"]["status"] != "Synced"):
        raise SystemExit("Demo Application is not ready for its self-heal exercise")
    current = deployment()
    original = current["spec"]["replicas"]
    if original != 2 or current["status"].get("readyReplicas") != original:
        raise SystemExit("Expected two healthy test Demo replicas")
    marker = original + 1
    started = time.monotonic()
    patch(original, marker)
    try:
        while time.monotonic() - started < 60:
            if deployment()["spec"]["replicas"] == original:
                print(f"{NAMESPACE}/{DEPLOYMENT} replicas {original}->{marker}->{original} restored by Argo CD in "
                      f"{time.monotonic() - started:.3f}s")
                return
            time.sleep(0.35)
        raise SystemExit("Argo CD did not restore the Deployment within 60 seconds")
    finally:
        if deployment()["spec"]["replicas"] == marker:
            patch(marker, original)


if __name__ == "__main__":
    main()
