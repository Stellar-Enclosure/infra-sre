#!/usr/bin/env python3
"""Verify Rancher's live node metrics and optionally refresh a missing Steve schema."""

import argparse
import datetime as dt
import http.cookiejar
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


BASE = "https://rancher.egon.top"
UID = "d0273516-a649-4372-8292-01e7b69f9b79"
KUBECONFIG = Path.home() / ".kube/pveprod-07-04.conf"
EXPECTED = {"cp01", "cp02", "cp03", "infra01", "infra02", "storage01", "storage02", "storage03", "worker01", "worker02"}
RAW = "/k8s/clusters/local/apis/metrics.k8s.io/v1beta1/nodes"
STEVE = "/k8s/clusters/local/v1/metrics.k8s.io.nodemetrics"
SCHEMA = "/k8s/clusters/local/v1/schema/metrics.k8s.io.nodemetrics"
UI_METRICS = "/v1/metrics.k8s.io.nodes"


def kube(*arguments):
    result = subprocess.run(["kubectl", "--kubeconfig", str(KUBECONFIG), "--request-timeout=15s", *arguments],
                            text=True, capture_output=True, timeout=20)
    if result.returncode:
        raise RuntimeError("Kubernetes metrics preflight or Rancher rollout operation failed")
    return result.stdout


def metrics(obj):
    items = obj.get("data", obj.get("items", []))
    if {item["metadata"]["name"] for item in items} != EXPECTED or len(items) != 10:
        raise RuntimeError("Expected exactly the ten registered nodes")
    now = dt.datetime.now(dt.timezone.utc)
    rows = []
    for item in items:
        age = (now - dt.datetime.fromisoformat(item["timestamp"].replace("Z", "+00:00"))).total_seconds()
        usage = item["usage"]
        if not -5 <= age <= 90 or any(not re.fullmatch(r"[0-9.]+[A-Za-z]*", usage[key]) for key in ("cpu", "memory")):
            raise RuntimeError("Node CPU/memory samples are missing or stale")
        rows.append({"node": item["metadata"]["name"], "timestamp": item["timestamp"],
                     "ageSeconds": round(age, 3), "usage": usage})
    return sorted(rows, key=lambda row: row["node"])


class Session:
    def __init__(self):
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                  urllib.request.HTTPCookieProcessor(self.cookies))

    def request(self, path, payload=None):
        request = urllib.request.Request(BASE + path,
            data=None if payload is None else json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "Accept": "application/json", "Origin": BASE,
                     "Referer": BASE + "/dashboard/auth/login"})
        try:
            with self.opener.open(request, timeout=15) as response:
                status, data = response.status, response.read()
        except urllib.error.HTTPError as error:
            status, data = error.code, error.read()
            error.close()
        try:
            return status, json.loads(data)
        except ValueError:
            return status, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh-schema", action="store_true",
                        help="roll Rancher only when native metrics work and its Steve schema is absent")
    args = parser.parse_args()
    os.umask(0o077)
    if os.uname().nodename.split(".")[0] != "admin" or kube("get", "ns", "kube-system", "-o", "jsonpath={.metadata.uid}") != UID:
        raise RuntimeError("Run on the registered admin VM")
    password = sys.stdin.read().removesuffix("\n")
    if not password or any(char in password for char in "\r\n"):
        raise RuntimeError("Supply the existing Rancher root password through stdin")
    metrics(json.loads(kube("get", "--raw", "/apis/metrics.k8s.io/v1beta1/nodes")))
    session = Session()
    login, _ = session.request("/v1-public/login", {"type": "localProvider", "username": "root",
        "password": password, "responseType": "cookie", "description": "Stage 12 live metrics verification"})
    password = None
    if login != 200 or not any(cookie.name == "R_SESS" and cookie.secure for cookie in session.cookies):
        raise RuntimeError(f"Rancher root login HTTP {login}")
    try:
        raw_code, raw = session.request(RAW)
        if raw_code != 200:
            raise RuntimeError(f"Rancher native Metrics API HTTP {raw_code}")
        metrics(raw)
        schema_code, _ = session.request(SCHEMA)
        steve_code, data = session.request(STEVE)
        before = {"raw": raw_code, "schema": schema_code, "steve": steve_code}
        if args.refresh_schema and schema_code == steve_code == 404:
            deployment = json.loads(kube("-n", "cattle-system", "get", "deploy", "rancher", "-o", "json"))
            spec = deployment["spec"]
            image = spec["template"]["spec"]["containers"][0]["image"]
            if (spec["replicas"] != 1 or spec["strategy"]["rollingUpdate"]["maxUnavailable"] != 0
                    or not re.fullmatch(r"harbor\.k8s\.internal\.egon\.top/.+@sha256:[0-9a-f]{64}", image)):
                raise RuntimeError("Rancher deployment differs from the registered safe rollout")
            kube("-n", "cattle-system", "rollout", "restart", "deploy/rancher")
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                schema_code, _ = session.request(SCHEMA)
                steve_code, data = session.request(STEVE)
                if schema_code == steve_code == 200:
                    break
                time.sleep(3)
        if schema_code != 200 or steve_code != 200:
            raise RuntimeError(f"Rancher Steve metrics HTTP {steve_code}, schema HTTP {schema_code}")
        rows = metrics(data)
        ui_code, ui_data = session.request(UI_METRICS)
        if ui_code != 200:
            raise RuntimeError(f"Rancher Nodes UI metrics endpoint HTTP {ui_code}")
        metrics(ui_data)
        evidence = {"checkedAt": dt.datetime.now(dt.timezone.utc).isoformat(), "clusterUID": UID,
                    "before": before, "after": {"schema": schema_code, "steve": steve_code,
                    "uiEndpoint": UI_METRICS, "uiStatus": ui_code}, "nodes": rows}
        state = Path.home() / ".local/state/cnpl/pveprod-12-rancher"
        state.mkdir(parents=True, mode=0o700, exist_ok=True)
        (state / "node-metrics-check.json").write_text(json.dumps(evidence, indent=2) + "\n")
        print(json.dumps(evidence, indent=2))
    finally:
        session.request("/v1/logout", {})


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, KeyError) as error:
        raise SystemExit(str(error)) from None
