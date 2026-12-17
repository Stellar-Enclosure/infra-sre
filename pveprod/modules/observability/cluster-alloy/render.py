#!/usr/bin/env python3
"""Render stage 12 Alloy configuration and narrowly scoped collection policies."""

import argparse
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from stellar_policy import MANAGEMENT_LABEL, STELLAR_NAMESPACES, stellar_policies

HERE = Path(__file__).resolve().parent
NS = "observability"
NODE_NS = "observability-node"
COMPONENT = "observability.egon.top/component"
OWNER_LABEL = "app.kubernetes.io/part-of"
OWNER = "pveprod-stage12"
NODE_OWNER = "pveprod-stage12-node"
REGISTRY = "harbor.k8s.internal.egon.top/stage12-observability"
ALL_NODES = dict(zip(
    ("cp01", "cp02", "cp03", "infra01", "infra02", "storage01", "storage02", "storage03", "worker01", "worker02"),
    map(lambda suffix: f"172.22.92.{suffix}", range(101, 111)),
))
INFRAS = ("infra01", "infra02")
TOKEN = "/var/run/secrets/kubernetes.io/serviceaccount/token"


@dataclass(frozen=True)
class Target:
    name: str
    namespace: str
    labels: dict
    port: int
    job: str
    path: str = "/metrics"
    tls_name: str | None = None
    host_port: bool = False
    params: dict | None = None
    token: bool = False


TARGETS = (
    Target("coredns", "kube-system", {"k8s-app": "kube-dns"}, 9153, "coredns"),
    Target("cilium_operator", "kube-system", {"app.kubernetes.io/name": "cilium-operator"}, 9963, "cilium", host_port=True),
    Target("npd", NODE_NS, {COMPONENT: "node-problem-detector"}, 20257, "node-problem-detector"),
    Target("argocd_controller", "argocd", {"app.kubernetes.io/name": "argocd-application-controller"}, 8082, "argocd"),
    Target("argocd_server", "argocd", {"app.kubernetes.io/name": "argocd-server"}, 8083, "argocd"),
    Target("argocd_repo", "argocd", {"app.kubernetes.io/name": "argocd-repo-server"}, 8084, "argocd"),
    Target("rollouts", "argo-rollouts", {"app.kubernetes.io/name": "argo-rollouts"}, 8090, "argo-rollouts"),
    Target("runner_release", "ci-runner", {"app": "stage11-release"}, 9252, "gitlab-runner"),
    Target("runner_smoke", "ci-runner", {"app": "stage11-unprotected-smoke"}, 9252, "gitlab-runner"),
    *(
        Target(f"java_{env}", f"baseline-{env}", {"app.kubernetes.io/name": "baseline-java",
            "app.kubernetes.io/component": "api"}, 8081, "baseline-java", "/actuator/prometheus")
        for env in ("test", "prod")
    ),
    *(
        Target(f"cnpg_{name.replace('-', '_')}", f"data-{env}", {"cnpg.io/cluster": name,
            "cnpg.io/podRole": "instance"}, 9187, "cnpg")
        for name, env in (("pg-test", "test"), ("pg-app", "prod"), ("pg-platform", "prod"))
    ),
    *(
        Target(f"rabbitmq_{env}{suffix}", f"data-{env}", {"app.kubernetes.io/name": f"rabbitmq-{env}",
            "app.kubernetes.io/component": "rabbitmq"}, 15691, "rabbitmq", path,
            f"rabbitmq-{env}.data-{env}.svc.cluster.local",
            params={**params, "vhost": [f"app-{env}"]} if params else None)
        for env in ("test", "prod")
        for suffix, path, params in (
            ("", "/metrics", None),
            ("_detailed", "/metrics/detailed", {"family": [
                "queue_coarse_metrics", "ra_metrics", "queue_delivery_metrics", "queue_consumer_count",
            ]}),
        )
    ),
)

PLATFORM_TARGETS = (
    Target("cilium_agent", "kube-system", {"app.kubernetes.io/name": "cilium-agent"}, 9962, "cilium", host_port=True),
    Target("hubble", "kube-system", {"app.kubernetes.io/name": "cilium-agent"}, 9965, "hubble", host_port=True),
    Target("cilium_envoy", "kube-system", {"app.kubernetes.io/name": "cilium-agent"}, 9964,
           "cilium-envoy", host_port=True),
    Target("metallb_controller", "metallb-system",
           {"app.kubernetes.io/name": "metallb", "app.kubernetes.io/component": "controller"}, 9120,
           "metallb-controller", tls_name="stage12-metallb-controller.svc.internal.egon.top", token=True),
    Target("metallb_speaker", "metallb-system",
           {"app.kubernetes.io/name": "metallb", "app.kubernetes.io/component": "speaker"}, 9120,
           "metallb-speaker", host_port=True, token=True),
)
CEPH_MGR_NODES = ("storage01", "storage02")
CEPH_EXPORTER_NODES = ("storage01", "storage02", "storage03")
PG_CLUSTERS = (("data-test", "pg-test"), ("data-prod", "pg-app"), ("data-prod", "pg-platform"))


def quote(value):
    return json.dumps(value, ensure_ascii=False)


def label(name):
    return "".join(char if char.isalnum() or char == "_" else "_" for char in name)


def line_rule(source, field, regex=None, action=None, replacement=None):
    fields = [f'source_labels = {quote(source)}'] if source else []
    if field:
        fields.append(f'target_label = {quote(field)}')
    if regex:
        fields.append(f'regex = {quote(regex)}')
    if action:
        fields.append(f'action = {quote(action)}')
    if replacement:
        fields.append(f'replacement = {quote(replacement)}')
    return "  rule {\n    " + "\n    ".join(fields) + "\n  }"


def scrape(name, job, targets, path="/metrics", ca=None, server_name=None, token=False, params=None,
           relay=False, receiver="prometheus.remote_write.prometheus.receiver", interval="30s", sample_limit=12000):
    fields = [
        f'  targets         = {targets}', f'  job_name        = {quote(job)}',
        f'  metrics_path    = {quote(path)}', f'  scrape_interval = {quote(interval)}', '  scrape_timeout  = "8s"',
        f'  sample_limit    = {sample_limit}', '  scrape_protocols = ["OpenMetricsText1.0.0", "PrometheusText0.0.4"]',
        f'  forward_to      = [{receiver}]',
    ]
    if ca:
        fields.extend(['  scheme = "https"', '  tls_config {', f'    ca_file = {quote(ca)}'])
        if server_name:
            fields.append(f'    server_name = {quote(server_name)}')
        if relay:
            fields.extend(['    cert_file = "/var/run/cnpl/relay/tls.crt"',
                           '    key_file = "/var/run/cnpl/relay/tls.key"'])
        fields.append('  }')
    if relay:
        fields.append('  follow_redirects = false')
    if token:
        fields.append(f'  bearer_token_file = {quote(TOKEN)}')
    if params:
        rendered = ", ".join(f'{quote(key)} = {quote(value)}' for key, value in params.items())
        fields.append(f'  params = {{{rendered}}}')
    return f'prometheus.scrape "{name}" {{\n' + "\n".join(fields) + "\n}\n"


def static_targets(*targets):
    return "[" + ", ".join(
        "{" + ", ".join(f'{quote(key)} = {quote(value)}' for key, value in target.items()) + "}"
        for target in targets
    ) + "]"


def postgres_config():
    sections = ["// PostgreSQL DSNs set native read-only and statement-timeout startup parameters."]
    for namespace, cluster in PG_CLUSTERS:
        name = label(cluster)
        sections.append(f'''
local.file "{name}" {{
  filename  = "/var/run/cnpl/pg/{cluster}"
  is_secret = true
}}

prometheus.exporter.postgres "{name}" {{
  data_source_names          = [local.file.{name}.content]
  disable_default_metrics    = true
  disable_settings_metrics   = true
  custom_queries_config_path = "/etc/alloy-pg/pg-queries.yaml"
}}

discovery.relabel "{name}_sql" {{
  targets = prometheus.exporter.postgres.{name}.targets

  rule {{
    target_label = "namespace"
    replacement  = "{namespace}"
  }}
  rule {{
    target_label = "cnpg_cluster"
    replacement  = "{cluster}"
  }}
  rule {{
    target_label = "job"
    replacement  = "cnpg-pgsql"
  }}
}}
'''.strip())
    targets = "array.concat(" + ", ".join(f"discovery.relabel.{label(cluster)}_sql.output"
                                         for _, cluster in PG_CLUSTERS) + ")"
    sections.append(scrape("cnpg_sql", "cnpg-pgsql", targets, interval="60s").strip())
    return "\n\n".join(sections)


def velero_metrics_config():
    targets = (
        ("velero", "velero", 8085),
        ("velero-retention", "stage13-velero-retention", 8080),
    )
    return "\n".join(scrape(label(job), job, static_targets({
        "__address__": f"{service}.velero.svc.cluster.local:{port}", "namespace": "velero",
    }), sample_limit=3000) for job, service, port in targets)


def stellar_workload_config():
    job = "stellar-enclosure-test"
    discovery = f'''discovery.kubernetes "stellar_pods" {{
  role = "pod"

  namespaces {{
    names = {quote(list(STELLAR_NAMESPACES))}
  }}

  selectors {{
    role  = "pod"
    label = "{MANAGEMENT_LABEL}=9090"
  }}
}}'''
    rules = [
        line_rule(["__meta_kubernetes_pod_phase"], None, "Running", "keep"),
        line_rule(["__meta_kubernetes_pod_container_port_number"], None, "9090", "keep"),
    ]
    for source, dest in (
        ("namespace", "namespace"), ("pod_name", "pod"), ("pod_node_name", "node"),
        ("pod_label_app_kubernetes_io_name", "app"),
    ):
        rules.append(line_rule([f"__meta_kubernetes_{source}"], dest))
    rules.append(line_rule([], None, "__meta_.+", "labeldrop"))
    actuator = ('discovery.relabel "stellar_actuator" {\n  targets = discovery.kubernetes.stellar_pods.targets\n\n'
                + "\n\n".join(rules) + "\n}")
    rabbit = next(target for target in TARGETS if target.name == "rabbitmq_test_detailed")
    rabbit_job = "rabbitmq-stellar-test"
    rabbitmq = ('discovery.relabel "rabbitmq_stellar_test_detailed" {\n'
                '  targets = discovery.relabel.rabbitmq_test_detailed.output\n\n'
                + line_rule([], "scrape_endpoint", replacement="stellar-test-detailed") + "\n\n"
                + line_rule([], "job", replacement=rabbit_job) + "\n}")
    return "\n\n".join((
        discovery, actuator,
        scrape("stellar_actuator", job, "discovery.relabel.stellar_actuator.output",
               "/actuator/prometheus").strip(),
        rabbitmq,
        scrape("rabbitmq_stellar_test_detailed", rabbit_job, "discovery.relabel.rabbitmq_stellar_test_detailed.output",
               rabbit.path, "/var/run/cnpl/internal/ca.crt", rabbit.tls_name,
               params={**rabbit.params, "vhost": ["stellar-test"]}, sample_limit=3000).strip(),
    )) + "\n"


def workload_config(targets, platform, pg=False, velero=False):
    sections = [(HERE / "cluster-base.alloy").read_text().strip()]
    namespaces = sorted({t.namespace for t in targets})
    sections.append('discovery.kubernetes "pods" {\n  role = "pod"\n\n  namespaces {\n    names = '
                    + quote(namespaces) + '\n  }\n}')
    groups = {}
    for t in targets:
        inputs = {"__meta_kubernetes_namespace": t.namespace, "__meta_kubernetes_pod_phase": "Running",
                  **{f"__meta_kubernetes_pod_label_{label(k)}": v for k, v in t.labels.items()}}
        rules = [line_rule([key], None, re.escape(value), "keep") for key, value in inputs.items()]
        if t.host_port and t.name in {"cilium_agent", "hubble"}:
            rules.append(line_rule(["__meta_kubernetes_pod_container_port_number"], None, "9879", "keep"))
        else:
            rules.append(line_rule(["__meta_kubernetes_pod_container_port_number"], None, str(t.port), "keep"))
        if t.host_port and platform:
            rules.append(line_rule(["__meta_kubernetes_pod_host_ip"], "__address__", "(.+)",
                                   replacement="$1:19442"))
        for source, dest in (
            ("namespace", "namespace"), ("pod_name", "pod"), ("pod_node_name", "node"),
        ):
            rules.append(line_rule([f"__meta_kubernetes_{source}"], dest))
        if t.job == "baseline-java":
            rules.append(line_rule(["__meta_kubernetes_pod_label_rollouts_pod_template_hash"],
                                   "rollout_hash"))
            rules.append(line_rule(["__meta_kubernetes_pod_label_app_kubernetes_io_name"], "app"))
        if t.job == "cnpg":
            rules.append(line_rule(["__meta_kubernetes_pod_label_cnpg_io_cluster"], "cnpg_cluster"))
        if t.job == "rabbitmq":
            rules.append(line_rule([], "scrape_endpoint",
                                   replacement="detailed" if t.params else "summary"))
        if t.namespace == NODE_NS:
            rules.append(line_rule(["__meta_kubernetes_pod_node_name"], "instance"))
        rules.append(line_rule([], "job", replacement=t.job))
        rules.append(line_rule([], None, "__meta_.+", "labeldrop"))
        sections.append(f'discovery.relabel "{t.name}" {{\n  targets = discovery.kubernetes.pods.targets\n\n'
                        + "\n\n".join(rules) + "\n}")
        relay = platform and t.host_port
        key = (f"/metrics/{t.port}" if relay else t.path, t.tls_name, quote(t.params), relay, t.token)
        groups.setdefault(key, []).append(f"discovery.relabel.{t.name}.output")
    static = []
    for name, port in {"prometheus": 9090, "alertmanager": 9093}.items():
        static.append({"__address__": f"{name}.{NS}.svc.cluster.local:{port}", "namespace": NS, "job": name})
    static.append({"__address__": f"stage12-redis-observer.{NS}.svc.cluster.local:9121", "job": "redis"})
    groups[("/metrics", None, "null", False, False)].append(static_targets(*static))
    for (path, server_name, params, relay, token), group in groups.items():
        block = group[0].split(".")[2] if len(group) == 1 else (
            "actuator" if path == "/actuator/prometheus" else "services")
        expression = group[0] if len(group) == 1 else "array.concat(" + ", ".join(group) + ")"
        options = {}
        if path == "/metrics/detailed":
            options = {"sample_limit": 3000}
        if path == "/metrics/9964":
            options = {"interval": "60s", "sample_limit": 20000,
                       "receiver": "prometheus.relabel.envoy_core.receiver"}
            sections.append('''prometheus.relabel "envoy_core" {
  forward_to = [prometheus.remote_write.prometheus.receiver]

  rule {
    source_labels = ["__name__"]
    regex = "up|scrape_.+|envoy_(server_(live|state|uptime)|cilium_(access_denied|npds_control_plane_connected_state)|listener_downstream_cx_(active|total)|http_downstream_rq_(total|xx)|cluster_upstream_rq_(total|xx|timeout))"
    action = "keep"
  }
}''')
        sections.append(scrape(block, "cluster-scrape", expression, path,
                               "/var/run/cnpl/internal/ca.crt" if server_name or relay else None, server_name,
                               token=token, params=json.loads(params), relay=relay, **options).strip())
    sections.append(scrape("kube_state_metrics", "kube-state-metrics", static_targets(
        {"__address__": f"kube-state-metrics.{NS}.svc.cluster.local:8080"},
    ), sample_limit=24000).strip())
    if platform:
        for role, nodes, port in (("ceph", CEPH_MGR_NODES, 9283),
                                  ("ceph_exporter", CEPH_EXPORTER_NODES, 9926)):
            sections.append(scrape(role, role.replace("_", "-"), static_targets(*(
                {"__address__": f"{ALL_NODES[node]}:19442", "instance": node, "node": node} for node in nodes
            )), f"/metrics/{port}", ca="/var/run/cnpl/internal/ca.crt", relay=True).strip())
    if pg:
        sections.append(postgres_config())
    if velero:
        sections.append(velero_metrics_config().strip())
    return "\n\n".join(sections) + "\n"


def control_config(platform):
    sections = [(HERE / "cluster-base.alloy").read_text().strip(),
                (HERE / "cluster-otel.alloy").read_text().strip()]
    for name, path, job in (("kubelet", "/metrics", "kubelet"), ("cadvisor", "/metrics/cadvisor", "kubelet-cadvisor")):
        sections.append(scrape(name, job, static_targets(*(
            {"__address__": f"{node}:10250", "instance": node, "node": node}
            for node in ALL_NODES
        )), path, ca="/var/run/cnpl/kubelets/ca.crt", token=True,
            receiver="prometheus.relabel.cadvisor.receiver" if name == "cadvisor" else "prometheus.remote_write.prometheus.receiver",
            interval="60s" if name == "cadvisor" else "30s",
            # The raw sample limit applies before the cAdvisor output allowlist.
            sample_limit=20000 if name == "cadvisor" else 12000).strip())
    sections.append('''prometheus.relabel "cadvisor" {
  forward_to = [prometheus.remote_write.prometheus.receiver]

  rule {
    source_labels = ["__name__"]
    regex = "up|scrape_.+|container_(cpu_usage_seconds_total|memory_working_set_bytes|memory_rss|network_(receive|transmit)_bytes_total|fs_(usage|limit)_bytes)"
    action = "keep"
  }
}''')
    if platform:
        cps = [name for name in ALL_NODES if name.startswith("cp")]
        for name, port in (("etcd", 2381), ("apiserver", 6443), ("kube-controller-manager", 10257), ("kube-scheduler", 10259)):
            sections.append(scrape(label(name), name, static_targets(*(
                {"__address__": f"{ip}:19442", "instance": node, "node": node}
                for node, ip in ALL_NODES.items() if node in cps
            )), f"/metrics/{port}", ca="/var/run/cnpl/internal/ca.crt",
                token=port != 2381, relay=True).strip())
    return "\n\n".join(sections) + "\n"


def resource(kind, name, namespace=None, api="v1", **fields):
    metadata = {"name": name, "labels": {OWNER_LABEL: NODE_OWNER if namespace == NODE_NS else OWNER}}
    if namespace:
        metadata["namespace"] = namespace
    return {"apiVersion": api, "kind": kind, "metadata": metadata, **fields}


def cnp(name, namespace, **spec):
    return resource("CiliumNetworkPolicy", name, namespace, api="cilium.io/v2", spec=spec)


def selector(labels):
    return {"matchLabels": labels}


def endpoint(namespace, labels):
    return selector({"k8s:io.kubernetes.pod.namespace": namespace,
                     **{f"k8s:{k}": v for k, v in labels.items()}})


def component(namespace, name):
    return endpoint(namespace, {COMPONENT: name})


def layer4(*ports, protocol="TCP"):
    return [{"ports": [{"port": str(port), "protocol": protocol} for port in ports]}]


def allow(from_or_to, destinations, *ports):
    return {from_or_to: destinations, "toPorts": layer4(*ports)}


def cnp_policies(targets, platform, pg=False):
    source = component(NS, "alloy-cluster")
    # Separate logical roles so an endpoint never gains a port belonging to another role.
    unique = {(t.namespace, t.port, tuple(sorted(t.labels.items()))): t for t in targets}
    egress = [
        {"toEndpoints": [endpoint("kube-system", {"k8s-app": "kube-dns"})],
         "toPorts": layer4(53, protocol="ANY")},
        allow("toEntities", ["kube-apiserver"], 443, 6443),
        allow("toNodes", [{"matchExpressions": [
            {"key": "kubernetes.io/hostname", "operator": "In", "values": list(ALL_NODES)}
        ]}], 10250, 19442 if platform else 9963),
        allow("toEntities", ["host"], 10250, 19442 if platform else 9963),
    ]
    egress.extend(allow("toEndpoints", [component(NS, name)], port) for name, port in {
        "kube-state-metrics": 8080, "prometheus": 9090, "alertmanager": 9093, "tempo": 4318, "redis-observer": 9121,
    }.items())
    egress.extend(allow("toEndpoints", [endpoint(t.namespace, t.labels)], t.port)
                  for t in unique.values() if not t.host_port)
    if pg:
        egress.extend(allow("toEndpoints", [endpoint(namespace, {"cnpg.io/cluster": cluster,
                     "cnpg.io/instanceRole": "primary"})], 5432) for namespace, cluster in PG_CLUSTERS)
    base_ingress = [allow("fromEntities", ["host"], 12345, 12346)] + [
        allow("fromEndpoints", [endpoint(f"baseline-{env}", {"app.kubernetes.io/name": "baseline-java",
             "app.kubernetes.io/component": "api"})], 4317, 4318)
        for env in ("test", "prod")
    ]
    manifests = [cnp("stage12-alloy-cluster", NS, endpointSelector=selector({COMPONENT: "alloy-cluster"}),
                     egress=egress, ingress=base_ingress)]
    # Cilium policy with explicit enableDefaultDeny false is additive in namespaces
    # that already restrict ingress and leaves open namespaces at their baseline.
    # Standard K8s NetworkPolicy would induce default deny in previously open namespaces.
    for t in unique.values():
        if t.host_port or t.namespace == NODE_NS:
            continue
        manifests.append(cnp(f"stage12-scrape-{t.name.replace('_', '-')}", t.namespace,
                             endpointSelector=selector(t.labels), enableDefaultDeny={"ingress": False},
                             ingress=[allow("fromEndpoints", [source], t.port)]))
    for env in ("test", "prod"):
        manifests.append(cnp("stage12-demo-otlp", f"baseline-{env}",
                             endpointSelector=selector({"app.kubernetes.io/name": "baseline-java",
                                                        "app.kubernetes.io/component": "api"}),
                             enableDefaultDeny={"egress": False},
                             egress=[allow("toEndpoints", [source], 4317, 4318)]))
    if pg:
        for namespace, cluster in PG_CLUSTERS:
            manifests.append(cnp(f"stage12-pg-read-{cluster}", namespace,
                                 endpointSelector=selector({"cnpg.io/cluster": cluster,
                                 "cnpg.io/instanceRole": "primary"}), enableDefaultDeny={"ingress": False},
                                 ingress=[allow("fromEndpoints", [source], 5432)]))
    return manifests


def rbac(targets):
    rbac_api = "rbac.authorization.k8s.io/v1"
    account = {"kind": "ServiceAccount", "name": "alloy-cluster", "namespace": NS}
    cluster_role = resource("ClusterRole", "stage12-alloy-cluster", api=rbac_api, rules=[
        {"apiGroups": [""], "resources": ["nodes/metrics"], "verbs": ["get"]},
        {"nonResourceURLs": ["/metrics"], "verbs": ["get"]},
    ])
    binding = resource("ClusterRoleBinding", "stage12-alloy-cluster", api=rbac_api, subjects=[account],
                       roleRef={"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole",
                                "name": "stage12-alloy-cluster"})
    yield cluster_role
    yield binding
    yield from discovery_rbac(sorted({t.namespace for t in targets}))


def discovery_rbac(namespaces, name="stage12-alloy-discovery"):
    rbac_api = "rbac.authorization.k8s.io/v1"
    account = {"kind": "ServiceAccount", "name": "alloy-cluster", "namespace": NS}
    for namespace in namespaces:
        yield resource("Role", name, namespace, api=rbac_api, rules=[
            {"apiGroups": [""], "resources": ["pods"], "verbs": ["list", "watch"]},
        ])
        yield resource("RoleBinding", name, namespace, api=rbac_api, subjects=[account],
                       roleRef={"apiGroup": "rbac.authorization.k8s.io", "kind": "Role",
                                "name": name})


def print_items(items):
    print(json.dumps({"apiVersion": "v1", "kind": "List", "items": list(items)}, indent=2))


def install_image(component="alloy"):
    for row in (HERE.parent / "artifacts" / "images.tsv").read_text().splitlines():
        if row.startswith(f"{component}\t"):
            name, source, digest = row.split("\t")
            return f"{REGISTRY}/{name}:{source.rsplit(':', 1)[1]}@{digest}"
    raise ValueError(f"the verified {component} lock is required")


def service_account(name, namespace, automount):
    return resource("ServiceAccount", name, namespace, automountServiceAccountToken=automount,
                    imagePullSecrets=[{"name": "stage12-harbor-pull"}])


def hostname_affinity(names):
    return {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": [
        {"matchExpressions": [{"key": "kubernetes.io/hostname", "operator": "In", "values": list(names)}]},
    ]}}}


def container(args, ports, mounts, memory_request, memory_limit, storage_limit):
    return {
        "name": "alloy", "image": install_image(), "imagePullPolicy": "IfNotPresent",
        "command": ["/bin/alloy"], "args": args,
        "ports": [{"name": name, "containerPort": port, "protocol": "TCP"} for name, port in ports],
        "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                            "capabilities": {"drop": ["ALL"]}},
        "resources": {"requests": {"cpu": "60m", "memory": memory_request, "ephemeral-storage": "32Mi"},
                      "limits": {"cpu": "1", "memory": memory_limit, "ephemeral-storage": storage_limit}},
        "startupProbe": {"httpGet": {"path": "/-/ready", "port": "health"}, "failureThreshold": 20,
                         "periodSeconds": 3},
        "readinessProbe": {"httpGet": {"path": "/-/ready", "port": "health"}, "periodSeconds": 5},
        "livenessProbe": {"httpGet": {"path": "/-/ready", "port": "health"}, "periodSeconds": 15,
                          "failureThreshold": 4},
        "volumeMounts": mounts,
    }


def config_volume(name, config_map):
    return {"name": name, "configMap": {"name": config_map, "defaultMode": 292}}


def mount(name, path, read_only=True, recursive=False):
    item = {"name": name, "mountPath": path, "readOnly": read_only}
    if recursive:
        item["recursiveReadOnly"] = "Enabled"
    return item


RUN_ARGS = ["run", "/etc/alloy/config.alloy", "--storage.path=/var/lib/alloy",
            "--server.http.listen-addr=0.0.0.0:12345"]


def workload_config_map(contents):
    return resource("ConfigMap", "stage12-alloy-cluster-config", NS, data={"config.alloy": contents})


def stellar_objects(workloads_contents):
    yield from discovery_rbac(STELLAR_NAMESPACES, name="ziwei-observability-discovery")
    yield from stellar_policies(cnp)
    yield workload_config_map(workloads_contents + "\n" + stellar_workload_config())


def cluster_objects(targets, platform, pg=False, velero=False, stellar_test=False):
    labels = {COMPONENT: "alloy-cluster"}
    workloads_contents = workload_config(targets, platform, pg, velero)
    control_contents = control_config(platform)
    yield service_account("alloy-cluster", NS, True)
    if stellar_test:
        yield from stellar_objects(workloads_contents)
    else:
        yield workload_config_map(workloads_contents)
    yield resource("ConfigMap", "stage12-alloy-control-config", NS,
                   data={"config.alloy": control_contents})
    yield resource("Service", "alloy-cluster", NS, spec={"selector": labels, "ports": [
        {"port": port, "targetPort": name, "name": name, "protocol": "TCP"}
        for name, port in (("otlp-grpc", 4317), ("otlp-http", 4318))
    ]})
    workloads = container(RUN_ARGS, (("health", 12345),),
        [mount("config", "/etc/alloy"), mount("storage", "/var/lib/alloy", False),
         mount("internal-ca", "/var/run/cnpl/internal")], "128Mi", "256Mi", "160Mi")
    control = container([*RUN_ARGS[:3], "--server.http.listen-addr=0.0.0.0:12346"],
        (("control-health", 12346), ("otlp-grpc", 4317), ("otlp-http", 4318)),
        [mount("control-config", "/etc/alloy"), mount("control-storage", "/var/lib/alloy", False),
         mount("internal-ca", "/var/run/cnpl/internal"), mount("kubelet-ca", "/var/run/cnpl/kubelets")],
        "128Mi", "256Mi", "160Mi")
    control["name"] = "alloy-control"
    for field in ("startupProbe", "readinessProbe", "livenessProbe"):
        control[field]["httpGet"]["port"] = "control-health"
    for process in (workloads, control):
        process["env"] = [{"name": "GOMEMLIMIT", "value": "140MiB"}]
    extra_volumes = []
    if pg:
        yield resource("ConfigMap", "stage12-pg-queries", NS,
                       data={"pg-queries.yaml": (HERE / "pg-queries.yaml").read_text()})
        workloads["volumeMounts"].extend([mount("pg-auth", "/var/run/cnpl/pg"), mount("pg-queries", "/etc/alloy-pg")])
        extra_volumes.extend([config_volume("pg-queries", "stage12-pg-queries"),
                              {"name": "pg-auth", "secret": {
                                  "secretName": "stage12-pg-observation", "defaultMode": 288,
                              }}])
    if platform:
        for process in (workloads, control):
            process["volumeMounts"].append(mount("relay-client", "/var/run/cnpl/relay"))
        extra_volumes.append({"name": "relay-client", "secret": {
            "secretName": "stage12-metrics-relay-client", "defaultMode": 288,
        }})
    yield resource("Deployment", "alloy-cluster", NS, api="apps/v1", spec={
        "replicas": 1, "selector": selector(labels), "strategy": {"type": "Recreate"},
        "revisionHistoryLimit": 3, "progressDeadlineSeconds": 180,
        "template": {"metadata": {"labels": labels, "annotations": {
            # The optional Stellar workload extension is hot-reloaded independently.
            "observability.egon.top/config-sha256": config_hash(workloads_contents + control_contents),
        }}, "spec": {
            "serviceAccountName": "alloy-cluster", "affinity": hostname_affinity(INFRAS),
            "automountServiceAccountToken": True, "enableServiceLinks": False, "terminationGracePeriodSeconds": 30,
            "hostAliases": [{"ip": ip, "hostnames": [name]} for name, ip in ALL_NODES.items()],
            "securityContext": {"runAsNonRoot": True, "runAsUser": 473, "runAsGroup": 473,
                                "fsGroup": 473, "seccompProfile": {"type": "RuntimeDefault"}},
            "containers": [workloads, control], "volumes": [
                config_volume("config", "stage12-alloy-cluster-config"),
                config_volume("control-config", "stage12-alloy-control-config"),
                config_volume("internal-ca", "stage12-internal-ca"),
                config_volume("kubelet-ca", "stage12-kubelet-ca"),
                {"name": "storage", "emptyDir": {"sizeLimit": "128Mi"}},
                {"name": "control-storage", "emptyDir": {"sizeLimit": "128Mi"}},
                *extra_volumes,
            ],
        }},
    })


def config_hash(contents):
    return hashlib.sha256(contents.encode()).hexdigest()


# Volume names, host source, container destination and mode are pinned in the
# pod-admission rule. None exposes a whole host filesystem or control socket.
NODE_MOUNTS = (
    ("proc", "/proc", "/host/proc", True),
    ("sys", "/sys", "/host/sys", True),
    ("disk", "/var/lib/cnpl-stage12-alloy", "/host/disk", True),
    ("pods", "/var/log/pods", "/host/pods", True),
    ("journal", "/var/log/journal", "/host/journal", True),
    ("wal", "/var/lib/cnpl-stage12-alloy/wal", "/var/lib/alloy", False),
    ("wal-ready", "/var/lib/cnpl-stage12-alloy/wal/.cnpl-mount-ready", "/host/wal-ready", True),
)
NPD_IMAGE = f"{REGISTRY}/node-problem-detector@sha256:b51baa63a0301722e134e31e6de52f78568c81746bb5d313df25cbdf79fadd7b"
NODE_RUN_ARGS = [*RUN_ARGS, "--stability.level=experimental"]


def host_path_type(name):
    return "File" if name == "wal-ready" else "Directory"


def node_security():
    api = "admissionregistration.k8s.io/v1"
    policy = "stage12-node-agents"
    validations = []

    def assertion(expression, message):
        validations.append({"expression": expression, "message": message})

    assertion('request.userInfo.username in ["system:serviceaccount:kube-system:daemon-set-controller", '
              '"system:kube-controller-manager"] && '
              'object.spec.serviceAccountName in ["alloy-node", "node-problem-detector"] && '
              'has(object.metadata.ownerReferences) && size(object.metadata.ownerReferences) == 1 && '
              'object.metadata.ownerReferences.all(o, o.kind == "DaemonSet" && has(o.controller) && '
              'o.controller && o.name == object.spec.serviceAccountName)',
              "Only the DaemonSet controller may create a registered node collector pod")
    assertion('(!has(object.spec.hostNetwork) || !object.spec.hostNetwork) && '
              '(!has(object.spec.hostPID) || !object.spec.hostPID) && '
              '(!has(object.spec.hostIPC) || !object.spec.hostIPC) && '
              '(!has(object.spec.shareProcessNamespace) || !object.spec.shareProcessNamespace) && '
              '(!has(object.spec.runtimeClassName)) && '
              '(!has(object.spec.initContainers) || size(object.spec.initContainers) == 0) && '
              '(!has(object.spec.ephemeralContainers) || size(object.spec.ephemeralContainers) == 0) && '
              'size(object.spec.containers) == 1 && '
              'object.spec.containers.all(c, !has(c.ports) || c.ports.all(p,!has(p.hostPort) || p.hostPort == 0))',
              "Node observers may not join host namespaces or run additional containers")
    assertion('has(object.spec.securityContext) && '
              'has(object.spec.securityContext.runAsNonRoot) && object.spec.securityContext.runAsNonRoot && '
              'has(object.spec.securityContext.seccompProfile) && '
              'object.spec.securityContext.seccompProfile.type == "RuntimeDefault" && '
              'object.spec.containers.all(c, has(c.securityContext) && '
              '(!has(c.securityContext.privileged) || !c.securityContext.privileged) && '
              'has(c.securityContext.allowPrivilegeEscalation) && !c.securityContext.allowPrivilegeEscalation && '
              'has(c.securityContext.readOnlyRootFilesystem) && c.securityContext.readOnlyRootFilesystem && '
              '!has(c.securityContext.runAsUser) && !has(c.securityContext.runAsGroup) && '
              '(!has(c.securityContext.runAsNonRoot) || c.securityContext.runAsNonRoot) && '
              '!has(c.securityContext.seLinuxOptions) && '
              '(!has(c.securityContext.seccompProfile) || c.securityContext.seccompProfile.type == "RuntimeDefault") && '
              'has(c.securityContext.capabilities) && c.securityContext.capabilities.drop == ["ALL"] && '
              '(!has(c.securityContext.capabilities.add) || size(c.securityContext.capabilities.add) == 0)) && '
              '(!has(object.spec.securityContext.seLinuxOptions) || '
              'object.spec.securityContext.seLinuxOptions.type == "cnpl_stage12_node_agent.process")',
              "Node observers must run non-root without privilege escalation and with default seccomp")
    alloy_volume = ' || '.join(f'(v.name == {quote(name)} && v.hostPath.path == {quote(path)} && '
                               f'v.hostPath.type == {quote(host_path_type(name))})' for name, path, _, _ in NODE_MOUNTS)
    alloy_mount = ' || '.join(f'(m.name == {quote(name)} && m.mountPath == {quote(dest)} && '
                              + ('has(m.readOnly) && m.readOnly)' if ro else '(!has(m.readOnly) || !m.readOnly))')
                              for name, _, dest, ro in NODE_MOUNTS)
    assertion('object.spec.serviceAccountName != "alloy-node" || ('
              'has(object.spec.automountServiceAccountToken) && !object.spec.automountServiceAccountToken && '
              'object.spec.securityContext.runAsUser == 473 && object.spec.securityContext.runAsGroup == 473 && '
              'object.spec.securityContext.supplementalGroupsPolicy == "Strict" && '
              'object.spec.securityContext.supplementalGroups == [0,190] && '
              f'object.spec.containers.all(c, c.name == "alloy" && c.image == {quote(install_image())} && '
              f'c.command == ["/bin/alloy"] && c.args == {quote(NODE_RUN_ARGS)} && '
              f'size(c.volumeMounts) == {1 + len(NODE_MOUNTS)} && c.volumeMounts.all(m, '
              '!has(m.subPath) && !has(m.subPathExpr) && (!has(m.mountPropagation) || m.mountPropagation == "None") && '
              f'(({alloy_mount}) || (m.name == "config" && m.mountPath == "/etc/alloy" && m.readOnly)))) && '
              f'size(object.spec.volumes) == {1 + len(NODE_MOUNTS)} && object.spec.volumes.all(v, '
              f'(has(v.hostPath) && ({alloy_volume})) || '
              '(v.name == "config" && has(v.configMap) && v.configMap.name == "stage12-alloy-node-config")))',
              "Alloy's pinned image may read only approved host paths and write only the bounded WAL")
    assertion('object.spec.serviceAccountName != "node-problem-detector" || ('
              'object.spec.securityContext.runAsUser == 65532 && object.spec.securityContext.runAsGroup == 65532 && '
              'object.spec.securityContext.supplementalGroupsPolicy == "Strict" && '
              'object.spec.securityContext.supplementalGroups == [190] && '
              f'object.spec.containers.all(c, c.image == {quote(NPD_IMAGE)} && c.volumeMounts.all(m, '
              '!has(m.subPath) && !has(m.subPathExpr) && m.readOnly && '
              '(!has(m.mountPropagation) || m.mountPropagation == "None"))) && '
              'object.spec.volumes.all(v, (has(v.hostPath) && '
              '((v.hostPath.path == "/var/log/journal" && v.hostPath.type == "Directory") || '
              '(v.hostPath.path == "/etc/localtime" && v.hostPath.type == "File"))) || '
              '(has(v.configMap) && v.configMap.name.startsWith("node-problem-detector")) || '
              '(has(v.projected) && v.name.startsWith("kube-api-access-"))))',
              "NPD may read only the host journal and timezone using its pinned image")
    yield resource("ValidatingAdmissionPolicy", policy, api=api, spec={
        "failurePolicy": "Fail", "matchConstraints": {"resourceRules": [{
            "apiGroups": [""], "apiVersions": ["v1"], "operations": ["CREATE", "UPDATE"],
            "resources": ["pods", "pods/ephemeralcontainers"], "scope": "Namespaced",
        }]}, "validations": validations,
    })
    yield resource("ValidatingAdmissionPolicyBinding", policy, api=api, spec={
        "policyName": policy, "validationActions": ["Deny"],
        "matchResources": {"namespaceSelector": selector({"kubernetes.io/metadata.name": NODE_NS})},
    })


def node_objects():
    namespace = resource("Namespace", NODE_NS)
    namespace["metadata"]["labels"].update({OWNER_LABEL: NODE_OWNER,
        "pod-security.kubernetes.io/enforce": "privileged", "pod-security.kubernetes.io/enforce-version": "v1.35",
        "pod-security.kubernetes.io/audit": "restricted", "pod-security.kubernetes.io/audit-version": "v1.35",
        "pod-security.kubernetes.io/warn": "restricted", "pod-security.kubernetes.io/warn-version": "v1.35",
    })
    yield namespace
    yield resource("NetworkPolicy", "stage12-node-default-deny", NODE_NS, api="networking.k8s.io/v1",
                   spec={"podSelector": {}, "policyTypes": ["Ingress", "Egress"]})
    yield cnp("stage12-alloy-node", NODE_NS, endpointSelector=selector({COMPONENT: "alloy-node"}),
              egress=[{"toEndpoints": [endpoint("kube-system", {"k8s-app": "kube-dns"})],
                       "toPorts": layer4(53, protocol="ANY")},
                      allow("toEndpoints", [component(NS, "prometheus")], 9090),
                      allow("toEndpoints", [component(NS, "loki")], 3100)],
              ingress=[allow("fromEntities", ["host"], 12345)])
    contents = (HERE / "node.alloy").read_text()
    yield service_account("alloy-node", NODE_NS, False)
    yield resource("ConfigMap", "stage12-alloy-node-config", NODE_NS, data={"config.alloy": contents})
    labels = {COMPONENT: "alloy-node"}
    pod_container = container(NODE_RUN_ARGS, (("health", 12345),), [mount("config", "/etc/alloy"), *(
        mount(name, destination, read_only, recursive=read_only and host_path_type(name) == "Directory")
        for name, _, destination, read_only in NODE_MOUNTS
    )], "64Mi", "256Mi", "96Mi")
    pod_container["env"] = [{"name": "NODE_NAME", "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}}}]
    pod_container["env"].append({"name": "GOMEMLIMIT", "value": "190MiB"})
    yield resource("DaemonSet", "alloy-node", NODE_NS, api="apps/v1", spec={
        "selector": selector(labels), "revisionHistoryLimit": 3,
        "updateStrategy": {"type": "RollingUpdate", "rollingUpdate": {"maxUnavailable": 1}},
        "template": {"metadata": {"labels": labels, "annotations": {
            "observability.egon.top/config-sha256": config_hash(contents),
        }}, "spec": {
            "serviceAccountName": "alloy-node", "automountServiceAccountToken": False,
            "affinity": hostname_affinity(ALL_NODES), "enableServiceLinks": False,
            "terminationGracePeriodSeconds": 35,
            "tolerations": [{"key": "node-role.kubernetes.io/control-plane", "operator": "Exists", "effect": "NoSchedule"},
                            {"key": "node-role.kubernetes.io/storage", "operator": "Exists", "effect": "NoSchedule"}],
            "securityContext": {"runAsNonRoot": True, "runAsUser": 473, "runAsGroup": 473,
                                "supplementalGroupsPolicy": "Strict", "supplementalGroups": [0, 190],
                                "seLinuxOptions": {"type": "cnpl_stage12_node_agent.process"},
                                "seccompProfile": {"type": "RuntimeDefault"}},
            "containers": [pod_container], "volumes": [config_volume("config", "stage12-alloy-node-config"), *(
                {"name": name, "hostPath": {"path": path, "type": host_path_type(name)}}
                for name, path, _, _ in NODE_MOUNTS
            )],
        }},
    })


def redis_objects():
    name = "stage12-redis-observer"
    labels = {COMPONENT: "redis-observer"}
    positions = [
        (f"data-{env}", {"app": f"redis-{env}-{role}"})
        for env in ("test", "prod") for role in ("leader", "follower")
    ]
    source = component(NS, "redis-observer")
    yield cnp(name, NS, endpointSelector=selector(labels), ingress=[
        allow("fromEndpoints", [component(NS, "alloy-cluster")], 9121),
        allow("fromEntities", ["host"], 9121),
    ], egress=[
        {"toEndpoints": [endpoint("kube-system", {"k8s-app": "kube-dns"})],
         "toPorts": layer4(53, protocol="ANY")},
        allow("toEndpoints", [endpoint(ns, ls) for ns, ls in positions], 6379),
    ])
    for namespace, node_labels in positions:
        yield cnp(f"stage12-read-{node_labels['app']}", namespace, endpointSelector=selector(node_labels),
                  enableDefaultDeny={"ingress": False}, ingress=[allow("fromEndpoints", [source], 6379)])
    contents = (HERE / "redis-observer.py").read_text()
    yield resource("ConfigMap", name, NS, data={"observer.py": contents})
    yield service_account(name, NS, False)
    yield resource("Service", name, NS, spec={"selector": labels, "ports": [
        {"name": "metrics", "port": 9121, "targetPort": 9121, "protocol": "TCP"},
    ]})
    con = container([], (("health", 9121),), [mount("code", "/app"), mount("internal-ca", "/run/redis-ca"),
        mount("auth", "/run/redis-auth")], "32Mi", "128Mi", "64Mi")
    con.update({"name": "observer", "image": install_image("python-webhook"),
                "command": ["/usr/local/bin/python3", "-B", "/app/observer.py"]})
    yield resource("Deployment", name, NS, api="apps/v1", spec={
        "replicas": 1, "strategy": {"type": "Recreate"}, "selector": selector(labels),
        "template": {"metadata": {"labels": labels, "annotations": {
            "observability.egon.top/config-sha256": config_hash(contents),
        }}, "spec": {
            "serviceAccountName": name, "automountServiceAccountToken": False,
            "enableServiceLinks": False, "affinity": hostname_affinity(INFRAS),
            "securityContext": {"runAsNonRoot": True, "runAsUser": 65532, "runAsGroup": 65532,
                                "fsGroup": 65532, "seccompProfile": {"type": "RuntimeDefault"}},
            "containers": [con], "volumes": [config_volume("code", name),
                config_volume("internal-ca", "stage12-internal-ca"), {"name": "auth", "secret": {
                    "secretName": "stage12-redis-observation", "defaultMode": 288,
                }},
            ],
        }},
    })


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("config", "cluster", "stellar-test", "node-policy", "node", "redis"))
    parser.add_argument("--platform", action="store_true",
                        help="include separately approved platform metrics after its gate passes")
    parser.add_argument("--profile", choices=("workloads", "control"), default="workloads",
                        help="which disjoint Alloy process config to print")
    parser.add_argument("--pg", action="store_true", help="include approved SQL observers")
    parser.add_argument("--velero", action="store_true", help="include the Stage 13 Velero and retention metrics")
    parser.add_argument("--stellar-test", action="store_true", help="include the Stellar test collection extension")
    return parser.parse_args()


def main():
    args = parse_args()
    targets = TARGETS + (PLATFORM_TARGETS if args.platform else ())
    if args.action == "config":
        contents = control_config(args.platform)
        if args.profile == "workloads":
            contents = workload_config(targets, args.platform, args.pg, args.velero)
            if args.stellar_test:
                contents += "\n" + stellar_workload_config()
        print(contents, end="")
    elif args.action == "cluster":
        print_items((*rbac(targets), *cnp_policies(targets, args.platform, args.pg),
                     *cluster_objects(targets, args.platform, args.pg, args.velero, args.stellar_test)))
    elif args.action == "stellar-test":
        contents = workload_config(targets, args.platform, args.pg, args.velero)
        print_items(stellar_objects(contents))
    elif args.action == "node-policy":
        print_items(node_security())
    elif args.action == "redis":
        print_items(redis_objects())
    else:
        print_items(node_objects())


if __name__ == "__main__":
    main()
