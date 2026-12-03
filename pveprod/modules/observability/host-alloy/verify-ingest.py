#!/usr/bin/env python3
"""Verify VM/host samples and journal markers at the two storage backends."""
import argparse
import datetime
import json
import os
import re
import socket
import subprocess
import time
import urllib.parse
import urllib.request
from contextlib import ExitStack
from pathlib import Path


HOSTS = {"prodpve92", "admin", "dns", "harbor", "gitlab", "nexus"}
GITLAB_COMPONENTS = {"puma", "sidekiq", "workhorse", "gitaly", "postgresql", "redis", "gitlab-exporter"}
GUESTS = {f"qemu/{value}" for value in [*range(911, 916), *range(1001, 1011)]}


def json_api(port, path, params):
    url = f"http://127.0.0.1:{port}{path}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(url, timeout=6) as result:
        data = json.load(result)
    if data.get("status") != "success":
        raise RuntimeError("Metrics or logs query failed")
    return data["data"]["result"]


def port_forward(stack, name, service_port):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    process = subprocess.Popen(["kubectl", "-n", "observability", "port-forward", "--address=127.0.0.1",
                                f"service/{name}", f"{port}:{service_port}"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
    def cancel():
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    stack.callback(cancel)
    for _ in range(25):
        if process.poll() is not None:
            break
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return port
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"Port-forward unavailable for {name}")


def query(port, expression):
    return json_api(port, "/api/v1/query", {"query": expression})


def verify(prom, loki, marker):
    freshness = query(prom, 'time() - timestamp(node_uname_info{job="stage12-host-os",origin="host"})')
    nodes = {item["metric"]["instance"]: round(float(item["value"][1]), 1) for item in freshness}
    gitlab = {item["metric"]["component"] for item in query(prom, 'up{job="stage12-host-gitlab"} == 1')}
    guests = {item["metric"]["id"] for item in query(prom, 'pve_up{job="stage12-pve",id=~"qemu/.*"}')}
    nexus = bool(query(prom, 'up{job="stage12-host-nexus",instance="nexus"} == 1'))
    thin = {item["metric"]["__name__"]: float(item["value"][1]) for item in query(
        prom, '{__name__=~"cnpl_pve_thin_pool_(data|metadata)_percent",pool="local-lvm",job="stage12-host-os"}')}
    smart = {item["metric"]["__name__"]: float(item["value"][1]) for item in query(
        prom, '{__name__=~"cnpl_pve_ssd_(smart_healthy|temperature_celsius)",device="sda",job="stage12-host-os"}')}
    values = json_api(loki, "/loki/api/v1/query_range", {
        "query": '{origin="host",source="journal",service="cnpl-stage12-alloy-proof"} |= "' + marker + '"',
        "start": str(int((time.time() - 1200) * 1e9)), "end": str(time.time_ns()), "limit": "100",
    })
    logs = {}
    for stream in values:
        host = stream["stream"]["host"]
        logs[host] = logs.get(host, 0) + len(stream["values"])
    result = {"node_age_seconds": nodes, "journal_markers": logs, "gitlab_components": sorted(gitlab),
              "pve_guest_metrics": len(GUESTS & guests), "pve_thin_pool": thin, "pve_ssd_smart": smart,
              "nexus_native_metrics": nexus}
    accepted = (set(nodes) == HOSTS and len(freshness) == len(HOSTS) and max(nodes.values()) < 100
                and logs == dict.fromkeys(HOSTS, 1) and gitlab == GITLAB_COMPONENTS and GUESTS <= guests
                and len(thin) == 2 and len(smart) == 2 and nexus)
    return accepted, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("marker", type=lambda text: text if re.fullmatch(r"cnpl-stage12-host-proof-[a-f0-9]{16}", text) else parser.error("Invalid run marker"))
    args = parser.parse_args()
    if socket.gethostname().split(".")[0] != "admin":
        raise SystemExit("Run on the registered admin host")
    os.environ["KUBECONFIG"] = str(Path.home() / ".kube/pveprod-07-04.conf")
    uid = subprocess.check_output(["kubectl", "get", "namespace", "kube-system", "-o", "jsonpath={.metadata.uid}"], text=True, timeout=15)
    if uid != "d0273516-a649-4372-8292-01e7b69f9b79":
        raise SystemExit("Unexpected Kubernetes cluster")
    with ExitStack() as stack:
        prom = port_forward(stack, "prometheus", 9090)
        loki = port_forward(stack, "loki", 3100)
        for _ in range(28):
            accepted, result = verify(prom, loki, args.marker)
            if accepted:
                break
            time.sleep(5)
    result["verified_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    result["accepted"] = accepted
    print(json.dumps(result, sort_keys=True))
    return 0 if accepted else 1


if __name__ == "__main__":
    raise SystemExit(main())
