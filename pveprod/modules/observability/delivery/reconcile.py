#!/usr/bin/env python3
"""Apply stage-12 AnalysisTemplate, HPA/PDB and self-heal through Baseline GitOps."""

import argparse
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import yaml


HERE = Path(__file__).resolve().parent
RELEASE_ADMIN = HERE.parents[1] / "delivery/gitops/release-admin.py"
KINDS = {"analysis": (("argoproj.io", "AnalysisTemplate"),),
         "autoscale": (("autoscaling", "HorizontalPodAutoscaler"), ("policy", "PodDisruptionBudget")),
         "self-heal": ()}
COMPONENTS = ("java", "spa")
RESOURCE_FILES = [f"{environment}/{name}.json" for environment in ("test", "prod")
                  for name in ("base", *COMPONENTS)]


def kube(*args):
    return subprocess.check_output(["kubectl", "--request-timeout=20s", *args], text=True)


def apply_patch(resource, name, namespace, operations):
    args = ("-n", namespace, "patch", resource, name, "--type=json", "-p", json.dumps(operations))
    kube(*args, "--dry-run=server", "-o", "name")
    return kube(*args, "-o", "name").strip()


def allow_project_kinds(kinds):
    project = json.loads(kube("-n", "argocd", "get", "appproject", "baseline", "-o", "json"))
    spec = project["spec"]
    if {d["namespace"] for d in spec["destinations"]} != {"baseline-test", "baseline-prod"}:
        raise SystemExit("Baseline AppProject destination scope changed")
    whitelist = {(g.get("group", ""), g["kind"]) for g in spec["namespaceResourceWhitelist"]}
    ops = [{"op": "test", "path": "/metadata/resourceVersion", "value": project["metadata"]["resourceVersion"]}]
    ops += [{"op": "add", "path": "/spec/namespaceResourceWhitelist/-", "value": {"group": group, "kind": kind}}
            for group, kind in kinds if (group, kind) not in whitelist]
    if len(ops) > 1:
        print(apply_patch("appproject", "baseline", "argocd", ops))


def autoscaling_objects():
    for component in COMPONENTS:
        name = f"baseline-{component}"
        meta = {"name": name, "namespace": "baseline-prod"}
        yield f"base/prod/pdb-{name}.json", {"apiVersion": "policy/v1", "kind": "PodDisruptionBudget",
            "metadata": meta, "spec": {"minAvailable": 1, "selector": {"matchLabels": {"app.kubernetes.io/name": name}}}}
        yield f"base/prod/hpa-{name}.json", {"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler",
            "metadata": meta, "spec": {"scaleTargetRef": {"apiVersion": "argoproj.io/v1alpha1", "kind": "Rollout", "name": name},
                "minReplicas": 2, "maxReplicas": 5, "metrics": [{"type": "Resource", "resource": {"name": "cpu",
                    "target": {"type": "Utilization", "averageUtilization": 65}}}],
                "behavior": {"scaleDown": {"stabilizationWindowSeconds": 120,
                    "policies": [{"type": "Pods", "value": 1, "periodSeconds": 45}]}}}}


def overlay(applications, self_heal):
    patches = []
    for app in applications:
        name = app["metadata"]["name"]
        spec = app["spec"]
        operations = []
        if self_heal:
            if spec["syncPolicy"]["automated"].get("prune") is not False:
                raise SystemExit(f"Prune must stay disabled for {name}")
            operations.append({"op": "add", "path": "/spec/syncPolicy/automated/selfHeal", "value": True})
        for component in COMPONENTS:
            target = f"baseline-{component}"
            if name == target + "-prod":
                rollout = {"group": "argoproj.io", "kind": "Rollout", "namespace": "baseline-prod", "name": target}
                entries = [{**rollout, "jsonPointers": ["/spec/replicas"]}]
                if component == "java":
                    entries.append({**rollout, "jqPathExpressions": [
                        ".spec.strategy.canary.dynamicStableScale | select(. == false)",
                    ]})
                if spec.get("ignoreDifferences"):
                    operations.extend({"op": "add", "path": "/spec/ignoreDifferences/-", "value": entry} for entry in entries)
                else:
                    operations.append({"op": "add", "path": "/spec/ignoreDifferences", "value": entries})
                if "RespectIgnoreDifferences=true" not in spec["syncPolicy"]["syncOptions"]:
                    operations.append({"op": "add", "path": "/spec/syncPolicy/syncOptions/-",
                                       "value": "RespectIgnoreDifferences=true"})
        if operations:
            patches.append({"target": {"group": "argoproj.io", "kind": "Application", "name": name},
                            "patch": json.dumps(operations)})
    return {"apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization",
            "resources": RESOURCE_FILES, "patches": patches}


def activate_kustomize():
    app = json.loads(kube("-n", "argocd", "get", "application", "baseline-control", "-o", "json"))
    source = app["spec"]["source"]
    if source["repoURL"] != "https://gitlab.svc.internal.egon.top/root/baseline-gitops.git" or source["path"] != "apps":
        raise SystemExit("Unexpected Baseline control Application source")
    if "kustomize" in source or "directory" not in source:
        return
    if app["spec"]["destination"]["namespace"] != "argocd":
        raise SystemExit("Unexpected Baseline control destination")
    ops = [{"op": "test", "path": "/spec/source", "value": source},
           {"op": "remove", "path": "/spec/source/directory"},
           {"op": "add", "path": "/spec/source/kustomize", "value": {"namespace": "argocd"}}]
    print(apply_patch("application", "baseline-control", "argocd", ops))


def prod_route_defaults(stage11, root, token):
    for component in COMPONENTS:
        name = f"baseline-{component}"
        path = f"base/prod/httproute-{name}.json"
        route = stage11["get_file"](root, token, path)
        if route["kind"] != "HTTPRoute" or (route["metadata"]["name"], route["metadata"]["namespace"]) != (name, "baseline-prod"):
            raise SystemExit("Unexpected production route")
        for parent in route["spec"]["parentRefs"]:
            parent.setdefault("group", "gateway.networking.k8s.io")
            parent.setdefault("kind", "Gateway")
        for rule in route["spec"]["rules"]:
            for backend in rule["backendRefs"]:
                if backend["name"] not in {f"{name}-stable", f"{name}-canary"}:
                    raise SystemExit("Unexpected production Demo backend")
                backend.setdefault("group", "")
                backend.setdefault("kind", "Service")
        yield path, route


def load_release_admin():
    # run_path does not add the script's parent for the sibling control import.
    sys.path.insert(0, str(RELEASE_ADMIN.parent))
    try:
        return runpy.run_path(str(RELEASE_ADMIN))
    finally:
        sys.path.pop(0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=KINDS)
    parser.add_argument("branch", help="new reviewed GitOps branch")
    args = parser.parse_args()
    os.environ["KUBECONFIG"] = str(Path.home() / ".kube/pveprod-07-04.conf")
    if os.uname().nodename.split(".")[0] != "admin":
        raise SystemExit("Run on the registered admin VM")
    if kube("get", "namespace", "kube-system", "-o", "jsonpath={.metadata.uid}") != "d0273516-a649-4372-8292-01e7b69f9b79":
        raise SystemExit("Unexpected cluster")
    stage11 = load_release_admin()
    auth = json.loads(stage11["read_controlled"]("pveprod11-gitlab.json"))["baseline-gitops"]
    root, token = f'/projects/{auth["id"]}', auth["operator"]["token"]
    if auth["url"] != "https://gitlab.svc.internal.egon.top/root/baseline-gitops.git":
        raise SystemExit("Unexpected GitOps project")
    if args.operation == "analysis":
        path = "values/prod/java.json"
        values = stage11["get_file"](root, token, path)
        values["rollout"]["analysis"] = {"enabled": True}
        desired = {
            "base/prod/analysistemplate-baseline-java-prometheus.json": yaml.safe_load((HERE / "analysis.yaml").read_text()),
            path: values,
        }
    else:
        applications = [stage11["get_file"](root, token, f"apps/{path}") for path in RESOURCE_FILES]
        wanted = {f"baseline-{env}-{kind}" if kind == "base" else f"baseline-{kind}-{env}"
                  for env in ("test", "prod") for kind in ("base", *COMPONENTS)}
        if {app["metadata"]["name"] for app in applications} != wanted:
            raise SystemExit("Baseline application inventory changed")
        desired = {"apps/kustomization.yaml": overlay(applications, args.operation == "self-heal")}
        if args.operation == "autoscale":
            desired.update(autoscaling_objects())
        else:
            desired.update(prod_route_defaults(stage11, root, token))
    allow_project_kinds(KINDS[args.operation])
    actions = []
    for path, obj in desired.items():
        if stage11["get_file"](root, token, path, missing=True) != obj:
            actions.append(stage11["file_change"](root, token, path, obj))
    if args.operation != "analysis":
        activate_kustomize()
    if actions:
        stage11["change"](root, token, args.branch, f"Stage 12 Baseline {args.operation}", actions)


if __name__ == "__main__":
    main()
