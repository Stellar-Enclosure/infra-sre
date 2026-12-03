#!/usr/bin/env python3
"""Read-only cluster acceptance, with a separately requested network probe."""

import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

STAGE = Path(__file__).resolve().parent.parent
ANSIBLE = STAGE.parents[2] / "ansible"
ADMIN = Path("/home/ops")
KUBECONFIG = ADMIN / ".kube/pveprod-07-04.conf"
UID_FILE = ADMIN / ".kube/pveprod-07-04.uid"
API = "https://api.k8s.internal.egon.top:6443"
CONTEXT = "kubernetes-admin@pveprod-07-04"
POD_CIDR = ipaddress.ip_network("10.244.0.0/16")
NODES = ("cp01", "cp02", "cp03", "infra01", "infra02",
         "storage01", "storage02", "storage03", "worker01", "worker02")
ADDRESSES = {name: f"172.22.92.{index}" for index, name in enumerate(NODES, 101)}
SSH = ["ssh", "-i", str(ADMIN / ".ssh/cnpl_pve9_deploy"), "-o", "IdentitiesOnly=yes",
       "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=5"]


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(*args, data=None, timeout=35):
    completed = subprocess.run(
        args, input=data, text=True, capture_output=True, timeout=timeout, check=False,
    )
    if completed.returncode:
        raise RuntimeError(f"{args[0]}: {completed.stderr.strip() or completed.stdout.strip()}")
    return completed.stdout.strip()


def kube(*args, data=None, timeout=35):
    return run("kubectl", "--kubeconfig", str(KUBECONFIG), "--context", CONTEXT, "--request-timeout=15s",
               *args, data=data, timeout=timeout)


def fetch(*args):
    return json.loads(kube("get", *args, "-o", "json"))


def identity():
    for path in (KUBECONFIG, UID_FILE):
        require(path.is_file() and not path.is_symlink() and
                path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o077,
                f"管理端身份文件需由当前用户独占: {path}")
    expected = UID_FILE.read_text().strip()
    require(str(uuid.UUID(expected)) == expected, "集群 UID 记录格式错误")
    config = json.loads(kube("config", "view", "--minify", "-o", "json"))
    clusters = config.get("clusters", [])
    target = clusters[0]["cluster"] if len(clusters) == 1 else {}
    require(config.get("current-context") == CONTEXT and target.get("server") == API and
            target.get("certificate-authority-data") and
            not any(target.get(key) for key in ("insecure-skip-tls-verify", "proxy-url", "tls-server-name")),
            "kubeconfig 必须使用 07-04 API 和 TLS 校验")
    require(fetch("namespace", "kube-system")["metadata"]["uid"] == expected, "集群 UID 不匹配")
    return expected


def etcd_health(node):
    return kube("-n", "kube-system", "exec", f"etcd-{node}", "--", "etcdctl",
                "--endpoints=https://127.0.0.1:2379", "--cacert=/etc/kubernetes/pki/etcd/ca.crt",
                "--cert=/etc/kubernetes/pki/etcd/healthcheck-client.crt",
                "--key=/etc/kubernetes/pki/etcd/healthcheck-client.key", "endpoint", "health")


def authorization(user, verb, resource, allowed, *scope):
    groups = ["--as-group=system:authenticated"]
    if user.startswith("system:serviceaccount:"):
        namespace = user.split(":")[2]
        groups += ["--as-group=system:serviceaccounts", f"--as-group=system:serviceaccounts:{namespace}"]
    probe = subprocess.run(
        ["kubectl", "--kubeconfig", str(KUBECONFIG), "--context", CONTEXT, "--request-timeout=15s",
         "auth", "can-i", verb, resource, "--as", user, *groups, *scope],
        capture_output=True, text=True, timeout=25, check=False,
    )
    expected = (0, "yes") if allowed else (1, "no")
    require((probe.returncode, probe.stdout.strip()) == expected,
            f"RBAC {user} {verb} {resource} {' '.join(scope)}: {probe.stdout.strip()} {probe.stderr.strip()}")


def baseline():
    uid = identity()
    require(kube("get", "--raw=/readyz") == "ok", "API VIP 未就绪")
    inventory = json.loads(run("ansible-inventory", "-i", str(ANSIBLE / "inventories/pveprod/hosts.yml"),
                               "--list"))["_meta"]["hostvars"]
    nodes = {node["metadata"]["name"]: node for node in fetch("nodes")["items"]}
    require(set(nodes) == set(NODES), f"节点清单不匹配: {sorted(nodes)}")
    cidrs = set()
    for name, node in sorted(nodes.items()):
        spec, status = node["spec"], node["status"]
        require(any(item == {"type": "InternalIP", "address": ADDRESSES[name]}
                    for item in status["addresses"]), f"{name} InternalIP 不匹配")
        require(any(item["type"] == "Ready" and item["status"] == "True"
                    for item in status["conditions"]), f"{name} 未 Ready")
        node_cidr = ipaddress.ip_network(spec["podCIDR"])
        require(node_cidr.prefixlen == 24 and node_cidr.subnet_of(POD_CIDR) and
                node_cidr not in cidrs, f"{name} PodCIDR 错误或重复: {node_cidr}")
        cidrs.add(node_cidr)
        role = inventory[name]["k8s_node_role_name"].replace("_", "-")
        role_key = f"node-role.kubernetes.io/{role}"
        require(role_key in node["metadata"]["labels"], f"{name} 缺少 {role_key}")
        if role in ("control-plane", "storage"):
            require(any(t["key"] == role_key and t["effect"] == "NoSchedule"
                        for t in spec.get("taints", [])), f"{name} 缺少 {role_key}:NoSchedule")
        config = json.loads(kube("get", f"--raw=/api/v1/nodes/{name}/proxy/configz"))["kubeletconfig"]
        for field, inventory_key in (("systemReserved", "k8s_node_system_reserved"),
                                     ("kubeReserved", "k8s_node_kube_reserved"),
                                     ("evictionHard", "k8s_node_eviction_hard")):
            require(config[field] == inventory[name][inventory_key], f"{name} {field} 与节点基线不同")
        allocatable = status["allocatable"]
        require(all(allocatable.get(key) for key in ("cpu", "memory", "ephemeral-storage")),
                f"{name} 缺少节点 Allocatable")
        print(f"{name}: Ready {node_cidr} Allocatable {json.dumps(allocatable, sort_keys=True)}")

    require(not fetch("-n", "kube-system", "daemonsets", "-l", "k8s-app=kube-proxy")["items"],
            "出现了 kube-proxy DaemonSet")
    service_ip = fetch("service", "kubernetes")["spec"]["clusterIP"]
    require(ipaddress.ip_address(service_ip) in ipaddress.ip_network("192.168.20.0/24"),
            f"Kubernetes Service IP 超出登记网段: {service_ip}")
    for name in NODES[:3]:
        print(f"{name}: {etcd_health(name)}")
    for resource in ("ds/cilium", "deploy/cilium-operator", "deploy/coredns",
                     "deploy/hubble-relay", "deploy/hubble-ui"):
        print(kube("-n", "kube-system", "rollout", "status", resource, "--timeout=12s"))
    agents = [pod for pod in fetch("-n", "kube-system", "pods", "-l", "k8s-app=cilium")["items"]
              if not pod["metadata"].get("deletionTimestamp")]
    require(sorted(agent["spec"]["nodeName"] for agent in agents) == sorted(NODES),
            "Cilium agent 未在十节点各运行一个实例")
    for cilium in agents:
        name = cilium["metadata"]["name"]
        status = kube("-n", "kube-system", "exec", name, "-c", "cilium-agent", "--",
                      "cilium-dbg", "status", "--brief")
        print(f"{name}: {status}")
        settings = kube("-n", "kube-system", "exec", name, "-c", "cilium-agent", "--",
                        "cilium-dbg", "status", "--verbose")
        require(re.search(r"(?m)^KubeProxyReplacement:\s+True\b", settings),
                f"{name} 未启用完整 kube-proxy replacement")
    print(f"cluster UID {uid}, API {API}")
    return nodes


def network_probe():
    identity()
    namespace = "cnpl-0704-probe-" + uuid.uuid4().hex[:12]
    ns = json.loads(kube("create", "-f", "-", "-o", "json", data=json.dumps({
        "apiVersion": "v1", "kind": "Namespace",
        "metadata": {"name": namespace, "labels": {
            "app.kubernetes.io/part-of": "cnpl-0704-probe",
            "pod-security.kubernetes.io/enforce": "restricted",
            "pod-security.kubernetes.io/enforce-version": "v1.35",
        }},
    })))
    try:
        kube("-n", namespace, "create", "-f", str(Path(__file__).with_name("network.yaml")))
        # A rollout alone can succeed with zero Pods. Verify exact cross-node placement below.
        print(kube("-n", namespace, "rollout", "status", "ds/network-probe", "--timeout=180s",
                   timeout=210))
        pods = {p["spec"]["nodeName"]: p for p in fetch("-n", namespace, "pods")["items"]}
        require(set(pods) == set(NODES), "网络验收 Pod 未覆盖十节点")
        server = "network-probe." + namespace + ".svc.cluster.local"
        for idx, node in enumerate(NODES):
            src, dst = pods[node], pods[NODES[(idx + 1) % len(NODES)]]
            name, address = src["metadata"]["name"], dst["status"]["podIP"]
            require(ipaddress.ip_address(src["status"]["podIP"]) in POD_CIDR,
                    f"{name} 没有使用登记的 Pod CIDR")
            result = kube("-n", namespace, "exec", name, "--", "wget", "-q", "-T", "6",
                          "-O", "-", f"http://{address}:8080")
            require(result == dst["spec"]["nodeName"], f"跨节点 Pod 路径异常: {node} → {address}")
            result = kube("-n", namespace, "exec", name, "--", "wget", "-q", "-T", "6",
                          "-O", "-", f"http://{server}:8080")
            require(result in NODES, f"{node} Service/DNS 路径响应异常: {result}")
            print(f"{node}: Pod 跨节点、CoreDNS 与 ClusterIP 通过")
        ip = fetch("-n", namespace, "service", "network-probe")["spec"]["clusterIP"]
        require(ipaddress.ip_address(ip) in ipaddress.ip_network("192.168.20.0/24"),
                f"验收 Service IP 不在登记网段: {ip}")
        for node in ("infra01", "infra02"):
            response = run(*SSH, f"ops@{ADDRESSES[node]}", "curl", "-fsS", "-m", "6", f"http://{ip}:8080/")
            require(response in NODES, f"{node} 主机至 ClusterIP 异常: {response}")
            print(f"{node}: 主机至 ClusterIP 通过")
        probe = pods["infra01"]["metadata"]["name"]
        agent = next(p["metadata"]["name"] for p in
                     fetch("-n", "kube-system", "pods", "-l", "k8s-app=cilium",
                           "--field-selector=spec.nodeName=infra01")["items"])
        flows = kube("-n", "kube-system", "exec", agent, "-c", "cilium-agent", "--",
                     "hubble", "observe", "--since", "5m", "--pod", f"{namespace}/{probe}",
                     "--verdict", "FORWARDED")
        require(flows, "Hubble 未记录本批探测的 FORWARDED flow")
        print(f"Hubble: {len(flows.splitlines())} 条 probe FORWARDED flow")
    finally:
        current = kube("get", "namespace", namespace, "--ignore-not-found", "-o", "json")
        if current:
            require(json.loads(current)["metadata"]["uid"] == ns["metadata"]["uid"],
                    f"验收命名空间 UID 已改变，请核对: {namespace}")
            kube("delete", "namespace", namespace, "--wait=false")
            print(f"已请求清理本轮探测 namespace {namespace} ({ns['metadata']['uid']})")


def panels():
    identity()
    for ns, release in (("headlamp", "headlamp"), ("cattle-system", "rancher")):
        print(kube("-n", ns, "rollout", "status", "deploy/" + release, "--timeout=12s"))
    workspaces = {item["metadata"]["name"] for item in fetch("namespaces")["items"]}
    components = set()
    for ns in ("cattle-system", "cattle-fleet-system", "cattle-fleet-local-system"):
        if ns not in workspaces:
            continue
        print(kube("-n", ns, "get", "deploy", "-o", "wide"))
        for deployment in fetch("-n", ns, "deployments")["items"]:
            name = deployment["metadata"]["name"]
            components.add(name)
            expected = deployment["spec"].get("replicas", 1)
            status = deployment["status"]
            require(status.get("observedGeneration") == deployment["metadata"]["generation"] and
                    status.get("availableReplicas", 0) >= expected,
                    f"{ns}/{name} 未收敛")
    expected_components = {"rancher-webhook", "fleet-controller", "fleet-agent"}
    require(expected_components <= components,
            f"尚缺 Rancher 派生组件: {sorted(expected_components - components)}")
    url = fetch("settings.management.cattle.io", "server-url")["value"]
    require(url == "https://rancher.egon.top", f"Rancher server-url 当前为 {url!r}")
    local = fetch("clusters.management.cattle.io", "local")
    require(any(c["type"] == "Ready" and c["status"] == "True"
                for c in local["status"]["conditions"]), "Rancher local 集群未 Ready")
    for node in ("infra01", "infra02"):
        print(kube("describe", "node", node).split("Allocated resources:", 1)[-1].split("Events:", 1)[0])
    for service_account in ("headlamp", "headlamp-viewer"):
        user = f"system:serviceaccount:headlamp:{service_account}"
        authorization(user, "list", "nodes", True)
        authorization(user, "list", "pods", True, "--all-namespaces")
        authorization(user, "get", "pods", True, "--subresource=log", "-n", "kube-system")
        authorization(user, "list", "events", True, "--all-namespaces")
        authorization(user, "list", "secrets", False, "-n", "kube-system")
        authorization(user, "create", "deployments.apps", False, "-n", "default")
        authorization(user, "create", "pods", False, "--subresource=exec", "-n", "kube-system")
    print("Headlamp 只读身份授权与拒绝检查通过")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("check", choices=("baseline", "network", "panels", "tools"))
    cli = parser.parse_args()
    try:
        if cli.check == "tools":
            print(run("kubectl", "version", "--client"))
            print(run(str(ADMIN / ".local/bin/helm"), "version", "--short"))
        else:
            {"baseline": baseline, "network": network_probe, "panels": panels}[cli.check]()
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        sys.exit(str(exc))
