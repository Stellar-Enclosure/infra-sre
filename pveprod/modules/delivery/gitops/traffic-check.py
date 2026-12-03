#!/usr/bin/env python3
"""Verify live Cilium weights and independently sample the public Demo version endpoint."""

import argparse
from collections import Counter
import concurrent.futures
import json
import re
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request

from control import CLUSTER_UID, kubectl

HOST = "baseline-prod.k8s.internal.egon.top"
NS = "baseline-prod"
APPS = ("baseline-java", "baseline-spa")
TLS = ssl.create_default_context()


def route_weights():
    obj = json.loads(kubectl("-n", NS, "get", "httproute", *APPS, "-o", "json"))
    return {
        route["metadata"]["name"]: {
            service["name"].rsplit("-", 1)[1]: service["weight"]
            for service in route["spec"]["rules"][0]["backendRefs"]
        }
        for route in obj["items"]
    }


def wait_weights(canary, timeout):
    end = time.monotonic() + timeout
    want = {"stable": 100 - canary, "canary": canary}
    while time.monotonic() < end:
        current = route_weights()
        if all(current[app] == want for app in APPS):
            return current
        time.sleep(1)
    raise RuntimeError(f"Weight convergence timed out: {current}")


def get_version(spa=False):
    path = "/config.js" if spa else "/api/version"
    req = urllib.request.Request(f"https://{HOST}{path}", headers={"Connection": "close"})
    try:
        with urllib.request.urlopen(req, context=TLS, timeout=8) as response:
            if spa:
                version = re.search(r'"version":"(v[0-9]+)"', response.read().decode())
                return version[1] if version else "SPA version unavailable"
            return json.load(response)["version"]
    except urllib.error.HTTPError as error:
        return f"HTTP {error.code}"
    except (OSError, ValueError) as error:
        return f"Request error: {type(error).__name__}"


def sample(stable, canary, weight):
    java = Counter(get_version() for _ in range(100))
    spa = Counter(get_version(spa=True) for _ in range(100))
    print(json.dumps({"stage": "sample", "weights": route_weights(), "observed": java,
                      "spaObserved": spa}), flush=True)
    for observed in (java, spa):
        if set(observed) - {stable, canary}:
            raise RuntimeError(f"Unexpected response in sample: {observed}")
        if weight == 0:
            assert observed == {stable: 100}, observed
        elif weight == 10:
            assert 2 <= observed[canary] <= 22, observed
        elif weight == 50:
            assert 32 <= observed[canary] <= 68, observed


def abort(stable, canary):
    before = wait_weights(10, 15)
    sample(stable, canary, 10)
    stop = threading.Event()
    observations = []

    def client():
        while not stop.is_set():
            value = get_version()
            observations.append((time.monotonic(), value))
            time.sleep(0.07)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        sampler = pool.submit(client)
        time.sleep(1)
        start = time.monotonic()
        try:
            for app in APPS:
                print(kubectl("argo", "rollouts", "abort", app, "-n", NS).strip(), flush=True)
            after = wait_weights(0, 35)
            changed = time.monotonic()
            time.sleep(3)
        finally:
            stop.set()
        sampler.result()
    during = Counter(value for _stamp, value in observations)
    post = Counter(value for stamp, value in observations if stamp > changed + 1.0)
    print(json.dumps({"stage": "abort", "before": before, "after": after,
                      "route_switch_seconds": round(changed - start, 3),
                      "continuous_samples": during, "post_switch_samples": post}), flush=True)
    assert post[stable] >= 5 and set(post) == {stable}, post
    assert not (set(during) - {stable, canary}), during
    sample(stable, canary, 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("sample", "abort"))
    parser.add_argument("stable")
    parser.add_argument("canary")
    parser.add_argument("--weight", type=int, choices=(0, 10, 50))
    args = parser.parse_args()
    assert kubectl("get", "ns", "kube-system", "-o", "jsonpath={.metadata.uid}") == CLUSTER_UID
    if args.action == "abort":
        abort(args.stable, args.canary)
    else:
        if args.weight is None:
            parser.error("sample requires --weight")
        wait_weights(args.weight, 70)
        sample(args.stable, args.canary, args.weight)


if __name__ == "__main__":
    main()
