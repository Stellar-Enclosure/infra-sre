"""Additive telemetry edges for the four Stellar test backend namespaces."""

MANAGEMENT_LABEL = "stellar.io/management-port"
STELLAR_NAMESPACES = (
    "stellar-apps-test",
    "stellar-permission-test",
    "stellar-platform-test",
    "stellar-system-test",
)
POLICY = "stage12-stellar-test-telemetry"
ALLOY = {"observability.egon.top/component": "alloy-cluster"}
JAVA = {MANAGEMENT_LABEL: "9090"}


def telemetry_endpoint(namespace, labels):
    return {"matchLabels": {
        "k8s:io.kubernetes.pod.namespace": namespace,
        **{f"k8s:{key}": value for key, value in labels.items()},
    }}


def telemetry_rule(direction, peers, *ports):
    return {direction: peers, "toPorts": [{"ports": [
        {"port": str(port), "protocol": "TCP"} for port in ports
    ]}]}


def stellar_policies(cnp):
    collector = [telemetry_endpoint("observability", ALLOY)]
    workloads = [telemetry_endpoint(namespace, JAVA) for namespace in STELLAR_NAMESPACES]
    additive = {"ingress": False, "egress": False}
    for namespace in STELLAR_NAMESPACES:
        yield cnp(POLICY, namespace, endpointSelector={"matchLabels": JAVA},
                  enableDefaultDeny=additive,
                  ingress=[telemetry_rule("fromEndpoints", collector, 9090)],
                  egress=[telemetry_rule("toEndpoints", collector, 4317, 4318)])
    yield cnp(POLICY, "observability", endpointSelector={"matchLabels": ALLOY},
              enableDefaultDeny=additive,
              ingress=[telemetry_rule("fromEndpoints", workloads, 4317, 4318)],
              egress=[telemetry_rule("toEndpoints", workloads, 9090)])
