#!/usr/bin/env python3
"""Verify Baseline HTTPS routing, cache policy, replicas and real data actions."""

import argparse
import json
import re
import ssl
import urllib.error
import urllib.request


def check(environment, java_version, spa_version, ca_path, run_checks):
    base = f"https://baseline-{environment}.k8s.internal.egon.top"
    context = ssl.create_default_context(cafile=ca_path)

    def request(path, method="GET", expected_status=200, headers=None):
        req = urllib.request.Request(
            f"{base}{path}", method=method,
            headers={"Connection": "close", **(headers or {})},
        )
        try:
            response = urllib.request.urlopen(req, context=context, timeout=25)
        except urllib.error.HTTPError as error:
            if error.status != expected_status:
                detail = error.read(500).decode(errors="replace")
                raise RuntimeError(f"{environment} {method} {path}: HTTP {error.status} {detail}") from None
            response = error
        with response:
            if response.status != expected_status:
                raise RuntimeError(f"{environment} {path}: expected {expected_status}, got {response.status}")
            return response.headers, response.read().decode()

    headers, index = request("/")
    assert "no-cache" in headers["Cache-Control"] and "text/html" in headers["Content-Type"]
    _, deep = request("/checks/postgres")
    assert deep == index, "Deep navigation did not serve the SPA shell"
    headers, js = request("/config.js")
    assert "no-cache" in headers["Cache-Control"]
    assert f'"version":"{spa_version}"' in js and '"apiBase":"/api"' in js
    assets = sorted(set(re.findall(r'["\'](/assets/[^"\']+\.(?:m?js|css))["\']', index)))
    assert assets, "No hashed assets found"
    for asset in assets:
        headers, _ = request(asset)
        assert "immutable" in headers["Cache-Control"]
    request("/assets/missing.NONEXISTENT.js", expected_status=404)
    headers, error = request("/api/this-route-does-not-exist", expected_status=404)
    assert error != index, "API 404 fell through to the SPA"
    request("/api/checks/postgres", method="POST", expected_status=403,
            headers={"Sec-Fetch-Site": "cross-site"})

    served_by = set()
    commits = set()
    for _ in range(16):
        _, body = request("/api/version")
        server = json.loads(body)
        assert server["version"] == java_version, server
        commits.add(server["commit"])
        served_by.add(server["pod"])
    assert len(served_by) >= 2, served_by
    assert len(commits) == 1 and re.fullmatch("[a-f0-9]{40}", next(iter(commits))), commits
    print(json.dumps({"environment": environment, "java": java_version, "spa": spa_version,
                      "commit": next(iter(commits)), "apiPods": sorted(served_by), "assets": assets}), flush=True)
    if not run_checks:
        return
    keys_by_check = {
        "postgres": ("transactionCommitted", "vectorHnsw", "replicaRead"),
        "redis": ("crossShardReadWrite", "targetedEviction", "refilledFromPostgres", "aclDenied"),
        "rabbitmq": ("publisherConfirms", "mandatoryReturn", "idempotent", "poisonRejected"),
    }
    for name, keys in keys_by_check.items():
        _, body = request(f"/api/checks/{name}", method="POST",
                          headers={"Sec-Fetch-Site": "same-origin"})
        result = json.loads(body)
        assert result["status"] == "pass" and all(result[key] for key in keys), result
        print(json.dumps({"check": name, **result}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("environment", choices=("test", "prod"))
    parser.add_argument("java_version")
    parser.add_argument("spa_version")
    parser.add_argument("--ca")
    parser.add_argument("--routes-only", action="store_true")
    args = parser.parse_args()
    check(args.environment, args.java_version, args.spa_version, args.ca, not args.routes_only)


if __name__ == "__main__":
    main()
