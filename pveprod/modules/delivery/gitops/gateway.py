#!/usr/bin/env python3
"""Add only the Baseline HTTPS listeners to the existing Cilium Gateway."""

import json
from control import CLUSTER_UID, kubectl

VIP = "172.22.92.201"
TLS_SECRET = "stage11-baseline-tls"
BASE = ("-n", "cnpl-0801")


def listener(environment):
    namespace = f"baseline-{environment}"
    return {
        "name": f"{namespace}-https", "hostname": f"{namespace}.k8s.internal.egon.top",
        "protocol": "HTTPS", "port": 443,
        "tls": {"mode": "Terminate", "certificateRefs": [{"name": TLS_SECRET, "group": "", "kind": "Secret"}]},
        "allowedRoutes": {
            "kinds": [{"group": "gateway.networking.k8s.io", "kind": "HTTPRoute"}],
            "namespaces": {"from": "Selector", "selector": {"matchLabels": {
                "kubernetes.io/metadata.name": namespace,
            }}},
        },
    }


def main():
    if kubectl("get", "ns", "kube-system", "-o", "jsonpath={.metadata.uid}") != CLUSTER_UID:
        raise SystemExit("Wrong cluster")
    gateway = json.loads(kubectl(*BASE, "get", "gateway", "internal", "-o", "json"))
    if gateway["spec"]["gatewayClassName"] != "cnpl-internal":
        raise SystemExit("Wrong Gateway class")
    if [address["value"] for address in gateway["status"]["addresses"]] != [VIP]:
        raise SystemExit("Wrong Gateway VIP")
    kubectl(*BASE, "get", "secret", TLS_SECRET, "-o", "name")
    previous = gateway["spec"]["listeners"]
    existing = {entry["name"]: entry for entry in previous}
    new = []
    for target in map(listener, ("test", "prod")):
        name = target["name"]
        if name in existing:
            if target != existing[name]:
                raise RuntimeError(f"Conflicting Gateway listener {name}")
        else:
            new.append({"op": "add", "path": "/spec/listeners/-", "value": target})
    if not new:
        print("Both Baseline listeners already present")
        return
    uid = gateway["metadata"]["resourceVersion"]
    patch = [{"op": "test", "path": "/metadata/resourceVersion", "value": uid}, *new]
    for dry_run in (["--dry-run=server"], []):
        result = kubectl(*BASE, "patch", "gateway", "internal", "--type=json", *dry_run,
                         "-p", json.dumps(patch), "-o", "json")
        if json.loads(result)["spec"]["listeners"][:len(previous)] != previous:
            raise RuntimeError("Existing listeners changed")
    print(f"Added {', '.join(entry['value']['name'] for entry in new)} to {VIP}")


if __name__ == "__main__":
    main()
