#!/usr/bin/env python3
"""Render the scoped Baseline GitOps repository and admin bootstrap definitions."""

import argparse
import json
from pathlib import Path

SERVER = "https://kubernetes.default.svc"
REPO = "https://gitlab.svc.internal.egon.top/root/baseline-gitops.git"
HARBOR = "harbor.k8s.internal.egon.top"
ENVIRONMENTS = ("test", "prod")


def resource(api_version, kind, name, namespace=None, **body):
    metadata = {"name": name}
    if namespace:
        metadata["namespace"] = namespace
    return {"apiVersion": api_version, "kind": kind, "metadata": metadata, **body}


def argo(kind, name, spec):
    return resource("argoproj.io/v1alpha1", kind, name, "argocd", spec=spec)


def project(name, sources, namespaces, kinds):
    return argo("AppProject", name, {
        "sourceRepos": sources,
        "destinations": [{"server": SERVER, "namespace": namespace} for namespace in namespaces],
        "namespaceResourceWhitelist": [{"group": group, "kind": kind} for group, kind in kinds],
        "clusterResourceWhitelist": [],
    })


def application(name, project_name, namespace, path, automatic=False):
    sync = {"syncOptions": ["FailOnSharedResource=true"]}
    if automatic:
        sync["automated"] = {"prune": False, "selfHeal": False}
    return argo("Application", name, {
        "project": project_name,
        "source": {"repoURL": REPO, "targetRevision": "main", "path": path},
        "destination": {"server": SERVER, "namespace": namespace},
        "syncPolicy": sync,
    })


def namespace(name, env):
    obj = resource("v1", "Namespace", name)
    obj["metadata"]["labels"] = {
        "workload.egon.top/environment": env,
        "pod-security.kubernetes.io/enforce": "restricted",
        "pod-security.kubernetes.io/warn": "restricted",
        "pod-security.kubernetes.io/audit": "restricted",
    }
    return obj


def network_policy(name, ns, selector, directions):
    return resource("networking.k8s.io/v1", "NetworkPolicy", name, ns, spec={
        "podSelector": selector,
        "policyTypes": [field.capitalize() for field in directions],
        **directions,
    })


def peer(namespace_name, labels=None, expressions=None):
    obj = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": namespace_name}}}
    if labels or expressions:
        obj["podSelector"] = {}
        if labels:
            obj["podSelector"]["matchLabels"] = labels
        if expressions:
            obj["podSelector"]["matchExpressions"] = expressions
    return obj


def environment_base(env):
    ns = f"baseline-{env}"
    data_ns = f"data-{env}"
    pg = "pg-test" if env == "test" else "pg-app"
    redis = f"redis-{env}"
    rabbit = f"rabbitmq-{env}"
    quota = resource("v1", "ResourceQuota", "baseline", ns, spec={"hard": {
        "pods": "12", "requests.cpu": "3", "limits.cpu": "8",
        "requests.memory": "4Gi", "limits.memory": "7Gi",
        "requests.ephemeral-storage": "4Gi", "limits.ephemeral-storage": "8Gi",
        "persistentvolumeclaims": "0",
    }})
    limits = resource("v1", "LimitRange", "baseline", ns, spec={"limits": [{
        "type": "Container", "defaultRequest": {
            "cpu": "50m", "memory": "64Mi", "ephemeral-storage": "64Mi",
        }, "default": {"cpu": "1", "memory": "512Mi", "ephemeral-storage": "256Mi"},
    }]})
    dns = network_policy("allow-dns", ns, {}, {"egress": [{
        "to": [peer("kube-system", {"k8s-app": "kube-dns"})],
        "ports": [{"protocol": proto, "port": 53} for proto in ("UDP", "TCP")],
    }]})
    matches = (("/api", "baseline-java"), ("/", "baseline-spa"))
    route_spec = {
        "parentRefs": [{"name": "internal", "namespace": "cnpl-0801", "sectionName": f"{ns}-https"}],
        "hostnames": [f"{ns}.k8s.internal.egon.top"],
    }

    def rule(prefix, backends):
        return {"matches": [{"path": {"type": "PathPrefix", "value": prefix}}], "backendRefs": backends}

    if env == "test":
        rules = [rule(prefix, [{"name": name, "port": 8080}]) for prefix, name in matches]
        routes = [resource("gateway.networking.k8s.io/v1", "HTTPRoute", "baseline", ns,
                           spec={**route_spec, "rules": rules})]
    else:
        routes = [
            resource("gateway.networking.k8s.io/v1", "HTTPRoute", name, ns, spec={
                **route_spec, "rules": [rule(prefix, [
                    {"name": f"{name}-stable", "port": 8080, "weight": 100},
                    {"name": f"{name}-canary", "port": 8080, "weight": 0},
                ])],
            })
            for prefix, name in matches
        ]
    ingress = [resource("cilium.io/v2", "CiliumNetworkPolicy", f"gateway-{component}", ns, spec={
        "endpointSelector": {"matchLabels": {"app.kubernetes.io/name": f"baseline-{component}"}},
        "ingress": [{"fromEntities": ["ingress"], "toPorts": [{
            "ports": [{"port": "8080", "protocol": "TCP"}],
        }]}],
    }) for component in ("java", "spa")]
    endpoints = [
        (pg, peer(data_ns, {"cnpg.io/cluster": pg}), 5432),
        (redis, peer(data_ns, {"redis_setup_type": "cluster"}, [{
            "key": "app", "operator": "In", "values": [f"{redis}-leader", f"{redis}-follower"],
        }]), 6379),
        (rabbit, peer(data_ns, {"app.kubernetes.io/component": "rabbitmq",
                               "app.kubernetes.io/name": rabbit}), 5671),
    ]
    egress = [network_policy(f"allow-{name}", ns, {
        "matchLabels": {f"access.platform-data.egon.top/{name}": "true"},
    }, {"egress": [{"to": [endpoint], "ports": [{"protocol": "TCP", "port": port}]}]})
        for name, endpoint, port in endpoints]
    return [quota, limits, network_policy("default-deny", ns, {}, {"ingress": [], "egress": []}),
            dns, *ingress, *egress, *routes]


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("bootstrap", type=Path)
    args = parser.parse_args()
    root = args.repository
    bootstrap = args.bootstrap
    namespaces = [f"baseline-{env}" for env in ENVIRONMENTS]
    write(bootstrap / "baseline-project.json", project("baseline", [
        REPO, *[f"oci://{HARBOR}/baseline-{component}/charts/baseline-{component}" for component in ("java", "spa")],
    ], namespaces, [
        ("", "ConfigMap"), ("", "LimitRange"), ("", "Pod"), ("", "ResourceQuota"), ("", "Service"),
        ("apps", "Deployment"), ("apps", "ReplicaSet"), ("batch", "Job"), ("networking.k8s.io", "NetworkPolicy"),
        ("cilium.io", "CiliumNetworkPolicy"), ("gateway.networking.k8s.io", "HTTPRoute"),
        ("policy", "PodDisruptionBudget"), ("argoproj.io", "Rollout"),
    ]))
    write(bootstrap / "baseline-control-project.json", project(
        "baseline-control", [REPO], ["argocd"], [("argoproj.io", "Application")],
    ))
    write(bootstrap / "baseline-control.json", application(
        "baseline-control", "baseline-control", "argocd", "apps", automatic=True,
    ))
    control = json.loads((bootstrap / "baseline-control.json").read_text())
    control["spec"]["source"]["directory"] = {"recurse": True}
    control["spec"]["ignoreDifferences"] = [{
        "group": "argoproj.io", "kind": "Application", "namespace": "argocd",
        "name": f"baseline-{component}-prod",
        "jqPathExpressions": ['.spec.ignoreDifferences[]? | select(.group == "") | .group'],
    } for component in ("java", "spa")]
    write(bootstrap / "baseline-control.json", control)
    for env in ENVIRONMENTS:
        ns = f"baseline-{env}"
        write(bootstrap / f"{ns}-namespace.json", namespace(ns, env))
        for obj in environment_base(env):
            write(root / "base" / env / f'{obj["kind"].lower()}-{obj["metadata"]["name"]}.json', obj)
        base_app = application(f"{ns}-base", "baseline", ns, f"base/{env}", automatic=True)
        if env == "prod":
            old_route = root / "base" / env / "httproute-baseline.json"
            old_route.unlink(missing_ok=True)
            base_app["spec"]["ignoreDifferences"] = [{
                "group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "namespace": ns,
                "name": f"baseline-{component}", "jsonPointers": [
                    "/spec/rules/0/backendRefs/0/weight", "/spec/rules/0/backendRefs/1/weight",
                    "/metadata/labels/rollouts.argoproj.io~1gatewayapi-canary",
                ],
            } for component in ("java", "spa")]
            base_app["spec"]["syncPolicy"]["syncOptions"].append("RespectIgnoreDifferences=true")
        write(root / "apps" / env / "base.json", base_app)
        pg = "pg-test" if env == "test" else "pg-app"
        write(root / "values" / env / "java.json", {
            "replicaCount": 2, "imagePullSecret": "baseline-pull",
            "banner": f"Baseline Java {env}",
            "dataNamespace": f"data-{env}", "pgInstance": pg,
            "redisInstance": f"redis-{env}", "rabbitInstance": f"rabbitmq-{env}",
            "rabbitVhost": f"app-{env}", "migration": {"fail": False},
            "rollout": {"enabled": env == "prod"},
        })
        write(root / "values" / env / "spa.json", {
            "replicaCount": 2, "imagePullSecret": "baseline-pull", "apiBase": "/api",
            "rollout": {"enabled": env == "prod"},
        })
        releases = root / "releases" / env
        releases.mkdir(parents=True, exist_ok=True)
        (releases / ".gitkeep").touch()


if __name__ == "__main__":
    main()
