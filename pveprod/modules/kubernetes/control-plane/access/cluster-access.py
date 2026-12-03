#!/usr/bin/env python3
"""Stage or withdraw the three temporary ProdPVE92 console NodePorts."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
API = "https://api.k8s.internal.egon.top:6443"
PVE = "172.22.92.1"
INFRA = {"172.22.92.104", "172.22.92.105"}
DOMAINS = ("console.k8s.internal.egon.top", "rancher.egon.top")
CONSOLE_CA = HERE.parents[3] / "ansible/files/pki/cnpl-lab-root-ca.crt"
OWNER = "cnpl-07-04-access"
UID_ANNOTATION = "cnpl.egon.top/cluster-uid"
CONSOLES = (
    ("headlamp", "headlamp", "headlamp", 4466),
    ("kube-system", "hubble-ui", "cilium", 8081),
    ("cattle-system", "rancher", "rancher", 80),
)


def run(*args: str, data: str | None = None) -> str:
    return subprocess.run(
        args, check=True, stdout=subprocess.PIPE, text=True, input=data,
    ).stdout


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


class Cluster:
    def __init__(self, kubeconfig: Path, uid_file: Path) -> None:
        self.kubeconfig = kubeconfig
        for path in (kubeconfig, uid_file):
            require(
                path.is_file() and not path.is_symlink()
                and path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o077 == 0,
                f"{path} 必须由当前用户独占。",
            )
        self.uid = uid_file.read_text().strip()
        require(str(uuid.UUID(self.uid)) == self.uid, "集群 UID 文件格式错误。")
        config = self.json("config", "view", "--minify")
        require(
            [cluster["cluster"]["server"] for cluster in config["clusters"]] == [API]
            and not config["clusters"][0]["cluster"].get("insecure-skip-tls-verify"),
            f"kubeconfig 必须通过可信 TLS 连接 {API}。",
        )
        actual_uid = self.get("namespace", "kube-system")["metadata"]["uid"]
        require(actual_uid == self.uid, f"kube-system UID 不符，实际为 {actual_uid}。")

    def kubectl(self, *args: str, data: str | None = None) -> str:
        return run("kubectl", f"--kubeconfig={self.kubeconfig}", "--request-timeout=20s", *args, data=data)

    def json(self, *args: str) -> dict:
        return json.loads(self.kubectl(*args, "-o", "json"))

    def get(self, *args: str, optional: bool = False) -> dict:
        result = self.kubectl("get", *args, "-o", "json", f"--ignore-not-found={str(optional).lower()}")
        return json.loads(result) if result.strip() else {}

    def verify_owner(self, obj: dict) -> None:
        metadata = obj["metadata"]
        require(
            metadata.get("labels", {}).get("app.kubernetes.io/managed-by") == OWNER
            and metadata.get("annotations", {}).get(UID_ANNOTATION) == self.uid,
            f"{metadata.get('namespace')}/{metadata['name']} 的现有对象不属于本批。",
        )

    def resource(self, kind: str, api_version: str, name: str, namespace: str, spec: dict) -> dict:
        return {
            "apiVersion": api_version,
            "kind": kind,
            "metadata": {
                "name": name,
                "namespace": namespace,
                "labels": {"app.kubernetes.io/managed-by": OWNER},
                "annotations": {UID_ANNOTATION: self.uid},
            },
            "spec": spec,
        }

    def reconcile(self, manifest: dict, validate_only: bool = False) -> None:
        metadata = manifest["metadata"]
        kind = "ciliumnetworkpolicy" if manifest["kind"] == "CiliumNetworkPolicy" else "service"
        existing = self.get(kind, metadata["name"], "-n", metadata["namespace"], optional=True)
        if existing:
            self.verify_owner(existing)
        args = ["apply", "--server-side", f"--field-manager={OWNER}", "-f", "-"]
        if validate_only:
            args.append("--dry-run=server")
        print(self.kubectl(*args, data=json.dumps(manifest)).strip())

    def withdraw(self) -> None:
        # Keep endpoint protection in place until all NodePort Services have been withdrawn.
        for kind in ("service", "ciliumnetworkpolicy"):
            for namespace, base, _, _ in CONSOLES:
                name = f"cnpl-07-04-{base}"
                obj = self.get(kind, name, "-n", namespace, optional=True)
                if obj:
                    self.verify_owner(obj)
                    print(self.kubectl("delete", kind, name, "-n", namespace).strip())

    def get_console(
        self, namespace: str, name: str, release: str, target_port: int
    ) -> tuple[dict, list[tuple[str, str]], dict]:
        upstream = self.get("service", name, "-n", namespace)
        annotations = upstream["metadata"].get("annotations", {})
        require(
            annotations.get("meta.helm.sh/release-name") == release
            and annotations.get("meta.helm.sh/release-namespace") == namespace,
            f"{namespace}/{name} 不是预期 Helm release 的 Service。",
        )
        service_spec = upstream["spec"]
        selector = service_spec.get("selector", {})
        expected_selectors = {
            "headlamp": {"app.kubernetes.io/name": "headlamp", "app.kubernetes.io/instance": "headlamp"},
            "hubble-ui": {"k8s-app": "hubble-ui"},
            "rancher": {"app": "rancher"},
        }
        require(
            service_spec["type"] == "ClusterIP" and selector == expected_selectors[name],
            f"{namespace}/{name} 的 Service 或 selector 变更。",
        )
        ports = service_spec["ports"]
        http = [port for port in ports if port.get("name") == "http"]
        port = http[0] if len(http) == 1 else ports[0] if len(ports) == 1 else {}
        require(port.get("protocol") == "TCP" and port.get("port") == 80, f"{namespace}/{name} 缺少 HTTP 服务端口。")
        endpoints = self.get(
            "endpointslices.discovery.k8s.io", "-n", namespace, "-l", f"kubernetes.io/service-name={name}"
        )
        pods = []
        for item in endpoints["items"]:
            ready = [endpoint for endpoint in item["endpoints"] if endpoint.get("conditions", {}).get("ready")]
            if not ready:
                continue
            actual_ports = {
                entry.get("port") for entry in item["ports"]
                if entry.get("name") == port.get("name") and entry.get("protocol") == "TCP"
            }
            require(actual_ports == {target_port}, f"{namespace}/{name} 的 Pod 目标端口变更。")
            for endpoint in ready:
                pod_name = endpoint["targetRef"]["name"]
                pod = self.get("pod", pod_name, "-n", namespace)
                require(
                    not pod["spec"].get("hostNetwork") and pod["status"].get("hostIP") in INFRA,
                    f"{namespace}/{pod_name} 必须是 infra 节点上的普通 Pod。",
                )
                pods.append((pod["spec"]["nodeName"], pod_name))
        require(bool(pods), f"{namespace}/{name} 无 Ready 后端。")

        resource_name = f"cnpl-07-04-{name}"
        policy_spec = {
            "endpointSelector": {"matchLabels": selector},
            "ingress": [
                {"fromCIDR": [f"{PVE}/32"], "toPorts": [{"ports": [{"port": str(target_port), "protocol": "TCP"}]}]},
            ],
        }
        if name == "rancher":
            # Fleet imports local through rancher-internal. The aggregated API uses its own port;
            # Cilium also reports control-plane host traffic as remote-node.
            policy_spec["ingress"].extend((
                {"fromEntities": ["kube-apiserver"], "toPorts": [{"ports": [{"port": "444", "protocol": "TCP"}]}]},
                {
                    "fromEndpoints": [{"matchLabels": {
                        "k8s:io.kubernetes.pod.namespace": "cattle-fleet-system",
                        "io.cilium.k8s.policy.serviceaccount": "fleet-controller",
                    }}],
                    "toPorts": [{"ports": [{"port": "444", "protocol": "TCP"}]}],
                },
                {
                    "fromEntities": ["kube-apiserver", "remote-node"],
                    "toPorts": [{"ports": [{"port": "6666", "protocol": "TCP"}]}],
                },
            ))
        policy = self.resource("CiliumNetworkPolicy", "cilium.io/v2", resource_name, namespace, policy_spec)
        sibling = self.resource("Service", "v1", resource_name, namespace, {
            "type": "NodePort",
            "externalTrafficPolicy": "Local",
            "selector": selector,
            "ports": [{"name": "http", "protocol": "TCP", "port": port["port"], "targetPort": port["targetPort"]}],
        })
        return policy, pods, sibling

    def wait_for_policy(self, namespace: str, name: str, pods: list[tuple[str, str]]) -> None:
        deadline = time.monotonic() + 90
        for node, pod in pods:
            agents = self.get("pods", "-n", "kube-system", "-l", "k8s-app=cilium", "--field-selector", f"spec.nodeName={node}")
            running = [item["metadata"]["name"] for item in agents["items"] if item["status"]["phase"] == "Running"]
            require(len(running) == 1, f"{node} 的 Cilium agent 不唯一。")
            while True:
                cep = self.get("ciliumendpoint", pod, "-n", namespace, optional=True)
                endpoint_id = cep.get("status", {}).get("id")
                if endpoint_id:
                    raw = self.kubectl(
                        "-n", "kube-system", "exec", running[0], "-c", "cilium-agent", "--",
                        "cilium-dbg", "endpoint", "get", str(endpoint_id), "-o", "json",
                    )
                    endpoint = json.loads(raw)[0]["status"]
                    realized = endpoint.get("policy", {}).get("realized", {})
                    realized_rules = realized.get("l4", {}).get("ingress", [])
                    origins = [
                        label for rule in realized_rules
                        for group in (rule.get("derived-from-rules") or [])
                        for label in group
                    ]
                    if realized.get("policy-enabled") in ("ingress", "both") and any(
                        label.endswith(f"policy.name={name}") for label in origins
                    ):
                        break
                require(time.monotonic() < deadline, f"{namespace}/{pod} 未实现预期 {name} ingress CNP。")
                time.sleep(2)

    def access_ports(self, apply: bool) -> dict[str, int]:
        config = self.get("configmap", "cilium-config", "-n", "kube-system")["data"]
        require(
            config.get("kube-proxy-replacement") == "true"
            and set(config.get("nodeport-addresses", "").split(",")) == {f"{ip}/32" for ip in INFRA}
            and config.get("enable-policy", "default") != "never",
            "Cilium 必须启用策略和 kube-proxy replacement，且 NodePort 地址只包含 infra01/02。",
        )
        desired = [self.get_console(*console) for console in CONSOLES]
        if apply:
            for policy, _, sibling in desired:
                self.reconcile(policy, validate_only=True)
                self.reconcile(sibling, validate_only=True)
            for policy, _, _ in desired:
                self.reconcile(policy)
        for policy, pods, _ in desired:
            metadata = policy["metadata"]
            active = self.get("ciliumnetworkpolicy", metadata["name"], "-n", metadata["namespace"])
            self.verify_owner(active)
            require(active["spec"] == policy["spec"], f"{metadata['namespace']}/{metadata['name']} CNP 已变更。")
            self.wait_for_policy(metadata["namespace"], metadata["name"], pods)
        if apply:
            for _, _, sibling in desired:
                self.reconcile(sibling)

        ports = {}
        for _, _, sibling in desired:
            metadata = sibling["metadata"]
            svc = self.get("service", metadata["name"], "-n", metadata["namespace"])
            self.verify_owner(svc)
            spec = svc["spec"]
            require(
                spec["type"] == "NodePort" and spec["externalTrafficPolicy"] == "Local"
                and spec["selector"] == sibling["spec"]["selector"] and len(spec["ports"]) == 1
                and spec["ports"][0]["protocol"] == "TCP"
                and spec["ports"][0]["name"] == "http"
                and spec["ports"][0]["targetPort"] == sibling["spec"]["ports"][0]["targetPort"]
                and 30000 <= spec["ports"][0].get("nodePort", 0) <= 32767,
                f"{metadata['namespace']}/{metadata['name']} NodePort 配置不符。",
            )
            ports[metadata["name"].removeprefix("cnpl-07-04-")] = spec["ports"][0]["nodePort"]
        return ports

    def verify_rancher_call_home(self) -> None:
        # Probe without --resolve or -k, using the same CA mount as Rancher's strict TLS mode.
        actual = self.kubectl(
            "-n", "cattle-system", "exec", "deployment/rancher", "-c", "rancher", "--", "curl",
            "--noproxy", "*", "--fail", "--silent", "--show-error", "--max-time", "15",
            "--cacert", "/etc/rancher/ssl/cacerts.pem", "-w", "\n%{remote_ip}",
            "https://rancher.egon.top/ping",
        )
        require(actual.split() == ["pong", PVE], "Rancher Pod 未通过私有 DNS 和可信 TLS 回连 PVE。")
        print("Rancher Pod: private DNS, CA verification and /ping passed.")


def stage_cluster(cluster: Cluster, output: Path, tls_dir: Path) -> None:
    require(not output.exists() and not output.is_symlink(), f"请指定尚不存在的导出目录 {output}。")
    output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    work = Path(tempfile.mkdtemp(prefix=".pve-07-04-", dir=output.parent))
    try:
        require(tls_dir.is_dir() and tls_dir.stat().st_uid == os.getuid() and tls_dir.stat().st_mode & 0o077 == 0,
                f"{tls_dir} 必须是当前用户独占的 TLS 材料目录。")
        ca = tls_dir / "ca.crt"
        shutil.copyfile(ca, work / "ca.crt")
        shutil.copyfile(tls_dir / "console.htpasswd", work / "console.htpasswd")
        for domain in DOMAINS:
            chain, key = tls_dir / f"{domain}.crt", tls_dir / f"{domain}.key"
            require(key.is_file() and not key.is_symlink() and key.stat().st_uid == os.getuid()
                    and key.stat().st_mode & 0o077 == 0, f"{key} 必须由当前用户独占。")
            trust = CONSOLE_CA if domain == DOMAINS[0] else ca
            run("openssl", "verify", "-CAfile", str(trust), "-untrusted", str(chain),
                "-purpose", "sslserver", "-verify_hostname", domain, str(chain))
            cert_public = run("openssl", "x509", "-pubkey", "-noout", "-in", str(chain))
            key_public = run("openssl", "pkey", "-pubout", "-in", str(key))
            require(cert_public == key_public, f"{domain} 证书与私钥不匹配。")
            shutil.copyfile(chain, work / f"{domain}.crt")
            shutil.copyfile(key, work / f"{domain}.key")

        ports = cluster.access_ports(apply=True)
        template = (HERE / "nginx.conf.in").read_text()
        for name, port in ports.items():
            template = template.replace(f"@{name.upper().replace('-', '_')}_PORT@", str(port))
        (work / "nginx.conf").write_text(template)
        (work / "ports.json").write_text(json.dumps({"clusterUID": cluster.uid, "ports": ports}, indent=2) + "\n")
        shutil.copyfile(HERE / "pve-access.sh", work / "pve-access.sh")
        os.chmod(work / "pve-access.sh", 0o700)
        for path in work.glob("*.key"):
            os.chmod(path, 0o600)
        work.rename(output)
        print(f"Exported {output}. Transfer it to a root-only temporary directory on ProdPVE92.")
    finally:
        if work.exists():
            shutil.rmtree(work)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kubeconfig", type=Path, default=Path("/home/ops/.kube/pveprod-07-04.conf"))
    parser.add_argument("--uid-file", type=Path, default=Path("/home/ops/.kube/pveprod-07-04.uid"))
    subcommands = parser.add_subparsers(dest="action", required=True)
    stage = subcommands.add_parser("stage")
    stage.add_argument("--output", type=Path, required=True)
    stage.add_argument("--tls-dir", type=Path, required=True)
    subcommands.add_parser("verify")
    subcommands.add_parser("withdraw")
    args = parser.parse_args()
    os.umask(0o077)
    cluster = Cluster(args.kubeconfig, args.uid_file)
    if args.action == "stage":
        stage_cluster(cluster, args.output, args.tls_dir)
    elif args.action == "verify":
        print(json.dumps({"clusterUID": cluster.uid, "ports": cluster.access_ports(apply=False)}, indent=2))
        cluster.verify_rancher_call_home()
    else:
        cluster.withdraw()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
