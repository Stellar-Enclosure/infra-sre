#!/usr/bin/env python3
"""Check the release boundary and write executable config samples for the pinned tools."""

import argparse
import re
from pathlib import Path

import yaml


PREFIX = "harbor.k8s.internal.egon.top/stage12-observability/"
ROLE = "observability.egon.top/component"
NODES = {"infra01", "infra02", "worker01", "worker02"}
ALERTMANAGER_NODES = {"worker01", "worker02"}
SERVICES = {"prometheus": 9090, "alertmanager": 9093, "kube-state-metrics": 8080}


def require(condition, description):
    if not condition:
        raise SystemExit(f"Chart render validation failed: {description}")


def workload_images(workloads):
    seen_roles = set()
    for workload in workloads:
        template = workload["spec"]["template"]
        role = template["metadata"]["labels"][ROLE]
        seen_roles.add(role)
        pod = template["spec"]
        require(not pod.get("hostNetwork") and not pod.get("hostPID") and not pod.get("hostIPC"), f"{role} shares a host namespace")
        require(not pod.get("tolerations"), f"{role} has unexpected taint tolerations")
        terms = pod["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"]
        allowed_nodes = ALERTMANAGER_NODES if role == "alertmanager" else NODES
        require(all(any(
            selector["key"] == "kubernetes.io/hostname" and selector["operator"] == "In" and set(selector["values"]) == allowed_nodes
            for selector in term.get("matchExpressions", [])
        ) for term in terms), f"{role} placement")
        security = pod.get("securityContext", {})
        require(security.get("runAsNonRoot") and security.get("seccompProfile", {}).get("type") == "RuntimeDefault", f"{role} pod security context")
        require({"name": "stage12-harbor-pull"} in pod.get("imagePullSecrets", []), f"{role} image pull identity")
        for container in [*pod["containers"], *pod.get("initContainers", [])]:
            require(container.get("securityContext", {}).get("allowPrivilegeEscalation") is False, f"{role} privilege escalation")
            require("ALL" in container.get("securityContext", {}).get("capabilities", {}).get("drop", []), f"{role} capability policy")
            for key in ("limits", "requests"):
                require(set(container.get("resources", {}).get(key, {})) >= {"cpu", "memory"}, f"{role} {key}")
            image = container["image"]
            require(re.fullmatch(fr"{re.escape(PREFIX)}[a-z0-9-]+(?::[A-Za-z0-9.\-]+)?@sha256:[0-9a-f]{{64}}", image), f"{role} image lock")
            yield image
    require(seen_roles == SERVICES.keys(), f"workload roles {seen_roles}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--allow-legacy-rules", action="store_true",
                        help="validate a recorded rollback revision while preserving workload security gates")
    args = parser.parse_args()
    docs = [item for item in yaml.safe_load_all(args.manifest.read_text()) if item is not None]
    by_id = {(doc["kind"], doc["metadata"]["name"]): doc for doc in docs}
    require(len(by_id) == len(docs), "duplicate resources")
    kinds = {"ConfigMap", "Service", "Deployment", "StatefulSet", "ServiceAccount", "ClusterRole", "ClusterRoleBinding"}
    for doc in docs:
        kind = doc["kind"]
        namespace = doc["metadata"].get("namespace", "observability")
        require(kind in kinds and namespace == "observability", f"unexpected resource {kind}/{doc['metadata']['name']}")
        if kind == "ClusterRole":
            for rule in doc["rules"]:
                require(set(rule["verbs"]) <= {"get", "list", "watch"}, "metric collection RBAC must be read-only")
                require(not set(rule.get("resources", [])) & {"*", "secrets", "configmaps"}, "metric collection RBAC must exclude credentials")
    images = list(workload_images(doc for doc in docs if doc["kind"] in {"Deployment", "StatefulSet"}))
    for name, port in SERVICES.items():
        service = by_id["Service", name]["spec"]
        require(service["type"] == "ClusterIP" and any(item["port"] == port for item in service["ports"]), f"{name} Service")
    prometheus = by_id["Deployment", "prometheus"]["spec"]
    am = by_id["StatefulSet", "alertmanager"]["spec"]
    require(prometheus["strategy"]["type"] == "Recreate", "Prometheus RBD must have a single writer")
    require(any(vol.get("persistentVolumeClaim", {}).get("claimName") == "stage12-prometheus-data" for vol in prometheus["template"]["spec"]["volumes"]), "Prometheus PVC")
    require(am["replicas"] == 1, "Alertmanager must have a single replica")
    claim = am["volumeClaimTemplates"][0]["spec"]
    require(claim["storageClassName"] == "ceph-rbd" and claim["resources"]["requests"]["storage"] == "1Gi", "Alertmanager PVC")
    config = by_id["ConfigMap", "prometheus"]["data"]
    require(not yaml.safe_load(config["prometheus.yml"]).get("scrape_configs"), "Prometheus enabled local scrape jobs")
    rules = yaml.safe_load(config["alerting_rules.yml"])
    groups = {group["name"] for group in rules["groups"]}
    required_groups = {"cnpl.stage12.data", "cnpl.stage13.recovery"}
    if not args.allow_legacy_rules:
        required_groups.update({"cnpl.stage12.recording", "cnpl.stage12.collection"})
    require(required_groups <= groups, "Stage 12 and Stage 13 rule sources must be rendered together")
    for group in rules["groups"]:
        for rule in group["rules"]:
            if "alert" in rule and not args.allow_legacy_rules:
                require({"cluster", "env", "component", "severity"} <= rule["labels"].keys(),
                        f"{rule['alert']} routing labels")
                require({"summary", "description", "value", "dashboard_url", "runbook_url"} <= rule["annotations"].keys(),
                        f"{rule['alert']} actionable annotations")
    alertmanager = by_id["ConfigMap", "alertmanager"]["data"]
    for receiver in yaml.safe_load(alertmanager["alertmanager.yml"])["receivers"]:
        for telegram in receiver.get("telegram_configs", []):
            require(not {"chat_id", "bot_token"} & set(telegram), "inline Telegram credential")
            require(telegram.get("chat_id_file") == "/etc/telegram/chat_id" and telegram.get("bot_token_file") == "/etc/telegram/bot_token", "Telegram Secret mount")
    samples = {
        "alerting_rules.yml": config["alerting_rules.yml"],
        "prometheus.yml": config["prometheus.yml"].replace("/etc/config/", str(args.output.resolve()) + "/"),
        "alertmanager.yml": alertmanager["alertmanager.yml"].replace("/etc/alertmanager/", str(args.output.resolve()) + "/"),
        "stage12.tmpl": alertmanager["stage12.tmpl"],
        "images": "\n".join(images) + "\n",
    }
    for name, content in samples.items():
        (args.output / name).write_text(content)
    print("Chart render: locked images, three scoped workloads, persistent single writers, no local scrapes or inline Telegram credentials")


if __name__ == "__main__":
    main()
