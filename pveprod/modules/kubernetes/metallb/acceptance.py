"""Prove MetalLB allocation, L2 speaker loss and reclamation with a disposable Service."""

import ipaddress
import json
import re
from contextlib import contextmanager
from time import monotonic, sleep
from uuid import uuid4

from metallb import (
    HOLD, INFRA, INTERFACE, KUBECONFIG, LOCK, MANAGEMENT, NS, OWNER, PART_OF, POOL,
    VIP_RANGE, arp_clear, get, kube, live_services, node_command, require, run, verify, write_json,
)

PORT = 8080
PROBE_POLICY = "cnpl-0704-panels"
HOLD_PATH = "/metadata/labels/" + HOLD.replace("/", "~1")


def poll(action, description, timeout=90):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        value = action()
        if value:
            return value
        sleep(1)
    raise ValueError(f"Time limit waiting for {description}")


def arping(vip):
    result = run("sudo", "-n", "arping", "-b", "-I", INTERFACE, "-c", "3", "-w", "4", vip, check=False)
    require(result.returncode in (0, 1), f"Could not query VIP ARP from admin: {vip}")
    return set(re.findall(r"\[([a-f0-9:]{17})\]", result.stdout.decode().lower()))


def node_macs():
    return {node: json.loads(node_command(node, "ip", "-j", "link", "show", "dev", INTERFACE).stdout)[0]["address"].lower()
            for node in INFRA}


class Probe:
    def __init__(self, state):
        self.name = "cnpl-0706-" + uuid4().hex[:10]
        self.directory = state / self.name
        self.directory.mkdir(mode=0o700)
        self.uid = None
        self.firewall = []
        self.result = {}

    def create(self, item):
        item["metadata"].setdefault("labels", {})[PART_OF] = OWNER
        return json.loads(kube("create", "-f", "-", "-o", "json", data=json.dumps(item).encode()).stdout)

    def setup(self):
        labels = {f"pod-security.kubernetes.io/{mode}": "restricted" for mode in ("enforce", "audit", "warn")}
        namespace = self.create({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": self.name, "labels": labels}})
        self.uid = namespace["metadata"]["uid"]
        self.create({"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": {
            "name": "web", "namespace": self.name,
        }, "spec": {"podSelector": {"matchLabels": {"app": "vip-test"}}, "policyTypes": ["Ingress"], "ingress": [{
            "from": [{"ipBlock": {"cidr": MANAGEMENT + "/32"}}], "ports": [{"protocol": "TCP", "port": PORT}],
        }]}})
        for node in INFRA:
            self.create(self.pod(node))
        kube("-n", self.name, "wait", "--for=condition=Ready", *[f"pod/{node}" for node in INFRA], "--timeout=180s")
        for node in INFRA:
            pod = get("pod", node, "-n", self.name)
            ip = ipaddress.IPv4Address(pod["status"]["podIP"])
            cidr = ipaddress.ip_network(get("node", node)["spec"]["podCIDR"])
            require(pod["spec"]["nodeName"] == node and ip in cidr, f"Unexpected probe Pod placement on {node}")
            rule = (f'rule family="ipv4" source address="{MANAGEMENT}/32" destination address="{ip}/32" '
                    f'port port="{PORT}" protocol="tcp" accept')
            fw = ("sudo", "-n", "firewall-cmd", f"--policy={PROBE_POLICY}")
            status = node_command(node, *fw, f"--query-rich-rule={rule}", check=False)
            require(status.returncode == 1, f"Probe forwarding rule already exists or cannot be inspected on {node}")
            node_command(node, *fw, f"--add-rich-rule={rule}", "--timeout=900")
            self.firewall.append((node, fw, rule))

    def pod(self, node):
        return {"apiVersion": "v1", "kind": "Pod", "metadata": {
            "name": node, "namespace": self.name, "labels": {"app": "vip-test"},
        }, "spec": {
            "nodeSelector": {"kubernetes.io/hostname": node}, "automountServiceAccountToken": False,
            "terminationGracePeriodSeconds": 2,
            "securityContext": {"runAsNonRoot": True, "runAsUser": 1000, "seccompProfile": {"type": "RuntimeDefault"}},
            "containers": [{"name": "web", "image": LOCK["probe_image"], "ports": [{"containerPort": PORT}],
                            "command": ["sh", "-ec", 'printf "%s\\n" "$1" > /tmp/index.html; exec httpd -f -p 8080 -h /tmp',
                                        "http", f"{self.name} {node}"],
                            "readinessProbe": {"exec": {"command": ["wget", "-qO-", "http://127.0.0.1:8080/"]},
                                               "periodSeconds": 2},
                            "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                                "capabilities": {"drop": ["ALL"]}},
                            "resources": {"requests": {"cpu": "10m", "memory": "16Mi"}, "limits": {"memory": "64Mi"}},
                            "volumeMounts": [{"name": "tmp", "mountPath": "/tmp"}]}],
            "volumes": [{"name": "tmp", "emptyDir": {"sizeLimit": "32Mi"}}],
        }}

    def service(self, vip=None):
        annotations = {"metallb.io/address-pool": POOL}
        if vip:
            annotations["metallb.io/loadBalancerIPs"] = vip
        self.create({"apiVersion": "v1", "kind": "Service", "metadata": {"name": "web", "namespace": self.name,
                                                                       "annotations": annotations}, "spec": {
            "type": "LoadBalancer", "externalTrafficPolicy": "Local", "allocateLoadBalancerNodePorts": False,
            "loadBalancerSourceRanges": [MANAGEMENT + "/32"], "selector": {"app": "vip-test"},
            "ports": [{"port": PORT, "targetPort": PORT, "protocol": "TCP"}],
        }})

        def assigned():
            svc = get("service", "web", "-n", self.name)
            ingress = svc["status"].get("loadBalancer", {}).get("ingress", [])
            if not ingress:
                return None
            require(len(ingress) == 1 and ingress[0]["ip"] in VIP_RANGE, "Service received an unexpected VIP")
            owner = svc["metadata"]["annotations"].get("metallb.io/ip-allocated-from-pool")
            if not owner:
                return None
            require(owner == POOL, "VIP controller attribution does not match MetalLB")
            return ingress[0]["ip"]

        return poll(assigned, "MetalLB VIP assignment")

    def l2_nodes(self):
        return {entry["node"] for item in get("servicel2statuses.metallb.io", "-n", NS)["items"]
                if (entry := item.get("status", {})).get("serviceNamespace") == self.name
                and entry.get("serviceName") == "web" and entry.get("node")}

    def request(self, vip):
        result = run("curl", "--noproxy", "*", "--interface", MANAGEMENT, "--fail", "--silent", "--show-error",
                     "--connect-timeout", "1", "--max-time", "2", f"http://{vip}:{PORT}/", check=False)
        if result.returncode:
            return None
        payload = result.stdout.decode().strip()
        require(payload in {f"{self.name} {node}" for node in INFRA}, f"Unexpected HTTP body at VIP {vip}")
        return payload.rsplit(" ", 1)[1]

    def assert_only_probe(self):
        services = live_services()
        require([(item["metadata"]["namespace"], item["metadata"]["name"]) for item in services] == [(self.name, "web")],
                "Speaker-loss exercise requires the disposable Service to be the only LoadBalancer")

    @contextmanager
    def hold_speaker(self, leader):
        self.assert_only_probe()
        node = get("node", leader)["metadata"]
        require(HOLD not in node["labels"], f"Node {leader} already has the speaker hold label")
        identity = {"op": "test", "path": "/metadata/uid", "value": node["uid"]}
        drop = json.dumps([identity, {"op": "test", "path": HOLD_PATH, "value": self.name},
                           {"op": "remove", "path": HOLD_PATH}])
        unit = self.name + "-restore"
        command = ("patch", "node", leader, "--request-timeout=15s", "--type=json", "-p")
        run("sudo", "-n", "systemd-run", f"--unit={unit}", "--on-active=180s", "--timer-property=AccuracySec=1s",
            "--property=Type=oneshot", "--uid=ops", "/usr/bin/kubectl", "--kubeconfig", KUBECONFIG, *command, drop)
        try:
            add = json.dumps([identity, {"op": "test", "path": "/metadata/resourceVersion", "value": node["resourceVersion"]},
                              {"op": "add", "path": HOLD_PATH, "value": self.name}])
            kube(*command, add)
            yield
        finally:
            current = get("node", leader)["metadata"]["labels"].get(HOLD)
            if current == self.name:
                kube(*command, drop)
            require(HOLD not in get("node", leader)["metadata"]["labels"], "Speaker hold remains; watchdog is armed")
            run("sudo", "-n", "systemctl", "stop", unit + ".timer", check=False)

    def failover(self, vip, leader, macs):
        other, = set(INFRA) - {leader}
        start = monotonic()
        attempts = []
        self.result["failoverAttempts"] = attempts
        with self.hold_speaker(leader):
            def on_other():
                response = self.request(vip)
                attempts.append({"elapsedSeconds": round(monotonic() - start, 3), "responseNode": response})
                return response == other

            poll(on_other, f"VIP HTTP recovery through {other}")
            recovered = attempts[-1]["elapsedSeconds"]
            poll(lambda: self.l2_nodes() == {other}, f"MetalLB status for {other}", timeout=30)
            check = arping(vip)
            require(check == {macs[other]}, f"ARP did not converge uniquely to {other}: {check}")

            def old_speaker_absent():
                pods = get("pods", "-n", NS, "--field-selector", f"spec.nodeName={leader}")["items"]
                return not any(owner["kind"] == "DaemonSet" and owner["name"] == "metallb-speaker"
                               for item in pods for owner in item["metadata"].get("ownerReferences", []))

            poll(old_speaker_absent, f"old speaker on {leader} to terminate", timeout=30)
        verify()
        return {"node": other, "mac": macs[other], "httpRecoverySeconds": recovered}

    def delete_service(self):
        kube("-n", self.name, "delete", "service", "web", "--ignore-not-found", "--wait", "--timeout=90s")

    def released(self, vip):
        poll(lambda: get("ipaddresspool.metallb.io", POOL, "-n", NS).get("status", {}).get("assignedIPv4") == 0,
             "pool assignment counter to return to zero")
        poll(lambda: not self.l2_nodes() and arp_clear(vip), "VIP ARP withdrawal")

    def save(self):
        write_json(self.directory / "checks.json", self.result)
        if self.uid:
            info = kube("-n", self.name, "get", "pods,services,events", "-o", "json", check=False)
            (self.directory / "objects.json").write_bytes(info.stdout)

    def clean(self):
        errors = []
        for node, fw, rule in reversed(self.firewall):
            node_command(node, *fw, f"--remove-rich-rule={rule}", check=False)
            queried = node_command(node, *fw, f"--query-rich-rule={rule}", check=False)
            if queried.returncode != 1:
                errors.append(f"Probe forwarding rule was not removed on {node}")
        if self.uid:
            namespace = get("namespace", self.name)["metadata"]
            require(namespace["uid"] == self.uid and namespace.get("labels", {}).get(PART_OF) == OWNER,
                    "Refusing to remove a namespace with different ownership")
            kube("delete", "namespace", self.name, "--wait", "--timeout=120s")
        require(not errors, "; ".join(errors))


def exercise(state):
    require(not live_services(), "Existing LoadBalancer Services prevent a scoped speaker-loss test")
    probe = Probe(state)
    print(f"Acceptance evidence: {probe.directory}", flush=True)
    try:
        probe.setup()
        vip = probe.service()
        leader = poll(lambda: probe.request(vip), "HTTP through the assigned VIP")
        poll(lambda: probe.l2_nodes() == {leader}, "initial MetalLB ServiceL2Status")
        macs = node_macs()
        require(arping(vip) == {macs[leader]}, "Initial VIP ARP response does not match the announcer")
        probe.result.update({"vip": vip, "initial": {"node": leader, "mac": macs[leader]}})
        probe.result["failover"] = probe.failover(vip, leader, macs)
        probe.delete_service()
        probe.released(vip)
        require(probe.service(vip) == vip, "The released VIP was not reusable")
        poll(lambda: probe.request(vip), "HTTP after VIP reallocation")
        probe.delete_service()
        probe.released(vip)
        probe.result["reclaimedAndReused"] = True
    except BaseException as error:
        probe.result["error"] = str(error)
        raise
    finally:
        try:
            probe.save()
        finally:
            probe.clean()
            probe.result["cleanupComplete"] = True
            write_json(probe.directory / "checks.json", probe.result)
    print(f"VIP assignment, ARP, HTTP speaker failover and reclamation passed: {probe.directory}")
