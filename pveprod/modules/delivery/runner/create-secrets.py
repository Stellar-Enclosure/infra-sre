#!/usr/bin/env python3
"""Create the namespace-local runner inputs without emitting credential material."""

import base64
import json
from pathlib import Path
import subprocess

home = Path.home()
state = home / ".local/state/cnpl/stage11-runner"
registry = "harbor.k8s.internal.egon.top"
ca = (home / "cnpl-pveprod/ansible/files/pki/cnpl-lab-root-ca.crt").read_text()
robot = json.loads((home / ".cnpl-secrets/stage11-harbor-robots.json").read_text())["platform-runner"]
auth = base64.b64encode(f"{robot['name']}:{robot['secret']}".encode()).decode()
dockerconfig = json.dumps({"auths": {registry: {"auth": auth}}})


def apply(kind, namespace, name, fields):
    obj = {"apiVersion": "v1", "kind": kind,
           "metadata": {"namespace": namespace, "name": name}, **fields}
    subprocess.run(["kubectl", "apply", "--server-side",
                    "--field-manager=cnpl-stage11-runner", "-f", "-"],
                   input=json.dumps(obj), text=True, check=True)


def secret(namespace, name, data, secret_type="Opaque"):
    apply("Secret", namespace, name, {
        "type": secret_type,
        "data": {key: base64.b64encode(value.encode()).decode() for key, value in data.items()},
    })


secret("ci-runner", "stage11-internal-ca", {"gitlab.svc.internal.egon.top.crt": ca})
for namespace in ("ci-runner", "ci-build", "ci-check"):
    secret(namespace, "stage11-harbor-pull", {".dockerconfigjson": dockerconfig},
           "kubernetes.io/dockerconfigjson")
for namespace in ("ci-build", "ci-check"):
    apply("ConfigMap", namespace, "stage11-internal-ca", {"data": {"ca.crt": ca}})
for release in ("stage11-release", "stage11-unprotected-smoke"):
    token = json.loads((state / (release + ".json")).read_text())["token"]
    if not token.startswith("glrt-"):
        raise RuntimeError("invalid Runner authentication token")
    secret("ci-runner", f"{release}-auth", {"runner-token": token, "runner-registration-token": ""})
