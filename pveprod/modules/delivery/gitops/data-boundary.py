#!/usr/bin/env python3
"""Capture the live stage-10 identities using Kubernetes read-only requests."""
import hashlib
import json
import subprocess

from control import CLUSTER_UID

NAMESPACES = {
    "cnpg-system", "redis-operator", "rabbitmq-system",
    "data-test", "data-prod", "platform-access",
}
KINDS = ",".join((
    "clusters.postgresql.cnpg.io", "redisclusters.redis.redis.opstreelabs.in",
    "rabbitmqclusters.rabbitmq.com", "deployments", "statefulsets", "pods", "persistentvolumeclaims",
))
FORBIDDEN = "platform-data"


def get(*args):
    return json.loads(subprocess.check_output(["kubectl", "get", *args, "-o", "json"], text=True))


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def scope_check():
    assert get("ns", "kube-system")["metadata"]["uid"] == CLUSTER_UID
    for obj in get("applications.argoproj.io,appprojects.argoproj.io", "-A")["items"]:
        spec = obj["spec"]
        assert FORBIDDEN not in obj["metadata"]["name"] and FORBIDDEN != spec.get("project")
        destinations = spec.get("destinations", [])
        if spec.get("destination"):
            destinations.append(spec["destination"])
        assert not NAMESPACES.intersection(dest["namespace"] for dest in destinations)
        urls = spec.get("sourceRepos", []) + [s.get("repoURL", "") for s in spec.get("sources", [])]
        if spec.get("source"):
            urls.append(spec["source"].get("repoURL", ""))
        assert all("root/platform-data" not in url for url in urls)


def main():
    scope_check()
    snapshot = {}
    for obj in get(KINDS, "-A")["items"]:
        kind = obj["kind"]
        meta = obj["metadata"]
        status = obj["status"]
        namespace = meta["namespace"]
        if namespace not in NAMESPACES or kind == "Pod" and status["phase"] in {"Succeeded", "Failed"}:
            continue
        key = f'{kind}:{namespace}/{meta["name"]}'
        entry = {"uid": meta["uid"], "specSHA256": fingerprint(obj["spec"])}
        if kind == "Pod":
            assert any(c["type"] == "Ready" and c["status"] == "True" for c in status["conditions"]), key
            entry["restarts"] = {c["name"]: c["restartCount"] for c in status["containerStatuses"]}
        elif kind == "PersistentVolumeClaim":
            volume = get("pv", obj["spec"]["volumeName"])
            assert status["phase"] == "Bound" and volume["spec"]["claimRef"]["uid"] == meta["uid"], key
            entry["pvUid"] = volume["metadata"]["uid"]
        elif kind in {"Deployment", "StatefulSet"}:
            assert status.get("readyReplicas") == obj["spec"]["replicas"], key
        snapshot[key] = entry
    print(json.dumps(snapshot, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
