#!/usr/bin/env python3
"""Publish Stage 12 listeners and attest the established Gateway source boundary."""
import copy
import json
from pathlib import Path
import shlex
import subprocess
import sys
import time

NS = "observability"
INGRESS = "cnpl-0801"
GATEWAY = "internal"
VIP = "172.22.92.201"
GROUP = "gateway.networking.k8s.io"
COMPONENTS = ("grafana", "prometheus", "alertmanager", "ingest")
FQDN = ".k8s.internal.egon.top"
EDGE = "stage12-edge"
CLUSTER_UID = "d0273516-a649-4372-8292-01e7b69f9b79"
PROBE = "stage12-source-check"
PROBE_PATH = "/.well-known/cnpl-stage12-source-check"
CA = Path.home() / ".cnpl-pki/root/ca.crt"
ADDED = ("172.22.92.11/32", "172.22.92.12/32", "172.22.92.13/32", "172.22.92.14/32")
ORIGINAL = ("172.22.92.15/32", "10.77.21.0/24", "172.22.92.1/32")
OWNER = {"app.kubernetes.io/part-of": "pveprod-stage12"}
OLD_HOSTS = {
    "gateway-08" + FQDN, "console" + FQDN, "rancher.egon.top", "dashboard" + FQDN,
    "hubble" + FQDN, "rabbit-test" + FQDN, "rabbit-prod" + FQDN, "redis" + FQDN,
    "argocd" + FQDN, "baseline-test" + FQDN, "baseline-prod" + FQDN,
}
SOURCE = r"(?:.*,\s*)?172\.22\.92\.(?:11|12|13|14)"
KUBE = ("kubectl", "--kubeconfig", str(Path.home() / ".kube/pveprod-07-04.conf"), "--request-timeout=20s")
SSH_KEY = Path.home() / ".ssh/cnpl_pve9_deploy"
GATEWAY_NODES = ("172.22.92.104", "172.22.92.105")
LEGACY_PATHS = {
    "gateway-08" + FQDN: ("/",), "console" + FQDN: ("/dashboard/", "/hubble/"),
    "rancher.egon.top": ("/ping",), "dashboard" + FQDN: ("/", "/dashboard/"),
    "hubble" + FQDN: ("/", "/hubble/"), "rabbit-test" + FQDN: ("/",), "rabbit-prod" + FQDN: ("/",),
    "redis" + FQDN: ("/",), "argocd" + FQDN: ("/",),
    "baseline-test" + FQDN: ("/", "/api/health"), "baseline-prod" + FQDN: ("/", "/api/health"),
}


def execute(*args, data=None):
    result = subprocess.run(args, input=data, text=True, capture_output=True, timeout=28, check=False)
    if result.returncode:
        raise RuntimeError(f"{args[0]} failed ({result.returncode}) {result.stderr.strip()}")
    return result.stdout


def remote(address, args):
    return ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=4",
            "-i", str(SSH_KEY), f"ops@{address}", shlex.join(args)]


def get(*args):
    return json.loads(execute(*KUBE, "get", *args, "-o", "json"))


def apply(documents):
    payload = json.dumps({"apiVersion": "v1", "kind": "List", "items": documents})
    execute(*KUBE, "apply", "--server-side", "--dry-run=server", "--field-manager=cnpl-stage12-gateway",
            "-f", "-", data=payload)
    print(execute(*KUBE, "apply", "--server-side", "--field-manager=cnpl-stage12-gateway",
                  "-f", "-", data=payload).strip(), flush=True)


def test_patch(resource, options, current, edits):
    revision = current["metadata"]["resourceVersion"]
    operations = [{"op": "test", "path": "/metadata/resourceVersion", "value": revision}, *edits]
    execute(*KUBE, "patch", resource, *options, "--type=json", "-p", json.dumps(operations), "--dry-run=server")
    execute(*KUBE, "patch", resource, *options, "--type=json", "-p", json.dumps(operations))


def wait_for(check, message, timeout=100):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return
        time.sleep(2)
    raise RuntimeError(message)


def route(name, namespace, hostname, listener, matches):
    return {
        "apiVersion": GROUP + "/v1", "kind": "HTTPRoute",
        "metadata": {"name": name, "namespace": namespace, "labels": OWNER},
        "spec": {
            "parentRefs": [{"name": GATEWAY, "namespace": INGRESS, "sectionName": listener}],
            "hostnames": [hostname],
            "rules": [{
                "matches": matches,
                "backendRefs": [{"name": EDGE, "namespace": NS, "port": 8080}],
            }],
        },
    }


def route_ready(document):
    meta = document["metadata"]
    listener = document["spec"]["parentRefs"][0]["sectionName"]
    observed = get("httproute", meta["name"], "-n", meta["namespace"])
    generation = observed["metadata"]["generation"]
    for parent in observed.get("status", {}).get("parents", []):
        if parent["parentRef"].get("sectionName") != listener:
            continue
        conditions = {
            entry["type"]: entry["status"] for entry in parent["conditions"]
            if entry.get("observedGeneration", generation) == generation
        }
        if conditions.get("Accepted") == conditions.get("ResolvedRefs") == "True":
            return True
    return False


def ensure_routes(documents):
    apply(documents)
    wait_for(lambda: all(route_ready(item) for item in documents), "HTTPRoute parents not ready")


def grant(name, froms, targets):
    return {
        "apiVersion": GROUP + "/v1", "kind": "ReferenceGrant",
        "metadata": {"name": name, "namespace": NS, "labels": OWNER},
        "spec": {"from": froms, "to": targets},
    }


def gateway():
    return get("gateway", GATEWAY, "-n", INGRESS)


def stage_routes():
    names = list(COMPONENTS)
    secret_grant = grant("stage12-gateway-tls", [{"group": GROUP, "kind": "Gateway", "namespace": INGRESS}],
                         [{"group": "", "kind": "Secret", "name": f"stage12-{name}-tls"} for name in names])
    apply([secret_grant])
    desired = [
        {
            "name": f"stage12-{name}",
            "hostname": name + FQDN,
            "port": 443,
            "protocol": "HTTPS",
            "allowedRoutes": {"kinds": [{"group": GROUP, "kind": "HTTPRoute"}], "namespaces": {
                "from": "Selector", "selector": {"matchLabels": {"kubernetes.io/metadata.name": NS}},
            }},
            "tls": {"mode": "Terminate", "certificateRefs": [{
                "group": "", "kind": "Secret", "name": f"stage12-{name}-tls", "namespace": NS,
            }]},
        }
        for name in names
    ]
    current = gateway()
    listeners = current["spec"]["listeners"]
    additions = []
    for expected in desired:
        current_by_name = [item for item in listeners if item["name"] == expected["name"]]
        if current_by_name:
            if current_by_name != [expected]:
                raise RuntimeError(f"Unexpected existing listener {expected['name']}")
        else:
            if any(item.get("hostname") == expected["hostname"] for item in listeners):
                raise RuntimeError(f"Listener hostname collision {expected['hostname']}")
            additions.append({"op": "add", "path": "/spec/listeners/-", "value": expected})
    if additions:
        test_patch("gateway", (GATEWAY, "-n", INGRESS), current, additions)
    ensure_routes([
        route(f"stage12-{name}", NS, name + FQDN, f"stage12-{name}", [{"path": {"type": "PathPrefix", "value": "/"}}])
        for name in names
    ])
    print(f"Four HTTPS listeners and routes accepted at {VIP}")


def guard_documents():
    legacy_listeners = {
        item["name"]: item["hostname"] for item in gateway()["spec"]["listeners"]
        if item["protocol"] == "HTTPS" and item["port"] == 443 and not item["name"].startswith("stage12-")
    }
    if set(legacy_listeners.values()) != OLD_HOSTS or len(legacy_listeners) != len(OLD_HOSTS):
        raise RuntimeError("Unexpected legacy listeners; resolve their source guard ownership first")
    paths = {name: [] for name in legacy_listeners}
    for item in get("httproute", "-A")["items"]:
        metadata = item["metadata"]
        if metadata.get("labels", {}).get("app.kubernetes.io/part-of") == OWNER["app.kubernetes.io/part-of"]:
            continue
        specification = item["spec"]
        attached = []
        for parent in specification.get("parentRefs", []):
            if parent["name"] != GATEWAY or parent.get("namespace", metadata["namespace"]) != INGRESS:
                continue
            section = parent.get("sectionName")
            if section is None:
                attached.extend(name for name, host in legacy_listeners.items() if host in specification.get("hostnames", []))
            elif section in legacy_listeners:
                attached.append(section)
        for listener in set(attached):
            for rule in specification["rules"]:
                for original in rule.get("matches") or [{}]:
                    match = copy.deepcopy(original)
                    headers = match.setdefault("headers", [])
                    if any(header["name"].lower() == "x-forwarded-for" for header in headers):
                        raise RuntimeError(f"Source guard overlaps existing header on {metadata['name']}")
                    headers.append({"name": "X-Forwarded-For", "type": "RegularExpression", "value": SOURCE})
                    entry = (metadata["namespace"], match)
                    if entry not in paths[listener]:
                        paths[listener].append(entry)
    guards = []
    for name, matches in paths.items():
        if len({ns for ns, _ in matches}) != 1:
            raise RuntimeError(f"Unexpected legacy route namespaces on listener {name}")
        ns = matches[0][0]
        guards.append(route("stage12-deny-" + name, ns, legacy_listeners[name], name, [match for _, match in matches]))
    return guards


def edge_grant(namespaces):
    return grant("stage12-legacy-deny", [{"group": GROUP, "kind": "HTTPRoute", "namespace": ns}
                                         for ns in sorted(namespaces)],
                 [{"group": "", "kind": "Service", "name": EDGE}])


def probe():
    apply([edge_grant({INGRESS, "cnpl-0901", "cattle-system", "platform-access", "argocd", "baseline-test", "baseline-prod"})])
    host = "gateway-08" + FQDN
    check_route = route(PROBE, INGRESS, host, "probe-https", [])
    match = {"path": {"type": "Exact", "value": PROBE_PATH}}
    headers = [{"name": "X-Forwarded-For", "type": "RegularExpression",
                "value": r"(?:.*,\s*)?172\.22\.92\.15"}]
    try:
        ensure_routes([{**check_route, "spec": {**check_route["spec"], "rules": [{
            **check_route["spec"]["rules"][0], "matches": [{**match, "headers": headers}],
        }]}}])
        wait_for(lambda: source_probe(host) == "403", "Real admin address did not match last-hop regex")
        headers[0]["value"] = SOURCE
        ensure_routes([{**check_route, "spec": {**check_route["spec"], "rules": [{
            **check_route["spec"]["rules"][0], "matches": [{**match, "headers": headers}],
        }]}}])
        wait_for(lambda: source_probe(host) == "404", "Spoofed collector source matched a trusted Gateway header")
    finally:
        execute(*KUBE, "delete", "httproute", PROBE, "-n", INGRESS, "--ignore-not-found")
    print("Gateway regex matched the observed admin source and ignored a forged .11/.14 header")


def source_probe(host):
    return execute("curl", "--silent", "--show-error", "--max-time", "5", "--cacert", str(CA),
                   "--resolve", f"{host}:443:{VIP}", "-H", "X-Forwarded-For: 172.22.92.11, 172.22.92.14",
                   "-o", "/dev/null", "-w", "%{http_code}", f"https://{host}{PROBE_PATH}")


def guards():
    documents = guard_documents()
    apply([edge_grant({item["metadata"]["namespace"] for item in documents})])
    ensure_routes(documents)
    print(f"Verified {len(documents)} legacy HTTPS deny routes while the original source ranges remain in force")


def config():
    return get("ciliumgatewayclassconfig", "cnpl-internal", "-n", INGRESS)


def ranges():
    service = get("service", "cilium-gateway-internal", "-n", INGRESS)
    if service["spec"].get("allocateLoadBalancerNodePorts") is not False:
        raise RuntimeError("Gateway NodePort allocation changed")
    return set(service["spec"]["loadBalancerSourceRanges"])


def guard_specs_current():
    for item in guard_documents():
        meta = item["metadata"]
        observed = get("httproute", meta["name"], "-n", meta["namespace"])
        if observed["metadata"].get("labels", {}).get("app.kubernetes.io/part-of") != OWNER["app.kubernetes.io/part-of"]:
            raise RuntimeError(f"Wrong legacy guard owner for {meta['name']}")
        observed_rule, = observed["spec"]["rules"]
        desired_rule, = item["spec"]["rules"]
        if observed_rule["matches"] != desired_rule["matches"] or not route_ready(item):
            raise RuntimeError(f"Stale or unready legacy guard {meta['name']}")
        backend, = observed_rule["backendRefs"]
        if (backend["name"], backend["namespace"], backend["port"]) != (EDGE, NS, 8080):
            raise RuntimeError(f"Unrecognized deny backend for {meta['name']}")


def curl_status(host, path, address=None, pair=None, spoof=False, redirect=False):
    command = ["curl", "--noproxy", "*", "--silent", "--show-error", "--connect-timeout", "3", "--max-time", "8",
               "--resolve", f"{host}:443:{VIP}", "-o", "/dev/null", "-w", "%{http_code}", f"https://{host}{path}"]
    if spoof:
        command += ["-H", "X-Forwarded-For: 172.22.92.15"]
    if redirect:
        command.append("--location")
    body = None
    if pair:
        command += ["--config", "-"]
        body = "user = " + json.dumps(pair["username"] + ":" + pair["password"]) + "\n"
    if address:
        command = remote(address, command)
    return execute(*command, data=body).strip()


def ingress_acceptance(expanded):
    values = json.loads((Path.home() / ".cnpl-secrets/stage12-lgt/ingest-auth.json").read_text())
    for name in COMPONENTS[:-1]:
        require_http(curl_status(name + FQDN, "/", redirect=True), "200", "admin " + name)
    host = "ingest" + FQDN
    require_http(curl_status(host, "/", pair=values["admin"]), "200", "admin ingest")
    require_http(curl_status(host, "/"), "403", "admin ingest missing credential")
    require_http(curl_status(host, "/", pair=values["dns"]), "403", "admin ingest wrong host credential")
    if not expanded:
        return
    guard_specs_current()
    for address, account in zip((cidr.removesuffix("/32") for cidr in ADDED), ("dns", "harbor", "gitlab", "nexus")):
        for service, paths in LEGACY_PATHS.items():
            for path in paths:
                require_http(curl_status(service, path, address=address, spoof=True), "403", f"{account} legacy {service}{path}")
        for name in COMPONENTS[:-1]:
            require_http(curl_status(name + FQDN, "/", address=address, spoof=True), "403", f"{account} denied {name}")
        require_http(curl_status(host, "/", address=address, pair=values[account]), "200", f"{account} ingest")
        require_http(curl_status(host, "/", address=address, pair=values["admin"]), "403", f"{account} wrong ingest credential")


def require_http(actual, expected, title):
    if actual != expected:
        raise RuntimeError(f"{title} returned {actual}, expected {expected}")
    print(f"{title} {actual}", flush=True)


def set_ranges(expected, desired):
    current = config()
    field = "/spec/service/loadBalancerSourceRanges"
    value = current["spec"]["service"]["loadBalancerSourceRanges"]
    if set(value) != set(expected):
        raise RuntimeError("Existing Gateway source ranges changed unexpectedly")
    test_patch("ciliumgatewayclassconfig", ("cnpl-internal", "-n", INGRESS), current,
               [{"op": "test", "path": field, "value": value}, {"op": "replace", "path": field, "value": list(desired)}])
    wait_for(lambda: ranges() == set(desired), "Gateway Service controller did not apply source ranges", timeout=45)


def source_policy():
    return {
        "apiVersion": "cilium.io/v2", "kind": "CiliumClusterwideNetworkPolicy",
        "metadata": {"name": "stage12-ingest-sources", "labels": OWNER},
        "spec": {"endpointSelector": {"matchExpressions": [{"key": "reserved:ingress", "operator": "Exists"}]},
                 "ingress": [{"fromCIDRSet": [{"cidr": address} for address in ADDED],
                              "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}]}]}]},
    }


def source_inputs():
    selected = get("servicel2statuses", "-n", "metallb-system")["items"]
    announcers = {item.get("status", {}).get("node") for item in selected
                  if item.get("status", {}).get("serviceName") == "cilium-gateway-internal"}
    if len(announcers) != 1 or not announcers <= {"infra01", "infra02"}:
        raise RuntimeError("Unexpected MetalLB announcer for the existing Gateway VIP")
    for address in GATEWAY_NODES:
        node = "infra01" if address.endswith(".104") else "infra02"
        addresses = get("node", node)["status"]["addresses"]
        if not any(entry["type"] == "InternalIP" and entry["address"] == address for entry in addresses):
            raise RuntimeError(f"Unexpected Gateway node address for {node}")
        state = execute(*remote(address, ("sudo", "-n", "firewall-cmd", "--state"))).strip()
        zone = execute(*remote(address, ("sudo", "-n", "firewall-cmd", "--get-zone-of-interface=ens18"))).strip()
        if (state, zone) != ("running", "public"):
            raise RuntimeError(f"Unexpected firewalld state on {node}")
        for source in ADDED:
            yield address, f'rule family="ipv4" source address="{source}" destination address="{VIP}/32" port port="443" protocol="tcp" accept'


def firewall_call(address, scope, operation, rule, *args):
    lookup = remote(address, ("sudo", "-n", "firewall-cmd", *scope, "--zone=public",
                              f"--{operation}-rich-rule={rule}", *args))
    if operation == "query":
        observed = subprocess.run(lookup, text=True, capture_output=True, timeout=15, check=False)
        if observed.returncode not in (0, 1):
            raise RuntimeError(f"Firewall rule query failed on {address}")
        return observed.returncode == 0
    execute(*lookup)
    return True


def temporary_firewall(rules):
    for address, rule in rules:
        if not firewall_call(address, (), "query", rule):
            firewall_call(address, (), "add", rule, "--timeout=240")


def persist_firewall(rules, changes):
    for address, rule in rules:
        if not firewall_call(address, ("--permanent",), "query", rule):
            firewall_call(address, ("--permanent",), "add", rule)
            changes.append((address, ("--permanent",), rule))
            if firewall_call(address, (), "query", rule):
                firewall_call(address, (), "remove", rule)
            firewall_call(address, (), "add", rule)
            changes.append((address, (), rule))


def verify_gateway():
    active = ranges()
    if active == set(ORIGINAL):
        ingress_acceptance(expanded=False)
    elif active == set(ORIGINAL + ADDED):
        observed = get("ciliumclusterwidenetworkpolicy", "stage12-ingest-sources")
        if observed["spec"] != source_policy()["spec"]:
            raise RuntimeError("Unexpected Stage 12 source policy")
        ingress_acceptance(expanded=True)
    else:
        raise RuntimeError("Unexpected Gateway source ranges")


def verify_gateway_expanded():
    if ranges() != set(ORIGINAL + ADDED):
        raise RuntimeError("Ingest DNS requires the verified Stage 12 source ranges")
    verify_gateway()


def close_ingest_sources():
    active = ranges()
    if active == set(ORIGINAL):
        return
    if active != set(ORIGINAL + ADDED):
        raise RuntimeError("Unrecognized Gateway source ranges; stop for ownership review")
    current = get("ciliumclusterwidenetworkpolicy", "stage12-ingest-sources")
    if current["metadata"].get("labels", {}).get("app.kubernetes.io/part-of") != OWNER["app.kubernetes.io/part-of"] or current["spec"] != source_policy()["spec"]:
        raise RuntimeError("The Ingest source policy did not match the Stage 12 declaration")
    execute(*KUBE, "delete", "ciliumclusterwidenetworkpolicy", "stage12-ingest-sources")
    set_ranges(ORIGINAL + ADDED, ORIGINAL)
    for address, rule in source_inputs():
        for scope in ((), ("--permanent",)):
            if firewall_call(address, scope, "query", rule):
                firewall_call(address, scope, "remove", rule)
    print("Original Gateway source ranges verified; stage 12 management listeners remain available")


def expand():
    if ranges() == set(ORIGINAL + ADDED):
        verify_gateway()
        return
    if ranges() != set(ORIGINAL):
        raise RuntimeError("Expected the original Gateway allow list")
    gateways = get("gateway", "-A")["items"]
    if [(item["metadata"]["namespace"], item["metadata"]["name"]) for item in gateways] != [(INGRESS, GATEWAY)] or get("ingress", "-A")["items"]:
        raise RuntimeError("Review source-rule scope with all Gateway and Ingress owners first")
    probe()
    guards()
    guard_specs_current()
    ingress_acceptance(expanded=False)
    rules = list(source_inputs())
    changes = []
    try:
        temporary_firewall(rules)
        set_ranges(ORIGINAL, ORIGINAL + ADDED)
        apply([source_policy()])
        time.sleep(4)
        verify_gateway()
        persist_firewall(rules, changes)
        for address, rule in rules:
            if not all(firewall_call(address, scope, "query", rule) for scope in ((), ("--permanent",))):
                raise RuntimeError(f"Firewall rule did not persist on {address}")
    except BaseException:
        execute(*KUBE, "delete", "ciliumclusterwidenetworkpolicy", "stage12-ingest-sources", "--ignore-not-found")
        if set(config()["spec"]["service"]["loadBalancerSourceRanges"]) == set(ORIGINAL + ADDED):
            set_ranges(ORIGINAL + ADDED, ORIGINAL)
        for address, scope, rule in reversed(changes):
            if firewall_call(address, scope, "query", rule):
                firewall_call(address, scope, "remove", rule)
        raise


def main():
    kube = get("namespace", "kube-system")
    observability = get("namespace", NS)
    environment = gateway()
    if (kube["metadata"]["uid"] != CLUSTER_UID or
            observability["metadata"].get("labels", {}).get("app.kubernetes.io/part-of") != OWNER["app.kubernetes.io/part-of"] or
            [item["value"] for item in environment["status"]["addresses"]] != [VIP]):
        raise SystemExit("Unexpected target Gateway or cluster")
    actions = {
        "routes": stage_routes,
        "probe": probe,
        "guards": guards,
        "expand": expand,
        "verify-gateway": verify_gateway,
        "verify-gateway-expanded": verify_gateway_expanded,
        "close-ingest-sources": close_ingest_sources,
    }
    if len(sys.argv) != 2 or sys.argv[1] not in actions:
        raise SystemExit("Expected one of " + ", ".join(actions))
    actions[sys.argv[1]]()


if __name__ == "__main__":
    main()
