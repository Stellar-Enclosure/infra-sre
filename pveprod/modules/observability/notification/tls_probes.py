#!/usr/bin/python3
"""Read certificates with hostname verification on the registered HTTPS entries."""
import concurrent.futures
import json
import socket
import ssl
import time
from pathlib import Path


def probe(target, kube_ca):
    host, port = target["host"], target["port"]
    try:
        trust = target.get("trust", "system")
        if trust not in {"system", "kubernetes"}:
            raise ValueError("Unexpected certificate trust profile")
        context = ssl.create_default_context(cafile=str(kube_ca) if trust == "kubernetes" else None)
        with socket.create_connection((host, port), timeout=5) as stream:
            with context.wrap_socket(stream, server_hostname=host) as secure:
                certificate = secure.getpeercert()
                expires = ssl.cert_time_to_seconds(certificate["notAfter"])
                serial = certificate["serialNumber"]
        return host, {"success": 1, "expires": expires, "serial": serial, "checked": time.time()}
    except (OSError, ValueError, KeyError):
        return host, {"success": 0, "checked": time.time()}


def monitor_tls(metrics, kube_ca):
    targets = json.loads(Path(__file__).with_name("tls-targets.json").read_text())
    if not targets or len(targets) > 64 or len({t["host"] for t in targets}) != len(targets):
        raise RuntimeError("Unexpected TLS target inventory")
    while True:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = dict(pool.map(lambda target: probe(target, kube_ca), targets))
        metrics.tls_results = results
        time.sleep(300)


def metric_lines(results):
    now = time.time()
    output = ["# TYPE cnpl_tls_probe_success gauge",
              "# TYPE cnpl_tls_certificate_not_after_seconds gauge",
              "# TYPE cnpl_tls_certificate_remaining_days gauge",
              "# TYPE cnpl_tls_certificate_info gauge",
              "# TYPE cnpl_tls_probe_checked_timestamp_seconds gauge"]
    for name, result in sorted(results.items()):
        label = "{target=" + json.dumps(name) + "}"
        output.append(f"cnpl_tls_probe_success{label} {result['success']}")
        output.append(f"cnpl_tls_probe_checked_timestamp_seconds{label} {result['checked']:.3f}")
        if "expires" in result:
            output.append(f"cnpl_tls_certificate_not_after_seconds{label} {result['expires']:.0f}")
            output.append(f"cnpl_tls_certificate_remaining_days{label} {(result['expires'] - now) / 86400:.6f}")
        if "serial" in result:
            info = "{target=" + json.dumps(name) + ",serial=" + json.dumps(result["serial"]) + "}"
            output.append(f"cnpl_tls_certificate_info{info} 1")
    return output
