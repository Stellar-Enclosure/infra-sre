"""Build and verify the stage 08 internal Gateway on the registered cluster."""

import json
from collections import Counter
from pathlib import Path
from subprocess import CalledProcessError
import sys
from time import monotonic

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "kubernetes" / "metallb"))
from acceptance import Probe, arping, node_macs, poll
from metallb import INFRA, MANAGEMENT, NODE_KEY, NS as METALLB, POOL, baseline, get, kube, live_services, node_command, require, run, verify, write_json

NAMESPACE = "cnpl-0801"
GATEWAY = "internal"
SERVICE = "cilium-gateway-internal"
HOST = "gateway-08.k8s.internal.egon.top"
VIP = "172.22.92.201"
CA = Path.home() / ".cnpl-pki/root/ca.crt"
CERT = Path.home() / ".cnpl-pki/issued" / HOST
SOURCES = {MANAGEMENT + "/32", "10.77.21.0/24"}
PVE_SOURCE = "172.22.92.1/32"


class GatewayProbe(Probe):
    def assert_only_probe(self):
        names = {(obj["metadata"]["namespace"], obj["metadata"]["name"]) for obj in live_services()}
        require(names == {(self.name, SERVICE)}, "Another LoadBalancer Service is active. Speaker test aborted.")


def apply(obj):
    kube("apply", "--server-side", "--field-manager", NAMESPACE, "-f", "-", data=json.dumps(obj).encode())


def installed():
    result = kube("-n", NAMESPACE, "get", "gateway", GATEWAY, "--ignore-not-found", "-o", "name").stdout
    return bool(result)


def assert_only_gateway():
    services = {(obj["metadata"]["namespace"], obj["metadata"]["name"]) for obj in live_services()}
    require(services <= {(NAMESPACE, SERVICE)}, "An unrelated LoadBalancer Service is active")


def open_gateway_input():
    for node in INFRA:
        for source in sorted(SOURCES | {PVE_SOURCE}):
            for port in (443,) if source == PVE_SOURCE else (80, 443):
                rule = (f'rule family="ipv4" source address="{source}" destination address="{VIP}/32" '
                        f'port port="{port}" protocol="tcp" accept')
                for mode in ((), ("--permanent",)):
                    args = ("sudo", "-n", "firewall-cmd", *mode, "--zone=public")
                    status = node_command(node, *args, f"--query-rich-rule={rule}", check=False)
                    require(status.returncode in (0, 1), f"Failed to read the Gateway input rules on {node}")
                    if status.returncode == 1:
                        node_command(node, *args, f"--add-rich-rule={rule}")


def setup(probe):
    assert_only_gateway()
    require(not get("ingress", "-A")["items"], "Review ingress source policy for the existing Ingress resources")
    require(all(obj["metadata"]["name"] == GATEWAY and obj["metadata"]["namespace"] == NAMESPACE
                for obj in get("gateway", "-A")["items"]), "Review ingress source policy for the existing Gateways")
    if not installed():
        require(not arping(VIP), f"VIP {VIP} is already responding on the LAN")
    if not (CERT / "server.crt").exists():
        run(HERE.parents[1] / "ansible/scripts/manage-pki.sh", "issue", HOST, VIP)
    kube("apply", "--server-side", "--field-manager", NAMESPACE, "-f", HERE / "gateway.yaml")
    secret = kube("-n", NAMESPACE, "create", "secret", "tls", "gateway-tls", "--dry-run=client", "-o", "json",
                  "--cert", str(CERT / "fullchain.crt"), "--key", str(CERT / "server.key")).stdout
    apply(json.loads(secret))
    for node in INFRA:
        apply(probe.pod(node))
    apply({"apiVersion": "v1", "kind": "Service", "metadata": {"name": "probe", "namespace": NAMESPACE},
           "spec": {"selector": {"app": "vip-test"}, "ports": [{"port": 8080, "targetPort": 8080}]}})
    apply({"apiVersion": "gateway.networking.k8s.io/v1", "kind": "HTTPRoute",
           "metadata": {"name": "probe", "namespace": NAMESPACE}, "spec": {
               "hostnames": [HOST], "parentRefs": [{"name": GATEWAY}],
               "rules": [{"matches": [{"path": {"type": "Exact", "value": "/"}}],
                          "backendRefs": [{"name": "probe", "port": 8080}]}]}})


def request(scheme="https", path="/"):
    port = 443 if scheme == "https" else 80
    return run("curl", "--noproxy", "*", "--interface", MANAGEMENT, "--cacert", CA,
               "--resolve", f"{HOST}:{port}:{VIP}", "--connect-timeout", "1", "--max-time", "3",
               "--silent", "--show-error", "--write-out", "\n%{http_code}", f"{scheme}://{HOST}{path}", check=False)


def response(scheme="https", path="/"):
    result = request(scheme, path)
    body, _, status = result.stdout.decode().rpartition("\n")
    return status, body.strip()


def announcer():
    return {status["node"] for item in get("servicel2statuses.metallb.io", "-n", METALLB)["items"]
            if (status := item.get("status", {})).get("serviceNamespace") == NAMESPACE
            and status.get("serviceName") == SERVICE and status.get("node")}


def route_ready():
    route = get("httproute", "probe", "-n", NAMESPACE)
    parents = route.get("status", {}).get("parents", [])
    return bool(parents) and all({"Accepted", "ResolvedRefs"} <= {c["type"] for c in parent.get("conditions", [])
                        if c["status"] == "True"} for parent in parents)


def main():
    baseline()
    verify()
    state = Path(sys.argv[1])
    probe = GatewayProbe(state)
    probe.name = NAMESPACE
    setup(probe)
    kube("-n", NAMESPACE, "wait", "--for=condition=Ready", *["pod/" + node for node in INFRA], "--timeout=180s")
    kube("-n", NAMESPACE, "wait", "--for=condition=Programmed", f"gateway/{GATEWAY}", "--timeout=180s")
    poll(route_ready, "accepted HTTPRoute with resolved references")
    svc = get("svc", SERVICE, "-n", NAMESPACE)
    require(svc["status"]["loadBalancer"]["ingress"][0]["ip"] == VIP
            and svc["metadata"]["annotations"].get("metallb.io/ip-allocated-from-pool") == POOL,
            "Gateway LoadBalancer is missing the assigned MetalLB VIP")
    require(set(svc["spec"]["loadBalancerSourceRanges"]) == SOURCES | {PVE_SOURCE}
            and svc["spec"]["allocateLoadBalancerNodePorts"] is False
            and not any(port.get("nodePort") for port in svc["spec"]["ports"]), "Gateway ingress restrictions differ")
    open_gateway_input()
    good = {f"{NAMESPACE} {node}" for node in INFRA}
    poll(lambda: response()[0] == "200", "Gateway HTTPS with a trusted certificate")
    require(response("http")[0] == "200" and response(path="/outside-probe")[0] == "404", "HTTP or route rejection failed")
    counts = Counter(response()[1] for _ in range(20))
    require(set(counts) == good, f"Gateway did not reach both healthy backends: {counts}")
    denied = {}
    for node, address in (("worker01", "172.22.92.109"), ("gitlab", "172.22.92.13")):
        restricted = run("ssh", "-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "IdentitiesOnly=yes",
                         "-i", NODE_KEY, "ops@" + address,
                         f"curl --noproxy '*' -ksS --resolve {HOST}:443:{VIP} --connect-timeout 2 --max-time 4 -o /dev/null -w '%{{http_code}}' https://{HOST}/",
                         check=False)
        code = restricted.stdout.decode()
        require((code == "000" and restricted.returncode in (7, 28, 35, 52, 56))
                or (code == "403" and restricted.returncode == 0), f"Unapproved {node} Gateway response: {code}")
        denied[node] = code
    leader, = poll(lambda: announcer() if len(announcer()) == 1 else None, "a single MetalLB announcer")
    macs = node_macs()
    require(arping(VIP) == {macs[leader]}, "Initial VIP MAC mismatch")
    other, = set(INFRA) - {leader}
    attempts = []
    start = monotonic()
    arp_samples = []
    with probe.hold_speaker(leader):
        def shifted():
            status, body = response()
            attempts.append({"seconds": round(monotonic() - start, 3), "http": status, "responder": body})
            return status == "200" and body in good and announcer() == {other}

        poll(shifted, f"HTTPS through VIP announced by {other}")

        def old_speaker_stopped():
            pods = get("pods", "-n", METALLB, "--field-selector", f"spec.nodeName={leader}")["items"]
            return not any(owner["kind"] == "DaemonSet" and owner["name"] == "metallb-speaker"
                           for item in pods for owner in item["metadata"].get("ownerReferences", []))

        poll(old_speaker_stopped, f"previous MetalLB speaker on {leader} to stop", timeout=35)

        def switched_arp():
            observed = arping(VIP)
            arp_samples.append({"seconds": round(monotonic() - start, 3), "macs": sorted(observed)})
            write_json(probe.directory / "arp-samples.json", arp_samples)
            return observed == {macs[other]} and announcer() == {other} and response()[0] == "200"

        poll(switched_arp, f"unique ARP and HTTPS on {other}", timeout=30)
    verify()
    result = {"vip": VIP, "httpsHostname": HOST, "initialNode": leader, "newNode": other, "macs": macs,
              "backendResponses": counts, "deniedSources": denied, "failoverAttempts": attempts,
              "arpSamples": arp_samples}
    write_json(probe.directory / "checks.json", result)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, CalledProcessError) as error:
        if isinstance(error, CalledProcessError):
            print(error.stderr.decode(errors="replace"), file=sys.stderr)
        sys.exit(str(error))
