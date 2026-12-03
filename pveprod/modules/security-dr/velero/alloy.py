#!/usr/bin/env python3
"""Attach the Stage 13 metrics endpoints to the existing Stage 12 Alloy collector."""
import argparse
import hashlib
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from urllib.request import urlopen
import ssl

from deploy import CA, HERE, HOME, K, UID, listed, require, run


ALLOY_NS = "observability"
MAP = "stage12-alloy-cluster-config"
CONTROL = "stage12-alloy-control-config"
ALLOY_HASH = "993c5a6abe1cffba54acf13084c1bf2d9f802905834e46c5fbcdb774392605fe"
DEFAULT_RENDERER = HERE.parents[1] / "observability/cluster-alloy/render.py"


def load_renderer(path):
    spec = importlib.util.spec_from_file_location("stage12_render", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    sys.path.insert(0, str(path.resolve().parent))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    return module


def prometheus(query):
    encoded = urlencode({"query": query})
    context = ssl.create_default_context(cafile=str(CA))
    with urlopen(f"https://prometheus.k8s.internal.egon.top/api/v1/query?{encoded}",
                 context=context, timeout=10) as response:
        result = json.load(response)
    require(result["status"] == "success", "Prometheus query failed")
    return result["data"]["result"]


def up_jobs():
    return {item["metric"]["job"] for item in prometheus('count by (job) (up == 1)')}


def report():
    result = {}
    for query in (
        'up{job="velero"}',
        'up{job="velero-retention"}',
        'cnpl_stage13_velero_last_verified_timestamp_seconds',
        'cnpl_stage13_velero_retention_success',
    ):
        result[query] = prometheus(query)
    return result


def update(render):
    current = listed("-n", ALLOY_NS, "get", "cm", MAP)
    control = listed("-n", ALLOY_NS, "get", "cm", CONTROL)["data"]["config.alloy"]
    base = current["data"]["config.alloy"]
    extra = "\n" + render.velero_metrics_config().strip() + "\n"
    candidate = base if base.endswith(extra) else base + extra
    before = up_jobs()
    require({"prometheus", "kube-state-metrics", "node", "alertmanager"}.issubset(before),
            "Stage 12 collection baseline incomplete")
    if candidate != base:
        artifact = HOME / ".local/state/cnpl/pveprod-12-artifacts/packages/signed-rpm/alloy-1.22.0-1.amd64.rpm"
        with artifact.open("rb") as source:
            require(hashlib.file_digest(source, "sha256").hexdigest() == ALLOY_HASH, "Alloy tool hash mismatch")
        with TemporaryDirectory(prefix="stage13-velero-alloy.") as scratch:
            scratch = Path(scratch)
            run("bash", "-o", "pipefail", "-c", 'rpm2cpio "$1" | (cd "$2"; cpio -id --quiet ./usr/bin/alloy)',
                "bash", str(artifact), str(scratch))
            config = scratch / "config.alloy"
            config.write_text(candidate)
            run(str(scratch / "usr/bin/alloy"), "validate", str(config))
        revision = hashlib.sha256((candidate + control).encode()).hexdigest()
        update_configmap = [
            {"op": "test", "path": "/metadata/resourceVersion", "value": current["metadata"]["resourceVersion"]},
            {"op": "replace", "path": "/data/config.alloy", "value": candidate},
        ]
        deployment_patch = {"spec": {"template": {"metadata": {"annotations": {
            "observability.egon.top/config-sha256": revision,
        }}}}}
        run(*K, "-n", ALLOY_NS, "patch", "cm", MAP, "--type=json",
            "--patch-file=/dev/stdin", data=json.dumps(update_configmap))
        try:
            run(*K, "-n", ALLOY_NS, "patch", "deploy", "alloy-cluster", "--type=merge",
                "--patch-file=/dev/stdin", data=json.dumps(deployment_patch))
            run("kubectl", "-n", ALLOY_NS, "rollout", "status", "deploy/alloy-cluster", "--timeout=160s")
        except Exception:
            inverse = [
                {"op": "test", "path": "/data/config.alloy", "value": candidate},
                {"op": "replace", "path": "/data/config.alloy", "value": base},
            ]
            run(*K, "-n", ALLOY_NS, "patch", "cm", MAP, "--type=json",
                "--patch-file=/dev/stdin", data=json.dumps(inverse))
            deployment_patch["spec"]["template"]["metadata"]["annotations"]["observability.egon.top/config-sha256"] = (
                hashlib.sha256((base + control).encode()).hexdigest()
            )
            run(*K, "-n", ALLOY_NS, "patch", "deploy", "alloy-cluster", "--type=merge",
                "--patch-file=/dev/stdin", data=json.dumps(deployment_patch))
            raise
    for _ in range(35):
        after = up_jobs()
        if before.union({"velero", "velero-retention"}).issubset(after):
            print(f"Alloy preserved {len(before)} previously up jobs; both Stage 13 jobs are up.", flush=True)
            break
        time.sleep(5)
    else:
        raise SystemExit(f"Metric jobs missing: {sorted(before.union({'velero', 'velero-retention'}) - after)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["apply", "verify"])
    parser.add_argument("--renderer", type=Path, default=DEFAULT_RENDERER)
    args = parser.parse_args()
    os.umask(0o077)
    os.environ["KUBECONFIG"] = str(HOME / ".kube/pveprod-07-04.conf")
    require(listed("get", "ns", "kube-system")["metadata"]["uid"] == UID, "Unexpected cluster")
    if args.action == "apply":
        update(load_renderer(args.renderer))
    print(json.dumps(report(), indent=2))


if __name__ == "__main__":
    main()
