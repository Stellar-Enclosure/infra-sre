#!/usr/bin/env python3
"""Apply collector resources with guarded recovery of two legacy Stage 13 fields."""

import argparse
import copy
import hashlib
import json
import subprocess
import sys


MANAGER = "cnpl-stage12-alloy"
NAMESPACE = "observability"
CONFIG = ("ConfigMap", "stage12-alloy-cluster-config")
DEPLOYMENT = ("Deployment", "alloy-cluster")
REVISION = "observability.egon.top/config-sha256"
RECOVERY = {
    CONFIG: ("data", "config.alloy"),
    DEPLOYMENT: ("spec", "template", "metadata", "annotations", REVISION),
}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def key(resource):
    return resource["kind"], resource["metadata"]["name"]


def kubectl(*arguments, resource=None):
    return subprocess.run(["kubectl", "--request-timeout=25s", *arguments],
                          input=json.dumps(resource) if resource is not None else None,
                          text=True, capture_output=True)


def read(kind, name):
    result = kubectl("-n", NAMESPACE, "get", kind, name, "-o", "json", "--show-managed-fields")
    require(result.returncode == 0, f"Cannot read collector baseline {kind}/{name}: {result.stderr}")
    return json.loads(result.stdout)


def field(resource, path):
    for part in path:
        resource = resource[part]
    return resource


def same_projection(desired, current, excluded, path=()):
    if path == excluded:
        return True
    if isinstance(desired, dict):
        return isinstance(current, dict) and all(
            (name in current and same_projection(value, current[name], excluded, (*path, name)))
            or (name not in current and name == "readOnly" and value is False and path[-2:-1] == ("volumeMounts",))
            for name, value in desired.items())
    if isinstance(desired, list):
        return isinstance(current, list) and len(desired) == len(current) and all(
            same_projection(value, actual, excluded, (*path, str(index)))
            for index, (value, actual) in enumerate(zip(desired, current)))
    return desired == current


def recoverable(desired, current):
    identity = key(desired)
    require(identity in RECOVERY, f"Recovery is forbidden for {identity}")
    meta = current["metadata"]
    require(key(current) == identity and meta.get("namespace") == NAMESPACE
            and meta.get("labels", {}).get("app.kubernetes.io/part-of") == "pveprod-stage12"
            and meta.get("uid") and meta.get("resourceVersion") and not meta.get("deletionTimestamp"),
            f"Unexpected collector identity for {identity}")
    expected = {}
    branch = expected
    for part in RECOVERY[identity]:
        branch["f:" + part] = {}
        branch = branch["f:" + part]
    legacy = [entry for entry in meta.get("managedFields", []) if entry.get("manager") == "kubectl-patch"]
    require(len(legacy) == 1 and legacy[0].get("operation") == "Update"
            and legacy[0].get("fieldsV1") == expected,
            f"Legacy ownership differs from the exact approved field for {identity}")
    require(same_projection(desired, current, RECOVERY[identity]),
            f"Collector drift outside the approved legacy field for {identity}")


def apply(resource, dry_run, force=False):
    arguments = ["apply", "--server-side", f"--field-manager={MANAGER}", "-f", "-", "-o", "name"]
    if dry_run:
        arguments.append("--dry-run=server")
    if force:
        arguments.append("--force-conflicts")
    return kubectl(*arguments, resource=resource)


def plan(resources):
    prepared = []
    baseline = None
    for resource in resources:
        result = apply(resource, True)
        force = result.returncode != 0
        if force:
            identity = key(resource)
            require(identity in RECOVERY and 'conflict with "kubectl-patch"' in result.stderr,
                    f"Collector preflight failed: {result.stderr}")
            if baseline is None:
                baseline = {CONFIG: read(*CONFIG), DEPLOYMENT: read(*DEPLOYMENT)}
                control = read("ConfigMap", "stage12-alloy-control-config")["data"]["config.alloy"]
                digest = hashlib.sha256((baseline[CONFIG]["data"]["config.alloy"] + control).encode()).hexdigest()
                require(field(baseline[DEPLOYMENT], RECOVERY[DEPLOYMENT]) == digest,
                        "Live collector revision does not match its two ConfigMaps")
            current = baseline[identity]
            recoverable(resource, current)
            resource = copy.deepcopy(resource)
            resource["metadata"].update({name: current["metadata"][name] for name in ("uid", "resourceVersion")})
            result = apply(resource, True, force=True)
            require(result.returncode == 0, f"Guarded collector preflight failed: {result.stderr}")
            print(f"Verified legacy field recovery for {identity[0]}/{identity[1]}", file=sys.stderr)
        prepared.append((resource, force))
    return prepared


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "apply"))
    arguments = parser.parse_args()
    source = json.load(sys.stdin)
    require(source.get("kind") == "List" and source.get("items"), "Expected rendered collector resource list")
    prepared = plan(source["items"])
    if arguments.action == "apply":
        for resource, force in prepared:
            result = apply(resource, False, force)
            require(result.returncode == 0, f"Collector apply failed: {result.stderr}")
            print(result.stdout.strip())


if __name__ == "__main__":
    main()
