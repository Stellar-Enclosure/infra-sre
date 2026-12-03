#!/usr/bin/env python3
"""Verify same-environment policy labels and cross-environment denial with restricted Jobs."""

import concurrent.futures
import json
import subprocess
from uuid import uuid4

from control import CLUSTER_UID, kubectl

IMAGE = ("harbor.k8s.internal.egon.top/bootstrap/pveprod-10/python"
         "@sha256:080b4f1282edb604b21e61dfca35d1d215ed6cd1c17de27ccfc34e6fadc4ee49")
REMOTE = """
import concurrent.futures, json, os, socket

def test(target):
    expected, host, port = target
    try:
        with socket.create_connection((host, port), timeout=3):
            result = True
    except TimeoutError:
        result = False
    if result != expected:
        raise RuntimeError(f'{host}:{port} expected accepted={expected}, got {result}')
    return {'host':host,'port':port,'accepted':result}

with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
    for item in executor.map(test, json.loads(os.environ['TARGETS'])):
        print(json.dumps(item), flush=True)
"""


def endpoints(env):
    namespace = f"data-{env}.svc.cluster.local"
    pg = "pg-test" if env == "test" else "pg-app"
    return [(pg, f"{pg}-rw.{namespace}", 5432),
            (f"redis-{env}", f"redis-{env}-leader.{namespace}", 6379),
            (f"rabbitmq-{env}", f"rabbitmq-{env}.{namespace}", 5671)]


def verify(env, authorized):
    peer = "prod" if env == "test" else "test"
    namespace = f"baseline-{env}"
    name = f"baseline-isolation-{uuid4().hex[:8]}"
    targets = [(authorized, host, port) for _, host, port in endpoints(env)]
    targets.extend((False, host, port) for _, host, port in endpoints(peer))
    other_service = "baseline-java-stable" if peer == "prod" else "baseline-java"
    targets.append((False, f"{other_service}.baseline-{peer}.svc.cluster.local", 8080))
    labels = ({f"access.platform-data.egon.top/{instance}": "true"
               for instance, _, _ in endpoints(env) + endpoints(peer)} if authorized else {})
    job = {
        "apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": name, "namespace": namespace},
        "spec": {"backoffLimit": 0, "activeDeadlineSeconds": 90, "ttlSecondsAfterFinished": 3600,
                 "template": {"metadata": {"labels": labels}, "spec": {
                     "restartPolicy": "Never", "automountServiceAccountToken": False,
                     "nodeSelector": {"node-role.kubernetes.io/worker": ""},
                     "securityContext": {"runAsNonRoot": True, "runAsUser": 10001,
                                         "seccompProfile": {"type": "RuntimeDefault"}},
                     "containers": [{
                         "name": "probe", "image": IMAGE, "command": ["python", "-c", REMOTE],
                         "env": [{"name": "TARGETS", "value": json.dumps(targets)}],
                         "securityContext": {"allowPrivilegeEscalation": False,
                                             "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
                         "resources": {"requests": {"cpu": "50m", "memory": "64Mi", "ephemeral-storage": "32Mi"},
                                       "limits": {"cpu": "200m", "memory": "64Mi", "ephemeral-storage": "64Mi"}},
                     }],
                 }}},
    }
    kubectl("create", "-f", "-", payload=json.dumps(job))
    try:
        kubectl("-n", namespace, "wait", f"job/{name}", "--for=condition=Complete", "--timeout=100s")
    except subprocess.CalledProcessError:
        print(kubectl("-n", namespace, "logs", f"job/{name}"))
        raise
    return f"{namespace}/{name} labeled={authorized}\n" + kubectl("-n", namespace, "logs", f"job/{name}")


def main():
    if kubectl("get", "ns", "kube-system", "-o", "jsonpath={.metadata.uid}") != CLUSTER_UID:
        raise SystemExit("Wrong cluster")
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        checks = [executor.submit(verify, env, label) for env in ("test", "prod") for label in (True, False)]
        for check in concurrent.futures.as_completed(checks):
            print(check.result(), flush=True)


if __name__ == "__main__":
    main()
