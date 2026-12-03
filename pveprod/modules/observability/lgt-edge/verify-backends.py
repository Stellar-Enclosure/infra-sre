#!/usr/bin/env python3
"""Verify the provisioned datasource connections and run an isolated log/trace canary."""
import argparse
import base64
import json
from pathlib import Path
import secrets
import ssl
import struct
import time
import urllib.parse
import urllib.request
import urllib.error

FQDN = ".k8s.internal.egon.top"
AUTH = Path.home() / ".cnpl-secrets/stage12-lgt"
CA = Path.home() / ".cnpl-pki/root/ca.crt"
GRAFANA = "https://grafana" + FQDN
INGEST = "https://ingest" + FQDN


def request(url, login=None, data=None, expected=200, headers=None):
    headers = {"Accept": "application/json", **(headers or {})}
    if login:
        headers["Authorization"] = "Basic " + base64.b64encode(
            f"{login[0]}:{login[1]}".encode()).decode()
    if data is not None and not isinstance(data, bytes):
        headers["Content-Type"] = "application/json"
        data = json.dumps(data).encode()
    req = urllib.request.Request(url, data=data, headers=headers)
    kwargs = {"context": ssl.create_default_context(cafile=str(CA))} if url.startswith("https://") else {}
    try:
        with urllib.request.urlopen(req, timeout=7, **kwargs) as response:
            status, result = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, result = exc.code, b""
    if status != expected:
        raise RuntimeError(f"{urllib.parse.urlsplit(url).path}: HTTP {status}, expected {expected}")
    return json.loads(result) if result else None


def varint(number):
    encoded = bytearray()
    while number >= 128:
        encoded.append((number & 127) | 128)
        number >>= 7
    encoded.append(number)
    return bytes(encoded)


def protobuf_field(field, value):
    return varint((field << 3) | 2) + varint(len(value)) + value


def remote_write_probe(stamp, service):
    """Encode a Prometheus v1 WriteRequest as a Snappy literal block."""
    labels = (("__name__", "cnpl_stage12_ingest_probe"), ("job", service))
    timeseries = b"".join(protobuf_field(1, protobuf_field(1, name.encode()) + protobuf_field(2, value.encode()))
                         for name, value in labels)
    sample = b"\x09" + struct.pack("<d", 1.0) + b"\x10" + varint(stamp // 1_000_000)
    uncompressed = protobuf_field(1, timeseries + protobuf_field(2, sample))
    length = len(uncompressed) - 1
    if length < 60:
        tag = bytes([length << 2])
    else:
        count = (length.bit_length() + 7) // 8
        tag = bytes([(59 + count) << 2]) + length.to_bytes(count, "little")
    return varint(len(uncompressed)) + tag + uncompressed


def grafana_login():
    raw = (AUTH / "grafana.password").read_text()
    for password in dict.fromkeys((raw.rstrip("\n"), raw)):
        try:
            request(GRAFANA + "/api/user", login=("admin", password))
            return "admin", password
        except RuntimeError:
            continue
    raise RuntimeError("The protected Grafana admin credential did not authenticate")


def datasource_check(login):
    datasources = request(GRAFANA + "/api/datasources", login)
    expected = {"stage12-prometheus", "stage12-loki", "stage12-tempo"}
    sources = {item["uid"]: item for item in datasources if item["uid"] in expected}
    assert set(sources) == expected, "Provisioned datasource UIDs differ"
    assert sources["stage12-prometheus"]["jsonData"]["exemplarTraceIdDestinations"][0]["datasourceUid"] == "stage12-tempo"
    assert sources["stage12-loki"]["jsonData"]["derivedFields"][0]["datasourceUid"] == "stage12-tempo"
    assert sources["stage12-tempo"]["jsonData"]["tracesToLogsV2"]["datasourceUid"] == "stage12-loki"
    for uid in sorted(expected):
        status = request(f"{GRAFANA}/api/datasources/uid/{uid}/health", login)
        assert status.get("status") == "OK", f"Datasource {uid} health failed"
        print(f"Grafana datasource {uid}: OK", flush=True)
    dashboard_files = sorted((Path(__file__).resolve().parent / "dashboards").glob("stage12-*.json"))
    assert dashboard_files, "Dashboard source inventory is empty"
    for path in dashboard_files:
        uid = json.loads(path.read_text())["uid"]
        dashboard = request(f"{GRAFANA}/api/dashboards/uid/{uid}", login)
        assert dashboard["dashboard"]["panels"], f"Missing dashboard panels {uid}"
    print(f"{len(dashboard_files)} dashboards and three correlation references verified", flush=True)


def synthetic(login):
    collector = json.loads((AUTH / "ingest-auth.json").read_text())["admin"]
    stamp = time.time_ns()
    trace_id, span_id = secrets.token_hex(16), secrets.token_hex(8)
    service = "cnpl-stage12-smoke"
    collector_login = (collector["username"], collector["password"])
    process = {
        "resourceSpans": [{
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]},
            "scopeSpans": [{"scope": {"name": service}, "spans": [{
                "traceId": trace_id, "spanId": span_id, "name": "stage12-backend-check",
                "kind": 2, "startTimeUnixNano": str(stamp - 10_000_000), "endTimeUnixNano": str(stamp),
                "attributes": [{"key": "http.request.method", "value": {"stringValue": "GET"}}],
            }]}],
        }]
    }
    request("http://127.0.0.1:14318/v1/traces", data=process)
    log_line = json.dumps({"message": "stage12 backend test", "trace_id": trace_id, "span_id": span_id})
    request(INGEST + "/loki/api/v1/push", collector_login, {
        "streams": [{"stream": {"job": service}, "values": [[str(stamp), log_line]]}]
    }, expected=204)
    request(INGEST + "/prometheus/api/v1/write", collector_login, remote_write_probe(stamp, service), expected=204,
            headers={"Content-Encoding": "snappy", "Content-Type": "application/x-protobuf",
                     "X-Prometheus-Remote-Write-Version": "0.1.0"})
    base = GRAFANA + "/api/datasources/proxy/uid/"
    loki = base + "stage12-loki/loki/api/v1/query_range?" + urllib.parse.urlencode({
        "query": f'{{job="{service}"}} | json | trace_id="{trace_id}"', "limit": 1,
    })
    metrics = base + "stage12-prometheus/api/v1/query?" + urllib.parse.urlencode({
        "query": f'traces_spanmetrics_calls_total{{source="tempo",service="{service}"}}',
    })
    ingest_metrics = base + "stage12-prometheus/api/v1/query?query=cnpl_stage12_ingest_probe"
    trace = base + "stage12-tempo/api/traces/" + trace_id
    checks = {
        "LogQL readback": lambda: trace_id in json.dumps(request(loki, login)["data"]["result"]),
        "Tempo trace readback": lambda: "stage12-backend-check" in json.dumps(request(trace, login)),
        "Tempo span metrics -> Prometheus": lambda: bool(request(metrics, login)["data"]["result"]),
        "External metrics write -> Prometheus": lambda: bool(request(ingest_metrics, login)["data"]["result"]),
    }
    deadline = time.monotonic() + 100
    while checks and time.monotonic() < deadline:
        for title, validate in list(checks.items()):
            try:
                ready = validate()
            except RuntimeError:
                ready = False
            if ready:
                print(f"{title}: OK", flush=True)
                del checks[title]
        if checks:
            time.sleep(3)
    if checks:
        raise RuntimeError("Missing synthetic readback: " + ", ".join(checks))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--synthetic", action="store_true")
    options = parser.parse_args()
    login = grafana_login()
    datasource_check(login)
    if options.synthetic:
        synthetic(login)


if __name__ == "__main__":
    main()
