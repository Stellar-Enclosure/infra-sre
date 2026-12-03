#!/usr/bin/env python3
"""Follow a real Baseline request through Grafana's three provisioned data sources."""

import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import ssl
import stat
import time
import urllib.error
import urllib.parse
import urllib.request


GRAFANA = "https://grafana.k8s.internal.egon.top"
PROXY = GRAFANA + "/api/datasources/proxy/uid/"
CA = Path.home() / ".cnpl-pki/root/ca.crt"
CREDENTIAL = Path.home() / ".cnpl-secrets/stage12-lgt/grafana.password"
PROBE = "/api/stage12/trace-probe"
CHILDREN = {"postgresql.replica.read", "redis.ping", "rabbitmq.queue.inspect"}


def request(url, *, auth=None, headers=None, expected=200):
    values = {"Accept": "application/json", **(headers or {})}
    if auth is not None:
        values["Authorization"] = "Basic " + auth
    context = ssl.create_default_context(cafile=str(CA))
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=values), context=context, timeout=12) as response:
            status, content = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, content = error.code, b""
    if status != expected:
        raise RuntimeError(f"{urllib.parse.urlsplit(url).path} returned HTTP {status} (expected {expected})")
    return json.loads(content) if content else None


def grafana_auth():
    properties = CREDENTIAL.lstat()
    if not stat.S_ISREG(properties.st_mode) or properties.st_uid != os.getuid() or stat.S_IMODE(properties.st_mode) != 0o600:
        raise SystemExit("Expected a protected Grafana credential file")
    raw = CREDENTIAL.read_text()
    for password in dict.fromkeys((raw.rstrip("\n"), raw)):
        auth = base64.b64encode(("admin:" + password).encode()).decode()
        try:
            request(GRAFANA + "/api/user", auth=auth)
            return auth
        except RuntimeError:
            continue
    raise SystemExit("Grafana credential did not authenticate")


def query(uid, path, parameters, auth):
    return request(f"{PROXY}{uid}{path}?{urllib.parse.urlencode(parameters)}", auth=auth)


def trace_spans(payload):
    if isinstance(payload, dict):
        if {"name", "spanId", "traceId"} <= payload.keys():
            yield payload
        for child in payload.values():
            yield from trace_spans(child)
    elif isinstance(payload, list):
        for child in payload:
            yield from trace_spans(child)


def ancestry(payload):
    spans = list(trace_spans(payload))
    children = {span["name"]: span for span in spans if span["name"] in CHILDREN}
    if set(children) != CHILDREN:
        return None
    parents = {child.get("parentSpanId") for child in children.values()}
    if len(parents) != 1:
        return None
    parent_id = parents.pop()
    parent = next((span for span in spans if span["spanId"] == parent_id and "get" in span["name"].lower()), None)
    if parent is not None:
        return {"httpSpan": parent["name"], "childSpans": sorted(children), "spanCount": len(spans)}
    return None


def trace_id_of(exemplar):
    return exemplar["labels"].get("trace_id") or exemplar["labels"].get("traceId")


def validate_links(auth):
    entries = request(GRAFANA + "/api/datasources", auth=auth)
    sources = {item["uid"]: item["jsonData"] for item in entries}
    destinations = sources["stage12-prometheus"]["exemplarTraceIdDestinations"]
    links = sources["stage12-tempo"]["tracesToLogsV2"]
    derived = sources["stage12-loki"]["derivedFields"]
    if not any(item.get("name") in {"trace_id", "traceId"} and item.get("datasourceUid") == "stage12-tempo"
               for item in destinations):
        raise SystemExit("Grafana exemplar link is missing")
    if links.get("datasourceUid") != "stage12-loki" or "trace_id" not in links.get("query", ""):
        raise SystemExit("Grafana Tempo-to-Loki link is missing")
    if not any(item.get("datasourceUid") == "stage12-tempo" and "trace_id" in item.get("matcherRegex", "")
               for item in derived):
        raise SystemExit("Grafana Loki-to-Tempo link is missing")


def run(environment, auth, timeout):
    namespace = f"baseline-{environment}"
    endpoint = f"https://{namespace}.k8s.internal.egon.top"
    request(endpoint + PROBE, expected=404)
    request(endpoint + "/api/stage12/release-probe", headers={"X-CNPL-Stage12-Probe": "release-drill"})
    request(endpoint + "/api/stage12/load", expected=404)
    if environment == "prod":
        request(endpoint + "/api/stage12/load", headers={"X-CNPL-Stage12-Probe": "load-drill"})
    trace_id = secrets.token_hex(16)
    upstream = secrets.token_hex(8)
    begin = time.time() - 10
    result = request(endpoint + PROBE, headers={"X-CNPL-Stage12-Probe": "trace-drill",
                                               "traceparent": f"00-{trace_id}-{upstream}-01"})
    if result.get("status") != "pass" or result.get("trace_id") != trace_id:
        raise SystemExit("Demo did not propagate the sampled request trace ID")
    selector = f'http_server_requests_seconds_bucket{{namespace="{namespace}",job="baseline-java",uri="{PROBE}",status="200"}}'
    deadline = time.monotonic() + timeout
    metrics_evidence = trace_evidence = logs_evidence = None
    while time.monotonic() < deadline:
        if metrics_evidence is None:
            payload = query("stage12-prometheus", "/api/v1/query_exemplars",
                            {"query": selector, "start": begin, "end": time.time()}, auth)
            for series in payload["data"]:
                if environment == "prod" and not series["seriesLabels"].get("rollout_hash"):
                    continue
                for exemplar in series["exemplars"]:
                    if trace_id_of(exemplar) == trace_id:
                        metrics_evidence = {"series": series["seriesLabels"], "exemplar": exemplar}
                        break
        if trace_evidence is None:
            try:
                payload = request(f"{PROXY}stage12-tempo/api/traces/{trace_id}", auth=auth)
            except RuntimeError:
                pass
            else:
                trace_evidence = ancestry(payload)
        if logs_evidence is None:
            log_query = f'{{namespace="{namespace}",container="java"}} | json | trace_id="{trace_id}"'
            payload = query("stage12-loki", "/loki/api/v1/query_range", {
                "query": log_query, "start": int(begin * 1_000_000_000), "end": time.time_ns(), "limit": 20,
            }, auth)
            lines = [json.loads(line) for stream in payload["data"]["result"] for _, line in stream["values"]]
            messages = [line["message"] for line in lines if line.get("trace_id") == trace_id and line.get("span_id")]
            expected = [f"Stage 12 probe {name} succeeded" for name in CHILDREN]
            if all(message in messages for message in expected) and "Stage 12 dependency trace probe complete" in messages:
                logs_evidence = {"logCount": len(messages), "messages": sorted(messages)}
        if metrics_evidence and trace_evidence and logs_evidence:
            print(json.dumps({"environment": namespace, "traceId": trace_id, "requestStatus": result["status"],
                              **metrics_evidence, **trace_evidence, **logs_evidence}, sort_keys=True), flush=True)
            return
        time.sleep(4)
    raise SystemExit(f"{namespace} trace {trace_id}: exemplar={bool(metrics_evidence)}, "
                     f"Tempo ancestry={bool(trace_evidence)}, Loki logs={bool(logs_evidence)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("environments", choices=("test", "prod"), nargs="+")
    parser.add_argument("--timeout", type=int, default=150)
    arguments = parser.parse_args()
    if os.uname().nodename.split(".")[0] != "admin":
        raise SystemExit("Run on the registered admin VM")
    auth = grafana_auth()
    validate_links(auth)
    for environment in arguments.environments:
        run(environment, auth, arguments.timeout)


if __name__ == "__main__":
    main()
